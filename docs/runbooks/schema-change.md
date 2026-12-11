# SourceSchemaChanged

**Means:** CDC read a DDL statement (`ALTER`, `CREATE`, `DROP`, `RENAME`,
`TRUNCATE TABLE`) for one of the shop tables in the binlog.

**Impact:** depends on the statement. Row-level CDC sees only rows that were
written. A statement that changes rows without writing them leaves the
warehouse copy incomplete, silently:

| Statement | Warehouse effect | Action |
|---|---|---|
| `ADD COLUMN … DEFAULT x` (instant in MySQL 8) | every existing row has the column in the source, not in the warehouse | resnapshot |
| `MODIFY` / `CHANGE` a type, or a value-changing collation | values change without row events | resnapshot |
| `DROP COLUMN` | warehouse rows keep the old column | resnapshot |
| `TRUNCATE TABLE` | rows gone without delete events: zombies | resnapshot |
| `RENAME COLUMN`, `RENAME TABLE` | staging models read the old name: dbt fails or reads nulls | fix the staging model; resnapshot |
| `ADD COLUMN` nullable without default, `ADD INDEX` | none | nothing |

If nothing is done, reconciliation finds the stale rows: WarehouseMismatch
fires after 5 minutes. This alert exists to get ahead of that (see
[INC-06](../incidents/INC-06-schema-change.md)).

## Confirm

```bash
docker compose logs --since 30m pipeline | grep "DDL on shop"
```

## Fix

When the statement is in the "resnapshot" rows above:

```bash
docker compose stop pipeline
docker compose run --rm pipeline resnapshot
docker compose start pipeline
```

## Verify

The next reconciliation shows 0 mismatches for `shop.*`. WarehouseMismatch
never fires.

## Prevent

Ask the shop team to announce schema changes in their release notes. The
alert catches unannounced ones.
