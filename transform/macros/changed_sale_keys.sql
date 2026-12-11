{#
  Sale keys touched since `since`: receipts and their lines from the POS,
  orders and their items from the shop, including rows that were deleted
  (tombstones carry a fresh updated_at too). A key touched in any way is
  rebuilt from scratch, which handles corrected receipts (lines deleted and
  re-inserted), voids, refunds and deleted orders alike.
#}
{% macro changed_sale_keys(since) -%}
  select distinct
         case when c.source = 'pos' then 'pos-' || (c.pk ->> 'sale_id')
              else 'web-' || coalesce(c.pk ->> 'order_id', c.pk ->> 'id') end as sale_key
    from {{ source('raw', 'current') }} c
   where c.updated_at > {{ since }}
     and ((c.source = 'pos' and c.table_name in ('sales', 'sale_lines'))
       or (c.source = 'shop' and c.table_name in ('orders', 'order_items')))
{%- endmacro %}

{#
  Lower bound for an incremental run: the last build, minus a margin for loads
  that started before it but committed after it read raw.current (their rows
  carry the load's start time). Tests set the margin to zero so an incremental
  run really is incremental.
#}
{% macro rebuild_since() -%}
  {%- if is_incremental() -%}
    (select coalesce(max(_built_at), '-infinity'::timestamptz) - interval '{{ var("rebuild_margin", "10 minutes") }}' from {{ this }})
  {%- else -%}
    '-infinity'::timestamptz
  {%- endif -%}
{%- endmacro %}
