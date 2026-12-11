"""Incremental extraction from the SQL Server point-of-sale database.

Each table is read in rowversion order from its checkpoint. The upper bound is
MIN_ACTIVE_ROWVERSION(), not the highest rowversion in the table: SQL Server
assigns a rowversion when a row is written, not when the transaction commits,
so a long transaction can commit a row whose rowversion is lower than rows
other transactions committed in the meantime. Reading up to the highest value
would move the checkpoint past that row and lose it for good. Everything below
MIN_ACTIVE_ROWVERSION() is committed (or rolled back) and cannot change.

One bound is taken per sync and used for every table, so all tables are cut
at the same point in the database's history. A receipt corrected while the
sync runs is then not landed with its new lines but its old total.

Deletes come from dbo.deleted_rows, filled by triggers, and are applied to the
table they name. Their rowversion comes from the same counter, so ordering
across tables still holds.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass

import psycopg

from .config import Settings
from .db import mssql
from .load import Change, apply_batch, checkpoint, finish_run, start_run

log = logging.getLogger(__name__)

SOURCE = "pos"
# table -> key columns, in the order dependencies make sense to land them
TABLES: dict[str, list[str]] = {
    "stores": ["store_id"],
    "products": ["product_id"],
    "sales": ["sale_id"],
    "sale_lines": ["sale_id", "line_no"],
}
DELETES = "deleted_rows"


@dataclass
class StreamResult:
    stream: str
    read: int = 0
    applied: int = 0


def sync(s: Settings, wh: psycopg.Connection, *, unsafe_upper_bound: bool = False) -> list[StreamResult]:
    """Brings every POS table up to date. `unsafe_upper_bound` exists only to show, in a test, the bug it avoids."""
    conn = mssql(s)
    try:
        cur = conn.cursor(as_dict=True)
        results = []
        cur.execute("select cast(min_active_rowversion() as bigint) as hi")
        hi = int(cur.fetchone()["hi"])
        conn.commit()
        for table in [*TABLES, DELETES]:
            bound = _unsafe_bound(cur, table) if unsafe_upper_bound else hi
            results.append(_sync_table(s, wh, cur, table, bound))
            conn.commit()  # end the read transaction between tables
        return results
    finally:
        conn.close()


def _unsafe_bound(cur, table: str) -> int:
    cur.execute(f"select cast(isnull(max(rv), 0) as bigint) + 1 as hi from dbo.{table}")
    return int(cur.fetchone()["hi"])


def _sync_table(s: Settings, wh: psycopg.Connection, cur, table: str, hi: int) -> StreamResult:
    result = StreamResult(table)
    run_id = start_run(wh, SOURCE, table)
    try:
        last = int((checkpoint(wh, SOURCE, table) or {}).get("rv", 0))
        while True:
            cur.execute(
                f"""select top ({s.batch_size}) *, cast(rv as bigint) as _rv from dbo.{table}
                     where rv > cast(cast(%d as bigint) as binary(8))
                       and rv < cast(cast(%d as bigint) as binary(8))
                     order by rv""",
                (last, hi),
            )
            rows = cur.fetchall()
            if not rows:
                break
            last = int(rows[-1]["_rv"])
            changes = [_to_change(table, r) for r in rows]
            result.read += len(rows)
            result.applied += apply_batch(wh, SOURCE, table, changes, {"rv": last}, run_id)
            if len(rows) < s.batch_size:
                break
        finish_run(wh, run_id, result.read, result.applied)
        return result
    except Exception as e:
        finish_run(wh, run_id, result.read, result.applied, error=f"{type(e).__name__}: {e}")
        raise


def _to_change(table: str, r: dict) -> Change:
    rv = int(r.pop("_rv"))
    r.pop("rv", None)
    if table == DELETES:
        return Change(table=r["table_name"], pk=json.loads(r["pk"]), op="d", row=None, seq=rv)
    pk = {k: r[k] for k in TABLES[table]}
    # A rowversion cannot tell an insert from an update; 'u' covers both.
    return Change(table=table, pk=pk, op="u", row=r, seq=rv)


def backlog(s: Settings, wh: psycopg.Connection) -> dict[str, int]:
    """Committed rows past the checkpoint, per table (used by the metrics exporter).

    No upper bound here: under READ_COMMITTED_SNAPSHOT the count sees committed
    rows only, including those a long transaction keeps the extractor from
    reading yet. Backlog rising while nothing is read is that situation's
    signature.
    """
    conn = mssql(s)
    try:
        cur = conn.cursor(as_dict=True)
        out = {}
        for table in [*TABLES, DELETES]:
            last = int((checkpoint(wh, SOURCE, table) or {}).get("rv", 0))
            cur.execute(
                f"select count_big(*) as n from dbo.{table} where rv > cast(cast(%d as bigint) as binary(8))",
                (last,),
            )
            out[table] = int(cur.fetchone()["n"])
        conn.commit()
        return out
    finally:
        conn.close()
