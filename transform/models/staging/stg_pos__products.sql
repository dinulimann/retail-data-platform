select
  (r ->> 'product_id')::int as product_id,
  r ->> 'sku'               as sku,
  r ->> 'name'              as product_name,
  r ->> 'category'          as category,
  (r ->> 'price')::bigint   as price,
  (r ->> 'active')::boolean as is_active
from ({{ raw_rows('pos', 'products') }}) x
