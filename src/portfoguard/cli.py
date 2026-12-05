"""Command-line entry point.

M0 scope: `portfoguard run` only proves the container can reach PostgreSQL.
The simulation replaces this body in M4.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

import psycopg

from portfoguard import __version__


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        # Fail loudly: a silent default could point tests at the wrong database.
        raise SystemExit("DATABASE_URL is not set")
    return url


def server_version(url: str) -> str:
    with psycopg.connect(url, connect_timeout=10) as conn:
        row = conn.execute("SHOW server_version").fetchone()
    if row is None:
        raise RuntimeError("SHOW server_version returned no row")
    return str(row[0])


def cmd_run(_: argparse.Namespace) -> int:
    version = server_version(database_url())
    print(f"PortfoGuard {__version__}: database reachable (PostgreSQL {version})")
    print("M0 skeleton only: simulation not implemented yet.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="portfoguard")
    parser.add_argument("--version", action="version", version=f"portfoguard {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run the end-to-end simulation")
    run.set_defaults(func=cmd_run)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result: int = args.func(args)
    return result


if __name__ == "__main__":
    sys.exit(main())
