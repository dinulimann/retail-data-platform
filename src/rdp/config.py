"""Settings from the environment, with defaults that match compose.yaml."""

import os
from dataclasses import dataclass


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "")
    return int(raw) if raw else default


@dataclass(frozen=True)
class Settings:
    mssql_host: str
    mssql_port: int
    mssql_user: str
    mssql_password: str
    mssql_database: str
    mysql_host: str
    mysql_port: int
    mysql_user: str
    mysql_password: str
    mysql_database: str
    # account the CDC reader uses; needs REPLICATION SLAVE/CLIENT, SELECT and RELOAD
    mysql_cdc_user: str
    mysql_cdc_password: str
    mysql_server_id: int
    warehouse_url: str
    batch_size: int


def load() -> Settings:
    e = os.environ.get
    return Settings(
        mssql_host=e("MSSQL_HOST", "127.0.0.1"),
        mssql_port=_int("MSSQL_PORT", 5595),
        mssql_user=e("MSSQL_USER", "sa"),
        mssql_password=e("MSSQL_PASSWORD", "Retail_Dev_2026!"),
        mssql_database=e("MSSQL_DATABASE", "pos"),
        mysql_host=e("MYSQL_HOST", "127.0.0.1"),
        mysql_port=_int("MYSQL_PORT", 3396),
        mysql_user=e("MYSQL_USER", "root"),
        mysql_password=e("MYSQL_PASSWORD", "Retail_Dev_2026!"),
        mysql_database=e("MYSQL_DATABASE", "shop"),
        mysql_cdc_user=e("MYSQL_CDC_USER", "cdc"),
        mysql_cdc_password=e("MYSQL_CDC_PASSWORD", "Cdc_Dev_2026!"),
        mysql_server_id=_int("MYSQL_SERVER_ID", 7301),
        warehouse_url=e("WAREHOUSE_URL", "postgresql://dw:dw@127.0.0.1:5596/dw"),
        batch_size=_int("BATCH_SIZE", 5000),
    )
