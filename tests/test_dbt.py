"""The incremental sales fact must always equal a full rebuild.

Several cycles of change hit both sources: new receipts, voids, corrected
receipts (lines deleted and written again), receipts deleted outright, price
changes, orders paid, shipped, refunded, cancelled and deleted. After each
cycle the pipeline syncs and dbt builds incrementally. At the end the fact is
rebuilt from scratch and the two must match row for row.
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from rdp import cdc_shop, db, extract_pos

TRANSFORM = Path(__file__).resolve().parents[1] / "transform"
DBT = str(Path(sys.executable).parent / "dbt")
COLUMNS = """sale_key, line_no, channel, store_code, sold_at, business_date, product_id, sku, qty,
             unit_price, discount, net_amount, status, is_revenue, customer_id, payment_method"""


def dbt(settings, *args: str) -> None:
    url = urlparse(settings.warehouse_url)
    env = {
        **os.environ,
        "DW_HOST": url.hostname,
        "DW_PORT": str(url.port),
        "DW_USER": url.username,
        "DW_PASSWORD": url.password,
        "DW_DBNAME": url.path.lstrip("/"),
    }
    cmd = [DBT, *args, "--project-dir", str(TRANSFORM), "--profiles-dir", str(TRANSFORM)]
    cmd += ["--vars", "{rebuild_margin: '0 seconds'}"]
    done = subprocess.run(cmd, env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout[-4000:]


def sync(settings, wh) -> None:
    extract_pos.sync(settings, wh)
    cdc_shop.sync(settings, wh)


def delete_receipt(settings, sale_id: int) -> None:
    ms = db.mssql(settings)
    try:
        cur = ms.cursor()
        cur.execute("delete dbo.sale_lines where sale_id = %d", (sale_id,))
        cur.execute("delete dbo.sales where sale_id = %d", (sale_id,))
        ms.commit()
    finally:
        ms.close()


def test_incremental_equals_full_rebuild(fresh, settings, wh):
    g = fresh
    start = datetime.now(UTC) - timedelta(days=2)
    g.history(days=1, pos_per_day=120, shop_per_day=60)
    sync(settings, wh)
    dbt(settings, "build", "--full-refresh")

    rnd = g.rnd
    landed: list[int] = []  # receipts already in the fact: changing these is what an incremental run can get wrong
    kept_from_earlier = 0
    for cycle in range(4):
        at = start + timedelta(hours=6 * (cycle + 1))
        sales = g.pos_sales(25, at=at, spread_minutes=60)
        if landed:
            for sid in rnd.sample(landed, 3):
                g.pos_void(sid)
            for sid in rnd.sample(landed, 3):
                g.pos_correct(sid)
            gone = rnd.choice(landed)
            delete_receipt(settings, gone)
            landed.remove(gone)
        landed += sales
        g.pos_reprice(2)
        g.shop_orders(15, at=at, spread_minutes=60)
        g.shop_progress(at=at + timedelta(hours=1))
        g.shop_progress(at=at + timedelta(hours=2))
        sync(settings, wh)

        before = wh.execute("select max(_built_at) from marts.fct_sales_lines").fetchone()[0]
        dbt(settings, "build", "--select", "fct_sales_lines+")
        kept_from_earlier += wh.execute(
            "select count(*) from marts.fct_sales_lines where _built_at <= %s", (before,)
        ).fetchone()[0]

    # The runs above must have been genuinely incremental, or this proves nothing.
    assert kept_from_earlier > 0

    wh.execute(
        f"drop table if exists public.fct_incremental; create table public.fct_incremental as "
        f"select {COLUMNS} from marts.fct_sales_lines"
    )
    dbt(settings, "build", "--select", "fct_sales_lines", "--full-refresh")
    only_incremental = wh.execute(
        f"select count(*) from (select * from public.fct_incremental except all select {COLUMNS} from marts.fct_sales_lines) x"
    ).fetchone()[0]
    only_full = wh.execute(
        f"select count(*) from (select {COLUMNS} from marts.fct_sales_lines except all select * from public.fct_incremental) x"
    ).fetchone()[0]
    total = wh.execute("select count(*) from marts.fct_sales_lines").fetchone()[0]
    wh.execute("drop table public.fct_incremental")
    assert total > 500
    assert (only_incremental, only_full) == (0, 0)
