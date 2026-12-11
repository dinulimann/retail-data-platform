# PipelineDown

**Means:** Prometheus cannot scrape the pipeline's metrics endpoint: the
`pipeline` process is not running or is hung.

**Impact:** nothing is synced, built or reconciled. Every other pipeline alert
is blind, so staleness alerts are suppressed while this fires.

## Confirm

```bash
docker compose ps pipeline
docker compose logs --tail 100 pipeline
```

## Fix

`docker compose up -d pipeline`. The service restarts on its own
(`restart: unless-stopped`); if it keeps exiting, the log's last traceback says
why (a migration not applied, a bad setting, a crash in dbt).

Restarting is always safe. Each batch, its effect and its checkpoint are
committed together, so a crash at any point resumes without loss or doubles.

## Verify

`up{job="pipeline"}` is 1; "Since last sync" and "Marts age" fall back to
normal within a minute.
