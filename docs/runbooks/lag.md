# CDCLagHigh / POSBacklogHigh

**Means:** changes are piling up faster than the pipeline lands them: more than
50 MB of binlog behind (shop), or more than 5,000 committed POS rows waiting.

**Impact:** data arrives late. For the shop it is also a countdown. If the lag
outlives binlog retention, it turns into BinlogPurgedBeforeRead.

## Confirm

On the Pipeline operations dashboard:

- **Rows read per second flat, lag rising:** the pipeline is slow. Look at
  "Sync duration, p95" and the warehouse (locks, disk).
- **Rows read per second high, lag rising:** a burst, typically a bulk update
  in the source (repricing every product, a back-fill).
- **POS backlog rising, POS rows read 0:** not lag. A long transaction is
  holding extraction back (LongTransactionOnPOS fires too, and suppresses
  POSBacklogHigh). See [long-transaction.md](long-transaction.md).

## Fix

- A burst drains by itself. Watch that the lag goes down.
- Slow loading: raise `BATCH_SIZE` (fewer, larger warehouse transactions), and
  check the warehouse for lock waits:
  `select pid, wait_event, query from pg_stat_activity where state <> 'idle';`
- The sync interval does not limit throughput: a sync reads everything pending.

## Verify

Lag back near 0 and falling, backlog 0.
