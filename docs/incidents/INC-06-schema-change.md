# INC-06 · A new column with a default made the warehouse copy incomplete

> Rehearsed incident: drill `schema-change`. Two runs on 2026-12-11: before and
> after the action item.

**Severity:** SEV-2 (warehouse silently incomplete) · **Detection:** 341 s on
the first run, 24 s after the fix

## Summary

A shop release added `customers.loyalty_tier NOT NULL DEFAULT 'basic'`. In
MySQL 8 that is an instant DDL. Every existing customer now has the column,
and **not one row event** says so. CDC carried on without an error. Only
customers updated after the DDL arrived with the new column. The other 1,495
were silently out of date.

## Impact

- 1,495 of 1,500 customer rows in the warehouse lacked a column the source had.
- Nothing failed. Without reconciliation this would have stayed wrong.

## Timeline: first run (before the fix)

| T+ | |
|---:|---|
| 0 s | `ALTER TABLE customers ADD COLUMN … DEFAULT 'basic'` |
| 0 s | CDC continues normally; the DDL was not looked at |
| ~30 s | Reconciliation finds 1,495 rows different |
| 341 s | **WarehouseMismatch** fires (5 min `for`, so rows in flight never page) |
| 355 s | Runbook: stop, resnapshot, start |
| 365 s | Reconciliation: 0 rows differ |

## Timeline: second run (after the fix)

| T+ | |
|---:|---|
| 0 s | Same DDL |
| 24 s | **SourceSchemaChanged{table=customers}** fires |
| 36 s | Reconciliation confirms 1,495 customers out of date |
| 39 s | Runbook [schema-change](../runbooks/schema-change.md): stop, resnapshot, start |
| 41 s | Reconciliation: 0 rows differ. **WarehouseMismatch never paged** |

## Root cause

Row-based CDC sees rows that were written. A DDL can change every row's
logical content without writing any of them: a column with a default, a type
change, a `TRUNCATE`. The pipeline ignored DDL events.

## Action items

- **Done:** CDC reads DDL statements from the binlog (`QueryEvent`), counts
  them per table (`rdp_cdc_ddl_total`), and checkpoints past them. The new
  SourceSchemaChanged alert has a promtool test and a runbook listing which
  statements need a re-snapshot. A pytest covers the whole scenario: the DDL
  is reported, all rows are stale, and the re-snapshot fixes them.
- *Open:* re-snapshot only the affected table instead of the whole shop.
- *Open:* agree with the shop team that schema changes are announced in
  release notes.
