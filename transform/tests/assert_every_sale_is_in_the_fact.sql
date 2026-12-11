-- No sale goes missing between staging and the incremental fact, and nothing stale stays in it.
with expected as (
  select 'pos-' || l.sale_id as sale_key, l.line_no
  from {{ ref('stg_pos__sale_lines') }} l
  join {{ ref('stg_pos__sales') }} s using (sale_id)
  union all
  select 'web-' || i.order_id, i.line_no
  from {{ ref('stg_shop__order_items') }} i
  join {{ ref('stg_shop__orders') }} o using (order_id)
  where o.paid_at is not null and o.status in ('paid', 'shipped', 'delivered', 'refunded')
),
actual as (select sale_key, line_no from {{ ref('fct_sales_lines') }})
select 'missing' as problem, * from (select * from expected except select * from actual) m
union all
select 'stale', * from (select * from actual except select * from expected) s
