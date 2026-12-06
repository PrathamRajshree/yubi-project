"""Command-line entry point: run, gen-clients, serve, bench."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import psycopg

from portfoguard import __version__
from portfoguard.db.conn import database_url

DATA = Path(__file__).resolve().parents[2] / "data"
if not DATA.exists():  # installed (non-editable) layout inside the image
    DATA = Path("/app/data")


def server_version(url: str) -> str:
    with psycopg.connect(url, connect_timeout=10) as conn:
        row = conn.execute("SHOW server_version").fetchone()
    if row is None:
        raise RuntimeError("SHOW server_version returned no row")
    return str(row[0])


def _run_config(args: argparse.Namespace) -> object:
    from portfoguard.market.loader import PriceQuality
    from portfoguard.orchestrator.loop import RunConfig

    return RunConfig(
        instruments=Path(args.instruments),
        clients=Path(args.clients),
        seed=args.seed,
        periods=args.periods,
        prices=Path(args.prices) if args.prices else None,
        allocator=args.allocator,
        scenarios=tuple(args.scenario),
        workers=args.workers,
        label=args.label,
        price_quality=PriceQuality(args.stale_days, args.max_jump),
    )


def cmd_run(args: argparse.Namespace) -> int:
    from portfoguard.market.loader import InputError
    from portfoguard.orchestrator.loop import run_simulation
    from portfoguard.orchestrator.report import render

    url = database_url()
    t0 = time.perf_counter()
    try:
        report = run_simulation(_run_config(args), url)  # type: ignore[arg-type]
    except InputError as e:
        print(f"input error: {e}", file=sys.stderr)
        return 2
    print(render(report))
    print(f"simulation wall time: {time.perf_counter() - t0:.1f}s")
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=2, sort_keys=True))
    # Invariant failures fail the command; passive drift is reported, not fatal.
    return 0 if report["compliance"]["verifier_clean"] else 1


def cmd_diagnose_cash(args: argparse.Namespace) -> int:
    import uuid

    from portfoguard.db.conn import connect
    from portfoguard.market.loader import generate_market, load_clients, load_universe
    from portfoguard.orchestrator.diagnose import diagnose, render
    from portfoguard.orchestrator.loop import run_simulation

    cfg = _run_config(args)
    report = run_simulation(cfg, database_url())  # type: ignore[arg-type]
    uni = load_universe(Path(args.instruments))
    clients = load_clients(Path(args.clients), uni)
    data = generate_market(uni, args.seed, args.periods)
    with connect() as conn:
        d = diagnose(
            conn, uuid.UUID(report["run_id"]), data, clients, uni.instruments, args.periods
        )
    print(f"reported median invested ratio: {report['portfolio_median']['invested_ratio']}")
    print(render(d))
    return 0


def cmd_gen_clients(args: argparse.Namespace) -> int:
    from portfoguard.market.clients_gen import generate_clients

    book = generate_clients(Path(args.profiles), args.n, args.seed)
    Path(args.out).write_text(json.dumps(book, indent=1) + "\n")
    print(f"wrote {args.n} clients to {args.out}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from portfoguard.api.app import create_app

    uvicorn.run(create_app(database_url()), host=args.host, port=args.port, log_level="warning")
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    from portfoguard.bench import run_bench

    return run_bench(
        Path(args.out), args.reps, args.seeds, Path(args.instruments), Path(args.clients)
    )


def _add_run_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--instruments", default=str(DATA / "instruments.json"))
    p.add_argument("--clients", default=str(DATA / "clients.json"))
    p.add_argument("--prices", default=None, help="CSV day,instrument_id,close (else generated)")
    p.add_argument(
        "--stale-days",
        type=int,
        default=5,
        help="CSV only: identical consecutive closes after this many are untradable",
    )
    p.add_argument(
        "--max-jump",
        type=float,
        default=0.9,
        help="CSV only: |ln(close/last accepted close)| above this is untradable",
    )
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--periods", type=int, default=24)


def cmd_export_prices(args: argparse.Namespace) -> int:
    """Synthetic prices in the --prices format (day,instrument_id,close), so a user can start
    from a valid file and edit it. repr() keeps the floats exact on the way back in."""
    import math

    from portfoguard.market.loader import generate_market, load_universe

    data = generate_market(load_universe(Path(args.instruments)), args.seed, args.periods)
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        f.write("day,instrument_id,close\n")
        for t in range(data.n_days):
            for j, iid in enumerate(data.ids):
                v = float(data.prices[t, j])
                f.write(f"{t},{iid},{'' if math.isnan(v) else repr(v)}\n")
    print(f"wrote {args.out}: {data.n_days} days x {len(data.ids)} instruments", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="portfoguard")
    parser.add_argument("--version", action="version", version=f"portfoguard {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run the end-to-end simulation")
    _add_run_args(run)
    run.add_argument("--allocator", choices=("optimizer", "rogue"), default="optimizer")
    run.add_argument("--scenario", action="append", default=[])
    run.add_argument("--workers", type=int, default=1)
    run.add_argument("--label", default="run")
    run.add_argument("--json", default=None, help="also write the report as JSON")
    run.set_defaults(func=cmd_run)

    diag = sub.add_parser("diagnose-cash", help="run once and break idle cash down by cause")
    _add_run_args(diag)
    diag.set_defaults(
        func=cmd_diagnose_cash, allocator="optimizer", scenario=[], workers=1, label="diagnose"
    )

    gen = sub.add_parser("gen-clients", help="generate a client book from profiles.json")
    gen.add_argument("--profiles", default=str(DATA / "profiles.json"))
    gen.add_argument("--n", type=int, default=50)
    gen.add_argument("--seed", type=int, default=2026)
    gen.add_argument("--out", default=str(DATA / "clients.json"))
    gen.set_defaults(func=cmd_gen_clients)

    exp = sub.add_parser(
        "export-prices", help="write the seeded synthetic prices as a CSV for --prices"
    )
    exp.add_argument("--instruments", default=str(DATA / "instruments.json"))
    exp.add_argument("--seed", type=int, default=42)
    exp.add_argument("--periods", type=int, default=24)
    exp.add_argument("--out", required=True)
    exp.set_defaults(func=cmd_export_prices)

    serve = sub.add_parser("serve", help="serve API and dashboard")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8000)
    serve.set_defaults(func=cmd_serve)

    bench = sub.add_parser("bench", help="benchmarks -> bench/results.json, bench/RESULTS.md")
    bench.add_argument("--out", default="bench")
    bench.add_argument("--reps", type=int, default=10)
    bench.add_argument("--seeds", type=int, default=30)
    bench.add_argument("--instruments", default=str(DATA / "instruments.json"))
    bench.add_argument("--clients", default=str(DATA / "clients.json"))
    bench.set_defaults(func=cmd_bench)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result: int = args.func(args)
    return result


if __name__ == "__main__":
    sys.exit(main())
