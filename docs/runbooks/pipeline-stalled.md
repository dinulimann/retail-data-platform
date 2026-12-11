# PipelineStalled / SyncFailing

**Means:** syncs of one source keep failing (SyncFailing), and none has
succeeded for two minutes (PipelineStalled), while the source database itself
answers (otherwise SourceDown fires instead).

**Impact:** that source's data in the warehouse gets older.

## Confirm

```sql
select started_at, status, left(error, 300)
  from ops.runs where source = 'shop' order by id desc limit 10;  -- or 'pos'
```

The error names the cause. Common ones:

| Error | Cause | Go to |
|---|---|---|
| `BinlogGone` | the binlog file the checkpoint needs was purged | [binlog-purged.md](binlog-purged.md) |
| lock timeout / deadlock in the warehouse | something else holds raw tables | check `pg_stat_activity` |
| a type or JSON error on one row | a source schema change | below |

## Fix: source schema changed

A new column is carried through automatically (rows land as JSON). A renamed
or dropped column that a staging model uses fails dbt, not the sync. A sync
that fails on a row usually means a type the loader cannot serialise; the
error shows the table and value. Fix the loader, deploy, and the next sync
resumes from the checkpoint.

## Verify

`rdp_sync_runs_total{status="ok"}` increases again and "Since last sync" falls
under the sync interval.
