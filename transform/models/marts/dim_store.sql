select store_code, store_name, city, time_zone, opened_on, 'store' as channel
from {{ ref('stg_pos__stores') }}
union all
select 'ONLINE', 'Lumbung Online', null, 'Asia/Jakarta', null, 'online'
