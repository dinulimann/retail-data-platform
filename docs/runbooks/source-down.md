# SourceDown

**Means:** the pipeline cannot connect to the `pos` (SQL Server) or `shop`
(MySQL) database for a minute or more.

**Impact:** no new data from that source. The other source keeps syncing (each
source is synced on its own). Dashboards show the last synced state.
PipelineStalled and SyncFailing for the same source are suppressed in
Alertmanager while this fires, so there is one page for one cause.

## Confirm

```bash
docker compose ps mssql mysql
docker compose logs --since 10m mssql    # or mysql
```

- Container stopped or restarting: the database itself is down.
- Container up: check connectivity and credentials from the pipeline's side:
  `docker compose logs --since 5m pipeline | grep -i "sync failed"`.

## Fix

- Database down: start it (`docker compose up -d mssql`) and look at its log
  for why it stopped (out of memory, disk full, crash).
- Login failed: credentials changed or the CDC account lost a grant. `rdp init`
  recreates the CDC account with the grants it needs.

Nothing has to be replayed. The checkpoint is where the last committed batch
ended, so the next sync continues from there.

## Verify

`rdp_source_up` is back to 1, "Since last sync" drops under 10 s, and the next
reconciliation reports 0 mismatches.
