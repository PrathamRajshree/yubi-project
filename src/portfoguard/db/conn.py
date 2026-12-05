"""Connections and schema setup."""

from __future__ import annotations

import hashlib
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
    """Install schema.sql once per version of its text.

    Re-running it on every run re-created triggers, whose table locks deadlocked against runs
    already holding row locks (see AI_LOG.md). The script's hash is recorded in schema_meta;
    when it matches, nothing is executed and no table lock is taken.
    """
    sql = resources.files("portfoguard.db").joinpath("schema.sql").read_text()
    digest = hashlib.sha256(sql.encode()).hexdigest()
    with connect(url) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (SCHEMA_LOCK,))
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_meta (digest text PRIMARY KEY,"
                " installed_at timestamptz NOT NULL DEFAULT now())"
            )
            if conn.execute("SELECT 1 FROM schema_meta WHERE digest=%s", (digest,)).fetchone():
                return
            conn.execute(sql.encode())  # bytes: a trusted, multi-statement script
            conn.execute("INSERT INTO schema_meta (digest) VALUES (%s)", (digest,))
            conn.commit()
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (SCHEMA_LOCK,))
            conn.commit()
