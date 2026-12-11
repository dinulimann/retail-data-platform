"""Rehearsed incidents against the running compose stack: `rdp drill [name …]`.

Each drill injects a real fault, waits for the alert the runbook is written
for, applies the runbook's fix, waits for the alert to resolve and then checks
the data itself (reconciliation, dbt). Every step is timestamped, and the
timelines are written to a report: the evidence the RCAs in docs/incidents
are written from.

Some drills expect no alert at all: a crash that the platform absorbs should
not wake anyone up.
"""

from __future__ import annotations

import contextlib
import json
import logging
import random
import subprocess
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pymssql
from prometheus_client.parser import text_string_to_metric_families

from . import db
from .config import Settings
from .generator import Generator

log = logging.getLogger(__name__)

PIPELINE = "http://127.0.0.1:9598/metrics"
ALERTMANAGER = "http://127.0.0.1:9593/api/v2/alerts"
# these clear by themselves once their window passes; nothing to do, and no reason to hold up the next drill
SELF_RESOLVING = {"DeadlocksOnPOS", "SourceSchemaChanged"}


class DrillFailed(AssertionError):
    pass


# --- observing the stack ---------------------------------------------------------------------


def metrics() -> list[tuple[str, dict, float]]:
    with urllib.request.urlopen(PIPELINE, timeout=10) as r:
        text = r.read().decode()
    return [(s.name, s.labels, s.value) for f in text_string_to_metric_families(text) for s in f.samples]


def metric(name: str, **labels) -> float | None:
    for n, ls, v in metrics():
        if n == name and all(ls.get(k) == v2 for k, v2 in labels.items()):
            return v
    return None


def alerts() -> list[dict]:
    with urllib.request.urlopen(ALERTMANAGER + "?active=true&inhibited=true&silenced=true", timeout=10) as r:
        return json.load(r)


def alert_state(name: str, **labels) -> str | None:
    """'active', 'suppressed' (inhibited) or None."""
    for a in alerts():
        ls = a["labels"]
        if ls.get("alertname") == name and all(ls.get(k) == v for k, v in labels.items()):
            return a["status"]["state"]
    return None


def compose(*args: str) -> None:
    subprocess.run(["docker", "compose", *args], cwd=db.ROOT, check=True, capture_output=True)


@dataclass
class Drill:
    name: str
    title: str
    expect: str  # the alert this drill must raise, or "none"
    run_fn: Callable[[Drill, Settings], None]
    events: list[tuple[float, str]] = field(default_factory=list)
    facts: dict[str, object] = field(default_factory=dict)
    outcome: str = "not run"
    t0: float = 0.0

    def mark(self, what: str) -> None:
        t = time.monotonic() - self.t0
        self.events.append((t, what))
        log.info("[%s] T+%5.0fs  %s", self.name, t, what)

    def wait(self, what: str, cond: Callable[[], bool], timeout: float, every: float = 2) -> float:
        deadline = time.monotonic() + timeout
        while True:
            try:
                if cond():
                    self.mark(what)
                    return time.monotonic() - self.t0
            except Exception as e:  # noqa: BLE001 - the thing we wait for may be down on purpose
                log.debug("waiting for %s: %s", what, e)
            if time.monotonic() > deadline:
                raise DrillFailed(f"{self.name}: no '{what}' within {timeout:.0f}s")
            time.sleep(every)

    def check(self, what: str, ok: bool) -> None:
        if not ok:
            raise DrillFailed(f"{self.name}: {what}")
        self.mark(what)


def wait_for_calm(timeout: float = 600) -> None:
    """No alert active except those that resolve by themselves, and a recent reconciliation."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            loud = [
                a["labels"]["alertname"]
                for a in alerts()
                if a["status"]["state"] == "active" and a["labels"]["alertname"] not in SELF_RESOLVING
            ]
            if not loud and metric("rdp_dbt_last_build_ok") == 1:
                return
            log.info("waiting for calm; active: %s", ", ".join(loud) or "none (dbt not ok yet)")
        except Exception as e:  # noqa: BLE001
            log.info("waiting for the stack: %s", e)
        time.sleep(5)
    raise DrillFailed("the stack did not calm down between drills")


def verify_data(d: Drill, timeout: float = 300) -> None:
    """Waits for a reconciliation that started after now, and requires it to be clean."""
    since = time.time()
    d.wait(
        "reconciliation after recovery: 0 confirmed mismatches",
        lambda: (
            (metric("rdp_reconcile_last_run_timestamp_seconds") or 0) > since
            and sum(v for n, _, v in metrics() if n == "rdp_reconcile_mismatched_rows") == 0
        ),
        timeout,
    )


# --- the drills ------------------------------------------------------------------------------


def source_down(d: Drill, s: Settings) -> None:
    compose("stop", "mysql")
    d.mark("injected: MySQL (shop) stopped")
    try:
        d.wait(
            "detected: SourceDown{source=shop} firing",
            lambda: alert_state("SourceDown", source="shop") == "active",
            240,
        )
        pos_age = time.time() - (metric("rdp_last_success_timestamp_seconds", source="pos") or 0)
        d.check(f"POS kept syncing during the outage (last success {pos_age:.0f}s ago)", pos_age < 30)
        d.facts["pos_sync_age_during_outage_s"] = round(pos_age)
        d.wait(
            # SyncFailing needs 2 minutes of failures: keep the outage going until it exists
            "consequence not paged: SyncFailing{shop} firing but inhibited by SourceDown",
            lambda: alert_state("SyncFailing", source="shop") == "suppressed",
            240,
        )
    finally:
        compose("start", "mysql")
        d.mark("recovered: MySQL started")
    d.wait("resolved: SourceDown cleared", lambda: alert_state("SourceDown", source="shop") is None, 300)
    verify_data(d)


def long_transaction(d: Drill, s: Settings) -> None:
    till = pymssql.connect(
        server=s.mssql_host,
        port=s.mssql_port,
        user=s.mssql_user,
        password=s.mssql_password,
        database=s.mssql_database,
        appname="till-07 (drill)",
        autocommit=False,
    )
    cur = till.cursor()
    cur.execute(
        "update dbo.products set price = price + 500 where product_id = (select min(product_id) from dbo.products)"
    )
    d.mark("injected: till-07 opened a transaction (price change) and never committed")
    read_before = metric("rdp_rows_read_total", source="pos") or 0
    try:
        d.wait("detected: LongTransactionOnPOS firing", lambda: alert_state("LongTransactionOnPOS") == "active", 420)
        backlog = sum(v for n, _, v in metrics() if n == "rdp_backlog_rows")
        read = (metric("rdp_rows_read_total", source="pos") or 0) - read_before
        d.facts.update(backlog_rows_at_detection=int(backlog), pos_rows_read_while_held=int(read))
        d.check(
            f"signature: {backlog:.0f} committed POS rows waiting, {read:.0f} read since the transaction opened",
            backlog > 0 and read == 0,
        )
        ops = db.mssql(s, autocommit=True)
        try:
            c = ops.cursor()
            c.execute("select session_id from sys.dm_exec_sessions where program_name = 'till-07 (drill)'")
            sid = c.fetchone()[0]
            d.facts["session"] = sid
            c.execute(f"kill {int(sid)}")
        finally:
            ops.close()
        d.mark(
            f"recovered: session {sid} (till-07) identified with the runbook query and killed; its change rolled back"
        )
    finally:
        with contextlib.suppress(Exception):  # killed on purpose
            till.close()
    d.wait("resolved: LongTransactionOnPOS cleared", lambda: alert_state("LongTransactionOnPOS") is None, 180)
    d.wait("backlog drained", lambda: sum(v for n, _, v in metrics() if n == "rdp_backlog_rows") < 50, 120)
    verify_data(d)


def binlog_purged(d: Drill, s: Settings) -> None:
    compose("stop", "pipeline")
    d.mark("injected: pipeline stopped (a long outage)…")
    time.sleep(15)  # the shop keeps selling
    conn = db.mysql(s)
    try:
        with conn.cursor() as c:
            c.execute("FLUSH BINARY LOGS")
            c.execute("SHOW BINARY LOG STATUS")
            current = c.fetchone()[0]
            c.execute(f"PURGE BINARY LOGS TO '{current}'")
    finally:
        conn.close()
    d.mark(f"injected: …long enough for retention to purge every binlog before {current}")
    compose("start", "pipeline")
    d.mark("pipeline back")
    d.wait("detected: BinlogPurgedBeforeRead firing", lambda: alert_state("BinlogPurgedBeforeRead") == "active", 180)
    compose("stop", "pipeline")
    out = subprocess.run(
        ["docker", "compose", "run", "--rm", "pipeline", "resnapshot"],
        cwd=db.ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    rows = out.stderr.strip().splitlines()[-1].rsplit(":", 1)[-1].strip()
    d.facts["resnapshot"] = rows
    compose("start", "pipeline")
    d.mark(f"recovered: runbook applied (stop, resnapshot: {rows}, start)")
    d.wait("resolved: BinlogPurgedBeforeRead cleared", lambda: alert_state("BinlogPurgedBeforeRead") is None, 180)
    verify_data(d)


def pipeline_crash(d: Drill, s: Settings) -> None:
    since = datetime.now(UTC)
    compose("stop", "pipeline")
    g = Generator(s, seed=random.randrange(10**6))
    g.seed_reference()
    g.pos_sales(1500)
    g.shop_orders(600)
    d.mark("set-up: pipeline stopped while the business wrote 1,500 receipts and 600 orders (a backlog to load)")
    with db.warehouse(s) as wh:
        for i in range(3):
            last = wh.execute("select coalesce(max(id), 0) from ops.runs").fetchone()[0]
            compose("start", "pipeline")
            # kill it the moment it is inside one of the big loads (the small tables finish in milliseconds)
            deadline = time.monotonic() + 60
            while not wh.execute(
                "select 1 from ops.runs where id > %s and status = 'running' and stream in ('sales', 'sale_lines', 'binlog')",
                (last,),
            ).fetchone():
                if time.monotonic() > deadline:
                    raise DrillFailed("pipeline-crash: the restarted pipeline never started a run")
                time.sleep(0.05)
            compose("kill", "-s", "SIGKILL", "pipeline")
            d.mark(f"injected: pipeline killed with SIGKILL in the middle of a run ({i + 1}/3)")
    compose("start", "pipeline")
    d.wait(
        "pipeline caught up",
        lambda: (
            sum(v for n, _, v in metrics() if n == "rdp_backlog_rows") == 0
            and time.time() - (metric("rdp_last_success_timestamp_seconds", source="shop") or 0) < 15
        ),
        180,
    )
    with db.warehouse(s) as wh:
        cut = wh.execute(
            "select count(*) from ops.runs where started_at >= %s and error like 'interrupted%%'",
            (since,),
        ).fetchone()[0]
    d.facts["runs_cut_off_mid_way"] = cut
    d.check(f"{cut} runs were cut off mid-load (marked 'interrupted' in ops.runs on restart)", cut > 0)
    verify_data(d)
    d.check("no page: PipelineDown never fired", alert_state("PipelineDown") is None)


def bad_release(d: Drill, s: Settings) -> None:
    g = Generator(s, seed=random.randrange(10**6))
    g.seed_reference()  # loads prices; inserts nothing that exists
    sales = g.pos_sales(30)
    ms = db.mssql(s)
    try:
        c = ms.cursor()
        ids = ",".join(map(str, sales))
        # firmware 2.3.1 rounds the printed total up to the next 1,000 rupiah; the lines stay exact
        c.execute(
            f"update dbo.sales set total = ceiling(total / 1000.0) * 1000 where sale_id in ({ids}) and total % 1000 <> 0"
        )
        bad = c.rowcount
        ms.commit()
    finally:
        ms.close()
    d.facts["bad_receipts"] = bad
    d.mark(f"injected: till firmware 2.3.1 printed {bad} receipts with totals rounded up to 1,000")
    d.wait(
        "dbt test assert_receipt_lines_match_total failing",
        lambda: (metric("rdp_dbt_failed_nodes", resource_type="test") or 0) > 0,
        180,
    )
    d.wait("detected: DbtBuildFailing firing", lambda: alert_state("DbtBuildFailing") == "active", 420)
    ms = db.mssql(s)
    try:
        c = ms.cursor()
        c.execute(f"""update s set total = l.lines from dbo.sales s
                       cross apply (select sum(qty * unit_price - discount) as lines from dbo.sale_lines where sale_id = s.sale_id) l
                       where s.sale_id in ({ids}) and s.total <> l.lines""")
        fixed = c.rowcount
        ms.commit()
    finally:
        ms.close()
    d.mark(f"recovered: vendor's correction script restored {fixed} totals from their lines")
    d.wait("resolved: DbtBuildFailing cleared", lambda: alert_state("DbtBuildFailing") is None, 300)
    d.check("dbt build passing", metric("rdp_dbt_last_build_ok") == 1)
    verify_data(d)


def schema_change(d: Drill, s: Settings) -> None:
    def alter(sql: str) -> None:
        conn = db.mysql(s)
        try:
            with conn.cursor() as c:
                c.execute(sql)
        finally:
            conn.close()

    def resnapshot() -> None:
        compose("stop", "pipeline")
        subprocess.run(
            ["docker", "compose", "run", "--rm", "pipeline", "resnapshot"], cwd=db.ROOT, check=True, capture_output=True
        )
        compose("start", "pipeline")

    alter("ALTER TABLE customers ADD COLUMN loyalty_tier VARCHAR(10) NOT NULL DEFAULT 'basic'")
    d.mark("injected: shop release adds customers.loyalty_tier, default 'basic' (instant DDL: no row events)")
    d.wait(
        "detected: SourceSchemaChanged{table=customers} firing",
        lambda: alert_state("SourceSchemaChanged", table="customers") == "active",
        120,
    )
    d.wait(
        "reconciliation confirms it: customers differ",
        lambda: (metric("rdp_reconcile_mismatched_rows", table="shop.customers", kind="different") or 0) > 0,
        120,
    )
    d.facts["customers_out_of_date"] = int(
        metric("rdp_reconcile_mismatched_rows", table="shop.customers", kind="different")
    )
    resnapshot()
    d.mark("recovered: runbook applied (stop, resnapshot, start): every row read again with its new column")
    verify_data(d)
    d.check("WarehouseMismatch never paged", alert_state("WarehouseMismatch", table="shop.customers") is None)
    # put the shop back the way the other drills expect it
    alter("ALTER TABLE customers DROP COLUMN loyalty_tier")
    resnapshot()
    d.mark("teardown: column dropped, shop re-snapshotted")


def deadlocks(d: Drill, s: Settings) -> None:
    failed_before = metric("rdp_sync_runs_total", source="pos", status="failed") or 0
    victims = 0
    lock = threading.Lock()

    def job(first: int, second: int, barrier: threading.Barrier) -> None:
        nonlocal victims
        conn = db.mssql(s)
        try:
            c = conn.cursor()
            c.execute("update dbo.products set price = price where product_id = %d", (first,))
            barrier.wait()
            c.execute("update dbo.products set price = price where product_id = %d", (second,))
            conn.commit()
        except pymssql.Error as e:
            if "1205" in str(e) or "deadlock" in str(e).lower():
                with lock:
                    victims += 1
            conn.rollback()
        finally:
            conn.close()

    conn = db.mssql(s)
    try:
        c = conn.cursor()
        c.execute("select top 2 product_id from dbo.products order by product_id")
        a, b = (r[0] for r in c.fetchall())
    finally:
        conn.close()
    for _ in range(8):
        barrier = threading.Barrier(2)
        ts = [threading.Thread(target=job, args=(a, b, barrier)), threading.Thread(target=job, args=(b, a, barrier))]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
    d.facts["deadlocks"] = victims
    d.mark(f"injected: two repricing jobs locking products in opposite order: {victims} deadlocks")
    d.wait("detected: DeadlocksOnPOS firing", lambda: alert_state("DeadlocksOnPOS") == "active", 120)
    failed = (metric("rdp_sync_runs_total", source="pos", status="failed") or 0) - failed_before
    d.check("extraction unaffected: no failed POS syncs (it reads under snapshot isolation)", failed == 0)
    verify_data(d)
    d.mark("no action on the data side; the alert clears 10 minutes after the last deadlock")


DRILLS = [
    Drill("source-down", "MySQL (shop) goes down", "SourceDown", source_down),
    Drill("long-transaction", "A till holds a transaction open", "LongTransactionOnPOS", long_transaction),
    Drill("binlog-purged", "Binlog purged during a pipeline outage", "BinlogPurgedBeforeRead", binlog_purged),
    Drill("pipeline-crash", "Pipeline killed mid-run, three times", "none", pipeline_crash),
    Drill("bad-release", "Till firmware prints wrong totals", "DbtBuildFailing", bad_release),
    Drill("schema-change", "Shop adds a column with a default", "SourceSchemaChanged", schema_change),
    Drill("deadlocks", "Deadlock storm on the POS", "DeadlocksOnPOS", deadlocks),
]


def report(drills: list[Drill]) -> str:
    started = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    out = [
        f"# Drill report ({started})",
        "",
        "Generated by `rdp drill`. Times are seconds from the moment the fault was injected.",
        "",
        "| Drill | Expected alert | Detected after | Recovered after | Outcome |",
        "|---|---|---|---|---|",
    ]
    for d in drills:
        det = next((f"{t:.0f} s" for t, w in d.events if w.startswith("detected")), "–")
        rec = next((f"{t:.0f} s" for t, w in d.events if w.startswith("recovered")), "–")
        out.append(f"| {d.title} | {d.expect} | {det} | {rec} | {d.outcome} |")
    for d in drills:
        out += ["", f"## {d.title} (`{d.name}`)", "", "| T+ | |", "|---:|---|"]
        out += [f"| {t:.0f} s | {w} |" for t, w in d.events]
        if d.facts:
            out += ["", "Facts: " + ", ".join(f"{k} = {v}" for k, v in d.facts.items())]
    return "\n".join(out) + "\n"


def run(s: Settings, names: list[str]) -> list[Drill]:
    chosen = [d for d in DRILLS if not names or d.name in names]
    unknown = set(names) - {d.name for d in DRILLS}
    if unknown:
        raise SystemExit(f"unknown drills: {', '.join(sorted(unknown))}; known: {', '.join(d.name for d in DRILLS)}")
    for d in chosen:
        wait_for_calm()
        d.t0 = time.monotonic()
        try:
            d.run_fn(d, s)
            d.outcome = "passed"
        except Exception as e:  # noqa: BLE001 - one failed drill must not hide the others
            d.outcome = f"FAILED: {e}"
            log.error("[%s] %s", d.name, e)
    return chosen
