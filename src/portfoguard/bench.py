"""`portfoguard bench`: measured numbers only. Writes bench/results.json and bench/RESULTS.md.

Nothing in SUBMISSION.md may quote a number that this file did not produce.
"""

from __future__ import annotations

import json
import os
import platform
import resource
import statistics
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from portfoguard.db.conn import connect, database_url, ensure_schema
from portfoguard.domain.canonical import canonical
from portfoguard.domain.types import Instrument, Limits, Mandate, OrderLine, Side, Snapshot
from portfoguard.execution.engine import deposit, submit_basket
from portfoguard.orchestrator.loop import DEFAULT_COSTS, RunConfig, run_simulation
from portfoguard.quant.stats import percentile


def _env() -> dict[str, Any]:
    def read(path: str) -> str:
        try:
            return Path(path).read_text().strip()
        except OSError:
            return "n/a"

    cpu = next(
        (
            ln.split(":", 1)[1].strip()
            for ln in read("/proc/cpuinfo").splitlines()
            if ln.startswith("model name")
        ),
        platform.processor() or "n/a",
    )
    mem = next(
        (
            ln.split(":", 1)[1].strip()
            for ln in read("/proc/meminfo").splitlines()
            if ln.startswith("MemTotal")
        ),
        "n/a",
    )
    with connect() as conn:
        pg = conn.execute("SHOW server_version").fetchone()
    return {
        "cpu_model": cpu,
        "logical_cpus": os.cpu_count(),
        "mem_total": mem,
        "os": platform.platform(),
        "python": platform.python_version(),
        "postgres": pg[0] if pg else "n/a",
        "git_sha": os.environ.get("GIT_SHA", "unknown"),
        "cgroup_cpu_max": read("/sys/fs/cgroup/cpu.max"),
        "cgroup_memory_max": read("/sys/fs/cgroup/memory.max"),
        "blas_threads": os.environ.get("OPENBLAS_NUM_THREADS", "unset"),
        "postgres_storage": "tmpfs (compose)",
    }


def _dist(xs: list[float]) -> dict[str, float]:
    return {
        "n": len(xs),
        "median": round(percentile(xs, 50), 4),
        "p95": round(percentile(xs, 95), 4),
        "p99": round(percentile(xs, 99), 4),
        "min": round(min(xs), 4),
        "max": round(max(xs), 4),
        "stdev": round(statistics.stdev(xs), 4) if len(xs) > 1 else 0.0,
    }


def _timed(cfg: RunConfig) -> tuple[float, dict[str, Any]]:
    t = time.perf_counter()
    rep = run_simulation(cfg)
    return time.perf_counter() - t, rep


def _throughput(writers: int, same_portfolio: bool, per_writer: int) -> dict[str, Any]:
    """Small buy baskets through the full engine (lock + kernel + ledger + audit)."""
    ins = {"BND": Instrument("BND", "Bench bond", "bond", "sovereign", "Gov", 1, 0)}
    snap = Snapshot(
        0, 252, {"BND": Decimal("10.0000")}, frozenset({"BND"}), ("BND",), ((Decimal("0.0001"),),)
    )
    mandate = Mandate(
        "B",
        1,
        0,
        3,
        60,
        frozenset({"bond"}),
        frozenset(),
        Limits(Decimal(1), Decimal(1), {"bond": Decimal(1)}, Decimal(1), Decimal(1)),
        {"bond": Decimal(1)},
    )
    rid = uuid.uuid4()  # benchmark scaffolding only, outside the simulation path
    n_ports = 1 if same_portfolio else writers
    with connect() as conn, conn.transaction():
        conn.execute(
            "INSERT INTO run (id, label, seed, config, periods, status, current_period)"
            # 'created': scaffolding with no owner process, so the orphan reaper ignores it.
            " VALUES (%s,'bench',0,%s,1,'created',0)",
            (rid, canonical({})),
        )
        for k in range(n_ports):
            conn.execute("INSERT INTO client VALUES (%s,%s,'b',%s)", (rid, f"B{k}", 10**9))
            deposit(conn, rid, f"B{k}", Decimal(10**9))
    lat: list[float] = []
    lock = threading.Lock()
    barrier = threading.Barrier(writers)

    def work(k: int) -> None:
        local = []
        with connect() as conn:
            barrier.wait()
            for j in range(per_writer):
                t = time.perf_counter()
                submit_basket(
                    conn,
                    run_id=rid,
                    client_id="B0" if same_portfolio else f"B{k}",
                    period=0,
                    purpose=f"w{k}-{j}",
                    lines=[OrderLine("BND", Side.BUY, 10)],
                    snapshot=snap,
                    mandate=mandate,
                    instruments=ins,
                    costs=DEFAULT_COSTS,
                )
                local.append((time.perf_counter() - t) * 1000)
        with lock:
            lat.extend(local)

    t0 = time.perf_counter()
    with ThreadPoolExecutor(writers) as ex:
        list(ex.map(work, range(writers)))
    wall = time.perf_counter() - t0
    return {
        "writers": writers,
        "same_portfolio": same_portfolio,
        "baskets": writers * per_writer,
        "baskets_per_s": round(writers * per_writer / wall, 1),
        "latency_ms": _dist(lat),
    }


STAGES = {
    # function name -> stage label, for the cProfile split of the 500-client run
    "build_snapshot": "market agent: decision-day snapshots",
    "build_day_snapshot": "market agent: day snapshots (monitor)",
    "_valuations": "valuation + baselines",
    "target_weights": "allocation agent: optimiser",
    "review_basket": "risk agent: basket review",
    "submit_basket": "execution + compliance kernel (one transaction)",
    "evaluate": "  of which compliance kernel",
    "_monitor_client": "daily monitor (incl. its cures)",
    "excess": "exact limit check (Decimal), all callers",
    "clear_days": "float pre-screen (monitor)",
    "load_state": "portfolio state reads",
    "_save_messages": "agent message log writes",
    "verify_run": "independent verifier",
}


def _stage_profile(cfg: RunConfig) -> dict[str, Any]:
    import cProfile
    import pstats

    pr = cProfile.Profile()
    pr.enable()
    run_simulation(cfg)
    pr.disable()
    st = pstats.Stats(pr)
    out: dict[str, Any] = {}
    for (f, _, fn), (_, calls, _, cum, _) in st.stats.items():  # type: ignore[attr-defined]
        if fn in STAGES and "portfoguard" in f:
            out[STAGES[fn]] = {"cum_s": round(cum, 2), "calls": calls}
    return {
        "profiled_total_s": round(st.total_tt, 2),  # type: ignore[attr-defined]
        "stages": dict(sorted(out.items(), key=lambda kv: -kv[1]["cum_s"])),
    }


def run_bench(out: Path, reps: int, seeds: int, instruments: Path, clients: Path) -> int:
    ensure_schema(database_url())
    out.mkdir(parents=True, exist_ok=True)
    base = RunConfig(instruments=instruments, clients=clients, seed=42, label="bench")
    res: dict[str, Any] = {
        "environment": _env(),
        "assumptions": {
            "data": "synthetic factor model (data/instruments.json), seeded; 12-month warm-up",
            "clients": f"{clients.name} (50 generated mandates)",
            "periods": 24,
            "costs_bps": "commission 3 + half-spread 5, no fixed fee",
            "rf_annual": 0.06,
            "benchmark": "period-0 strategic weights, monthly rebalanced, frictionless",
            "buy_and_hold": "period-0 strategic weights bought once, never traded, frictionless",
        },
    }
    log: Callable[[str], None] = lambda s: print(s, flush=True)  # noqa: E731

    log("warm-up run (discarded)")
    _timed(base)
    times = []
    for k in range(reps):
        dt, rep = _timed(base)
        times.append(dt)
        log(f"50x24 rep {k + 1}/{reps}: {dt:.2f}s")
    res["sim_50x24_wall_s"] = _dist(times)
    res["sim_50x24_stage_split_s"] = rep["timings"]
    res["sim_50x24_report"] = {
        k: rep[k] for k in ("compliance", "activity", "portfolio_median", "run_hash")
    }

    dt_crash, crash = _timed(replace(base, scenarios=("equity_crash",)))
    res["stress_equity_crash"] = {
        "wall_s": round(dt_crash, 3),
        "overhead_vs_median": round(dt_crash / percentile(times, 50), 3),
        "compliance": crash["compliance"],
    }
    log(f"crash scenario: {dt_crash:.2f}s")

    dt_rogue, rogue = _timed(replace(base, allocator="rogue"))
    res["rogue_allocator"] = {
        "wall_s": round(dt_rogue, 3),
        "compliance": rogue["compliance"],
        "activity": rogue["activity"],
    }
    log(f"rogue run: {dt_rogue:.2f}s")

    from portfoguard.market.clients_gen import generate_clients

    with tempfile.TemporaryDirectory() as tmp:
        big = Path(tmp) / "clients500.json"
        big.write_text(json.dumps(generate_clients(clients.parent / "profiles.json", 500, 2026)))
        big_cfg = replace(base, clients=big)
        dt500, rep500 = _timed(big_cfg)
        log(f"500x24: {dt500:.2f}s")
        # Before/after for the one optimisation (the monitor's float pre-screen).
        dt_exact, rep_exact = _timed(replace(big_cfg, fast_screen=False))
        log(f"500x24 without screen: {dt_exact:.2f}s")
        prof = _stage_profile(replace(big_cfg, fast_screen=False))
        prof_fast = _stage_profile(big_cfg)
        log("profiles done")
    res["sim_500x24"] = {
        "wall_s": round(dt500, 3),
        "stage_split_s": rep500["timings"],
        "verifier_clean": rep500["compliance"]["verifier_clean"],
        "month_end_breaches": rep500["compliance"]["month_end_breaches"],
        "optimisation": {
            "change": "daily monitor: batched float pre-screen before the exact Decimal check",
            "before_wall_s": round(dt_exact, 3),
            "after_wall_s": round(dt500, 3),
            "before_monitor_s": rep_exact["timings"]["monitor_s"],
            "after_monitor_s": rep500["timings"]["monitor_s"],
            "same_run_hash": rep_exact["run_hash"] == rep500["run_hash"],
        },
        "profile_before": prof,
        "profile_after": prof_fast,
    }

    from portfoguard.orchestrator.attribution import attribute_run

    att = attribute_run(base, rep["run_id"])
    res["attribution_seed42"] = {k: v for k, v in att.items() if k != "per_client"}
    log("attribution done")

    res["execution_throughput"] = [
        _throughput(w, same, 40) for w in (1, 8, 32) for same in (False, True)
    ]
    log("throughput done")

    per_seed = []
    for s in range(seeds):
        _, r = _timed(replace(base, seed=1000 + s))
        c, m = r["compliance"], r["portfolio_median"]
        per_seed.append(
            {
                "seed": 1000 + s,
                **{
                    k: c[k]
                    for k in (
                        "trade_induced_breaches",
                        "unsuitable_trades",
                        "passive_drift_events",
                        "uncured_breaches",
                        "ledger_mismatches",
                    )
                },
                "rejected": r["activity"]["rejected"],
                "month_end_breaches": c["month_end_breaches"],
                "monitor_detections": r["monitoring"]["detections"],
                "monitor_added_turnover": r["monitoring"]["added_turnover"],
                "risk_objections": r["agents"]["risk_objections"],
                "excess_return_vs_bench": round(m["total_return"] - m["bench_return"], 6),
                **m,
            }
        )
        log(f"seed {s + 1}/{seeds}")
    keys = [k for k in per_seed[0] if k != "seed"]
    res["multi_seed"] = {
        "seeds": seeds,
        "per_seed": per_seed,
        "summary": {
            k: {
                "mean": round(statistics.fmean(float(x[k]) for x in per_seed), 4),
                "p5": round(percentile([float(x[k]) for x in per_seed], 5), 4),
                "p50": round(percentile([float(x[k]) for x in per_seed], 50), 4),
                "p95": round(percentile([float(x[k]) for x in per_seed], 95), 4),
                "max": max(float(x[k]) for x in per_seed),
            }
            for k in keys
        },
    }
    from portfoguard.quant.attribution import ci95

    res["multi_seed"]["ci95"] = {
        k: ci95([float(x[k]) for x in per_seed])
        for k in (
            "total_return",
            "bench_return",
            "bh_return",
            "excess_return_vs_bench",
            "excess_return_vs_bh",
            "sharpe",
            "bench_sharpe",
            "ann_vol",
            "max_drawdown",
            "invested_ratio",
            "tracking_error",
            "month_end_breaches",
            "monitor_added_turnover",
        )
    }
    res["peak_rss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)

    (out / "results.json").write_text(json.dumps(res, indent=2, sort_keys=True) + "\n")
    (out / "RESULTS.md").write_text(render_md(res))
    log(f"wrote {out / 'results.json'} and {out / 'RESULTS.md'}")
    return 0


def render_md(r: dict[str, Any]) -> str:
    e = r["environment"]
    s = r["sim_50x24_wall_s"]
    ms = r["multi_seed"]["summary"]
    lines = [
        "# Benchmark results",
        "",
        "Generated by `make bench` (`portfoguard bench`). Do not edit by hand.",
        "",
        "## Environment",
        "",
        *[f"- {k}: {v}" for k, v in sorted(e.items())],
        "",
        "## Assumptions",
        "",
        *[f"- {k}: {v}" for k, v in sorted(r["assumptions"].items())],
        "",
        "## Simulation wall time (50 clients x 24 months, in-process, DB warm)",
        "",
        "| n | median s | p95 s | p99 s | min | max | stdev |",
        "|---|---|---|---|---|---|---|",
        f"| {s['n']} | {s['median']} | {s['p95']} | {s['p99']} | {s['min']} | {s['max']} |"
        f" {s['stdev']} |",
        "",
        f"Stage split of last rep (s): {r['sim_50x24_stage_split_s']}",
        "",
        f"500 clients x 24 months: {r['sim_500x24']['wall_s']} s, verifier clean:"
        f" {r['sim_500x24']['verifier_clean']}, in breach at month end:"
        f" {r['sim_500x24']['month_end_breaches']}",
        "",
        *_profile_md(r["sim_500x24"]),
        f"Equity-crash scenario: {r['stress_equity_crash']['wall_s']} s"
        f" ({r['stress_equity_crash']['overhead_vs_median']}x median)",
        "",
        f"Peak RSS of the bench process: {r['peak_rss_mb']} MB",
        "",
        "## Execution throughput (full engine: lock, kernel, fills, ledger, audit)",
        "",
        "| writers | portfolios | baskets/s | p50 ms | p95 ms | p99 ms |",
        "|---|---|---|---|---|---|",
        *[
            f"| {t['writers']} | {'1 (contended)' if t['same_portfolio'] else t['writers']} |"
            f" {t['baskets_per_s']} | {t['latency_ms']['median']} | {t['latency_ms']['p95']} |"
            f" {t['latency_ms']['p99']} |"
            for t in r["execution_throughput"]
        ],
        "",
        "## Rogue allocator (hostile random baskets, 50 x 24)",
        "",
        f"- activity: {r['rogue_allocator']['activity']}",
        f"- trade-induced breaches {r['rogue_allocator']['compliance']['trade_induced_breaches']},"
        f" unsuitable trades {r['rogue_allocator']['compliance']['unsuitable_trades']},"
        f" verifier clean {r['rogue_allocator']['compliance']['verifier_clean']}",
        "",
        f"## Multi-seed study ({r['multi_seed']['seeds']} market seeds, medians across clients)",
        "",
        "| metric | mean | p5 | p50 | p95 | max |",
        "|---|---|---|---|---|---|",
        *[
            f"| {k} | {v['mean']} | {v['p5']} | {v['p50']} | {v['p95']} | {v['max']} |"
            for k, v in ms.items()
        ],
        "",
        "Sharpe from 24 monthly points is descriptive only (standard error about 0.7).",
        "",
        f"## Portfolio vs baselines (p50 across {r['multi_seed']['seeds']} seeds of the"
        " per-run median client)",
        "",
        "Baselines are frictionless and hold the period-0 strategic weights: they ignore costs,"
        " horizon ageing (later-unsuitable holdings) and the volatility ceiling, so they are"
        " not mandate-compliant portfolios.",
        "",
        "| metric | portfolio | rebalanced monthly | buy-and-hold |",
        "|---|---|---|---|",
        *[
            f"| {name} | {ms[p]['p50']} | {ms[rb]['p50']} | {ms[bh]['p50']} |"
            for name, p, rb, bh in BASELINE_ROWS
        ],
        "",
    ]
    lines += _stats_md(r)
    return "\n".join(lines)


BASELINE_ROWS = (
    ("total return", "total_return", "bench_return", "bh_return"),
    ("annualised vol", "ann_vol", "bench_ann_vol", "bh_ann_vol"),
    ("Sharpe", "sharpe", "bench_sharpe", "bh_sharpe"),
    ("max drawdown", "max_drawdown", "bench_max_drawdown", "bh_max_drawdown"),
    ("annual turnover", "annual_turnover", "bench_annual_turnover", "bh_annual_turnover"),
)


def _profile_md(b: dict[str, Any]) -> list[str]:
    o = b["optimisation"]
    before, after = b["profile_before"]["stages"], b["profile_after"]["stages"]
    return [
        "## 500-client run: stage profile and the one optimisation",
        "",
        f"Change: {o['change']}. Wall {o['before_wall_s']} s -> {o['after_wall_s']} s;"
        f" monitor stage {o['before_monitor_s']} s -> {o['after_monitor_s']} s;"
        f" identical run hash: {o['same_run_hash']}.",
        "",
        "cProfile cumulative seconds (profiler overhead included; stages overlap, e.g. the"
        " monitor contains its exact checks):",
        "",
        "| stage | before s | calls | after s | calls |",
        "|---|---|---|---|---|",
        *[
            f"| {k} | {v['cum_s']} | {v['calls']} | {after.get(k, {}).get('cum_s', '-')} |"
            f" {after.get(k, {}).get('calls', '-')} |"
            for k, v in before.items()
        ],
        "",
    ]


def _stats_md(r: dict[str, Any]) -> list[str]:
    ci = r["multi_seed"]["ci95"]
    att = r["attribution_seed42"]
    return [
        f"## 95% confidence intervals across {r['multi_seed']['seeds']} market seeds",
        "",
        "Per seed: the median client's value. Student-t interval and seeded percentile"
        " bootstrap (10,000 resamples) of the mean.",
        "",
        "| metric | mean | sd | t 95% CI | bootstrap 95% CI |",
        "|---|---|---|---|---|",
        *[
            f"| {k} | {v['mean']} | {v['sd']} | [{v['t_lo']}, {v['t_hi']}] |"
            f" [{v['boot_lo']}, {v['boot_hi']}] |"
            for k, v in ci.items()
        ],
        "",
        "## Where the return gap to the rebalanced baseline comes from (seed 42)",
        "",
        f"{att['method']}; {att['clients']} clients. Sequential attribution: costs, then cash"
        " above the baseline's, then implementation (drift band, whole units, buffers) against"
        " a fresh optimiser target, then the volatility ceiling (target with vs without it),"
        " then limits and suitability (target without the ceiling vs the baseline mix)."
        " Counterfactual targets are never traded.",
        "",
        f"Median gap {att['median_gap']}, mean gap {att['mean_gap']}.",
        "",
        "| term | median across clients | mean across clients |",
        "|---|---|---|",
        *[
            f"| {k} | {att['median_terms'][k]} | {att['mean_terms'][k]} |"
            for k in att["median_terms"]
        ],
        "",
    ]
