select
  (r ->> 'order_id')::bigint     as order_id,
  (r ->> 'line_no')::int         as line_no,
  r ->> 'sku'                    as sku_as_typed,
  {{ normalise_sku("r ->> 'sku'") }} as sku,
  (r ->> 'qty')::int             as qty,
  (r ->> 'unit_price')::bigint   as unit_price,
  _landed_at
from ({{ raw_rows('shop', 'order_items') }}) x
