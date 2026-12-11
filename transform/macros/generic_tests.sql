{# Small generic tests, kept here rather than pulling a package for two macros. #}

{% test unique_combination(model, columns) %}
select {{ columns | join(', ') }}, count(*) as n
from {{ model }}
group by {{ columns | join(', ') }}
having count(*) > 1
{% endtest %}

{# Every key of a type 2 table has exactly one current version. #}
{% test one_current_version(model, key) %}
select {{ key }}, count(*) filter (where is_current) as current_versions
from {{ model }}
group by {{ key }}
having count(*) filter (where is_current) <> 1
{% endtest %}
