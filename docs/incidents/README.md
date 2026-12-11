# Incidents

Seven incidents, each rehearsed by a drill against the running platform
(`rdp drill`, run on every push by the `drills` CI job). Each drill injects a
real fault, waits for the alert, applies the runbook, waits for the alert to
clear, and reconciles the data. The write-ups use the format of a blameless
post-incident review: impact, timeline, detection, root cause, resolution,
action items.

| # | Incident | Alert | Detected | Found and fixed by the drill |
|---|---|---|---:|---|
| [01](INC-01-shop-database-down.md) | Shop database down | SourceDown | 74 s | SyncFailing notified after recovery |
| [02](INC-02-long-transaction-on-till.md) | A till holds a transaction open | LongTransactionOnPOS | 207 s | backlog metric read 0 during exactly this incident |
| [03](INC-03-binlog-purged.md) | Binlog purged during an outage | BinlogPurgedBeforeRead | 18 s after restart | — |
| [04](INC-04-pipeline-crash.md) | Pipeline killed mid-load ×3 | none (absorbed) | — | interrupted runs stayed "running"; 10 s stop timeout |
| [05](INC-05-till-firmware-wrong-totals.md) | Till firmware prints wrong totals | DbtBuildFailing | 216 s (test failed at 18 s) | — |
| [06](INC-06-schema-change.md) | New column with a default | SourceSchemaChanged | 24 s (was 341 s) | DDL was invisible to the pipeline |
| [07](INC-07-deadlock-storm.md) | Deadlock storm on the POS | DeadlocksOnPOS | 17 s | — |

Every drill ends with reconciliation reporting 0 differing rows. The times
above are from a local run; [drill-report-ci.md](drill-report-ci.md) is the
full timeline of a CI run on SQL Server 2022, where all seven passed (each push
publishes a new one in the job summary).

Run them yourself:

```bash
SYNC_EVERY=5 DBT_EVERY=15 RECONCILE_EVERY=30 docker compose --profile stack up -d --build
docker compose run --rm setup seed --days 2
rdp drill                        # all of them, ~25 minutes; or: rdp drill schema-change
rdp drill --report report.md     # timeline per drill, like the tables in these write-ups
```
