# INC-01 · Shop database unavailable

> Rehearsed incident: drill `source-down` (`rdp drill source-down`). Times are
> from the drill run of 2026-12-11 and repeat on every CI run.

**Severity:** SEV-2 (online sales late, store sales unaffected) · **Duration:**
74 s until recovery started, data complete 33 s later

## Summary

The shop's MySQL server stopped. The pipeline kept extracting store sales from
SQL Server, paged once for the cause, and caught up on its own when MySQL came
back. No data was lost or duplicated.

## Impact

- Online orders, customers and stock stopped arriving in the warehouse for as
  long as MySQL was down. Dashboards showed online figures as of the last sync.
- Store sales were not affected: POS synced every 5 s throughout (last success
  2 s before the alert fired).

## Timeline

| T+ | |
|---:|---|
| 0 s | MySQL stopped |
| 74 s | **SourceDown{source=shop}** fires (1 min `for`, plus scrape and evaluation) |
| 74 s | POS last synced 2 s earlier: unaffected |
| 74 s | SyncFailing{shop} is firing too, and **inhibited** by SourceDown: one page, for the cause |
| 74 s | MySQL started (runbook: [source-down](../runbooks/source-down.md)) |
| 84 s | SourceDown resolved |
| 107 s | Reconciliation: 0 rows differ in any table |

## Detection

`rdp_source_up` comes from a probe that connects to each source every cycle,
separately from the sync. So "the database is down" and "the sync is broken"
are told apart, and Alertmanager suppresses the second while the first fires.

## Root cause

The source database was unavailable (in the drill: the container was stopped).

## Resolution

Start MySQL. Nothing was replayed by hand. The binlog checkpoint sits after the
last committed transaction, MySQL starts a new binlog file on restart, and CDC
continued across the file change from where it stopped.

## What went well

- Sources are synced independently: one source down does not stall the other.
- One page, not three (SourceDown, PipelineStalled, SyncFailing).

## What could be better

- **Found by this drill, fixed:** SyncFailing was defined as "a sync failed in
  the last 5 minutes". It outlived its cause: once SourceDown resolved, it was
  no longer inhibited, and it notified about an outage that was already over.
  It now means "the latest syncs fail" (`rdp_last_sync_ok == 0`), clears on the
  first successful sync, and a promtool test pins that.

- An outage longer than binlog retention (7 days) would turn into
  [INC-03](INC-03-binlog-purged.md). CDCLagHigh gives warning, but nothing
  alerts on "checkpoint file is close to the oldest retained file". *Open.*
