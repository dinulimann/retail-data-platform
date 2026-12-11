# INC-03 · Binlog purged while the pipeline was down

> Rehearsed incident: drill `binlog-purged`. Times from the drill run of
> 2026-12-11.

**Severity:** SEV-1 (data loss possible without the right recovery) ·
**Duration:** 22 s from pipeline restart to recovery, data complete 44 s later

## Summary

While the pipeline was stopped, MySQL purged the binlog files the shop
checkpoint pointed into (in production: retention running out during a long
outage, or a manual `PURGE BINARY LOGS`). Changes in that range no longer
exist anywhere but in the tables themselves. A re-snapshot restored an exact
copy, including the deletes that happened during the gap.

## Impact

- Online data stopped at the moment the pipeline stopped.
- Without a correct recovery, rows deleted during the gap would have stayed
  in the warehouse forever (zombies), and changes in the gap would be missing.

## Timeline

| T+ | |
|---:|---|
| 0 s | Pipeline stopped; the shop keeps selling |
| 15 s | Binlogs purged up to the current file |
| 17 s | Pipeline back; the CDC read fails with error 1236 |
| 35 s | **BinlogPurgedBeforeRead** fires (no `for`: it cannot fix itself) |
| 39 s | Runbook [binlog-purged](../runbooks/binlog-purged.md): stop, `resnapshot` (10,953 rows), start |
| 55 s | Alert resolved |
| 83 s | Reconciliation: 0 rows differ, no zombies |

## Detection

The CDC reader turns MySQL error 1236 into an explicit `BinlogGone` error. The
probe also checks, every cycle, whether the checkpoint's file is still in
`SHOW BINARY LOGS`, so the condition is visible even before a sync tries.

## Root cause

The pipeline was down longer than binlog retention, or someone purged by hand.

## Resolution

`rdp resnapshot` takes a new consistent snapshot. Every row is written with a
newer sequence number. Every live warehouse row the snapshot did not see gets
a tombstone and a delete in `raw.changes`. CDC continues from the snapshot's
binlog position. Re-running it is safe.

## What went well

- The failure is loud and specific, and its runbook is three commands.
- The pytest suite proves the same recovery against zombies on every CI run.

## What could be better

- Warn before it happens: alert when the checkpoint's file is the oldest one
  still retained. *Open.*
- Retention (7 days here) should be set from the longest outage the team is
  willing to recover from without a snapshot. *Open, decision for the owner.*
