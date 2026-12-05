"""Connections and schema setup."""

from __future__ import annotations

import os
from importlib import resources

import psycopg

SCHEMA_LOCK = 7_420_001  # advisory lock id: parallel test workers apply the schema one at a time


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        # Fail loudly: a silent default could point at the wrong database.
        raise SystemExit("DATABASE_URL is not set")
    return url


def connect(url: str | None = None) -> psycopg.Connection[tuple[object, ...]]:
    # Autocommit: every `with conn.transaction()` is then a real BEGIN/COMMIT, never a
    # savepoint inside an implicit transaction that would hold the row lock too long.
    return psycopg.connect(url or database_url(), connect_timeout=10, autocommit=True)


def ensure_schema(url: str | None = None) -> None:
    sql = resources.files("portfoguard.db").joinpath("schema.sql").read_text()
    with connect(url) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (SCHEMA_LOCK,))
        try:
            conn.execute(sql.encode())  # bytes: a trusted, multi-statement script
            conn.commit()
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (SCHEMA_LOCK,))
            conn.commit()
