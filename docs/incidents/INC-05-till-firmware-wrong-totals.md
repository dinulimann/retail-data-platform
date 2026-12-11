# INC-05 · Till firmware printed wrong totals

> Rehearsed incident: drill `bad-release`. Times from the drill run of
> 2026-12-11.

**Severity:** SEV-2 (financial figures at risk) · **Duration:** 3 min 36 s to
the page, fixed 30 s after the correction

## Summary

A till firmware release (2.3.1 in the story) rounded the printed receipt total
up to the next 1,000 rupiah, while the lines stayed exact. Every receipt
reached the warehouse correctly: the pipeline copies what the source holds.
The dbt business test *every receipt's lines add up to its total* failed on
the next build. The marts kept their last good state instead of publishing
inflated revenue.

## Impact

- 18 receipts had totals higher than their lines.
- Marts were not refreshed while the test failed (downstream models skipped),
  so dashboards showed figures up to 4 minutes old, not wrong ones.

## Timeline

| T+ | |
|---:|---|
| 0 s | 18 receipts written with rounded-up totals |
| 18 s | Next dbt build: `assert_receipt_lines_match_total` fails (visible on the dashboard as "dbt failed: 1 test") |
| 216 s | **DbtBuildFailing** fires (3 min `for`) |
| 216 s | The vendor's correction script restores the 18 totals from their lines |
| 246 s | Build passes, alert resolved |
| 272 s | Reconciliation: 0 rows differ |

## Detection

The data was caught by a business rule, not by a technical check: every
system was healthy. The 3-minute `for` keeps the alert from paging on a
single transient failure. The dashboard showed the failing test 18 s in.

## Root cause

A defect in the till software: it rounded the total but not the lines.

## Resolution

Correct the source (the vendor's script), never the warehouse: the next sync
carries the corrected totals, and the next build passes.

## What could be better

- 3 min 36 s to the page is slow for a financial-integrity issue. A data test
  failure could page immediately while a model error keeps its `for`. *Open.*
- Report the failing rows in the alert itself (`dbt --store-failures` plus a
  count per test). *Open.*
