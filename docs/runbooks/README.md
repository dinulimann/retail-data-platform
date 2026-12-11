# Runbooks

One page per alert. Each says what the alert means, what is affected, how to
confirm it, how to fix it and how to know it is fixed. Commands assume the
compose stack (`docker compose --profile stack up -d`).

| Alert | Severity | Runbook |
|---|---|---|
| SourceDown | critical | [source-down.md](source-down.md) |
| PipelineDown | critical | [pipeline-down.md](pipeline-down.md) |
| PipelineStalled, SyncFailing | critical, warning | [pipeline-stalled.md](pipeline-stalled.md) |
| BinlogPurgedBeforeRead | critical | [binlog-purged.md](binlog-purged.md) |
| WarehouseMismatch, ReconcileNotRunning | critical, warning | [warehouse-mismatch.md](warehouse-mismatch.md) |
| MartsStale, DbtBuildFailing | critical, warning | [dbt-failing.md](dbt-failing.md) |
| LongTransactionOnPOS | warning | [long-transaction.md](long-transaction.md) |
| DeadlocksOnPOS | warning | [deadlocks.md](deadlocks.md) |
| CDCLagHigh, POSBacklogHigh | warning | [lag.md](lag.md) |
| SourceSchemaChanged | warning | [schema-change.md](schema-change.md) |

Useful everywhere:

```bash
docker compose logs --since 15m pipeline          # what the pipeline saw
docker compose exec warehouse psql -U dw dw        # the warehouse
```

```sql
-- last runs per stream, newest first: status, rows, error
select source, stream, started_at, status, rows_read, rows_applied, left(error, 120)
  from ops.runs order by id desc limit 20;

-- the incident timeline Alertmanager delivered
select starts_at, alertname, status, ends_at - starts_at as lasted, annotations->>'summary'
  from ops.alerts order by starts_at desc limit 20;
```

Grafana: http://127.0.0.1:3590 (Pipeline operations, Sales). Prometheus:
http://127.0.0.1:9590. Alertmanager: http://127.0.0.1:9593.
