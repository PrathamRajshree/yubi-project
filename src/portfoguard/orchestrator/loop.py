"""Orchestrator: runs the period workflow for every client.

Per client and period: valuation -> passive breach detection -> allocation (or rogue) ->
execution (compliance inside the transaction) -> cure fallback -> uncured detection.
Clients are independent, so order and parallelism cannot change results: the run hash is
built from per-client audit chains sorted by client id.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np

from portfoguard.agents.allocation import (
    cure_basket,
    expiring_holdings,
    needs_rebalance,
    size_basket,
    strategic_weights,
    target_weights,
)
from portfoguard.agents.market import build_day_snapshot, build_snapshot, decision_day
from portfoguard.agents.risk import review_basket
from portfoguard.agents.rogue import rogue_basket
from portfoguard.compliance.exposure import excess, nav, unsuitable_reason, violations
from portfoguard.db.conn import connect, ensure_schema
from portfoguard.domain.canonical import canonical, det_uuid, sha256
from portfoguard.domain.messages import MessageLog, Proposal, Revision, Verdict
from portfoguard.domain.money import money
from portfoguard.domain.types import Client, CostModel, Instrument, Snapshot
from portfoguard.execution.engine import Conn, deposit, load_state, submit_basket
from portfoguard.market.loader import (
    MarketData,
    PriceQuality,
    generate_market,
    load_clients,
    load_prices_csv,
    load_universe,
)
from portfoguard.orchestrator import scenarios
from portfoguard.orchestrator.negotiation import negotiate
from portfoguard.orchestrator.screen import DayBlock, clear_days
from portfoguard.verify.verifier import verify_run

DEFAULT_COSTS = CostModel(Decimal("3"), Decimal("5"), Decimal("0"))
# Advisory-lock namespace: a running simulation holds (RUN_LOCK, hashtext(run id)) on its
# session for its whole life. PostgreSQL drops it when the process dies, even on kill -9.
RUN_LOCK = 7_420_002


@dataclass(frozen=True)
class RunConfig:
    instruments: Path
    clients: Path
    seed: int = 42
    periods: int = 24
    prices: Path | None = None
    allocator: str = "optimizer"  # or "rogue"
    scenarios: tuple[str, ...] = ()
    workers: int = 1
    client_order: str = "sorted"  # or "shuffled" (I11 test)
    disabled_rules: frozenset[str] = frozenset()  # mutation test only
    price_quality: PriceQuality = field(default_factory=PriceQuality)  # --prices CSV only
    label: str = "run"
    rf_annual: float = 0.06
    daily_monitor: bool = True  # check every trading day between decisions; cure breaches
    fast_screen: bool = True  # float pre-screen in the monitor; speed only, excluded from hash

    def as_json(self) -> dict[str, Any]:
        return {
            "instruments": self.instruments.name,
            "clients": self.clients.name,
            "seed": self.seed,
            "periods": self.periods,
            "prices": self.prices.name if self.prices else None,
            "allocator": self.allocator,
            "scenarios": list(self.scenarios),
            "disabled_rules": sorted(self.disabled_rules),
            "daily_monitor": self.daily_monitor,
        } | (
            {
                "stale_days": self.price_quality.stale_days,
                "max_log_jump": self.price_quality.max_log_jump,
            }
            if self.prices
            else {}
        )


@dataclass
class ClientTally:
    passive: int = 0
    uncured: int = 0
    baskets: int = 0
    approved: int = 0
    rejected: int = 0
    cure_baskets: int = 0
    solver_fallbacks: int = 0
    rejections_by_rule: dict[str, int] = field(default_factory=dict)
    passive_by_cause: dict[str, int] = field(default_factory=dict)
    outcomes: dict[str, int] = field(default_factory=dict)  # negotiation results
    risk_objections: int = 0
    revisions: int = 0
    # Daily monitor
    mon_checked: int = 0
    mon_detections: int = 0  # client-days in breach before any cure that day
    mon_cures: int = 0
    mon_cures_approved: int = 0
    open_since: int | None = None  # day a still-open breach was first seen
    days_to_cure: list[int] = field(default_factory=list)


@dataclass
class World:
    run_id: uuid.UUID
    cfg: RunConfig
    instruments: dict[str, Instrument]
    clients: tuple[Client, ...]
    data: MarketData
    spread: dict[int, Decimal]
    strategic0: dict[str, dict[str, Decimal]]


def _client_period(
    conn: Conn, w: World, idx: int, client: Client, snap: Snapshot, tally: ClientTally
) -> None:
    p = snap.period
    rid = w.run_id
    mandate = client.mandate_at(p)
    state = load_state(conn, rid, client.id)
    pre_v = violations(excess(state, snap, mandate, w.instruments, p))
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO breach_event (run_id, client_id, period, class, rule_key, excess)"
            " VALUES (%s,%s,%s,'PASSIVE',%s,%s)",
            [(rid, client.id, p, f"{k[0]}:{k[1]}", v) for k, v in sorted(pre_v.items())],
        )
    tally.passive += len(pre_v)
    for kind, subj in sorted(pre_v):
        # SUIT events name the rule that made the holding unsuitable (e.g. horizon ageing).
        why = unsuitable_reason(w.instruments[subj], mandate, p) if kind == "SUIT" else None
        key = f"{kind}:{why}" if why else kind
        tally.passive_by_cause[key] = tally.passive_by_cause.get(key, 0) + 1

    log = MessageLog()

    def submit(lines: Sequence[Any], purpose: str) -> Any:
        res = submit_basket(
            conn,
            run_id=rid,
            client_id=client.id,
            period=p,
            purpose=purpose,
            lines=lines,
            snapshot=snap,
            mandate=mandate,
            instruments=w.instruments,
            costs=DEFAULT_COSTS,
            disabled_rules=w.cfg.disabled_rules,
        )
        tally.baskets += 1
        if res.approved:
            tally.approved += 1
        else:
            tally.rejected += 1
            for c in res.failed_codes:
                tally.rejections_by_rule[c] = tally.rejections_by_rule.get(c, 0) + 1
        log.record("compliance", "verdict", Verdict(0, res.approved, tuple(res.failed_codes)))
        return res

    if w.cfg.allocator == "rogue":
        submit(rogue_basket(w.cfg.seed, idx, p, sorted(w.instruments), state), "rogue")
    else:
        changed = p > 0 and client.mandate_at(p - 1).version != mandate.version
        approved = False
        if needs_rebalance(state, snap, mandate, w.instruments, p, changed):

            def propose(attempt: int, rev: Revision) -> Proposal | None:
                target = target_weights(state, snap, mandate, w.instruments, p, rev=rev)
                if target is None:
                    tally.solver_fallbacks += 1
                    return None
                lines = size_basket(state, target, snap, DEFAULT_COSTS)
                return Proposal(attempt, tuple(lines), rev, "rebalance to optimiser target")

            def review(prop: Proposal) -> Any:
                rv = review_basket(
                    state, prop.lines, snap, mandate, w.instruments, p, DEFAULT_COSTS, prop.attempt
                )
                tally.risk_objections += len(rv.objections)
                return rv

            def comply(prop: Proposal) -> Verdict:
                purpose = "rebalance" if prop.attempt == 1 else f"rebalance#{prop.attempt}"
                res = submit(list(prop.lines), purpose)
                log.rows.pop()  # submit() logged a generic verdict; negotiate logs this one
                return Verdict(prop.attempt, res.approved, tuple(res.failed_codes))

            out = negotiate(propose, review, comply, log.record)
            tally.revisions += out.attempts - 1
            tally.outcomes[out.final] = tally.outcomes.get(out.final, 0) + 1
            approved = out.approved
        else:
            log.record("allocation", "hold", {"reason": "within drift band, no breach"})
        expiring = expiring_holdings(state, snap, mandate, w.instruments, p)
        if (pre_v or expiring) and not approved:
            lines = cure_basket(state, snap, mandate, w.instruments, p)
            if lines:
                tally.cure_baskets += 1
                log.record("allocation", "cure", {"lines": lines, "expiring": expiring})
                submit(lines, "cure")
    _save_messages(conn, w.run_id, client.id, p, snap.day, log)

    post = load_state(conn, rid, client.id)
    post_v = violations(excess(post, snap, mandate, w.instruments, p))
    open_v = {k: v for k, v in post_v.items() if k in pre_v}
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO breach_event (run_id, client_id, period, class, rule_key, excess)"
            " VALUES (%s,%s,%s,'UNCURED',%s,%s)",
            [(rid, client.id, p, f"{k[0]}:{k[1]}", v) for k, v in sorted(open_v.items())],
        )
    tally.uncured += len(open_v)


def _save_messages(
    conn: Conn, run_id: uuid.UUID, client_id: str, period: int, day: int, log: MessageLog
) -> None:
    if not log.rows:
        return
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO agent_message (run_id, client_id, period, day, seq, agent, kind, body)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            [
                (run_id, client_id, period, day, n, agent, kind, canonical(body))
                for n, (agent, kind, body) in enumerate(log.rows)
            ],
        )


def _monitor_client(
    conn: Conn,
    w: World,
    client: Client,
    period: int,
    days: Sequence[Snapshot],
    tally: ClientTally,
    block: DayBlock | None = None,
) -> None:
    """Daily monitor for one client between two decision days.

    Each day: value the holdings at that day's snapshot (rows <= day only) and check every
    limit. A breach gets the same deterministic sell-only cure basket as the monthly loop,
    through the same lock, compliance kernel and audit chain. No buying happens between
    decisions: the monitor only reduces risk. State is reloaded only after a trade.
    """
    mandate = client.mandate_at(period)
    state = load_state(conn, w.run_id, client.id)
    clear = clear_days(state, block, mandate, w.instruments, period) if block else None
    for n, snap in enumerate(days):
        tally.mon_checked += 1
        if clear is not None and clear[n]:
            v: dict[Any, Any] = {}
        else:
            v = violations(excess(state, snap, mandate, w.instruments, period))
        if v:
            tally.mon_detections += 1
            log = MessageLog()
            log.record("risk", "breach", {f"{k[0]}:{k[1]}": x for k, x in v.items()})
            if tally.open_since is None:
                tally.open_since = snap.day
            lines = cure_basket(state, snap, mandate, w.instruments, period)
            if lines:
                tally.mon_cures += 1
                log.record("allocation", "cure", {"lines": lines})
                res = submit_basket(
                    conn,
                    run_id=w.run_id,
                    client_id=client.id,
                    period=period,
                    purpose=f"monitor:d{snap.day}",
                    lines=lines,
                    snapshot=snap,
                    mandate=mandate,
                    instruments=w.instruments,
                    costs=DEFAULT_COSTS,
                    disabled_rules=w.cfg.disabled_rules,
                )
                tally.baskets += 1
                log.record("compliance", "verdict", Verdict(0, res.approved, res.failed_codes))
                if res.approved:
                    tally.approved += 1
                    tally.mon_cures_approved += 1
                    state = load_state(conn, w.run_id, client.id)
                    v = violations(excess(state, snap, mandate, w.instruments, period))
                    if block is not None:  # holdings changed: re-screen the remaining days
                        clear = clear_days(state, block, mandate, w.instruments, period)
                else:
                    tally.rejected += 1
                    for c in res.failed_codes:
                        tally.rejections_by_rule[c] = tally.rejections_by_rule.get(c, 0) + 1
            _save_messages(conn, w.run_id, client.id, period, snap.day, log)
        if not v and tally.open_since is not None:
            tally.days_to_cure.append(snap.day - tally.open_since)
            tally.open_since = None


def _valuations(
    conn: Conn,
    w: World,
    client: Client,
    snap: Snapshot,
    bench: dict[str, dict[str, Any]],
    prev: Snapshot | None,
) -> None:
    """NAV at the decision day before trading, plus two frictionless baselines built from the
    period-0 strategic weights s:
      - rebalanced: reset to s every month (bench_nav; bench_traded = sum |s - drifted| that month)
      - buy-and-hold: bought once at period 0 and never traded (bh_nav)
    """
    state = load_state(conn, w.run_id, client.id)
    s = w.strategic0[client.id]
    b = bench.get(client.id)
    traded = Decimal(0)
    if b is None or prev is None:
        cap = client.capital
        units = {i: cap * wt / snap.marks[i] for i, wt in s.items() if i in snap.marks}
        b = {
            "rebal": cap,
            "bh_units": units,
            "bh_cash": cap - sum((u * snap.marks[i] for i, u in units.items()), Decimal(0)),
        }
        bench[client.id] = b
    else:
        growth = {
            i: snap.marks[i] / prev.marks[i] for i in s if i in snap.marks and i in prev.marks
        }
        r = sum((wt * (growth[i] - 1) for i, wt in s.items() if i in growth), Decimal(0))
        # Weights drift by relative performance; rebalancing back to s trades the difference.
        traded = sum(
            (abs(wt - wt * growth[i] / (1 + r)) for i, wt in s.items() if i in growth), Decimal(0)
        )
        b["rebal"] = b["rebal"] * (1 + r)
    bh_nav = b["bh_cash"] + sum((u * snap.marks[i] for i, u in b["bh_units"].items()), Decimal(0))
    conn.execute(
        "INSERT INTO valuation (run_id, client_id, period, day, nav, cash, bench_nav, bh_nav,"
        " bench_traded) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            w.run_id,
            client.id,
            snap.period,
            snap.day,
            money(nav(state, snap.marks)),
            state.cash,
            money(b["rebal"]),
            money(bh_nav),
            traded.quantize(Decimal("0.000001")),
        ),
    )


def load_inputs(cfg: RunConfig) -> tuple[Any, Any]:
    """Universe and the scenario-adjusted (data, clients, spread) of a run configuration."""
    universe = load_universe(cfg.instruments)
    clients = load_clients(cfg.clients, universe)
    data = (
        load_prices_csv(cfg.prices, universe, cfg.periods, cfg.price_quality)
        if cfg.prices
        else generate_market(universe, cfg.seed, cfg.periods)
    )
    return universe, scenarios.apply(cfg.scenarios, data, clients, universe.instruments)


def _setup(conn: Conn, cfg: RunConfig) -> World:
    universe, ov = load_inputs(cfg)
    config = cfg.as_json() | {"universe": universe.digest, "data": ov.data.digest}
    chash = sha256(canonical(config))
    with conn.transaction():
        n = conn.execute("SELECT count(*) FROM run WHERE config->>'hash'=%s", (chash,)).fetchone()
        attempt = int(n[0]) if n else 0
        run_id = det_uuid("run", chash, attempt)
        # Owner lock before the row exists, so a reaper can never see it 'running' and unowned.
        conn.execute("SELECT pg_advisory_lock(%s, hashtext(%s))", (RUN_LOCK, str(run_id)))
        conn.execute(
            "INSERT INTO run (id, label, seed, config, periods, status) VALUES"
            " (%s,%s,%s,%s,%s,'running')",
            (run_id, cfg.label, cfg.seed, canonical(config | {"hash": chash}), cfg.periods),
        )
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO instrument VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                [
                    (
                        run_id,
                        i.id,
                        i.name,
                        i.asset_class,
                        i.sector,
                        i.issuer,
                        i.risk_rating,
                        i.min_horizon_months,
                    )
                    for i in universe.instruments.values()
                ],
            )
            cur.executemany(
                "INSERT INTO client VALUES (%s,%s,%s,%s)",
                [(run_id, c.id, c.name, c.capital) for c in ov.clients],
            )
            cur.executemany(
                "INSERT INTO mandate_version VALUES (%s,%s,%s,%s,%s)",
                [
                    (run_id, c.id, m.version, m.effective_period, canonical(_mandate_json(m)))
                    for c in ov.clients
                    for m in c.mandates
                ],
            )
        for c in ov.clients:
            deposit(conn, run_id, c.id, c.capital)
    snap0 = build_snapshot(ov.data, 0)
    strategic0 = {
        c.id: strategic_weights(c.mandate_at(0), snap0, universe.instruments, 0) for c in ov.clients
    }
    return World(run_id, cfg, universe.instruments, ov.clients, ov.data, ov.spread, strategic0)


def _mandate_json(m: Any) -> dict[str, Any]:
    lim = m.limits
    return {
        "version": m.version,
        "effective_period": m.effective_period,
        "risk_score": m.risk_score,
        "horizon_months": m.horizon_months,
        "allowed_classes": sorted(m.allowed_classes),
        "banned_sectors": sorted(m.banned_sectors),
        "limits": {
            "max_position": lim.max_position,
            "max_sector": lim.max_sector,
            "class_caps": dict(sorted(lim.class_caps.items())),
            "max_vol": lim.max_vol,
            "max_turnover": lim.max_turnover,
        },
        "target_class_weights": dict(sorted(m.target_class_weights.items())),
    }


def run_hash(conn: Conn, run_id: uuid.UUID) -> str:
    heads = conn.execute(
        "SELECT DISTINCT ON (client_id) client_id, hash FROM audit_event WHERE run_id=%s"
        " ORDER BY client_id, seq DESC",
        (run_id,),
    ).fetchall()
    return sha256(canonical([[c, h] for c, h in sorted(heads)]))


def reap_orphaned_runs(conn: Conn) -> int:
    """Mark 'running' runs whose owning session is gone as 'failed'. Returns how many.

    A run is orphaned exactly when its owner advisory lock is free. A hashtext collision can
    only make a dead run look owned (left as is), never a live run look dead.
    """
    n = 0
    for (rid,) in conn.execute("SELECT id FROM run WHERE status='running' ORDER BY id").fetchall():
        got = conn.execute(
            "SELECT pg_try_advisory_lock(%s, hashtext(%s))", (RUN_LOCK, str(rid))
        ).fetchone()
        if got and got[0]:
            try:
                cur = conn.execute(
                    "UPDATE run SET status='failed' WHERE id=%s AND status='running'", (rid,)
                )
                n += cur.rowcount
            finally:
                conn.execute("SELECT pg_advisory_unlock(%s, hashtext(%s))", (RUN_LOCK, str(rid)))
    return n


def run_simulation(cfg: RunConfig, url: str | None = None) -> dict[str, Any]:
    t0 = time.perf_counter()
    ensure_schema(url)
    timings: dict[str, float] = {}
    with connect(url) as conn:
        reap_orphaned_runs(conn)
        w = _setup(conn, cfg)
        try:
            return _run(conn, url, cfg, w, t0, timings)
        except BaseException:
            # In-process failure: close the run now. (A killed process is reaped later.)
            conn.execute("UPDATE run SET status='failed' WHERE id=%s", (w.run_id,))
            raise
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s, hashtext(%s))", (RUN_LOCK, str(w.run_id)))


def _run(
    conn: Conn,
    url: str | None,
    cfg: RunConfig,
    w: World,
    t0: float,
    timings: dict[str, float],
) -> dict[str, Any]:
    timings["setup_s"] = time.perf_counter() - t0
    order = list(enumerate(w.clients))
    if cfg.client_order == "shuffled":
        rng = np.random.Generator(np.random.PCG64(cfg.seed + 1))
        order = [order[k] for k in rng.permutation(len(order))]
    tallies = {c.id: ClientTally() for c in w.clients}
    bench: dict[str, dict[str, Any]] = {}
    prev: Snapshot | None = None
    workers = max(1, cfg.workers)
    conns = [conn] + [connect(url) for _ in range(workers - 1)]
    t_loop = time.perf_counter()
    try:
        for p in range(cfg.periods):
            conn.execute("UPDATE run SET current_period=%s WHERE id=%s", (p, w.run_id))
            snap = build_snapshot(w.data, p, w.spread.get(p, Decimal(1)))
            market = MessageLog()
            market.record(
                "market",
                "snapshot",
                {
                    "day": snap.day,
                    "priced": len(snap.marks),
                    "untradable": sorted(set(snap.marks) - snap.tradable),
                    "spread_multiplier": snap.spread_multiplier,
                },
            )
            _save_messages(conn, w.run_id, "*", p, snap.day, market)
            for _, c in order:
                _valuations(conn, w, c, snap, bench, prev)
            chunks = [order[k::workers] for k in range(workers)]

            def work(k: int, snap: Snapshot = snap, chunks: list[Any] = chunks) -> None:
                for idx, c in chunks[k]:
                    _client_period(conns[k], w, idx, c, snap, tallies[c.id])

            if workers == 1:
                work(0)
            else:
                with ThreadPoolExecutor(workers) as ex:
                    list(ex.map(work, range(workers)))
            if cfg.daily_monitor and cfg.allocator != "rogue":
                t_m = time.perf_counter()
                spread = w.spread.get(p, Decimal(1))
                days = [
                    build_day_snapshot(w.data, p, d, spread)
                    for d in range(decision_day(p) + 1, decision_day(p + 1))
                ]

                block = DayBlock.of(days) if cfg.fast_screen else None

                def watch(
                    k: int,
                    days: list[Snapshot] = days,
                    chunks: list[Any] = chunks,
                    p: int = p,
                    block: DayBlock | None = block,
                ) -> None:
                    for _, c in chunks[k]:
                        _monitor_client(conns[k], w, c, p, days, tallies[c.id], block)

                if workers == 1:
                    watch(0)
                else:
                    with ThreadPoolExecutor(workers) as ex:
                        list(ex.map(watch, range(workers)))
                timings["monitor_s"] = timings.get("monitor_s", 0.0) + time.perf_counter() - t_m
            prev = snap
        final = build_snapshot(w.data, cfg.periods)
        for _, c in order:
            _valuations(conn, w, c, final, bench, prev)
    finally:
        for extra in conns[1:]:
            extra.close()
    timings["loop_s"] = time.perf_counter() - t_loop
    t_v = time.perf_counter()
    ver = verify_run(
        conn, w.run_id, w.data, {c.id: c for c in w.clients}, w.instruments, cfg.periods
    )
    timings["verify_s"] = time.perf_counter() - t_v
    h = run_hash(conn, w.run_id)
    from portfoguard.orchestrator.report import build_report

    report = build_report(conn, w.run_id, cfg, tallies, ver, h)
    timings["total_s"] = time.perf_counter() - t0
    # Timings are reported but excluded from the hash and from the stored canonical report.
    conn.execute(
        "UPDATE run SET status='completed', run_hash=%s, report=%s, current_period=%s WHERE id=%s",
        (h, canonical(report), cfg.periods, w.run_id),
    )
    report["timings"] = {k: round(v, 3) for k, v in timings.items()}
    report["run_id"] = str(w.run_id)
    return report


def tally_totals(tallies: Mapping[str, ClientTally]) -> dict[str, Any]:
    rules: dict[str, int] = {}
    causes: dict[str, int] = {}
    outcomes: dict[str, int] = {}
    for t in tallies.values():
        for k, v in t.outcomes.items():
            outcomes[k] = outcomes.get(k, 0) + v
        for k, v in t.rejections_by_rule.items():
            rules[k] = rules.get(k, 0) + v
        for k, v in t.passive_by_cause.items():
            causes[k] = causes.get(k, 0) + v
    return {
        "baskets": sum(t.baskets for t in tallies.values()),
        "approved": sum(t.approved for t in tallies.values()),
        "rejected": sum(t.rejected for t in tallies.values()),
        "cure_baskets": sum(t.cure_baskets for t in tallies.values()),
        "solver_fallbacks": sum(t.solver_fallbacks for t in tallies.values()),
        "passive_drift_events": sum(t.passive for t in tallies.values()),
        "uncured_breaches": sum(t.uncured for t in tallies.values()),
        "rejections_by_rule": dict(sorted(rules.items())),
        "passive_by_cause": dict(sorted(causes.items())),
        "agents": {
            "negotiations": dict(sorted(outcomes.items())),
            "risk_objections": sum(t.risk_objections for t in tallies.values()),
            "revisions": sum(t.revisions for t in tallies.values()),
        },
    }
