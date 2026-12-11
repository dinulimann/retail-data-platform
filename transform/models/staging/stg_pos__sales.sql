-- Tills record local time with no offset. The store's zone turns it into an
-- instant; the local calendar date is kept as the store's business date.
select
  (s.r ->> 'sale_id')::bigint                                as sale_id,
  (s.r ->> 'store_id')::int                                  as store_id,
  s.r ->> 'receipt_no'                                       as receipt_no,
  s.r ->> 'cashier'                                          as cashier,
  (s.r ->> 'sold_at')::timestamp                             as sold_at_local,
  (s.r ->> 'sold_at')::timestamp at time zone st.time_zone   as sold_at,
  (s.r ->> 'sold_at')::date                                  as business_date,
  s.r ->> 'status'                                           as status,
  s.r ->> 'payment'                                          as payment_method,
  (s.r ->> 'total')::bigint                                  as receipt_total,
  s._landed_at
from ({{ raw_rows('pos', 'sales') }}) s
join {{ ref('stg_pos__stores') }} st on st.store_id = (s.r ->> 'store_id')::int
