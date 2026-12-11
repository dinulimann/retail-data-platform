select
  f.business_date,
  f.channel,
  f.store_code,
  coalesce(p.category, 'Unmatched')                                     as category,
  count(distinct f.sale_key) filter (where f.is_revenue)                as sales,
  coalesce(sum(f.qty) filter (where f.is_revenue), 0)                   as units,
  coalesce(sum(f.net_amount) filter (where f.is_revenue), 0)::bigint    as revenue,
  coalesce(sum(f.net_amount) filter (where f.status = 'refunded'), 0)::bigint as refunded,
  count(distinct f.sale_key) filter (where f.status = 'voided')         as voided_receipts
from {{ ref('fct_sales_lines') }} f
left join {{ ref('dim_product') }} p on p.product_id = f.product_id
group by 1, 2, 3, 4
