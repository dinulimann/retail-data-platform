select product_id, sku, product_name, category, price as current_price, is_active
from {{ ref('stg_pos__products') }}
