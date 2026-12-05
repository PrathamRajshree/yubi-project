"""Allocation agent: proposes baskets. Untrusted by design: every proposal goes through the
compliance kernel inside the execution transaction, so a bug here can cost return, not safety."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import ROUND_CEILING, Decimal

import numpy as np

from portfoguard.compliance.exposure import excess, nav, unsuitable_reason, violations
from portfoguard.domain.basket import apply_fills, plan_fills
from portfoguard.domain.money import floor_units
from portfoguard.domain.types import (
    CostModel,
    Instrument,
    Mandate,
    OrderLine,
    PortfolioState,
    Side,
    Snapshot,
)
from portfoguard.quant.optimizer import Problem, solve

POS_BUFFER = Decimal("0.01")
GROUP_BUFFER = Decimal("0.02")
VOL_BUFFER = Decimal("0.95")  # aim for 95% of the volatility ceiling
CASH_RESERVE = Decimal("0.01")  # covers costs so buys never push cash negative
DRIFT_BAND = Decimal("0.05")
MIN_BUY_FRACTION = Decimal("0.002")  # skip buys below 0.2% of NAV: churn, not risk


def strategic_weights(
    mandate: Mandate, snapshot: Snapshot, instruments: Mapping[str, Instrument], period: int
) -> dict[str, Decimal]:
    """Class targets spread equally over suitable, tradable instruments; unplaceable -> cash."""
    out: dict[str, Decimal] = {}
    for cls, target in sorted(mandate.target_class_weights.items()):
        if cls == "cash" or target == 0 or cls not in mandate.allowed_classes:
            continue
        members = [
            i.id
            for i in sorted(instruments.values(), key=lambda x: x.id)
            if i.asset_class == cls
            and i.id in snapshot.tradable
            and unsuitable_reason(i, mandate, period) is None
        ]
        for iid in members:
            out[iid] = target / len(members)
    return out


def class_weights(
    weights: Mapping[str, Decimal], instruments: Mapping[str, Instrument]
) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for iid, w in weights.items():
        c = instruments[iid].asset_class
        out[c] = out.get(c, Decimal(0)) + w
    return out


def current_weights(state: PortfolioState, snapshot: Snapshot) -> dict[str, Decimal]:
    total = nav(state, snapshot.marks)
    if total <= 0:
        return {}
    return {i: snapshot.marks[i] * q / total for i, q in sorted(state.positions.items()) if q}


def needs_rebalance(
    state: PortfolioState,
    snapshot: Snapshot,
    mandate: Mandate,
    instruments: Mapping[str, Instrument],
    period: int,
    mandate_changed: bool,
) -> bool:
    if period == 0 or mandate_changed:
        return True
    if violations(excess(state, snapshot, mandate, instruments, period)):
        return True
    cur = class_weights(current_weights(state, snapshot), instruments)
    tgt = class_weights(strategic_weights(mandate, snapshot, instruments, period), instruments)
    return any(
        abs(cur.get(c, Decimal(0)) - tgt.get(c, Decimal(0))) > DRIFT_BAND
        for c in sorted(set(cur) | set(tgt))
    )


def target_weights(
    state: PortfolioState,
    snapshot: Snapshot,
    mandate: Mandate,
    instruments: Mapping[str, Instrument],
    period: int,
) -> dict[str, Decimal] | None:
    """Optimiser target, or None if it fails (caller falls back to a cure or holds)."""
    ids = list(snapshot.cov_ids)
    idx = {iid: k for k, iid in enumerate(ids)}
    lim = mandate.limits
    s_dec = strategic_weights(mandate, snapshot, instruments, period)
    w0_dec = current_weights(state, snapshot)
    n = len(ids)
    s = np.array([float(s_dec.get(i, 0)) for i in ids])
    w0 = np.array([float(w0_dec.get(i, 0)) for i in ids])
    lo = np.zeros(n)
    hi = np.zeros(n)
    for i in ids:
        k = idx[i]
        ins = instruments[i]
        if i not in snapshot.tradable:
            lo[k] = hi[k] = w0[k]  # cannot trade it today: weight is fixed
        elif unsuitable_reason(ins, mandate, period) is None:
            hi[k] = float(lim.max_position - POS_BUFFER)
    groups = []
    for key, cap in _group_caps(mandate, instruments).items():
        members = np.array([idx[i] for i in ids if _in_group(instruments[i], key)], dtype=np.intp)
        if members.size:
            groups.append((members, float(cap - GROUP_BUFFER)))
    cov = np.array([[float(x) for x in row] for row in snapshot.cov])
    prob = Problem(
        s, w0, cov, lo, hi, float(1 - CASH_RESERVE), groups, float(lim.max_vol * VOL_BUFFER)
    )
    w = solve(prob)
    if w is None:
        return None
    return {
        i: Decimal(repr(float(w[idx[i]]))).quantize(Decimal("0.000001"))
        for i in ids
        if w[idx[i]] > 0
    }


def _group_caps(mandate: Mandate, instruments: Mapping[str, Instrument]) -> dict[str, Decimal]:
    caps: dict[str, Decimal] = {}
    for ins in sorted(instruments.values(), key=lambda x: x.id):
        caps[f"SEC:{ins.sector}"] = mandate.limits.max_sector
        caps[f"CLS:{ins.asset_class}"] = mandate.limits.class_caps.get(ins.asset_class, Decimal(0))
    return caps


def _in_group(ins: Instrument, key: str) -> bool:
    kind, name = key.split(":", 1)
    return (ins.sector if kind == "SEC" else ins.asset_class) == name


def size_basket(
    state: PortfolioState, target: Mapping[str, Decimal], snapshot: Snapshot, costs: CostModel
) -> list[OrderLine]:
    """Whole units, sells before buys, buys trimmed until post-trade cash >= 0."""
    total = nav(state, snapshot.marks)
    lines: list[OrderLine] = []
    buys: list[OrderLine] = []
    for iid in sorted(set(state.positions) | set(target)):
        if iid not in snapshot.tradable:
            continue
        price = snapshot.marks[iid]
        want = floor_units(target.get(iid, Decimal(0)) * total, price)
        delta = want - state.qty(iid)
        if delta < 0:
            lines.append(OrderLine(iid, Side.SELL, -delta))
        elif delta > 0 and delta * price >= MIN_BUY_FRACTION * total:
            buys.append(OrderLine(iid, Side.BUY, delta))
    while buys:
        post = apply_fills(state, plan_fills(lines + buys, snapshot, costs))
        if post.cash >= 0:
            break
        # Trim the largest buy by just enough units to cover the shortfall (plus one).
        big = max(
            range(len(buys)),
            key=lambda k: (buys[k].qty * snapshot.marks[buys[k].instrument_id], -k),
        )
        b = buys[big]
        price = snapshot.marks[b.instrument_id]
        cut = int((-post.cash / price).to_integral_value(rounding=ROUND_CEILING)) + 1
        if b.qty - cut > 0:
            buys[big] = OrderLine(b.instrument_id, Side.BUY, b.qty - cut)
        else:
            buys.pop(big)
    return lines + buys


def cure_basket(
    state: PortfolioState,
    snapshot: Snapshot,
    mandate: Mandate,
    instruments: Mapping[str, Instrument],
    period: int,
) -> list[OrderLine]:
    """Deterministic sell-only fallback that reduces every violated limit it can."""
    ex = violations(excess(state, snapshot, mandate, instruments, period))
    weights = current_weights(state, snapshot)
    lim = mandate.limits
    sell_frac: dict[str, Decimal] = {}

    def want(iid: str, frac: Decimal) -> None:
        if iid in snapshot.tradable and state.qty(iid) > 0:
            sell_frac[iid] = min(Decimal(1), max(sell_frac.get(iid, Decimal(0)), frac))

    for (kind, subj), _ in sorted(ex.items()):
        if kind == "SUIT":
            want(subj, Decimal(1))
        elif kind == "POS":
            w = weights[subj]
            want(subj, (w - (lim.max_position - POS_BUFFER)) / w)
        elif kind in ("SEC", "CLS"):
            members = [
                i
                for i in weights
                if (instruments[i].sector if kind == "SEC" else instruments[i].asset_class) == subj
            ]
            cap = lim.max_sector if kind == "SEC" else lim.class_caps.get(subj, Decimal(0))
            gw = sum((weights[i] for i in members), Decimal(0))
            frac = (gw - max(cap - GROUP_BUFFER, Decimal(0))) / gw
            for i in members:
                want(i, frac)
        elif kind == "VOL":
            target_var = (lim.max_vol * VOL_BUFFER) ** 2
            cur_var = ex[(kind, subj)] + lim.max_vol * lim.max_vol
            frac = 1 - (target_var / cur_var).sqrt()
            for i in weights:
                want(i, frac)
    lines = []
    for iid, frac in sorted(sell_frac.items()):
        q = state.qty(iid)
        n = q if frac >= 1 else min(q, int((frac * q).to_integral_value(rounding=ROUND_CEILING)))
        if n > 0:
            lines.append(OrderLine(iid, Side.SELL, n))
    return lines
