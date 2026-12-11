# Retail Data Platform (SQL Server + MySQL → PostgreSQL)

A data platform for a fictional retail chain, Lumbung: eleven stores ringing up
sales in **SQL Server**, an online shop and warehouse stock in **MySQL**, and a
**PostgreSQL** warehouse that has to stay an exact copy of both while they keep
changing.

The project is being built in stages. Each stage is pushed with green CI.

| Stage | What | Status |
|---|---|---|
| 1 | Extract and load: SQL Server incremental by rowversion, MySQL CDC from the binlog, exactly-once landing, reconciliation | done |
| 2 | dbt models: unified sales, stock, price and customer history, tests | done |
| 3 | Monitoring: metrics, alerts, Grafana dashboards, runbooks | next |
| 4 | Rehearsed incidents: injected failures, detection, recovery, RCA write-ups | planned |

## Stage 1: getting the data out, without losing or doubling a row

```
SQL Server (pos)  ── rowversion window ──┐
                                         ├──► PostgreSQL  raw.changes  (every change, append-only)
MySQL (shop)      ── binlog row events ──┘                raw.current  (latest version of each row)
                                                          ops.checkpoints, ops.runs
```

### SQL Server: incremental by rowversion, bounded by MIN_ACTIVE_ROWVERSION()

Every POS table has a `rowversion` column, which SQL Server bumps on each insert
and update from one counter for the whole database. The extractor reads each
table from its checkpoint in rowversion order.

The upper bound is the subtle part. SQL Server hands out a rowversion when a row
is *written*, not when its transaction *commits*. If a till holds a transaction
open while others commit, its row carries a lower rowversion than rows that are
already visible. An extractor that reads "everything up to the highest
rowversion" moves its checkpoint past that row, and never sees it. Reading only
below `MIN_ACTIVE_ROWVERSION()` (the lowest rowversion still held by an open
transaction) avoids that. The test suite runs both versions side by side: the
naive bound loses the row, the real one does not.

The bound is read once per sync and used for every table, so receipts and their
lines are cut at the same point: a receipt corrected mid-sync does not land with
its new lines and its old total.

Deletes leave nothing to read, so triggers record them in `dbo.deleted_rows`,
which is extracted the same way and draws from the same counter. The database
runs with `READ_COMMITTED_SNAPSHOT`, so extraction never blocks the tills.

### MySQL: change data capture from the binlog

The first run takes a consistent snapshot: tables are locked just long enough to
read the binlog position and open a `REPEATABLE READ` snapshot at exactly that
point. After that, row events come from the binlog (`binlog_row_metadata=FULL`).
The checkpoint only ever sits right after a transaction's commit event, so a
restart never resumes in the middle of a transaction.

Two things the tests caught, both handled:

- **Cascaded deletes are not in the binlog.** MySQL 8.4 applies `ON DELETE
  CASCADE` inside InnoDB and writes only the parent delete. Deleting an abandoned
  order left its items alive in the warehouse ("zombies"), until the loader
  learned to apply the cascade itself, including for items created and deleted
  between two syncs.
- **A purged binlog cannot be caught up.** If the checkpoint points at a file
  the server has already purged, the run fails with an explicit error and
  `rdp resnapshot` recovers: a new snapshot, and every row it no longer sees
  becomes a delete.

### Exactly once, by construction

A batch of changes, its effect on `raw.current` and the new checkpoint are
written in one PostgreSQL transaction. A crash before the commit leaves nothing
behind; a crash after it leaves the checkpoint already moved. Replaying a batch
anyway (the tests force it) is a no-op: `raw.changes` has a unique key on
(table, key, source sequence), and `raw.current` only accepts a version with a
higher sequence number. Deletes stay as tombstones, so a late, older version of
a row cannot bring it back.

### Reconciliation

`rdp reconcile` fingerprints every live row in both sources and compares it
with `raw.current`, listing rows that are missing, rows the warehouse still has
but the source deleted, and rows whose values differ. CI runs it after a minute
of live traffic and fails the build on any mismatch.

## Stage 2: dbt models

```
raw.current ──► staging (views)               ──► marts (tables)
raw.changes     stg_pos__*  stg_shop__*            fct_sales_lines   (incremental)
                types, time zones, clean SKUs      fct_daily_sales   fct_stock
                                                   dim_store   dim_product
                                                   dim_product_price_history  (type 2)
                                                   dim_customer_history       (type 2)
```

**Time zones.** Tills record local time with no offset, and Lumbung has stores
in WIB, WITA and WIT. Staging turns each receipt into a real instant using its
store's zone and keeps the local date as the business date, so a sale at 23:30
in Makassar counts on that day in Makassar, not the next. The online shop
stores UTC; an order counts on the Jakarta date it was paid.

**Messy SKUs.** Merchandisers type SKUs into the shop admin by hand
(`lmb0012`, ` LMB 0012`, `LMB-0012 `). Staging normalises them, and a test
fails the build if any online line does not resolve to a product.

**Incremental, and provably equal to a full rebuild.** `fct_sales_lines` holds
every line sold, in stores and online. Each run rebuilds only the sales whose
source rows changed since the last run, found through `raw.current.updated_at`,
including tombstones. A pre-hook first removes those sales, so a receipt that
was deleted, or corrected with fewer lines, does not leave stale rows behind.
`tests/test_dbt.py` runs four cycles of voids, corrections, deleted receipts,
price changes, refunds and cancellations, builds incrementally after each,
then rebuilds from scratch and compares row by row. Remove the pre-hook and it
fails.

**History from the change log.** Neither source keeps history. Because
`raw.changes` keeps every version the extractors saw, product prices and
customer addresses become type 2 tables without snapshots. Prices are valid
from the moment they landed (the POS keeps no timestamp on products), so they
are accurate to the sync interval, and the model says so.

**Tests that check the business, not just the schema.** Besides keys and
accepted values:

- every receipt's lines add up to its printed total
- every paid order's items plus shipping add up to its total
- no sale goes missing between staging and the incremental fact, and nothing
  stale stays in it
- daily revenue in the mart equals revenue counted straight from staging
- each type 2 key has exactly one current version

## Run it

```bash
cp .env.example .env          # Apple Silicon: uncomment the ARM SQL Server engine
docker compose up -d --wait   # SQL Server :5595, MySQL :3396, PostgreSQL :5596
uv venv && uv pip install -e ".[dev,transform]"   # or: python -m venv .venv && pip install -e ".[dev,transform]"

rdp init                      # source databases, CDC account, warehouse schema
rdp seed --days 30            # reference data and 30 days of business
rdp sync                      # first run: full POS read and MySQL snapshot
rdp simulate --seconds 120 &  # the business keeps going…
rdp sync --every 10           # …and the warehouse keeps up
rdp reconcile                 # row-by-row comparison, exit 1 on any mismatch

cd transform && dbt build --profiles-dir .   # 15 models, 25 tests
```

## Tests

`pytest` runs against the real databases from `compose.yaml`, in separate
`pos_test`, `shop_test` and `dw_test` databases. Among them:

- a long-open SQL Server transaction is not skipped, and the naive watermark
  provably skips it
- a crash in the middle of a run, then a resume: no row lost, none doubled
- replaying from an old checkpoint changes nothing
- rows written while the MySQL snapshot is being read arrive from the binlog
- cascaded deletes missing from the binlog are applied anyway
- a purged binlog is reported, and a re-snapshot restores an exact copy
- the incremental sales fact equals a full rebuild after rounds of corrections
  and deletes

CI runs them on SQL Server 2022, MySQL 8.4 and PostgreSQL 17, then an
end-to-end run: a minute of live traffic, with a sync and an incremental
`dbt build` (all tests included) every 5 seconds, a final reconciliation and a
final build.

## License

MIT
