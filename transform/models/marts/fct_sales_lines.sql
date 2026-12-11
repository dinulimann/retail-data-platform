{#
  One row per line sold, in stores and online. Incremental: each run rebuilds
  only the sales whose source rows changed since the last run. The pre-hook
  first removes those sales, so a sale that no longer qualifies (deleted
  receipt, order deleted before payment) disappears instead of lingering.
  tests/test_dbt.py checks that this always equals a full rebuild.
#}
{{
  config(
    materialized = 'incremental',
    unique_key = 'sale_key',
    incremental_strategy = 'delete+insert',
    on_schema_change = 'fail',
    pre_hook = "{% if is_incremental() %}delete from {{ this }} where sale_key in ({{ changed_sale_keys(rebuild_since()) }}){% endif %}",
  )
}}

with changed as (
  {{ changed_sale_keys(rebuild_since()) }}
),

store_lines as (
  select
    'pos-' || s.sale_id          as sale_key,
    l.line_no,
    'store'                      as channel,
    st.store_code,
    s.sold_at,
    s.business_date,
    l.product_id,
    p.sku,
    l.qty,
    l.unit_price,
    l.discount,
    l.qty * l.unit_price - l.discount as net_amount,
    s.status,
    s.status = 'completed'       as is_revenue,
    null::bigint                 as customer_id,
    s.payment_method
  from {{ ref('stg_pos__sales') }} s
  join {{ ref('stg_pos__stores') }} st on st.store_id = s.store_id
  join {{ ref('stg_pos__sale_lines') }} l on l.sale_id = s.sale_id
  left join {{ ref('stg_pos__products') }} p on p.product_id = l.product_id
  where 'pos-' || s.sale_id in (select sale_key from changed)
),

online_lines as (
  select
    'web-' || o.order_id         as sale_key,
    i.line_no,
    'online'                     as channel,
    'ONLINE'                     as store_code,
    o.paid_at                    as sold_at,
    o.business_date,
    p.product_id,
    i.sku,
    i.qty,
    i.unit_price,
    0::bigint                    as discount,
    i.qty * i.unit_price         as net_amount,
    o.status,
    o.status in ('paid', 'shipped', 'delivered') as is_revenue,
    o.customer_id,
    'online'                     as payment_method
  from {{ ref('stg_shop__orders') }} o
  join {{ ref('stg_shop__order_items') }} i on i.order_id = o.order_id
  left join {{ ref('stg_pos__products') }} p on p.sku = i.sku
  -- an order becomes a sale once it is paid; refunds stay, flagged
  where o.paid_at is not null
    and o.status in ('paid', 'shipped', 'delivered', 'refunded')
    and 'web-' || o.order_id in (select sale_key from changed)
)

select *, now() as _built_at from store_lines
union all
select *, now() as _built_at from online_lines
