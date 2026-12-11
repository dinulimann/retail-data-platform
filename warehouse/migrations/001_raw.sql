-- Landing zone of the warehouse (PostgreSQL).
--
--   raw.changes   every change read from a source, append-only, in source order
--   raw.current   the latest version of every source row, deletes kept as tombstones
--   ops.*         checkpoints and the run ledger
--
-- A batch of changes, its effect on raw.current and the new checkpoint are
-- written in one transaction. A crash anywhere replays the batch from the old
-- checkpoint, and the unique key on raw.changes plus the sequence comparison in
-- raw.current make the replay a no-op: each change lands exactly once.

create schema if not exists raw;
create schema if not exists ops;

create table raw.changes (
  id         bigint generated always as identity primary key,
  source     text not null check (source in ('pos', 'shop')),
  table_name text not null,
  pk         jsonb not null,
  op         char(1) not null check (op in ('r', 'c', 'u', 'd')), -- r = initial snapshot read
  row        jsonb,                                                 -- null for deletes
  -- position in the source's own order: the rowversion for SQL Server, the
  -- binlog coordinates (file, offset, row) for MySQL
  seq        numeric(38, 0) not null,
  source_ts  timestamptz,
  run_id     bigint,
  loaded_at  timestamptz not null default now(),
  constraint changes_once unique (source, table_name, pk, seq),
  constraint delete_has_no_row check ((op = 'd') = (row is null))
);
create index changes_by_table on raw.changes (source, table_name, id);
create index changes_loaded on raw.changes (loaded_at);

create table raw.current (
  source     text not null,
  table_name text not null,
  pk         jsonb not null,
  row        jsonb,
  seq        numeric(38, 0) not null,
  deleted    boolean not null default false,
  updated_at timestamptz not null default now(),
  primary key (source, table_name, pk),
  constraint tombstone_has_no_row check (deleted = (row is null))
);
create index current_live on raw.current (source, table_name) where not deleted;

create table ops.checkpoints (
  source     text not null,
  stream     text not null,
  position   jsonb not null,
  updated_at timestamptz not null default now(),
  primary key (source, stream)
);

create table ops.runs (
  id           bigint generated always as identity primary key,
  source       text not null,
  stream       text not null,
  started_at   timestamptz not null default now(),
  finished_at  timestamptz,
  status       text not null default 'running' check (status in ('running', 'ok', 'failed')),
  rows_read    bigint not null default 0,
  rows_applied bigint not null default 0,
  error        text
);
create index runs_recent on ops.runs (source, stream, id desc);
