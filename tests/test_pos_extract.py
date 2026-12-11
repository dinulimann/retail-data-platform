"""SQL Server point of sale -> warehouse."""

from __future__ import annotations

import pytest

from rdp import db, extract_pos, load, reconcile


def sync(s, wh, **kw):
    return {r.stream: r for r in extract_pos.sync(s, wh, **kw)}


def assert_reconciled(s, wh, source="pos"):
    reports = [r for r in reconcile.run(s, wh) if r.source == source]
    assert all(r.ok for r in reports), reconcile.summary(reports)


def test_lands_everything_once_and_a_second_run_reads_nothing(settings, fresh, wh):
    fresh.pos_sales(40)
    first = sync(settings, wh)
    assert first["sales"].read == 40
    assert_reconciled(settings, wh)

    changes = wh.execute("select count(*) from raw.changes").fetchone()[0]
    again = sync(settings, wh)
    assert all(r.read == 0 for r in again.values())
    assert wh.execute("select count(*) from raw.changes").fetchone()[0] == changes


def test_voids_corrections_and_price_changes_arrive(settings, fresh, wh):
    ids = fresh.pos_sales(10)
    sync(settings, wh)
    fresh.pos_void(ids[0])
    fresh.pos_correct(ids[1])  # deletes every line and writes them again, one fewer
    fresh.pos_reprice(3)
    sync(settings, wh)
    assert_reconciled(settings, wh)

    status = wh.execute(
        "select row->>'status' from raw.current where source='pos' and table_name='sales' and pk = %s",
        (load.dumps({"sale_id": ids[0]}),),
    ).fetchone()[0]
    assert status == "voided"
    deletes = wh.execute(
        "select count(*) from raw.changes where source='pos' and table_name='sale_lines' and op='d'"
    ).fetchone()[0]
    assert deletes >= 1


def test_a_long_open_transaction_is_not_skipped(settings, fresh, wh):
    """The reason for MIN_ACTIVE_ROWVERSION(): a row written early but committed late."""
    slow = db.mssql(settings)
    try:
        cur = slow.cursor()
        cur.execute(
            "insert dbo.sales (store_id, receipt_no, cashier, sold_at, payment, total) "
            "values (1, 'SLOW-0001', 'Kasir 9', '2026-12-01 10:00', 'cash', 5000)"
        )  # rowversion assigned now, transaction left open
        fresh.pos_sales(5)  # later rows, committed first
        sync(settings, wh)
        assert not _has_receipt(wh, "SLOW-0001")
        slow.commit()
    finally:
        slow.close()
    sync(settings, wh)
    assert _has_receipt(wh, "SLOW-0001")
    assert_reconciled(settings, wh)


def test_the_naive_watermark_loses_that_row(settings, fresh, wh):
    """Same scenario with "highest rowversion seen" as the bound: the row is lost for good."""
    slow = db.mssql(settings)
    try:
        slow.cursor().execute(
            "insert dbo.sales (store_id, receipt_no, cashier, sold_at, payment, total) "
            "values (1, 'SLOW-0002', 'Kasir 9', '2026-12-01 10:00', 'cash', 5000)"
        )
        fresh.pos_sales(5)
        sync(settings, wh, unsafe_upper_bound=True)
        slow.commit()
    finally:
        slow.close()
    sync(settings, wh, unsafe_upper_bound=True)
    sync(settings, wh, unsafe_upper_bound=True)
    assert not _has_receipt(wh, "SLOW-0002")
    missing = {r.table: r.missing for r in reconcile.run(settings, wh) if r.source == "pos"}
    assert len(missing["sales"]) == 1


def test_a_crash_mid_run_replays_without_duplicates(settings, fresh, wh, monkeypatch):
    fresh.pos_sales(150)  # ~500 lines: several batches of 100
    s = _small_batches(settings)
    calls = {"n": 0}
    real = load.apply_batch

    def crash_on_third(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 3:
            raise ConnectionError("simulated crash")
        return real(*a, **kw)

    monkeypatch.setattr(extract_pos, "apply_batch", crash_on_third)
    with pytest.raises(ConnectionError):
        sync(s, wh)
    failed = wh.execute("select status, error from ops.runs order by id desc limit 1").fetchone()
    assert failed[0] == "failed" and "simulated crash" in failed[1]

    monkeypatch.setattr(extract_pos, "apply_batch", real)
    sync(s, wh)
    assert_reconciled(s, wh)

    # Replaying from an old checkpoint (as after a crash right after a commit) changes nothing.
    before = wh.execute("select count(*) from raw.changes").fetchone()[0]
    wh.execute("delete from ops.checkpoints where source = 'pos'")
    replay = sync(s, wh)
    assert replay["sale_lines"].read > 0 and replay["sale_lines"].applied == 0
    assert wh.execute("select count(*) from raw.changes").fetchone()[0] == before


def _has_receipt(wh, receipt: str) -> bool:
    return (
        wh.execute(
            "select count(*) from raw.current where source='pos' and table_name='sales' "
            "and not deleted and row->>'receipt_no' = %s",
            (receipt,),
        ).fetchone()[0]
        == 1
    )


def _small_batches(s):
    from dataclasses import replace

    return replace(s, batch_size=100)
