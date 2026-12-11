-- Revenue in the daily mart equals revenue counted straight from staging, per day and channel.
with mart as (
  select business_date, channel, sum(revenue) as revenue
  from {{ ref('fct_daily_sales') }} group by 1, 2
),
direct as (
  select s.business_date, 'store' as channel, sum(l.qty * l.unit_price - l.discount) as revenue
  from {{ ref('stg_pos__sales') }} s join {{ ref('stg_pos__sale_lines') }} l using (sale_id)
  where s.status = 'completed'
  group by 1
  union all
  select o.business_date, 'online', sum(i.qty * i.unit_price)
  from {{ ref('stg_shop__orders') }} o join {{ ref('stg_shop__order_items') }} i using (order_id)
  where o.status in ('paid', 'shipped', 'delivered')
  group by 1
)
select coalesce(m.business_date, d.business_date) as business_date,
       coalesce(m.channel, d.channel) as channel, m.revenue as mart, d.revenue as direct
from mart m full join direct d on d.business_date = m.business_date and d.channel = m.channel
where coalesce(m.revenue, 0) <> coalesce(d.revenue, 0)
