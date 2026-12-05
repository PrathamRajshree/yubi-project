from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import new_conn
from portfoguard.db.conn import ensure_schema
from portfoguard.execution.engine import Conn


@pytest.fixture(scope="session", autouse=True)
def _schema() -> None:
    # No skip if the database is missing: a skipped DB test would hide a broken environment.
    ensure_schema()


@pytest.fixture
def conn() -> Iterator[Conn]:
    c = new_conn()
    try:
        yield c
    finally:
        c.close()
