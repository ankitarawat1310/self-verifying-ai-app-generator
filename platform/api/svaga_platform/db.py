"""Postgres access with a small connection pool."""

from __future__ import annotations

from importlib.resources import files

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


class Database:
    def __init__(self, url: str):
        self.pool = ConnectionPool(url, min_size=1, max_size=8, kwargs={"row_factory": dict_row}, open=True)

    def migrate(self) -> None:
        sql = files("svaga_platform").joinpath("schema.sql").read_text()
        with self.pool.connection() as conn:
            conn.execute(sql)

    def ping(self) -> bool:
        with self.pool.connection() as conn:
            return conn.execute("SELECT 1 AS ok").fetchone()["ok"] == 1

    def close(self) -> None:
        self.pool.close()
