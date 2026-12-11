select
  (r ->> 'sale_id')::bigint    as sale_id,
  (r ->> 'line_no')::int       as line_no,
  (r ->> 'product_id')::int    as product_id,
  (r ->> 'qty')::int           as qty,
  (r ->> 'unit_price')::bigint as unit_price,
  (r ->> 'discount')::bigint   as discount,
  _landed_at
from ({{ raw_rows('pos', 'sale_lines') }}) x
