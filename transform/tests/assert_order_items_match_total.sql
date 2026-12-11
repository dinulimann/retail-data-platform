-- A paid order's items plus shipping add up to the order total.
select f.sale_key, o.order_total, sum(f.net_amount) + o.shipping_fee as items_total
from {{ ref('fct_sales_lines') }} f
join {{ ref('stg_shop__orders') }} o on 'web-' || o.order_id = f.sale_key
group by f.sale_key, o.order_total, o.shipping_fee
having sum(f.net_amount) + o.shipping_fee <> o.order_total
