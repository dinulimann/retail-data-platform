{#
  Type 2 history of product prices, rebuilt from raw.changes. The POS keeps
  no timestamp on products, so a price is "valid from" the moment the
  warehouse landed it: accurate to the sync interval, and labelled as such.
#}
with versions as (
  select
    (pk ->> 'product_id')::int as product_id,
    (row ->> 'price')::bigint  as price,
    loaded_at,
    seq
  from {{ source('raw', 'changes') }}
  where source = 'pos' and table_name = 'products' and op <> 'd'
),
changes_only as (
  select *, lag(price) over (partition by product_id order by seq) as previous_price
  from versions
)
select
  product_id,
  price,
  loaded_at                                                           as valid_from,
  lead(loaded_at) over (partition by product_id order by seq)         as valid_to,
  lead(loaded_at) over (partition by product_id order by seq) is null as is_current
from changes_only
where previous_price is distinct from price
