"""Idle-cash diagnosis: why is part of each portfolio in cash?

For every client and decision period p >= 1 of a completed run (state = ledger replayed up to p,
pre-trade), the cash share of NAV is split into additive components:

  cash_target    the mandate's own strategic cash weight
  class_blocked  class targets whose class the mandate does not allow
  no_suitable    class targets with no suitable, tradable instrument (rating, horizon, bans)
  caps_vol       strategic weight the optimiser cannot place even with zero buffers
                 (hard position/sector/class caps and the volatility ceiling)
  buffers        what the safety buffers and the cost reserve take on top
  residual       actual cash minus all of the above: whole-unit sizing, minimum trade size,
                 the drift band (no rebalance), solver fallbacks, cost drag
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from portfoguard.agents.allocation import strategic_weights, target_weights
from portfoguard.agents.market import build_snapshot
from portfoguard.compliance.exposure import nav, unsuitable_reason
from portfoguard.domain.types import Client, Instrument, PortfolioState
from portfoguard.execution.engine import Conn
from portfoguard.market.loader import MarketData

COMPONENTS = ("cash_target", "class_blocked", "no_suitable", "caps_vol", "buffers", "residual")


def _state_at(conn: Conn, run_id: uuid.UUID, client_id: str, period: int) -> PortfolioState:
    rows = conn.execute(
        "SELECT instrument_id, cash_delta, qty_delta FROM ledger_entry WHERE run_id=%s AND"
        " client_id=%s AND period < %s ORDER BY seq",
        (run_id, client_id, period),
    ).fetchall()
    cash = Decimal(0)
    pos: dict[str, int] = {}
    for iid, cd, qd in rows:
        cash += cd
        if iid:
            pos[iid] = pos.get(iid, 0) + int(qd)
    return PortfolioState(cash, {k: v for k, v in pos.items() if v})


def diagnose(
    conn: Conn,
    run_id: uuid.UUID,
    data: MarketData,
    clients: tuple[Client, ...],
    instruments: Mapping[str, Instrument],
    periods: int,
) -> dict[str, Any]:
    totals = dict.fromkeys(COMPONENTS, 0.0)
    solver_failures = 0
    n = 0
    actual_cash = 0.0
    for p in range(1, periods):
        snap = build_snapshot(data, p)
        for c in clients:
            m = c.mandate_at(p)
            st = _state_at(conn, run_id, c.id, p)
            total = nav(st, snap.marks)
            if total <= 0:
                continue
            cash_share = float(st.cash / total)
            target_cash = float(m.target_class_weights.get("cash", Decimal(0)))
            blocked = float(
                sum(
                    (
                        w
                        for k, w in m.target_class_weights.items()
                        if k != "cash" and k not in m.allowed_classes
                    ),
                    Decimal(0),
                )
            )
            s = strategic_weights(m, snap, instruments, p)
            placed = float(sum(s.values(), Decimal(0)))
            # Strategic weight with nowhere suitable to go. Split so that blocked classes are
            # only counted when they are actually lost (redistribution may have placed them).
            unplaced = max(1 - target_cash - placed, 0.0)
            blocked = min(blocked, unplaced)
            no_suit = unplaced - blocked
            w_free = target_weights(st, snap, m, instruments, p, buffers=False)
            w_opt = target_weights(st, snap, m, instruments, p)
            if w_free is None or w_opt is None:
                solver_failures += 1
            inv_free = float(sum(w_free.values(), Decimal(0))) if w_free else placed
            inv_opt = float(sum(w_opt.values(), Decimal(0))) if w_opt else inv_free
            parts = {
                "cash_target": target_cash,
                "class_blocked": blocked,
                "no_suitable": no_suit,
                "caps_vol": max(placed - inv_free, 0.0),
                "buffers": max(inv_free - inv_opt, 0.0),
            }
            parts["residual"] = cash_share - sum(parts.values())
            for k, v in parts.items():
                totals[k] += v
            actual_cash += cash_share
            n += 1
    mean = {k: round(v / n, 4) for k, v in totals.items()} if n else totals
    return {
        "observations": n,
        "mean_cash_share": round(actual_cash / max(n, 1), 4),
        "components": mean,
        "solver_failures": solver_failures,
        "unsuitable_reasons": _reasons(clients, instruments, periods),
    }


def _reasons(
    clients: tuple[Client, ...], instruments: Mapping[str, Instrument], periods: int
) -> dict[str, int]:
    """How often each suitability rule excludes an instrument (client x period x instrument)."""
    out: dict[str, int] = {}
    for p in range(1, periods):
        for c in clients:
            m = c.mandate_at(p)
            for ins in instruments.values():
                r = unsuitable_reason(ins, m, p)
                if r:
                    out[r] = out.get(r, 0) + 1
    return dict(sorted(out.items()))


def render(d: Mapping[str, Any]) -> str:
    lines = [
        f"Idle-cash diagnosis over {d['observations']} client-periods"
        f" (mean cash share {d['mean_cash_share']:.4f}, invested"
        f" {1 - d['mean_cash_share']:.4f})",
        "",
        "| cause | mean share of NAV |",
        "|---|---|",
    ]
    lines += [f"| {k} | {v:.4f} |" for k, v in d["components"].items()]
    lines += [
        "",
        f"solver fallbacks: {d['solver_failures']}",
        f"suitability exclusions (client x period x instrument): {d['unsuitable_reasons']}",
    ]
    return "\n".join(lines)
