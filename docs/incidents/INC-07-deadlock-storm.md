# INC-07 · Deadlock storm on the POS database

> Rehearsed incident: drill `deadlocks`. Times from the drill run of
> 2026-12-11.

**Severity:** SEV-3 for the data platform (tills affected, data not) ·
**Detection:** 17 s after the storm

## Summary

Two repricing jobs updated the same products in opposite order and deadlocked
8 times in a few seconds. SQL Server rolled back one side of each. The
extractor kept running without a single failed sync, because it reads under
`READ_COMMITTED_SNAPSHOT` and takes no shared locks.

## Impact

- In production each deadlock is a failed or retried till transaction.
- No effect on the warehouse: no failed syncs, reconciliation clean.

## Timeline

| T+ | |
|---:|---|
| 0–13 s | 8 deadlocks between the two jobs |
| 30 s | **DeadlocksOnPOS** fires (`increase(…[10m]) > 5`) |
| 30 s | Confirmed: 0 failed POS syncs during the storm |
| 32 s | Reconciliation: 0 rows differ |
| ~10 min | Alert clears by itself once the window no longer holds the storm |

## Detection

The metric is SQL Server's own cumulative deadlock counter. The threshold was
set from a promtool test: `increase()` extrapolates, and 3 real deadlocks read
as about 3.5, which had crossed the first threshold of 3.

## Root cause

Two code paths acquiring the same locks in opposite order.

## Resolution

Runbook [deadlocks](../runbooks/deadlocks.md): read the deadlock graphs from
`system_health`, then make both jobs take locks in the same order (here:
ascending `product_id`).

## What could be better

- The alert says *that* deadlocks happen, not *which* statements. Scraping
  the deadlock graphs into the alert annotation would save the first
  diagnosis step. *Open.*
