"""Connections and schema scripts for the three databases."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pymssql
import pymysql

from .config import Settings

ROOT = Path(__file__).resolve().parents[2]


def mssql(s: Settings, database: str | None = None, autocommit: bool = False) -> pymssql.Connection:
    conn = pymssql.connect(
        server=s.mssql_host,
        port=s.mssql_port,
        user=s.mssql_user,
        password=s.mssql_password,
        database=database if database is not None else s.mssql_database,
        login_timeout=10,
        timeout=120,
        autocommit=autocommit,
    )
    return conn


def mysql(s: Settings, database: str | None = None, user: str | None = None, password: str | None = None):
    return pymysql.connect(
        host=s.mysql_host,
        port=s.mysql_port,
        user=user or s.mysql_user,
        password=password or s.mysql_password,
        database=database if database is not None else s.mysql_database,
        autocommit=False,
        connect_timeout=10,
        init_command="SET time_zone = '+00:00'",
    )


@contextmanager
def warehouse(s: Settings) -> Iterator[psycopg.Connection]:
    # Autocommit, so every `with conn.transaction()` is a real transaction, not a savepoint.
    with psycopg.connect(s.warehouse_url, connect_timeout=10, autocommit=True) as conn:
        yield conn


def run_mssql_script(s: Settings, path: Path) -> None:
    """Runs a T-SQL file whose batches are separated by lines containing only GO."""
    text = path.read_text().replace("$(POS_DB)", s.mssql_database)
    batches = [b.strip() for b in re.split(r"^\s*GO\s*$", text, flags=re.M | re.I)]
    conn = mssql(s, database="master", autocommit=True)
    try:
        cur = conn.cursor()
        for batch in batches:
            if batch and not all(line.strip().startswith("--") for line in batch.splitlines() if line.strip()):
                cur.execute(batch)
    finally:
        conn.close()


def run_mysql_script(s: Settings, path: Path) -> None:
    """Runs a SQL file whose statements end with a semicolon at the end of a line."""
    raw = path.read_text().replace("$(SHOP_DB)", s.mysql_database)
    text = "\n".join(line for line in raw.splitlines() if not line.strip().startswith("--"))
    conn = mysql(s, database="")
    try:
        with conn.cursor() as cur:
            for stmt in re.split(r";\s*$", text, flags=re.M):
                if stmt.strip():
                    cur.execute(stmt)
        conn.commit()
    finally:
        conn.close()


def migrate_warehouse(s: Settings) -> list[str]:
    """Applies warehouse/migrations/*.sql in name order, once each."""
    applied = []
    with warehouse(s) as conn:
        conn.execute("select pg_advisory_lock(727003)")
        conn.execute(
            "create table if not exists public.schema_migrations "
            "(name text primary key, applied_at timestamptz not null default now())"
        )
        conn.commit()
        done = {r[0] for r in conn.execute("select name from public.schema_migrations")}
        for f in sorted((ROOT / "warehouse" / "migrations").glob("*.sql")):
            if f.name in done:
                continue
            with conn.transaction():
                conn.execute(f.read_text())
                conn.execute("insert into public.schema_migrations (name) values (%s)", (f.name,))
            applied.append(f.name)
        conn.execute("select pg_advisory_unlock(727003)")
        conn.commit()
    return applied


def init_sources(s: Settings) -> None:
    """Creates the source databases and the CDC account. Safe to run again."""
    for f in sorted((ROOT / "sources" / "mssql").glob("*.sql")):
        run_mssql_script(s, f)
    for f in sorted((ROOT / "sources" / "mysql").glob("*.sql")):
        run_mysql_script(s, f)
    conn = mysql(s, database="")
    try:
        with conn.cursor() as cur:
            cur.execute("CREATE USER IF NOT EXISTS %s@'%%' IDENTIFIED BY %s", (s.mysql_cdc_user, s.mysql_cdc_password))
            cur.execute(
                f"GRANT SELECT, RELOAD, REPLICATION SLAVE, REPLICATION CLIENT ON *.* TO '{s.mysql_cdc_user}'@'%'"
            )
        conn.commit()
    finally:
        conn.close()
