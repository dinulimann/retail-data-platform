# Retail Data Platform (SQL Server + MySQL → PostgreSQL)

A data platform for a fictional retail chain, Lumbung: eleven stores ringing up
sales in **SQL Server**, an online shop and warehouse stock in **MySQL**, and a
**PostgreSQL** warehouse that has to stay an exact copy of both while they keep
changing.

The project is being built in stages. Each stage is pushed with green CI.

| Stage | What | Status |
|---|---|---|
| 1 | Extract and load: SQL Server incremental by rowversion, MySQL CDC from the binlog, exactly-once landing, reconciliation | done |
| 2 | dbt models: unified sales, stock, customers with history, tests | next |
| 3 | Monitoring: metrics, alerts, Grafana dashboards, runbooks | planned |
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

## Run it

```bash
cp .env.example .env          # Apple Silicon: uncomment the ARM SQL Server engine
docker compose up -d --wait   # SQL Server :5595, MySQL :3396, PostgreSQL :5596
uv venv && uv pip install -e ".[dev]"   # or: python -m venv .venv && pip install -e ".[dev]"

rdp init                      # source databases, CDC account, warehouse schema
rdp seed --days 30            # reference data and 30 days of business
rdp sync                      # first run: full POS read and MySQL snapshot
rdp simulate --seconds 120 &  # the business keeps going…
rdp sync --every 10           # …and the warehouse keeps up
rdp reconcile                 # row-by-row comparison, exit 1 on any mismatch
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

CI runs them on SQL Server 2022, MySQL 8.4 and PostgreSQL 17, then an
end-to-end run with live traffic and a final reconciliation.

## License

MIT
