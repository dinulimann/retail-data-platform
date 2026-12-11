# INC-02 · A till held a transaction open: store sales stopped arriving

> Rehearsed incident: drill `long-transaction`. Times from the drill run of
> 2026-12-11.

**Severity:** SEV-2 · **Duration:** 3 min 27 s until the session was killed,
data complete 45 s later

## Summary

Till 07 began a price change and never committed. Every sync after that
**succeeded and read nothing**, and committed sales from every other till piled
up unread. The extractor did the right thing: it reads only below
`MIN_ACTIVE_ROWVERSION()`. Reading past an open transaction is how rows get
lost for good. A metric that only counted failures would have shown a healthy
pipeline.

## Impact

- No store sales reached the warehouse for 3 min 27 s. 268 committed POS rows
  were waiting when the alert fired.
- No data lost. The till's uncommitted price change was rolled back by the
  kill, and correctly never reached the warehouse.

## Timeline

| T+ | |
|---:|---|
| 0 s | till-07 opens a write transaction and stalls |
| 0–207 s | POS syncs succeed, read 0 rows; backlog grows |
| 207 s | **LongTransactionOnPOS** fires (open > 120 s, for 1 min) |
| 207 s | Signature confirmed: 268 rows waiting, 0 read since the transaction opened |
| 207 s | Session found by `program_name = till-07` with the runbook query, and killed |
| 227 s | Alert resolved |
| 231 s | Backlog drained in one sync |
| 252 s | Reconciliation: 0 rows differ |

## Detection

`rdp_mssql_oldest_transaction_seconds` (from `sys.dm_tran_database_transactions`)
names the cause directly. During the drill, building it surfaced a design flaw
in the backlog metric: it counted only rows below the bound, so it read 0
during exactly this incident. It now counts every committed row past the
checkpoint. "Backlog rising, nothing read" is now the visible signature, and
a test pins it.

## Root cause

An application session opened a write transaction and neither committed nor
rolled back (in practice: a till crash mid-sale, or a manual update left
uncommitted in a query window).

## Resolution

Runbook [long-transaction](../runbooks/long-transaction.md): identify the
session (host, program, last statement), agree with its owner, `KILL` it.

## What went well

- The extractor's safety rule held: no row skipped, no checkpoint moved
  past the open transaction.
- The probe identifies the session by program name, so the fix took one query.

## What could be better

- Tills should set a lock/transaction timeout, so a crash cannot hold the
  database for minutes. *Open, owner: POS vendor.*
- The alert threshold (2 min plus 1 min) is a trade-off against legitimate long
  end-of-day jobs. Revisit with real workload data. *Open.*
