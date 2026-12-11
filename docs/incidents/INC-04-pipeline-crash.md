# INC-04 · Pipeline killed in the middle of loading, three times

> Rehearsed incident: drill `pipeline-crash`. Times from the drill run of
> 2026-12-11. The expected outcome is **no page**.

**Severity:** none (absorbed) · **Duration:** caught up 31 s after the first
kill

## Summary

With a backlog of 1,500 receipts and 600 orders waiting, the pipeline was
started and killed with `SIGKILL` three times, each time while a large load
(`sales`, `sale_lines` or the binlog) was in flight. On the fourth start it
caught up, and reconciliation found every row present exactly once.

## Impact

None beyond a few seconds of delay. No alert fired, which is the point: a
crash the design absorbs must not wake anyone up.

## Timeline

| T+ | |
|---:|---|
| 0–16 s | Pipeline stopped; 1,500 receipts and 600 orders written |
| ~17–20 s | Three restarts, each killed as soon as `ops.runs` showed a large load in progress |
| 31 s | Caught up; 3 runs marked `interrupted` in `ops.runs` |
| 65 s | Reconciliation: 0 rows differ. PipelineDown never fired |

## Why nothing was lost or doubled

Each batch is one PostgreSQL transaction holding three things: the changes, the
latest version of each row, and the new checkpoint. A kill before the commit
rolls all three back. A kill after it has already moved the checkpoint.
Replayed changes hit a unique key and are ignored, and older versions never
overwrite newer ones.

## What could be better

- **Found by this drill, fixed:** runs cut off by a crash stayed `running` in
  `ops.runs` forever, so the ledger misreported what happened. The pipeline now
  marks them `failed` with "interrupted" when it starts. This assumes one
  pipeline per warehouse.
- **Found by this drill, fixed:** containers ran the pipeline as PID 1, which
  ignores SIGTERM, so every `docker compose stop` waited the full 10 s before
  killing. The app services now run under an init process (`init: true`).
