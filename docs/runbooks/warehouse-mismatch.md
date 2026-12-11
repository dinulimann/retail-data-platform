# WarehouseMismatch / ReconcileNotRunning

**Means:** reconciliation found rows that differ between a source and
`raw.current`, and they still differed after three syncs in a row, in two
consecutive runs. Rows that are only in flight do not count.

**Impact:** reports on that table are **wrong**, not just late. Treat as data
loss until shown otherwise.

## Confirm

```bash
docker compose run --rm pipeline reconcile     # per table: missing, zombies, different
```

- **missing:** in the source, not in the warehouse. Look for a change the
  extractor skipped: a long transaction combined with a naive watermark,
  a manual edit of `ops.checkpoints`, a restored source backup with older
  rowversions.
- **zombies:** deleted in the source, alive in the warehouse. Deletes that
  never reached the binlog or the delete log: a cascade, a delete trigger
  disabled, a `TRUNCATE`.
- **different:** both have it, values differ: an update that bypassed CDC
  (binlog disabled for a session with `sql_log_bin=0`), or a loader bug.

## Fix

Fix the cause first, otherwise the mismatch comes back. Then rebuild the copy:

- shop: `rdp resnapshot` (also turns zombies into deletes).
- pos: reset that table's checkpoint so the next sync reads it again in full.
  Rows are upserted by key and sequence, so re-reading is safe:

  ```sql
  delete from ops.checkpoints where source = 'pos' and stream = 'sales';
  ```

  This does not remove zombies. For those, delete them from `raw.current` by
  key, or mark them as tombstones.

## Verify

`rdp reconcile` exits 0. The Mismatched rows stat on the dashboard is 0.
