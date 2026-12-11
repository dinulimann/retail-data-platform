select
  (r ->> 'id')::bigint                              as customer_id,
  lower(r ->> 'email')                              as email,
  r ->> 'full_name'                                 as full_name,
  r ->> 'city'                                      as city,
  (r ->> 'created_at')::timestamp at time zone 'UTC' as created_at,
  (r ->> 'updated_at')::timestamp at time zone 'UTC' as updated_at
from ({{ raw_rows('shop', 'customers') }}) x
