-- Grafana reads the marts and the ops tables, nothing else, and cannot write.
-- dbt rebuilds mart tables on every run, so the grant is a default privilege
-- on tables dw creates, not a one-off grant on today's tables.
do $$ begin
  if not exists (select from pg_roles where rolname = 'grafana') then
    create role grafana login password 'grafana';
  end if;
end $$;
create schema if not exists marts;
grant usage on schema marts, ops to grafana;
grant select on all tables in schema marts, ops to grafana;
alter default privileges for role dw in schema marts grant select on tables to grafana;
alter default privileges for role dw in schema ops grant select on tables to grafana;
