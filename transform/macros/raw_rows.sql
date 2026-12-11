{# Live rows of one source table from raw.current, with the JSON row as `r`. #}
{% macro raw_rows(source_name, table) -%}
  select c.row as r, c.updated_at as _landed_at
    from {{ source('raw', 'current') }} c
   where c.source = '{{ source_name }}' and c.table_name = '{{ table }}' and not c.deleted
{%- endmacro %}

{# Shop SKUs are typed by hand: "lmb0012", " LMB 0012", "LMB-0012 " all mean LMB-0012. #}
{% macro normalise_sku(expr) -%}
  case
    when regexp_replace(upper({{ expr }}), '[^A-Z0-9]', '', 'g') ~ '^[A-Z]+[0-9]+$'
    then regexp_replace(regexp_replace(upper({{ expr }}), '[^A-Z0-9]', '', 'g'), '^([A-Z]+)([0-9]+)$', '\1-\2')
    else upper(trim({{ expr }}))
  end
{%- endmacro %}
