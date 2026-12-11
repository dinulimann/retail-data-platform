{#
  Type 2 history of where customers live and which e-mail they use, from
  every version the binlog delivered. Versions that changed neither are
  dropped; validity comes from the shop's own updated_at.
#}
with versions as (
  select
    (pk ->> 'id')::bigint                                as customer_id,
    lower(row ->> 'email')                               as email,
    row ->> 'full_name'                                  as full_name,
    row ->> 'city'                                       as city,
    (row ->> 'updated_at')::timestamp at time zone 'UTC' as changed_at,
    seq
  from {{ source('raw', 'changes') }}
  where source = 'shop' and table_name = 'customers' and op <> 'd'
),
marked as (
  select *,
         lag(email) over w as prev_email,
         lag(city) over w  as prev_city,
         row_number() over w as version_no
  from versions
  window w as (partition by customer_id order by seq)
),
kept as (
  select * from marked
  where version_no = 1 or email is distinct from prev_email or city is distinct from prev_city
)
select
  customer_id,
  email,
  full_name,
  city,
  changed_at                                                          as valid_from,
  lead(changed_at) over (partition by customer_id order by seq)         as valid_to,
  lead(changed_at) over (partition by customer_id order by seq) is null as is_current
from kept
