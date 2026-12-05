"""Replays a finished run and attributes each client's return gap to the rebalanced baseline
(quant/attribution.py has the identity). Diagnostic only: the counterfactual targets are
computed on the state the allocator saw and are never traded."""

from __future__ import annotations

import statistics
import uuid
from decimal import Decimal
from typing import Any

from portfoguard.agents.allocation import strategic_weights, target_weights
from portfoguard.agents.market import build_snapshot, decision_day
from portfoguard.db.conn import connect
from portfoguard.domain.messages import Revision
from portfoguard.domain.types import PortfolioState
from portfoguard.orchestrator.loop import RunConfig, load_inputs
from portfoguard.quant.attribution import TERMS, period_terms

# "No volatility ceiling" counterfactual: the cap is multiplied far past any feasible vol.
NO_CEILING = Revision(vol_scale=Decimal(1000))


def _state(rows: list[tuple[Any, ...]], upto_day: int, inclusive: bool) -> PortfolioState:
    cash = Decimal(0)
    pos: dict[str, int] = {}
    for _, iid, cd, qd, day in rows:
        if day is not None and (day > upto_day or (day == upto_day and not inclusive)):
            continue
        cash += cd
        if iid is not None:
            pos[iid] = pos.get(iid, 0) + int(qd)
    return PortfolioState(cash, {i: q for i, q in sorted(pos.items()) if q})


def _floats(w: dict[str, Decimal]) -> dict[str, float]:
    return {i: float(v) for i, v in sorted(w.items()) if v > 0}


def attribute_run(cfg: RunConfig, run_id: str, url: str | None = None) -> dict[str, Any]:
    universe, ov = load_inputs(cfg)
    ins = universe.instruments
    snaps = [
        build_snapshot(ov.data, p, ov.spread.get(p, Decimal(1))) for p in range(cfg.periods + 1)
    ]
    rid = uuid.UUID(run_id)
    per_client: dict[str, Any] = {}
    with connect(url) as conn:
        for client in ov.clients:
            rows = conn.execute(
                "SELECT l.seq, l.instrument_id, l.cash_delta, l.qty_delta, b.day FROM ledger_entry"
                " l LEFT JOIN basket b ON b.id=l.basket_id WHERE l.run_id=%s AND l.client_id=%s"
                " ORDER BY l.seq",
                (rid, client.id),
            ).fetchall()
            navs: dict[int, Decimal] = {
                int(str(x)): Decimal(str(y))
                for x, y in conn.execute(
                    "SELECT period, nav FROM valuation WHERE run_id=%s AND client_id=%s",
                    (rid, client.id),
                ).fetchall()
            }
            # Costs of the decision-day baskets of each period (monitor costs land in residual).
            costs: dict[int, Decimal] = {
                int(str(x)): Decimal(str(y))
                for x, y in conn.execute(
                    "SELECT b.period, sum(f.cost) FROM fill f JOIN order_line ol ON"
                    " ol.id=f.order_line_id JOIN basket b ON b.id=ol.basket_id WHERE b.run_id=%s"
                    " AND b.client_id=%s AND b.day=%s + b.period * %s GROUP BY b.period",
                    (rid, client.id, decision_day(0), decision_day(1) - decision_day(0)),
                ).fetchall()
            }
            s = _floats(strategic_weights(client.mandate_at(0), snaps[0], ins, 0))
            sums = dict.fromkeys(TERMS, 0.0)
            gap = 0.0
            for p in range(cfg.periods):
                snap, nxt = snaps[p], snaps[p + 1]
                nav0, nav1 = navs.get(p), navs.get(p + 1)
                if not nav0 or nav1 is None:
                    continue
                m = client.mandate_at(p)
                pre = _state(rows, snap.day, inclusive=False)
                post = _state(rows, snap.day, inclusive=True)
                post_nav = post.cash + sum(
                    (snap.marks[i] * q for i, q in post.positions.items()), Decimal(0)
                )
                held = {i: float(snap.marks[i] * q / post_nav) for i, q in post.positions.items()}
                t_vol = target_weights(pre, snap, m, ins, p)
                t_free = target_weights(pre, snap, m, ins, p, rev=NO_CEILING)
                tv = _floats(t_vol) if t_vol is not None else held
                tf = _floats(t_free) if t_free is not None else tv
                r = {
                    i: float(nxt.marks[i] / snap.marks[i]) - 1 for i in snap.marks if i in nxt.marks
                }
                realised = float(nav1 / nav0) - 1
                bench = sum(s[i] * r.get(i, 0.0) for i in s)
                terms = period_terms(
                    r, held, s, tv, tf, float(costs.get(p, Decimal(0)) / nav0), realised
                )
                for k in TERMS:
                    sums[k] += terms[k]
                gap += realised - bench
            per_client[client.id] = {
                "terms": {k: round(v, 10) for k, v in sums.items()},
                "gap": round(gap, 10),
            }
    cols = {k: [c["terms"][k] for c in per_client.values()] for k in TERMS}
    gaps = [c["gap"] for c in per_client.values()]
    return {
        "clients": len(per_client),
        "method": "sum over months of arithmetic monthly contributions, per client",
        "median_gap": round(statistics.median(gaps), 6),
        "mean_gap": round(statistics.fmean(gaps), 6),
        "median_terms": {k: round(statistics.median(v), 6) for k, v in cols.items()},
        "mean_terms": {k: round(statistics.fmean(v), 6) for k, v in cols.items()},
        "per_client": per_client,
    }
