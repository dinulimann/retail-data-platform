"""Simulated business for the fictional retail chain "Lumbung".

Writes into the source systems the way their applications would, including
the untidy parts a pipeline has to cope with:

  POS (SQL Server)   receipts in store-local time across three time zones,
                     voids (updates), corrected receipts (lines deleted and
                     re-inserted), price changes
  Shop (MySQL)       orders moving pending -> paid -> shipped -> delivered,
                     cancellations, refunds, abandoned carts deleted (with
                     their items, by ON DELETE CASCADE), customers changing
                     e-mail and city, SKUs typed in inconsistent formats,
                     stock going up and down

Everything is driven by one seeded random generator, so a run is repeatable.
"""

from __future__ import annotations

import random
import secrets
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from .config import Settings
from .db import mssql, mysql

STORES = [
    (1, "MDN01", "Lumbung Medan Petisah", "Medan", "Asia/Jakarta"),
    (2, "MDN02", "Lumbung Medan Johor", "Medan", "Asia/Jakarta"),
    (3, "JKT01", "Lumbung Tebet", "Jakarta", "Asia/Jakarta"),
    (4, "JKT02", "Lumbung Kelapa Gading", "Jakarta", "Asia/Jakarta"),
    (5, "BDG01", "Lumbung Dago", "Bandung", "Asia/Jakarta"),
    (6, "SBY01", "Lumbung Darmo", "Surabaya", "Asia/Jakarta"),
    (7, "DPS01", "Lumbung Renon", "Denpasar", "Asia/Makassar"),
    (8, "MKS01", "Lumbung Panakkukang", "Makassar", "Asia/Makassar"),
    (9, "BPN01", "Lumbung Sepinggan", "Balikpapan", "Asia/Makassar"),
    (10, "AMQ01", "Lumbung Ambon", "Ambon", "Asia/Jayapura"),
    (11, "DJJ01", "Lumbung Abepura", "Jayapura", "Asia/Jayapura"),
]
CATEGORIES = {
    "Sembako": [
        "Beras Premium 5kg",
        "Minyak Goreng 2L",
        "Gula Pasir 1kg",
        "Tepung Terigu 1kg",
        "Telur 10 butir",
    ],
    "Minuman": ["Air Mineral 600ml", "Teh Botol 350ml", "Kopi Bubuk 200g", "Susu UHT 1L", "Jus Jeruk 1L"],
    "Snack": ["Keripik Singkong", "Biskuit Kelapa", "Kacang Atom", "Wafer Cokelat", "Kerupuk Udang"],
    "Perawatan": ["Sabun Mandi", "Sampo 170ml", "Pasta Gigi", "Deterjen 800g", "Tisu Wajah"],
    "Rumah Tangga": ["Sapu Ijuk", "Ember 15L", "Spons Cuci", "Kantong Sampah", "Lampu LED 9W"],
}
WAREHOUSES = ["GDG-MDN", "GDG-JKT", "GDG-MKS"]
CITIES = [
    "Medan",
    "Jakarta",
    "Bandung",
    "Surabaya",
    "Denpasar",
    "Makassar",
    "Balikpapan",
    "Ambon",
    "Jayapura",
]
FIRST = ["Rina", "Bima", "Sari", "Yoga", "Tari", "Andi", "Dewi", "Fajar", "Lestari", "Putra", "Maya", "Rizky"]
LAST = [
    "Siregar",
    "Lubis",
    "Wijaya",
    "Pratama",
    "Saputra",
    "Hasibuan",
    "Nasution",
    "Halim",
    "Purba",
    "Tanjung",
]


def sku_of(n: int) -> str:
    return f"LMB-{n:04d}"


def messy_sku(sku: str, rnd: random.Random) -> str:
    """How merchandisers type SKUs into the shop admin, 10% of the time."""
    if rnd.random() >= 0.10:
        return sku
    return rnd.choice([sku.lower(), sku.replace("-", ""), f" {sku}", sku.replace("-", " "), f"{sku.lower()} "])


@dataclass
class Generator:
    s: Settings
    seed: int = 7
    rnd: random.Random = field(init=False)
    prices: dict[int, int] = field(default_factory=dict)  # product_id -> price
    skus: dict[int, str] = field(default_factory=dict)  # product_id -> sku

    def __post_init__(self):
        self.rnd = random.Random(self.seed)

    # ---- reference data ----------------------------------------------------

    def seed_reference(self) -> None:
        """Stores, products, customers and stock. Does nothing if already there."""
        ms = mssql(self.s)
        try:
            cur = ms.cursor()
            cur.execute("select count(*) from dbo.stores")
            if cur.fetchone()[0] == 0:
                for sid, code, name, city, tz in STORES:
                    cur.execute(
                        "insert dbo.stores (store_id, code, name, city, tz, opened_on) values (%d, %s, %s, %s, %s, %s)",
                        (sid, code, name, city, tz, date(2020, 1, 1) + timedelta(days=90 * sid)),
                    )
                n = 0
                for cat, names in CATEGORIES.items():
                    for name in names:
                        for size in ("", " Hemat"):
                            n += 1
                            price = self.rnd.choice([3_500, 6_000, 9_500, 12_000, 18_500, 27_000, 45_000, 72_000])
                            cur.execute(
                                "insert dbo.products (sku, name, category, price) values (%s, %s, %s, %d)",
                                (sku_of(n), f"{name}{size}", cat, price),
                            )
            ms.commit()
            cur.execute("select product_id, sku, price from dbo.products")
            for pid, sku, price in cur.fetchall():
                self.prices[pid] = price
                self.skus[pid] = sku
        finally:
            ms.close()

        my = mysql(self.s)
        try:
            with my.cursor() as cur:
                cur.execute("select count(*) from customers")
                if cur.fetchone()[0] == 0:
                    rows = []
                    for i in range(1, 1501):
                        first, last = self.rnd.choice(FIRST), self.rnd.choice(LAST)
                        rows.append(
                            (
                                f"{first.lower()}.{last.lower()}{i}@mail.example",
                                f"{first} {last}",
                                self.rnd.choice(CITIES),
                                datetime(2025, 1, 1) + timedelta(hours=i * 5),
                            )
                        )
                    cur.executemany(
                        "insert into customers (email, full_name, city, created_at, updated_at) values (%s,%s,%s,%s,%s)",
                        [(*r, r[3]) for r in rows],
                    )
                    cur.executemany(
                        "insert into stock_levels (warehouse, sku, on_hand) values (%s, %s, %s)",
                        [(w, sku, self.rnd.randint(50, 400)) for w in WAREHOUSES for sku in self.skus.values()],
                    )
            my.commit()
        finally:
            my.close()

    # ---- POS ---------------------------------------------------------------

    def _basket(self, max_lines: int = 6) -> list[tuple[int, int, int, int]]:
        """(product_id, qty, unit_price, discount) lines."""
        pids = self.rnd.sample(sorted(self.prices), self.rnd.randint(1, max_lines))
        lines = []
        for pid in pids:
            qty = self.rnd.choice([1, 1, 1, 2, 2, 3, 5])
            price = self.prices[pid]
            disc = (qty * price) // 10 if self.rnd.random() < 0.1 else 0
            lines.append((pid, qty, price, disc))
        return lines

    def pos_sales(self, count: int, at: datetime | None = None, spread_minutes: int = 0) -> list[int]:
        """Rings up `count` receipts. `at` is UTC; each store records its own local time."""
        ms = mssql(self.s)
        ids = []
        try:
            cur = ms.cursor()
            for _ in range(count):
                sid, code, _, _, tz = self.rnd.choice(STORES)
                when = (at or datetime.now(UTC)) - timedelta(minutes=self.rnd.uniform(0, spread_minutes))
                local = when.astimezone(ZoneInfo(tz)).replace(tzinfo=None, microsecond=0)
                lines = self._basket()
                total = sum(q * p - d for _, q, p, d in lines)
                receipt = f"{code}-{local:%y%m%d}-{secrets.token_hex(4).upper()}"
                cur.execute(
                    """insert dbo.sales (store_id, receipt_no, cashier, sold_at, payment, total)
                       output inserted.sale_id values (%d, %s, %s, %s, %s, %d)""",
                    (
                        sid,
                        receipt,
                        f"Kasir {self.rnd.randint(1, 4)}",
                        local,
                        self.rnd.choice(["cash", "cash", "qris", "qris", "card"]),
                        total,
                    ),
                )
                sale_id = cur.fetchone()[0]
                for i, (pid, qty, price, disc) in enumerate(lines, start=1):
                    cur.execute(
                        """insert dbo.sale_lines (sale_id, line_no, product_id, qty, unit_price, discount)
                           values (%d, %d, %d, %d, %d, %d)""",
                        (sale_id, i, pid, qty, price, disc),
                    )
                ms.commit()
                ids.append(sale_id)
            return ids
        finally:
            ms.close()

    def pos_void(self, sale_id: int) -> None:
        ms = mssql(self.s)
        try:
            ms.cursor().execute("update dbo.sales set status = 'voided' where sale_id = %d", (sale_id,))
            ms.commit()
        finally:
            ms.close()

    def pos_correct(self, sale_id: int) -> None:
        """A cashier fixes a receipt: the till deletes all lines and writes them again."""
        ms = mssql(self.s)
        try:
            cur = ms.cursor()
            cur.execute(
                "select product_id, qty, unit_price, discount from dbo.sale_lines where sale_id = %d order by line_no",
                (sale_id,),
            )
            lines = [list(r) for r in cur.fetchall()]
            if not lines:
                return
            lines[0][1] += 1  # one more of the first item
            if len(lines) > 1:
                lines.pop()  # and the last item taken out
            cur.execute("delete dbo.sale_lines where sale_id = %d", (sale_id,))
            for i, (pid, qty, price, disc) in enumerate(lines, start=1):
                cur.execute(
                    "insert dbo.sale_lines (sale_id, line_no, product_id, qty, unit_price, discount) "
                    "values (%d, %d, %d, %d, %d, %d)",
                    (sale_id, i, pid, qty, price, disc),
                )
            cur.execute(
                "update dbo.sales set total = %d where sale_id = %d",
                (sum(q * p - d for _, q, p, d in lines), sale_id),
            )
            ms.commit()
        finally:
            ms.close()

    def pos_reprice(self, count: int = 1) -> None:
        ms = mssql(self.s)
        try:
            cur = ms.cursor()
            for pid in self.rnd.sample(sorted(self.prices), count):
                new = max(1_000, int(self.prices[pid] * self.rnd.choice([0.9, 1.05, 1.1])) // 500 * 500)
                cur.execute("update dbo.products set price = %d where product_id = %d", (new, pid))
                self.prices[pid] = new
            ms.commit()
        finally:
            ms.close()

    # ---- shop --------------------------------------------------------------

    def shop_orders(self, count: int, at: datetime | None = None, spread_minutes: int = 0) -> list[int]:
        my = mysql(self.s)
        ids = []
        try:
            with my.cursor() as cur:
                cur.execute("select min(id), max(id) from customers")
                lo, hi = cur.fetchone()
                for _ in range(count):
                    when = (at or datetime.now(UTC)) - timedelta(minutes=self.rnd.uniform(0, spread_minutes))
                    when = when.astimezone(UTC).replace(tzinfo=None)
                    lines = self._basket(4)
                    fee = self.rnd.choice([0, 9_000, 15_000])
                    total = sum(q * p - d for _, q, p, d in lines) + fee
                    cur.execute(
                        """insert into orders (order_no, customer_id, status, shipping_fee, total, created_at, updated_at)
                           values (%s, %s, 'pending', %s, %s, %s, %s)""",
                        (
                            f"WEB-{secrets.token_hex(5).upper()}",
                            self.rnd.randint(lo, hi),
                            fee,
                            total,
                            when,
                            when,
                        ),
                    )
                    oid = cur.lastrowid
                    cur.executemany(
                        "insert into order_items (order_id, line_no, sku, qty, unit_price) values (%s,%s,%s,%s,%s)",
                        [
                            (oid, i, messy_sku(self.skus[pid], self.rnd), q, p - d // max(q, 1))
                            for i, (pid, q, p, d) in enumerate(lines, start=1)
                        ],
                    )
                    my.commit()
                    ids.append(oid)
            return ids
        finally:
            my.close()

    def shop_progress(self, at: datetime | None = None) -> dict[str, int]:
        """Moves orders along their lifecycle as the shop's back office would."""
        now = (at or datetime.now(UTC)).astimezone(UTC).replace(tzinfo=None)
        moved = {"paid": 0, "cancelled": 0, "shipped": 0, "delivered": 0, "refunded": 0, "deleted": 0}
        my = mysql(self.s)
        try:
            with my.cursor() as cur:
                cur.execute(
                    """select id, status, total from orders
                        where status in ('pending', 'paid', 'shipped', 'delivered') and updated_at < %s
                          and not (status = 'delivered' and updated_at < %s - interval 7 day)
                        order by updated_at limit 400""",
                    (now, now),
                )
                for oid, status, _ in cur.fetchall():
                    r = self.rnd.random()
                    if status == "pending":
                        if r < 0.70:
                            cur.execute(
                                "update orders set status='paid', paid_at=%s, updated_at=%s where id=%s",
                                (now, now, oid),
                            )
                            cur.execute(
                                """update stock_levels s join order_items i on i.order_id = %s
                                      and replace(replace(upper(trim(i.sku)), ' ', ''), '-', '') = replace(s.sku, '-', '')
                                      set s.on_hand = greatest(0, s.on_hand - i.qty), s.updated_at = %s
                                    where s.warehouse = %s""",
                                (oid, now, self.rnd.choice(WAREHOUSES)),
                            )
                            moved["paid"] += 1
                        elif r < 0.80:
                            cur.execute("update orders set status='cancelled', updated_at=%s where id=%s", (now, oid))
                            moved["cancelled"] += 1
                        elif r < 0.85:
                            # abandoned cart housekeeping: the items go with it (ON DELETE CASCADE)
                            cur.execute("delete from orders where id=%s", (oid,))
                            moved["deleted"] += 1
                    elif status == "paid" and r < 0.8:
                        cur.execute("update orders set status='shipped', updated_at=%s where id=%s", (now, oid))
                        moved["shipped"] += 1
                    elif status == "shipped" and r < 0.8:
                        cur.execute("update orders set status='delivered', updated_at=%s where id=%s", (now, oid))
                        moved["delivered"] += 1
                    # Whether an order comes back is a property of the order (about 1 in 33), not a draw
                    # repeated on every call: called every second, a 3% draw would refund nearly everything.
                    elif status == "delivered" and oid % 33 == 0 and r < 0.2:
                        cur.execute("update orders set status='refunded', updated_at=%s where id=%s", (now, oid))
                        moved["refunded"] += 1
                if self.rnd.random() < 0.3:
                    cur.execute(
                        "update customers set city=%s, updated_at=%s order by rand(%s) limit 1",
                        (self.rnd.choice(CITIES), now, self.rnd.randint(0, 10**6)),
                    )
                if self.rnd.random() < 0.2:
                    cur.execute(
                        "update stock_levels set on_hand = on_hand + 100, updated_at=%s "
                        "where warehouse=%s and on_hand < 60",
                        (now, self.rnd.choice(WAREHOUSES)),
                    )
            my.commit()
            return moved
        finally:
            my.close()

    # ---- scenarios ---------------------------------------------------------

    def history(self, days: int, pos_per_day: int = 300, shop_per_day: int = 120) -> None:
        """Back-fills `days` of business up to now, an hour at a time, busier in the evening."""
        start = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(days=days)
        weights = [1, 0, 0, 0, 0, 1, 2, 4, 5, 6, 6, 7, 8, 7, 6, 6, 7, 8, 10, 10, 9, 7, 4, 2]
        total_w = sum(weights)
        for h in range(days * 24):
            at = start + timedelta(hours=h + 1)
            wib_hour = (at + timedelta(hours=7)).hour
            n_pos = round(pos_per_day * weights[wib_hour] / total_w * self.rnd.uniform(0.7, 1.3))
            n_shop = round(shop_per_day / 24 * self.rnd.uniform(0.5, 1.5))
            sales = self.pos_sales(n_pos, at=at, spread_minutes=59) if n_pos else []
            for sid in sales:
                r = self.rnd.random()
                if r < 0.02:
                    self.pos_void(sid)
                elif r < 0.03:
                    self.pos_correct(sid)
            if n_shop:
                self.shop_orders(n_shop, at=at, spread_minutes=59)
            self.shop_progress(at=at)
            if h % 24 == 0 and self.rnd.random() < 0.5:
                self.pos_reprice()

    def tick(self) -> None:
        """A few seconds of live business."""
        sales = self.pos_sales(self.rnd.randint(1, 4))
        if self.rnd.random() < 0.05:
            self.pos_void(sales[0])
        if self.rnd.random() < 0.03:
            self.pos_correct(sales[-1])
        if self.rnd.random() < 0.6:
            self.shop_orders(self.rnd.randint(1, 2))
        self.shop_progress()
