"""Row-by-row reconciliation: does raw.current hold exactly what the sources hold?

For every table, each live source row is fingerprinted (key + normalised
values) and compared with the live rows in raw.current. The report lists rows
missing from the warehouse, rows the warehouse still has but the source
deleted ("zombies"), and rows whose values differ.

Run it when the sources are quiet, or right after a sync: a row written in
between shows up as a difference that the next sync resolves.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

import psycopg
import pymysql.cursors

from . import cdc_shop, extract_pos
from .config import Settings
from .db import mssql, mysql
from .load import dumps


@dataclass
class TableReport:
    source: str
    table: str
    source_rows: int
    warehouse_rows: int
    missing: list = field(default_factory=list)
    zombies: list = field(default_factory=list)
    different: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.missing or self.zombies or self.different)


def _fingerprint(row: dict) -> str:
    # Values round-trip through JSON on the way to the warehouse; compare in that form.
    return hashlib.sha256(dumps(json.loads(dumps(row))).encode()).hexdigest()


def _key(pk_cols: list[str], row: dict) -> str:
    return dumps({k: row[k] for k in pk_cols})


def _compare(source: str, table: str, keys: list[str], src_rows, wh: psycopg.Connection) -> TableReport:
    src = {_key(keys, r): _fingerprint(r) for r in src_rows}
    dw = {
        dumps(pk): _fingerprint(row)
        for pk, row in wh.execute(
            "select pk, row from raw.current where source = %s and table_name = %s and not deleted",
            (source, table),
        )
    }
    rep = TableReport(source, table, len(src), len(dw))
    rep.missing = sorted(k for k in src.keys() - dw.keys())
    rep.zombies = sorted(k for k in dw.keys() - src.keys())
    rep.different = sorted(k for k in src.keys() & dw.keys() if src[k] != dw[k])
    return rep


def run(s: Settings, wh: psycopg.Connection) -> list[TableReport]:
    reports = []
    ms = mssql(s)
    try:
        cur = ms.cursor(as_dict=True)
        for table, keys in extract_pos.TABLES.items():
            cur.execute(f"select * from dbo.{table}")
            rows = []
            for r in cur.fetchall():
                r.pop("rv", None)
                rows.append(r)
            reports.append(_compare("pos", table, keys, rows, wh))
    finally:
        ms.close()
    my = mysql(s)
    try:
        for table, keys in cdc_shop.TABLES.items():
            with my.cursor(pymysql.cursors.DictCursor) as cur:
                cur.execute(f"select * from `{table}`")
                reports.append(_compare("shop", table, keys, cur.fetchall(), wh))
    finally:
        my.close()
    return reports


def summary(reports: list[TableReport]) -> str:
    lines = []
    for r in reports:
        state = "ok" if r.ok else "MISMATCH"
        lines.append(
            f"{r.source}.{r.table:<13} source {r.source_rows:>7}  warehouse {r.warehouse_rows:>7}  "
            f"missing {len(r.missing):>4}  zombies {len(r.zombies):>4}  different {len(r.different):>4}  {state}"
        )
    return "\n".join(lines)
