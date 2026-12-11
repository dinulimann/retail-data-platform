"""MySQL shop -> warehouse through the binlog."""

from __future__ import annotations

import pytest

from rdp import cdc_shop, db, reconcile


def assert_reconciled(s, wh):
    reports = [r for r in reconcile.run(s, wh) if r.source == "shop"]
    assert all(r.ok for r in reports), reconcile.summary(reports)


def mysql_exec(s, *stmts):
    conn = db.mysql(s)
    try:
        with conn.cursor() as cur:
            for st in stmts:
                cur.execute(st)
        conn.commit()
    finally:
        conn.close()


def test_snapshot_then_binlog(settings, fresh, wh):
    fresh.shop_orders(20)
    first = cdc_shop.sync(settings, wh)
    assert first.snapshot and first.read > 1500  # customers, stock, orders, items
    assert_reconciled(settings, wh)

    fresh.shop_orders(15)
    fresh.shop_progress()
    fresh.shop_progress()
    nxt = cdc_shop.sync(settings, wh)
    assert not nxt.snapshot and nxt.read > 0
    assert_reconciled(settings, wh)
    assert cdc_shop.sync(settings, wh).read == 0


def test_writes_during_the_snapshot_are_not_lost(settings, fresh, wh, monkeypatch):
    """Rows written after the snapshot position must come from the binlog, not be skipped."""
    real_mysql = cdc_shop.mysql
    written = {"done": False}

    def mysql_then_write(*a, **kw):
        conn = real_mysql(*a, **kw)
        if not written["done"]:
            written["done"] = True
            real_cursor = conn.cursor

            def cursor(*ca, **ckw):
                c = real_cursor(*ca, **ckw)
                orig = c.execute

                def execute(sql, *ea, **ekw):
                    r = orig(sql, *ea, **ekw)
                    if sql.startswith("UNLOCK TABLES"):
                        fresh.shop_orders(3)  # after the snapshot position, before the rows are read
                    return r

                c.execute = execute
                return c

            conn.cursor = cursor
        return conn

    monkeypatch.setattr(cdc_shop, "mysql", mysql_then_write)
    cdc_shop.sync(settings, wh)  # snapshot: does not see the 3 orders
    cdc_shop.sync(settings, wh)  # binlog: does
    assert_reconciled(settings, wh)


def test_cascaded_deletes_missing_from_the_binlog_are_applied(settings, fresh, wh):
    [keep, gone] = fresh.shop_orders(2)
    cdc_shop.sync(settings, wh)
    [born_and_gone] = fresh.shop_orders(1)  # created and deleted between two syncs
    mysql_exec(settings, f"delete from orders where id in ({gone}, {born_and_gone})")
    cdc_shop.sync(settings, wh)

    # MySQL 8.4 logged the order deletes but not the cascaded item deletes...
    logged = wh.execute(
        """select count(*) from raw.changes where source='shop' and table_name='order_items'
            and op='d' and run_id is not null and (pk->>'order_id')::int in (%s, %s)
            and seq not in (select seq from raw.changes where table_name='orders' and op='d')""",
        (gone, born_and_gone),
    ).fetchone()[0]
    assert logged == 0
    # ...and the warehouse still matches the source, because the platform applied them.
    assert_reconciled(settings, wh)
    live_items = wh.execute(
        """select count(*) from raw.current where source='shop' and table_name='order_items' and not deleted
            and (pk->>'order_id')::int = %s""",
        (keep,),
    ).fetchone()[0]
    assert live_items > 0


def test_purged_binlog_is_reported_and_resnapshot_recovers(settings, fresh, wh):
    [a, b, c] = fresh.shop_orders(3)
    cdc_shop.sync(settings, wh)
    # While CDC is not looking: an order deleted, a customer edited, and the binlog purged.
    mysql_exec(
        settings,
        f"delete from orders where id = {a}",
        "update customers set city = 'Sorong' where id = (select min(id) from (select id from customers) x)",
        "flush binary logs",
    )
    conn = db.mysql(settings)
    with conn.cursor() as cur:
        cur.execute("show binary log status")
        current = cur.fetchone()[0]
        cur.execute(f"purge binary logs to '{current}'")
    conn.close()

    with pytest.raises(cdc_shop.BinlogGone, match="resnapshot"):
        cdc_shop.sync(settings, wh)
    assert wh.execute("select status from ops.runs order by id desc limit 1").fetchone()[0] == "failed"

    cdc_shop.resnapshot(settings, wh)
    assert_reconciled(settings, wh)
    gone = wh.execute(
        "select deleted from raw.current where source='shop' and table_name='orders' and pk = %s",
        (f'{{"id":{a}}}',),
    ).fetchone()[0]
    assert gone is True
    assert {b, c}  # still live, checked by the reconciliation above


def test_sequence_numbers_follow_binlog_order():
    assert cdc_shop.seq_of("binlog.000002", 100, 0) < cdc_shop.seq_of("binlog.000002", 100, 1)
    assert cdc_shop.seq_of("binlog.000002", 999_999_999, 9) < cdc_shop.seq_of("binlog.000003", 4, 1)


def test_ddl_is_reported_and_a_column_added_with_a_default_needs_a_resnapshot(settings, fresh, wh):
    fresh.shop_orders(5)
    cdc_shop.sync(settings, wh)
    try:
        mysql_exec(settings, "ALTER TABLE customers ADD COLUMN loyalty_tier VARCHAR(10) NOT NULL DEFAULT 'basic'")
        r = cdc_shop.sync(settings, wh)
        assert [t for t, _ in r.ddl] == ["customers"]
        assert "loyalty_tier" in r.ddl[0][1]
        assert cdc_shop.sync(settings, wh).ddl == []  # the checkpoint moved past it

        # every customer now has a loyalty tier, and not one row event said so
        stale = [x for x in reconcile.run(settings, wh) if x.table == "customers"][0]
        assert len(stale.different) == stale.source_rows

        # rows written after the DDL carry the column; the rest need reading again
        fresh.shop_orders(3)
        assert cdc_shop.sync(settings, wh).read > 0
        cdc_shop.resnapshot(settings, wh)
        assert_reconciled(settings, wh)
    finally:
        mysql_exec(settings, "ALTER TABLE customers DROP COLUMN loyalty_tier")
        cdc_shop.resnapshot(settings, wh)
