# BinlogPurgedBeforeRead

**Means:** the shop checkpoint points into a binlog file MySQL has already
deleted (retention ran out while the pipeline was stopped or far behind, or
someone ran `PURGE BINARY LOGS`).

**Impact:** online orders stop arriving. Changes in the purged range cannot be
read anymore: not from CDC, not from anywhere. They can only be recovered by
reading the tables again.

## Confirm

```bash
docker compose logs --since 10m pipeline | grep BinlogGone
docker compose exec mysql mysql -uroot -p"$MYSQL_PASSWORD" -e "SHOW BINARY LOGS"
```

```sql
select position from ops.checkpoints where source = 'shop';
```

The checkpoint's file is older than the oldest file `SHOW BINARY LOGS` lists.

## Fix

```bash
docker compose stop pipeline
docker compose run --rm pipeline resnapshot
docker compose start pipeline
```

`resnapshot` takes a new consistent snapshot. Every row it reads is upserted,
and every row the warehouse still holds but the snapshot no longer contains
becomes a delete, so rows deleted during the gap are not left behind as zombies.
The snapshot uses a new binlog position, and CDC continues from there.

## Verify

`rdp_cdc_binlog_gone` is 0 and the next reconciliation reports 0 mismatches for
`shop.*`.

## Prevent

Binlog retention (`binlog_expire_logs_seconds`, 7 days here) must be longer
than the longest outage you would want to recover without a snapshot. CDCLagHigh
warns while there is still time.
