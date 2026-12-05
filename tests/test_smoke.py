"""M0 smoke tests: the package imports, the CLI works, and a real PostgreSQL is reachable."""

from __future__ import annotations

import importlib
import os

import pytest

import portfoguard
from portfoguard import cli

SUBPACKAGES = (
    "domain",
    "quant",
    "market",
    "agents",
    "compliance",
    "execution",
    "orchestrator",
    "verify",
    "db",
    "api",
)


@pytest.mark.parametrize("name", SUBPACKAGES)
def test_subpackage_imports(name: str) -> None:
    module = importlib.import_module(f"portfoguard.{name}")
    assert module.__name__ == f"portfoguard.{name}"


def test_cli_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"portfoguard {portfoguard.__version__}"


def test_cli_requires_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(SystemExit, match="DATABASE_URL is not set"):
        cli.main(["run"])


def test_real_postgres_reachable() -> None:
    # Deliberately not skipped when DATABASE_URL is missing: tests run inside compose,
    # and a skipped DB test would hide a broken environment.
    url = os.environ["DATABASE_URL"]
    major = int(cli.server_version(url).split(".")[0])
    assert major == 17
