select
  r ->> 'warehouse'                                  as warehouse,
  {{ normalise_sku("r ->> 'sku'") }}                 as sku,
  (r ->> 'on_hand')::int                             as on_hand,
  (r ->> 'updated_at')::timestamp at time zone 'UTC' as updated_at
from ({{ raw_rows('shop', 'stock_levels') }}) x
