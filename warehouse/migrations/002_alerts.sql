-- Alerts as Alertmanager delivered them: the incident timeline lives next to the data it is about.
create table ops.alerts (
  fingerprint text        not null,
  starts_at   timestamptz not null,
  alertname   text        not null,
  severity    text,
  status      text        not null check (status in ('firing', 'resolved')),
  ends_at     timestamptz,
  labels      jsonb       not null,
  annotations jsonb       not null,
  first_seen  timestamptz not null default now(),
  last_seen   timestamptz not null default now(),
  primary key (fingerprint, starts_at)
);
create index alerts_by_name on ops.alerts (alertname, starts_at desc);
