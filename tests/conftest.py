"""Tests run against real SQL Server, MySQL and PostgreSQL (docker compose up -d).

They use their own databases (pos_test, shop_test, dw_test), so a running demo
on the same servers keeps its data. Every test starts from empty sources and
an empty warehouse.
"""

from __future__ import annotations

import os
from dataclasses import replace

import pytest

from rdp import db
from rdp.config import load
from rdp.generator import Generator

TEST_WAREHOUSE = os.environ.get("TEST_WAREHOUSE_URL", "postgresql://dw:dw@127.0.0.1:5596/dw_test")


@pytest.fixture(scope="session")
def settings():
    s = replace(
        load(),
        mssql_database="pos_test",
        mysql_database="shop_test",
        warehouse_url=TEST_WAREHOUSE,
        mysql_server_id=7399,
        batch_size=500,
    )
    assert "test" in s.warehouse_url.rsplit("/", 1)[1], "refusing to wipe a warehouse whose name lacks 'test'"
    db.init_sources(s)
    with db.warehouse(s) as wh:
        wh.execute("drop schema if exists raw cascade")
        wh.execute("drop schema if exists ops cascade")
        wh.execute("drop schema if exists staging cascade")
        wh.execute("drop schema if exists marts cascade")
        wh.execute("drop table if exists public.schema_migrations")
    db.migrate_warehouse(s)
    return s


POS_TABLES = ["sale_lines", "sales", "products", "stores", "deleted_rows"]
SHOP_TABLES = ["order_items", "orders", "stock_levels", "customers"]


@pytest.fixture
def fresh(settings):
    """Empty sources, empty warehouse, reference data seeded. Returns a Generator."""
    ms = db.mssql(settings)
    try:
        cur = ms.cursor()
        for t in POS_TABLES:
            cur.execute(f"delete dbo.{t}")
        ms.commit()
        # the deletes above fired the triggers; forget those
        cur.execute("delete dbo.deleted_rows")
        ms.commit()
    finally:
        ms.close()
    my = db.mysql(settings)
    try:
        with my.cursor() as cur:
            for t in SHOP_TABLES:
                cur.execute(f"delete from `{t}`")
        my.commit()
    finally:
        my.close()
    with db.warehouse(settings) as wh:
        wh.execute("truncate raw.changes, raw.current, ops.checkpoints, ops.runs")
    g = Generator(settings, seed=3)
    g.seed_reference()
    return g


@pytest.fixture
def wh(settings):
    with db.warehouse(settings) as conn:
        yield conn
