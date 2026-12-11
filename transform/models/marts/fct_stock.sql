-- Current stock per warehouse, with how many days it lasts at the last 14 days' online pace.
with pace as (
  select sku, sum(qty)::numeric / 14 as units_per_day
  from {{ ref('fct_sales_lines') }}
  where channel = 'online' and is_revenue and sold_at >= now() - interval '14 days'
  group by sku
)
select
  s.warehouse,
  s.sku,
  p.product_name,
  p.category,
  s.on_hand,
  s.on_hand < 20                                              as is_low,
  case when coalesce(pace.units_per_day, 0) = 0 then null
       else round(s.on_hand / pace.units_per_day, 1) end      as days_of_cover,
  s.updated_at
from {{ ref('stg_shop__stock_levels') }} s
left join {{ ref('dim_product') }} p on p.sku = s.sku
left join pace on pace.sku = s.sku
