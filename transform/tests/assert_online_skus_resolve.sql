-- Every SKU typed into the shop resolves to a product once normalised.
select sale_key, line_no, sku
from {{ ref('fct_sales_lines') }}
where channel = 'online' and product_id is null
