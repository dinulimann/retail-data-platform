"""Row-by-row reconciliation: does raw.current hold exactly what the sources hold?

For every table, each live source row is fingerprinted (key + normalised
values) and compared with the live rows in raw.current. The report lists rows
missing from the warehouse, rows the warehouse still has but the source
deleted ("zombies"), and rows whose values differ.

Run it when the sources are quiet, or right after a sync: a row written in
between shows up as a difference that the next sync resolves. Under live
traffic, `recheck` looks again at just the mismatched keys after another sync:
a key that still differs is a real problem, not a row in flight.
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


RECHECK_LIMIT = 500  # keys per table; more than that is not "a few rows in flight" anyway


def _fetch_one(cur, sql: str, params: tuple) -> dict | None:
    cur.execute(sql, params)
    row = cur.fetchone()
    if row is not None:
        row = dict(row)
        row.pop("rv", None)
    return row


def recheck(s: Settings, wh: psycopg.Connection, reports: list[TableReport]) -> list[TableReport]:
    """Compares only the keys `reports` flagged, against fresh reads of both sides."""
    out = []
    ms, my = mssql(s), mysql(s)
    try:
        for r in reports:
            keys_cols = (extract_pos.TABLES if r.source == "pos" else cdc_shop.TABLES)[r.table]
            flagged = sorted({*r.missing, *r.zombies, *r.different})
            again = TableReport(r.source, r.table, r.source_rows, r.warehouse_rows)
            for key in flagged[:RECHECK_LIMIT]:
                pk = json.loads(key)
                where = " and ".join(f"{c} = %s" for c in keys_cols)
                params = tuple(pk[c] for c in keys_cols)
                if r.source == "pos":
                    src = _fetch_one(ms.cursor(as_dict=True), f"select * from dbo.{r.table} where {where}", params)
                    ms.commit()
                else:
                    src = _fetch_one(
                        my.cursor(pymysql.cursors.DictCursor), f"select * from `{r.table}` where {where}", params
                    )
                    my.commit()
                hit = wh.execute(
                    "select row from raw.current where source = %s and table_name = %s and pk = %s::jsonb and not deleted",
                    (r.source, r.table, key),
                ).fetchone()
                if src is not None and hit is None:
                    again.missing.append(key)
                elif src is None and hit is not None:
                    again.zombies.append(key)
                elif src is not None and _fingerprint(src) != _fingerprint(hit[0]):
                    again.different.append(key)
            # past the limit, keys are not rechecked and keep counting as mismatched
            for key in flagged[RECHECK_LIMIT:]:
                (again.missing if key in r.missing else again.zombies if key in r.zombies else again.different).append(
                    key
                )
            out.append(again)
    finally:
        ms.close()
        my.close()
    return out


def summary(reports: list[TableReport]) -> str:
    lines = []
    for r in reports:
        state = "ok" if r.ok else "MISMATCH"
        lines.append(
            f"{r.source}.{r.table:<13} source {r.source_rows:>7}  warehouse {r.warehouse_rows:>7}  "
            f"missing {len(r.missing):>4}  zombies {len(r.zombies):>4}  different {len(r.different):>4}  {state}"
        )
    return "\n".join(lines)
