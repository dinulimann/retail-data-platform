"""Command line: rdp <command>. Run `rdp -h` for the list."""

from __future__ import annotations

import argparse
import logging
import sys
import time

from . import alert_sink, cdc_shop, db, extract_pos, monitor, reconcile
from .config import load
from .generator import Generator

log = logging.getLogger("rdp")


def _wait_for_sources(s, timeout: int = 180) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            db.mssql(s, database="master").close()
            db.mysql(s, database="").close()
            with db.warehouse(s):
                pass
            return
        except Exception as e:  # noqa: BLE001 - any connection error means "not yet"
            if time.monotonic() > deadline:
                raise SystemExit(f"databases not reachable after {timeout}s: {e}") from e
            time.sleep(2)


def cmd_init(s, args) -> None:
    _wait_for_sources(s)
    db.init_sources(s)
    applied = db.migrate_warehouse(s)
    log.info("sources ready; warehouse migrations applied: %s", applied or "none")


def cmd_seed(s, args) -> None:
    g = Generator(s, seed=args.seed)
    g.seed_reference()
    if args.days:
        log.info("back-filling %d days of business…", args.days)
        g.history(args.days, args.pos_per_day, args.shop_per_day)
    log.info("seed done")


def cmd_simulate(s, args) -> None:
    g = Generator(s, seed=args.seed)
    g.seed_reference()
    end = time.monotonic() + args.seconds if args.seconds else None
    while end is None or time.monotonic() < end:
        g.tick()
        time.sleep(args.interval)


def sync_once(s) -> dict:
    with db.warehouse(s) as wh:
        pos = extract_pos.sync(s, wh)
        shop = cdc_shop.sync(s, wh)
    return {
        "pos": {r.stream: r.read for r in pos},
        "shop": {"read": shop.read, "snapshot": shop.snapshot},
    }


def cmd_sync(s, args) -> None:
    while True:
        started = time.monotonic()
        try:
            log.info("sync %s (%.1fs)", sync_once(s), time.monotonic() - started)
        except Exception as e:  # noqa: BLE001 - the loop keeps going; the run ledger has the details
            if not args.every:
                raise
            log.error("sync failed: %s", e)
        if not args.every:
            return
        time.sleep(max(0.0, args.every - (time.monotonic() - started)))


def cmd_resnapshot(s, args) -> None:
    with db.warehouse(s) as wh:
        r = cdc_shop.resnapshot(s, wh)
    log.info("shop re-snapshot: %d rows", r.read)


def cmd_reconcile(s, args) -> None:
    with db.warehouse(s) as wh:
        reports = reconcile.run(s, wh)
    print(reconcile.summary(reports))
    if not all(r.ok for r in reports):
        raise SystemExit(1)


def cmd_run(s, args) -> None:
    _wait_for_sources(s)
    monitor.run(s, args.metrics_port, monitor.Timers(args.sync_every, args.dbt_every, args.reconcile_every))


def cmd_drill(s, args) -> None:
    from . import drills  # only needed against the running stack

    done = drills.run(s, args.names)
    text = drills.report(done)
    if args.report:
        with open(args.report, "w") as f:
            f.write(text)
    print(text)
    if any(d.outcome != "passed" for d in done):
        raise SystemExit(1)


def cmd_alert_sink(s, args) -> None:
    alert_sink.serve(s, args.port)


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="rdp", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create source databases, CDC account and warehouse schema")
    sp = sub.add_parser("seed", help="reference data, optionally with back-filled history")
    sp.add_argument("--days", type=int, default=0)
    sp.add_argument("--pos-per-day", type=int, default=300)
    sp.add_argument("--shop-per-day", type=int, default=120)
    sp.add_argument("--seed", type=int, default=7)
    sm = sub.add_parser("simulate", help="keep the business running (live traffic)")
    sm.add_argument("--seconds", type=int, default=0, help="stop after this long (0 = forever)")
    sm.add_argument("--interval", type=float, default=2.0)
    sm.add_argument("--seed", type=int, default=11)
    sy = sub.add_parser("sync", help="extract and load both sources")
    sy.add_argument("--every", type=float, default=0, help="repeat every N seconds")
    sub.add_parser("resnapshot", help="recover the shop stream after the binlog was purged")
    sub.add_parser("reconcile", help="compare every source row with the warehouse; exit 1 on any mismatch")
    rn = sub.add_parser("run", help="the pipeline: sync, dbt, reconcile on timers, with Prometheus metrics")
    rn.add_argument("--metrics-port", type=int, default=9598)
    rn.add_argument("--sync-every", type=float, default=10)
    rn.add_argument("--dbt-every", type=float, default=60)
    rn.add_argument("--reconcile-every", type=float, default=120)
    dr = sub.add_parser("drill", help="rehearse incidents against the running compose stack")
    dr.add_argument("names", nargs="*", help="drills to run (default: all)")
    dr.add_argument("--report", help="write the timeline report (markdown) here")
    al = sub.add_parser("alert-sink", help="receive Alertmanager webhooks into ops.alerts")
    al.add_argument("--port", type=int, default=9599)
    args = p.parse_args(argv)
    s = load()
    {
        "init": cmd_init,
        "seed": cmd_seed,
        "simulate": cmd_simulate,
        "sync": cmd_sync,
        "resnapshot": cmd_resnapshot,
        "reconcile": cmd_reconcile,
        "run": cmd_run,
        "alert-sink": cmd_alert_sink,
        "drill": cmd_drill,
    }[args.cmd](s, args)


if __name__ == "__main__":
    sys.exit(main())
