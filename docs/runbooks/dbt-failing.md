# DbtBuildFailing / MartsStale

**Means:** `dbt build` fails: a model errors, or a data test finds a row that
breaks a business rule (a receipt whose lines do not add up to its total, an
online SKU that matches no product, revenue that does not reconcile).

**Impact:** a failed model keeps its last good table, and the models
downstream of it are skipped. Raw data keeps flowing. MartsStale fires after 15
minutes without a successful build: from then on, dashboards are knowingly old.

## Confirm

```bash
docker compose logs --since 15m pipeline | grep "dbt "
```

The log names each failing node and its message. Reproduce locally:

```bash
cd transform && dbt build --select <node>+ --profiles-dir .
```

A failing test stores the offending rows: add `--store-failures` and query the
`*_dbt_test__audit` schema.

## Fix

- **Model error after a source change:** a staging model refers to a column
  that was renamed or dropped. Map the new column in the staging model. Raw
  data already holds every row.
- **Business test failing:** look at the rows. If they are genuinely wrong in
  the source (a till bug), raise it with the owner of the source system, and
  decide whether to exclude or flag them. Do not silence the test.
- **SKU not resolving:** a new SKU format in the shop. Extend `normalise_sku`.

## Verify

`rdp_dbt_last_build_ok` is 1 and "Marts age" falls under the dbt interval.
