select
  (r ->> 'store_id')::int  as store_id,
  r ->> 'code'             as store_code,
  r ->> 'name'             as store_name,
  r ->> 'city'             as city,
  r ->> 'tz'               as time_zone,
  (r ->> 'opened_on')::date as opened_on
from ({{ raw_rows('pos', 'stores') }}) x
