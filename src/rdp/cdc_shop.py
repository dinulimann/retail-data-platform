"""Change data capture from the MySQL shop database, read from the binlog.

First run: a consistent snapshot. Tables are briefly locked to read the binlog
position, a REPEATABLE READ snapshot is opened at exactly that point, the locks
are released, and every row is read from the snapshot. Changes after that
position then come from the binlog, so nothing is missed and nothing is read
twice in a way that matters (the sequence numbers decide).

Afterwards: row events from the binlog, committed in whole source transactions.
The checkpoint is the position just after a transaction's commit (XID) event,
so a restart never resumes in the middle of a transaction.

The sequence number of a change is its binlog coordinate:
    file number * 10^20 + end offset of the event * 10^6 + row index (from 1)
Snapshot rows use the snapshot position with row index 0, which sorts them
before any binlog event that follows.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

import psycopg
import pymysql
import pymysql.cursors
from pymysqlreplication import BinLogStreamReader
from pymysqlreplication.event import QueryEvent, XidEvent
from pymysqlreplication.row_event import DeleteRowsEvent, UpdateRowsEvent, WriteRowsEvent

from .config import Settings
from .db import mysql
from .load import Change, apply_batch, checkpoint, finish_run, start_run

log = logging.getLogger(__name__)

SOURCE = "shop"
STREAM = "binlog"
TABLES: dict[str, list[str]] = {
    "customers": ["id"],
    "orders": ["id"],
    "order_items": ["order_id", "line_no"],
    "stock_levels": ["warehouse", "sku"],
}


DDL = re.compile(
    r"^\s*(alter|create|drop|rename|truncate)\s+table\s+(?:if\s+(?:not\s+)?exists\s+)?`?(?:\w+`?\.`?)?(\w+)", re.I
)


class BinlogGone(RuntimeError):
    """The checkpoint points at binlog files the server has already purged."""


def seq_of(log_file: str, end_pos: int, row: int) -> int:
    file_no = int(log_file.rsplit(".", 1)[1])
    return file_no * 10**20 + end_pos * 10**6 + row


@dataclass
class SyncResult:
    stream: str
    read: int = 0
    applied: int = 0
    snapshot: bool = False
    # DDL seen in the binlog: (table, statement). Changes that need no row events (a new column with a
    # default, a TRUNCATE) leave the warehouse incomplete until the table is read again.
    ddl: list[tuple[str, str]] = field(default_factory=list)


def sync(s: Settings, wh: psycopg.Connection) -> SyncResult:
    pos = checkpoint(wh, SOURCE, STREAM)
    if pos is None:
        return snapshot(s, wh)
    return _stream(s, wh, pos)


def snapshot(s: Settings, wh: psycopg.Connection) -> SyncResult:
    result = SyncResult(STREAM, snapshot=True)
    run_id = start_run(wh, SOURCE, "snapshot")
    conn = mysql(s, user=s.mysql_cdc_user, password=s.mysql_cdc_password)
    try:
        with conn.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cur.execute("FLUSH TABLES WITH READ LOCK")
            try:
                cur.execute("SHOW BINARY LOG STATUS")
                status = cur.fetchone()
                log_file, log_pos = status[0], int(status[1])
                cur.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT")
            finally:
                cur.execute("UNLOCK TABLES")
        position = {"file": log_file, "pos": log_pos}
        seq = seq_of(log_file, log_pos, 0)
        for table, keys in TABLES.items():
            with conn.cursor(pymysql.cursors.SSDictCursor) as cur:
                cur.execute(f"SELECT * FROM `{s.mysql_database}`.`{table}`")
                while rows := cur.fetchmany(s.batch_size):
                    changes = [Change(table, {k: r[k] for k in keys}, "r", r, seq) for r in rows]
                    result.read += len(rows)
                    # The checkpoint is written only after the last table, below.
                    result.applied += apply_batch(wh, SOURCE, "snapshot", changes, position, run_id)
        conn.commit()
        apply_batch(wh, SOURCE, STREAM, [], position, run_id)
        finish_run(wh, run_id, result.read, result.applied)
        return result
    except Exception as e:
        finish_run(wh, run_id, result.read, result.applied, error=f"{type(e).__name__}: {e}")
        raise
    finally:
        conn.close()


def _stream(s: Settings, wh: psycopg.Connection, pos: dict) -> SyncResult:
    result = SyncResult(STREAM)
    run_id = start_run(wh, SOURCE, STREAM)
    reader = BinLogStreamReader(
        connection_settings={
            "host": s.mysql_host,
            "port": s.mysql_port,
            "user": s.mysql_cdc_user,
            "password": s.mysql_cdc_password,
        },
        server_id=s.mysql_server_id,
        resume_stream=True,
        log_file=pos["file"],
        log_pos=int(pos["pos"]),
        blocking=False,
        only_schemas=[s.mysql_database],
        only_events=[WriteRowsEvent, UpdateRowsEvent, DeleteRowsEvent, XidEvent, QueryEvent],
        enable_logging=False,
    )
    pending: list[Change] = []  # complete transactions not yet landed
    txn: list[Change] = []  # the transaction being read
    position = pos
    try:
        for event in reader:
            if isinstance(event, XidEvent):
                pending.extend(txn)
                txn = []
                position = {"file": reader.log_file, "pos": int(event.packet.log_pos)}
                if len(pending) >= s.batch_size:
                    result.applied += apply_batch(wh, SOURCE, STREAM, pending, position, run_id)
                    result.read += len(pending)
                    pending = []
                continue
            if isinstance(event, QueryEvent):
                m = DDL.match(event.query or "")
                schema = event.schema.decode() if isinstance(event.schema, bytes) else event.schema
                if m and schema == s.mysql_database and m.group(2) in TABLES:
                    result.ddl.append((m.group(2), " ".join(event.query.split())[:300]))
                    log.warning("DDL on shop.%s: %s", m.group(2), event.query.strip()[:300])
                    if not txn:  # a DDL commits on its own: a safe place for the checkpoint
                        position = {"file": reader.log_file, "pos": int(event.packet.log_pos)}
                continue
            if event.table not in TABLES:
                continue
            txn.extend(_changes(event, reader.log_file))
        # Flush whole transactions only; a trailing partial one is re-read next run.
        if pending or position != pos:
            result.applied += apply_batch(wh, SOURCE, STREAM, pending, position, run_id)
            result.read += len(pending)
        finish_run(wh, run_id, result.read, result.applied)
        return result
    except pymysql.err.OperationalError as e:
        if e.args and e.args[0] == 1236:
            msg = (
                f"binlog position {pos['file']}:{pos['pos']} is no longer on the server ({e.args[1]}). "
                "Changes in between are lost to CDC: take a new snapshot (rdp resnapshot)."
            )
            finish_run(wh, run_id, result.read, result.applied, error=msg)
            raise BinlogGone(msg) from e
        finish_run(wh, run_id, result.read, result.applied, error=f"{type(e).__name__}: {e}")
        raise
    except Exception as e:
        finish_run(wh, run_id, result.read, result.applied, error=f"{type(e).__name__}: {e}")
        raise
    finally:
        reader.close()


def _changes(event, log_file: str) -> list[Change]:
    keys = TABLES[event.table]
    end = int(event.packet.log_pos)
    ts = datetime.fromtimestamp(event.timestamp, UTC)  # when the source committed the statement
    out = []
    for i, r in enumerate(event.rows, start=1):
        seq = seq_of(log_file, end, i)
        if isinstance(event, WriteRowsEvent):
            row, op = r["values"], "c"
        elif isinstance(event, UpdateRowsEvent):
            row, op = r["after_values"], "u"
        else:
            row, op = r["values"], "d"
        pk = {k: row[k] for k in keys}
        if isinstance(event, UpdateRowsEvent):
            before = {k: r["before_values"][k] for k in keys}
            if before != pk:
                # A key change is a delete of the old key plus an insert of the new one.
                out.append(Change(event.table, before, "d", None, seq, ts))
        out.append(Change(event.table, pk, op, None if op == "d" else row, seq, ts))
    return out


def resnapshot(s: Settings, wh: psycopg.Connection) -> SyncResult:
    """Recovery after the binlog moved on without us: drop the checkpoint and take a new snapshot.

    The snapshot rewrites every live row with its (newer) sequence number. Rows it
    did not see were deleted in the source while CDC was blind; they are turned
    into tombstones here, with a delete recorded in raw.changes.
    """
    with wh.transaction():
        wh.execute("delete from ops.checkpoints where source = %s", (SOURCE,))
    result = snapshot(s, wh)
    snap = _snapshot_seq(wh)
    with wh.transaction():
        wh.execute(
            """insert into raw.changes (source, table_name, pk, op, row, seq)
               select source, table_name, pk, 'd', null, %s from raw.current
                where source = %s and not deleted and seq < %s
               on conflict on constraint changes_once do nothing""",
            (snap, SOURCE, snap),
        )
        wh.execute(
            """update raw.current set row = null, deleted = true, seq = %s, updated_at = now()
                where source = %s and not deleted and seq < %s""",
            (snap, SOURCE, snap),
        )
    return result


def _snapshot_seq(wh: psycopg.Connection) -> int:
    pos = checkpoint(wh, SOURCE, STREAM)
    return seq_of(pos["file"], int(pos["pos"]), 0)
