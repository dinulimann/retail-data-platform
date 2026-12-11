"""The signals the alerts are built on: lag, long transactions, alert recording."""

from __future__ import annotations

import threading

from prometheus_client import REGISTRY

from rdp import alert_sink, db, monitor


def metric(name: str, **labels) -> float | None:
    return REGISTRY.get_sample_value(name, labels)


def test_cdc_lag_spans_binlog_files():
    logs = [("binlog.000003", 1_000), ("binlog.000004", 5_000), ("binlog.000005", 700)]
    assert monitor.cdc_lag_bytes(logs, ("binlog.000005", 700), {"file": "binlog.000005", "pos": 700}) == 0
    assert monitor.cdc_lag_bytes(logs, ("binlog.000005", 700), {"file": "binlog.000005", "pos": 200}) == 500
    # 800 left in .000003, all of .000004, 700 into .000005
    assert monitor.cdc_lag_bytes(logs, ("binlog.000005", 700), {"file": "binlog.000003", "pos": 200}) == 6_500
    # the checkpoint's file is gone: not a lag, an incident
    assert monitor.cdc_lag_bytes(logs, ("binlog.000005", 700), {"file": "binlog.000002", "pos": 4}) is None


def test_long_open_transaction_is_seen_and_holds_extraction_back(fresh, settings, wh):
    from rdp import extract_pos

    g = fresh
    g.pos_sales(5)
    extract_pos.sync(settings, wh)

    # a till opens a transaction and walks away
    held = db.mssql(settings)
    cur = held.cursor()
    cur.execute(
        "update dbo.products set price = price + 500 where product_id = (select min(product_id) from dbo.products)"
    )
    try:
        g.pos_sales(3)  # other tills keep selling and committing
        threading.Event().wait(2.5)
        monitor.probe_pos(settings)
        assert metric("rdp_mssql_oldest_transaction_seconds") >= 2
        assert metric("rdp_source_up", source="pos") == 1
        # the committed sales show up as backlog, but cannot be extracted yet: the signature of this incident
        assert metric("rdp_backlog_rows", table="sales") == 3
        assert sum(r.read for r in extract_pos.sync(settings, wh)) == 0
    finally:
        held.rollback()
        held.close()
    monitor.probe_pos(settings)
    assert metric("rdp_mssql_oldest_transaction_seconds") == 0
    assert sum(r.read for r in extract_pos.sync(settings, wh)) > 0
    monitor.probe_pos(settings)
    assert metric("rdp_backlog_rows", table="sales") == 0


def test_alert_sink_records_firing_then_resolved_once(settings, wh):
    wh.execute("truncate ops.alerts")
    alert = {
        "fingerprint": "abc123",
        "status": "firing",
        "startsAt": "2026-12-11T10:00:00Z",
        "endsAt": "0001-01-01T00:00:00Z",
        "labels": {"alertname": "SourceDown", "severity": "critical", "source": "shop"},
        "annotations": {"summary": "shop database is not answering"},
    }
    alert_sink.record(settings, {"alerts": [alert]})
    alert_sink.record(settings, {"alerts": [alert]})  # Alertmanager repeats notifications
    alert_sink.record(settings, {"alerts": [{**alert, "status": "resolved", "endsAt": "2026-12-11T10:04:30Z"}]})
    rows = wh.execute("select alertname, status, ends_at - starts_at from ops.alerts").fetchall()
    assert len(rows) == 1
    assert rows[0][0] == "SourceDown" and rows[0][1] == "resolved"
    assert rows[0][2].total_seconds() == 270
