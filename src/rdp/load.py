"""Writes batches of source changes into the warehouse, exactly once.

One batch = one PostgreSQL transaction that
  1. appends the changes to raw.changes (a replayed change hits the unique key and is skipped),
  2. folds them into raw.current (only a newer sequence number wins; deletes leave tombstones),
  3. moves the stream's checkpoint.

If the process dies before the commit, nothing happened and the next run
starts again from the old checkpoint. If it dies after, the checkpoint already
says so. Either way every change lands once.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

import psycopg


@dataclass(frozen=True)
class Change:
    table: str
    pk: dict[str, Any]
    op: str  # 'r' snapshot read, 'c' insert, 'u' update, 'd' delete
    row: dict[str, Any] | None
    seq: int
    source_ts: datetime | None = None


def _default(v: Any) -> Any:
    if isinstance(v, datetime | date | time):
        return v.isoformat()
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else str(v)
    if isinstance(v, bytes | bytearray):
        return v.hex()
    if isinstance(v, set):
        return sorted(v)
    raise TypeError(f"cannot serialise {type(v).__name__}")


def dumps(v: Any) -> str:
    return json.dumps(v, default=_default, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


# Foreign keys with ON DELETE CASCADE in a source. MySQL 8.4 applies cascades
# inside InnoDB and does not write the child deletes to the binlog, so the
# platform has to apply them itself: (source, parent) -> [(child, child_col, parent_col)].
CASCADES: dict[tuple[str, str], list[tuple[str, str, str]]] = {
    ("shop", "orders"): [("order_items", "order_id", "id")],
}


def checkpoint(conn: psycopg.Connection, source: str, stream: str) -> dict | None:
    row = conn.execute(
        "select position from ops.checkpoints where source = %s and stream = %s", (source, stream)
    ).fetchone()
    return row[0] if row else None


def apply_batch(
    conn: psycopg.Connection,
    source: str,
    stream: str,
    changes: list[Change],
    position: dict,
    run_id: int | None,
) -> int:
    """Lands one batch and moves the checkpoint, atomically. Returns rows that changed raw.current."""
    with conn.transaction():
        conn.execute(
            """create temp table if not exists batch (
                 table_name text, pk jsonb, op char(1), row jsonb, seq numeric(38,0), source_ts timestamptz
               ) on commit delete rows"""
        )
        with conn.cursor().copy("copy batch (table_name, pk, op, row, seq, source_ts) from stdin") as cp:
            for c in changes:
                cp.write_row((c.table, dumps(c.pk), c.op, None if c.row is None else dumps(c.row), c.seq, c.source_ts))
        _cascade(conn, source)
        conn.execute(
            """insert into raw.changes (source, table_name, pk, op, row, seq, source_ts, run_id)
               select %s, table_name, pk, op, row, seq, source_ts, %s from batch
               on conflict on constraint changes_once do nothing""",
            (source, run_id),
        )
        applied = conn.execute(
            """insert into raw.current as c (source, table_name, pk, row, seq, deleted, updated_at)
               select distinct on (table_name, pk) %s, table_name, pk, row, seq, op = 'd', now()
                 from batch order by table_name, pk, seq desc
               on conflict (source, table_name, pk) do update
                  set row = excluded.row, seq = excluded.seq, deleted = excluded.deleted, updated_at = now()
                where c.seq < excluded.seq""",
            (source,),
        ).rowcount
        conn.execute(
            """insert into ops.checkpoints (source, stream, position, updated_at) values (%s, %s, %s, now())
               on conflict (source, stream) do update set position = excluded.position, updated_at = now()""",
            (source, stream, dumps(position)),
        )
    return applied


def _cascade(conn: psycopg.Connection, source: str) -> None:
    """Adds the child deletes a cascading source did not report.

    Children may already be in the warehouse or arrive in this very batch
    (an order created and deleted between two syncs); both are covered.
    """
    for (src, parent), children in CASCADES.items():
        if src != source:
            continue
        for child, child_col, parent_col in children:
            conn.execute(
                f"""insert into batch (table_name, pk, op, row, seq, source_ts)
                    select distinct on (c.pk) %s, c.pk, 'd', null, b.seq, b.source_ts
                      from batch b
                      join (select pk, row from raw.current
                             where source = %s and table_name = %s and not deleted
                            union all
                            select pk, row from batch where table_name = %s and op <> 'd') c
                        on c.row ->> '{child_col}' = b.pk ->> '{parent_col}'
                     where b.table_name = %s and b.op = 'd'
                     order by c.pk, b.seq desc""",
                (child, source, child, child, parent),
            )


def start_run(conn: psycopg.Connection, source: str, stream: str) -> int:
    with conn.transaction():
        return conn.execute(
            "insert into ops.runs (source, stream) values (%s, %s) returning id", (source, stream)
        ).fetchone()[0]


def finish_run(conn: psycopg.Connection, run_id: int, read: int, applied: int, error: str | None = None) -> None:
    if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
        conn.rollback()
    with conn.transaction():
        conn.execute(
            """update ops.runs set finished_at = now(), status = %s, rows_read = %s, rows_applied = %s, error = %s
                where id = %s""",
            ("failed" if error else "ok", read, applied, error, run_id),
        )
