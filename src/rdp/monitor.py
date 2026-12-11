"""The long-running pipeline (`rdp run`) and the Prometheus metrics it exposes.

Every cycle each source is synced on its own, so a source that is down stalls
only itself. Between syncs the pipeline probes the sources for the things that
precede an incident: a long open transaction on the POS (it holds
MIN_ACTIVE_ROWVERSION back, so nothing newer can be read), deadlocks, CDC lag
in bytes, and whether the binlog file the checkpoint needs still exists.
dbt and the row-by-row reconciliation run on their own, slower, timers.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from prometheus_client import Counter, Gauge, Histogram, start_http_server

from . import cdc_shop, db, extract_pos, reconcile
from .config import Settings
from .load import checkpoint

log = logging.getLogger(__name__)

TRANSFORM = db.ROOT / "transform"

SYNC_RUNS = Counter("rdp_sync_runs", "Sync attempts per source, by outcome.", ["source", "status"])
ROWS_READ = Counter("rdp_rows_read", "Source rows read.", ["source"])
SYNC_SECONDS = Histogram(
    "rdp_sync_duration_seconds",
    "Time a sync of one source took.",
    ["source"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120),
)
LAST_SUCCESS = Gauge("rdp_last_success_timestamp_seconds", "When a sync of the source last succeeded.", ["source"])
LAST_SYNC_OK = Gauge("rdp_last_sync_ok", "1 if the latest sync of the source succeeded.", ["source"])
SOURCE_UP = Gauge("rdp_source_up", "1 if the source database answers.", ["source"])
BACKLOG = Gauge("rdp_backlog_rows", "POS rows committed past the checkpoint, extractable or not.", ["table"])
CDC_LAG = Gauge("rdp_cdc_lag_bytes", "Binlog bytes between the shop checkpoint and the server's current position.")
DDL_SEEN = Counter("rdp_cdc_ddl", "Schema changes (DDL) seen in the shop binlog, per table.", ["table"])
BINLOG_GONE = Gauge("rdp_cdc_binlog_gone", "1 if the binlog file the shop checkpoint needs has been purged.")
OLDEST_TXN = Gauge(
    "rdp_mssql_oldest_transaction_seconds", "Age of the oldest open write transaction in the POS database."
)
DEADLOCKS = Gauge("rdp_mssql_deadlocks", "Deadlocks since SQL Server started (cumulative).")
RECON_MISMATCH = Gauge(
    "rdp_reconcile_mismatched_rows", "Rows that differ between source and warehouse.", ["table", "kind"]
)
RECON_LAST = Gauge("rdp_reconcile_last_run_timestamp_seconds", "When reconciliation last completed.")
DBT_OK = Gauge("rdp_dbt_last_build_ok", "1 if the last dbt build passed.")
DBT_LAST_SUCCESS = Gauge("rdp_dbt_last_success_timestamp_seconds", "When dbt build last passed.")
DBT_FAILED = Gauge("rdp_dbt_failed_nodes", "Models or tests that failed in the last dbt build.", ["resource_type"])
DBT_SECONDS = Gauge("rdp_dbt_build_duration_seconds", "How long the last dbt build took.")


RECHECK_ROUNDS = 3


@dataclass
class Timers:
    sync_every: float = 10
    dbt_every: float = 60
    reconcile_every: float = 120


def sync_pos(s: Settings, wh) -> int:
    return sum(r.read for r in extract_pos.sync(s, wh))


def sync_shop(s: Settings, wh) -> int:
    r = cdc_shop.sync(s, wh)
    for table, _ in r.ddl:
        DDL_SEEN.labels(table).inc()
    return r.read


SYNCS = {"pos": sync_pos, "shop": sync_shop}


def sync_source(s: Settings, name: str) -> bool:
    started = time.monotonic()
    try:
        with db.warehouse(s) as wh:
            n = SYNCS[name](s, wh)
    except Exception as e:  # noqa: BLE001 - recorded and retried next cycle; ops.runs has the details
        SYNC_RUNS.labels(name, "failed").inc()
        LAST_SYNC_OK.labels(name).set(0)
        if isinstance(e, cdc_shop.BinlogGone):
            BINLOG_GONE.set(1)
        log.error("%s sync failed: %s: %s", name, type(e).__name__, e)
        return False
    finally:
        SYNC_SECONDS.labels(name).observe(time.monotonic() - started)
    SYNC_RUNS.labels(name, "ok").inc()
    LAST_SYNC_OK.labels(name).set(1)
    ROWS_READ.labels(name).inc(n)
    LAST_SUCCESS.labels(name).set_to_current_time()
    if name == "shop":
        BINLOG_GONE.set(0)
    return True


def probe_pos(s: Settings) -> None:
    try:
        conn = db.mssql(s)
    except Exception:  # noqa: BLE001
        SOURCE_UP.labels("pos").set(0)
        return
    try:
        cur = conn.cursor()
        cur.execute(
            """select isnull(max(datediff(second, database_transaction_begin_time, getdate())), 0)
                 from sys.dm_tran_database_transactions
                where database_id = db_id() and database_transaction_begin_time is not null"""
        )
        OLDEST_TXN.set(cur.fetchone()[0])
        cur.execute(
            """select cntr_value from sys.dm_os_performance_counters
                where counter_name = 'Number of Deadlocks/sec' and instance_name = '_Total'"""
        )
        row = cur.fetchone()
        if row:
            DEADLOCKS.set(row[0])
        conn.commit()
        SOURCE_UP.labels("pos").set(1)
    except Exception as e:  # noqa: BLE001
        log.warning("pos probe: %s", e)
    finally:
        conn.close()
    try:
        with db.warehouse(s) as wh:
            for table, n in extract_pos.backlog(s, wh).items():
                BACKLOG.labels(table).set(n)
    except Exception as e:  # noqa: BLE001
        log.warning("pos backlog: %s", e)


def cdc_lag_bytes(binlogs: list[tuple[str, int]], current: tuple[str, int], ckpt: dict) -> int | None:
    """Bytes between the checkpoint and the current position; None if the checkpoint's file is gone."""
    names = [name for name, _ in binlogs]
    if ckpt["file"] not in names:
        return None
    lag = 0
    for name, size in binlogs[names.index(ckpt["file"]) :]:
        if name == current[0]:
            lag += current[1]
            break
        lag += size
    return lag - int(ckpt["pos"])


def probe_shop(s: Settings) -> None:
    try:
        conn = db.mysql(s, user=s.mysql_cdc_user, password=s.mysql_cdc_password)
    except Exception:  # noqa: BLE001
        SOURCE_UP.labels("shop").set(0)
        return
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW BINARY LOGS")
            binlogs = [(r[0], int(r[1])) for r in cur.fetchall()]
            cur.execute("SHOW BINARY LOG STATUS")
            r = cur.fetchone()
            current = (r[0], int(r[1]))
        SOURCE_UP.labels("shop").set(1)
        with db.warehouse(s) as wh:
            ckpt = checkpoint(wh, cdc_shop.SOURCE, cdc_shop.STREAM)
        if ckpt:
            lag = cdc_lag_bytes(binlogs, current, ckpt)
            BINLOG_GONE.set(1 if lag is None else 0)
            if lag is not None:
                CDC_LAG.set(lag)
    except Exception as e:  # noqa: BLE001
        log.warning("shop probe: %s", e)
    finally:
        conn.close()


def dbt_env(s: Settings) -> dict[str, str]:
    url = urlparse(s.warehouse_url)
    return {
        **os.environ,
        "DW_HOST": url.hostname or "127.0.0.1",
        "DW_PORT": str(url.port or 5432),
        "DW_USER": url.username or "",
        "DW_PASSWORD": url.password or "",
        "DW_DBNAME": url.path.lstrip("/"),
    }


def run_dbt(s: Settings) -> bool:
    started = time.monotonic()
    dbt = str(Path(sys.executable).parent / "dbt")
    done = subprocess.run(
        [dbt, "build", "--project-dir", str(TRANSFORM), "--profiles-dir", str(TRANSFORM)],
        env=dbt_env(s),
        capture_output=True,
        text=True,
    )
    DBT_SECONDS.set(time.monotonic() - started)
    failed = {"model": 0, "test": 0}
    try:
        results = json.loads((TRANSFORM / "target" / "run_results.json").read_text())["results"]
        for r in results:
            if r["status"] in ("error", "fail"):
                kind = "test" if r["unique_id"].startswith("test.") else "model"
                failed[kind] += 1
                log.error("dbt %s %s: %s", kind, r["unique_id"], (r.get("message") or "")[:300])
    except (OSError, ValueError, KeyError):
        failed["model"] += 1 if done.returncode else 0
    for kind, n in failed.items():
        DBT_FAILED.labels(kind).set(n)
    ok = done.returncode == 0
    DBT_OK.set(1 if ok else 0)
    if ok:
        DBT_LAST_SUCCESS.set_to_current_time()
    else:
        log.error("dbt build failed:\n%s", done.stdout[-2000:])
    return ok


def run_reconcile(s: Settings) -> None:
    """Full pass, then a sync, then a second look at only the keys that differed.

    Under live traffic the full pass always catches rows in flight, and a busy
    order can change again between a sync and the second look. Only keys that
    still differ after RECHECK_ROUNDS syncs in a row are counted, and the alert
    also requires two consecutive runs to agree.
    """
    try:
        with db.warehouse(s) as wh:
            reports = reconcile.run(s, wh)
        for _ in range(RECHECK_ROUNDS):
            if all(r.ok for r in reports):
                break
            for name in SYNCS:
                sync_source(s, name)
            with db.warehouse(s) as wh:
                reports = reconcile.recheck(s, wh, reports)
    except Exception as e:  # noqa: BLE001 - a source being down is reported by its own metrics
        log.warning("reconcile skipped: %s", e)
        return
    for r in reports:
        for kind in ("missing", "zombies", "different"):
            RECON_MISMATCH.labels(f"{r.source}.{r.table}", kind).set(len(getattr(r, kind)))
    RECON_LAST.set_to_current_time()
    bad = [f"{r.source}.{r.table}" for r in reports if not r.ok]
    if bad:
        log.warning("reconcile: mismatches in %s", ", ".join(bad))


def close_interrupted_runs(s: Settings) -> int:
    """Runs still marked running were cut off by a crash (one pipeline per warehouse): say so in the ledger."""
    with db.warehouse(s) as wh:
        n = wh.execute(
            """update ops.runs set status = 'failed', finished_at = now(),
                      error = 'interrupted: the process stopped during this run; its batch was rolled back'
                where status = 'running'"""
        ).rowcount
    if n:
        log.warning("marked %d interrupted runs as failed", n)
    return n


def run(s: Settings, port: int, timers: Timers) -> None:
    close_interrupted_runs(s)
    start_http_server(port)
    log.info(
        "metrics on :%d; sync every %ss, dbt every %ss, reconcile every %ss",
        port,
        timers.sync_every,
        timers.dbt_every,
        timers.reconcile_every,
    )
    for name in SYNCS:
        for status in ("ok", "failed"):
            SYNC_RUNS.labels(name, status)  # export zeros, so rate() works from the first failure
        # "last success" starts at process start: staleness alerts get a grace period, not a false page,
        # and a source that never syncs still alerts once the grace period is over
        LAST_SUCCESS.labels(name).set_to_current_time()
    for table in cdc_shop.TABLES:
        DDL_SEEN.labels(table)  # from 0, so increase() sees the first DDL
    DBT_LAST_SUCCESS.set_to_current_time()
    RECON_LAST.set_to_current_time()
    next_dbt = next_recon = 0.0
    while True:
        started = time.monotonic()
        probe_pos(s)
        probe_shop(s)
        for name in SYNCS:
            sync_source(s, name)
        if time.monotonic() >= next_dbt:
            run_dbt(s)
            next_dbt = time.monotonic() + timers.dbt_every
        if time.monotonic() >= next_recon:
            run_reconcile(s)
            next_recon = time.monotonic() + timers.reconcile_every
        time.sleep(max(0.0, timers.sync_every - (time.monotonic() - started)))
