-- A store receipt's lines add up to the total printed on it.
select f.sale_key, s.receipt_total, sum(f.net_amount) as lines_total
from {{ ref('fct_sales_lines') }} f
join {{ ref('stg_pos__sales') }} s on 'pos-' || s.sale_id = f.sale_key
group by f.sale_key, s.receipt_total
having sum(f.net_amount) <> s.receipt_total
