-- The shop stores UTC. Online sales count on the day they were paid, Jakarta time.
select
  (r ->> 'id')::bigint                                as order_id,
  r ->> 'order_no'                                    as order_no,
  (r ->> 'customer_id')::bigint                       as customer_id,
  r ->> 'status'                                      as status,
  (r ->> 'shipping_fee')::bigint                      as shipping_fee,
  (r ->> 'total')::bigint                             as order_total,
  (r ->> 'created_at')::timestamp at time zone 'UTC'  as created_at,
  (r ->> 'paid_at')::timestamp at time zone 'UTC'     as paid_at,
  ((r ->> 'paid_at')::timestamp at time zone 'UTC' at time zone 'Asia/Jakarta')::date as business_date,
  _landed_at
from ({{ raw_rows('shop', 'orders') }}) x
