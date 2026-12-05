"""Allocation agent: proposes baskets. Untrusted by design: every proposal goes through the
compliance kernel inside the execution transaction, so a bug here can cost return, not safety."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import ROUND_CEILING, Decimal

import numpy as np

from portfoguard.compliance.exposure import excess, nav, unsuitable_reason, violations
from portfoguard.domain.basket import apply_fills, plan_fills
from portfoguard.domain.messages import Revision
from portfoguard.domain.money import floor_units
from portfoguard.domain.types import (
    CostModel,
    Instrument,
    Limits,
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


def holdable(ins: Instrument, mandate: Mandate, period: int) -> bool:
    """Suitable now and still suitable at the next monthly decision.

    Suitability changes between decisions only through horizon ageing, which the mandate
    calendar fixes in advance (min_horizon > horizon - period). Looking one period ahead uses
    no market data, so it is not look-ahead; it lets the allocator exit at the last decision
    where the holding is still suitable instead of breaching passively one month later.
    """
    return (
        unsuitable_reason(ins, mandate, period) is None
        and unsuitable_reason(ins, mandate, period + 1) is None
    )


def expiring_holdings(
    state: PortfolioState,
    snapshot: Snapshot,
    mandate: Mandate,
    instruments: Mapping[str, Instrument],
    period: int,
) -> list[str]:
    """Held, tradable, suitable today, unsuitable at the next decision: exit them now."""
    return [
        iid
        for iid, q in sorted(state.positions.items())
        if q > 0
        and iid in snapshot.tradable
        and unsuitable_reason(instruments[iid], mandate, period) is None
        and not holdable(instruments[iid], mandate, period)
    ]


def strategic_weights(
    mandate: Mandate, snapshot: Snapshot, instruments: Mapping[str, Instrument], period: int
) -> dict[str, Decimal]:
    """Feasible strategic weights by capped water-filling.

    The invested budget is 1 - the mandate's cash target. Each suitable, tradable instrument of
    a targeted class gets a base share (class target / members). Weight that cannot be placed,
    because a class has no suitable instrument or an instrument, sector or class hits its cap
    (minus buffer), flows to the other suitable instruments in proportion to their base. A second
    pass lets allowed classes with a zero target absorb what is still left. Only what fits under
    no cap anywhere stays in cash. No limit or suitability rule is relaxed: caps are inputs.
    """
    lim = mandate.limits
    suitable = [
        i
        for i in sorted(instruments.values(), key=lambda x: x.id)
        if i.id in snapshot.tradable
        and i.asset_class in mandate.allowed_classes
        and holdable(i, mandate, period)
    ]
    budget = 1 - mandate.target_class_weights.get("cash", Decimal(0))
    targeted: dict[str, Decimal] = {}
    for cls, target in sorted(mandate.target_class_weights.items()):
        members = [i for i in suitable if i.asset_class == cls]
        if cls != "cash" and target > 0 and members:
            for i in members:
                targeted[i.id] = target / len(members)
    fallback = {i.id: Decimal(1) for i in suitable if i.id not in targeted}
    weights: dict[str, Decimal] = {}
    left = budget
    for base in (targeted, fallback):
        left = _water_fill(weights, base, left, lim, instruments)
    return {k: v for k, v in sorted(weights.items()) if v > 0}


def _water_fill(
    weights: dict[str, Decimal],
    base: Mapping[str, Decimal],
    amount: Decimal,
    lim: Limits,
    instruments: Mapping[str, Instrument],
) -> Decimal:
    """Add up to `amount` to `weights`, proportional to `base`, under item and group caps.
    Returns the amount that could not be placed. Deterministic: sorted iteration only."""
    item_cap = lim.max_position - POS_BUFFER
    eps = Decimal("1e-9")
    active = {k for k, b in base.items() if b > 0}

    def group_keys(iid: str) -> tuple[str, str]:
        ins = instruments[iid]
        return (f"SEC:{ins.sector}", f"CLS:{ins.asset_class}")

    def group_cap(key: str) -> Decimal:
        kind, name = key.split(":", 1)
        cap = lim.max_sector if kind == "SEC" else lim.class_caps.get(name, Decimal(0))
        return max(cap - GROUP_BUFFER, Decimal(0))

    for _ in range(100):
        if amount <= eps or not active:
            break
        used: dict[str, Decimal] = {}
        for k, w in weights.items():
            for g in group_keys(k):
                used[g] = used.get(g, Decimal(0)) + w
        total_base = sum((base[k] for k in sorted(active)), Decimal(0))
        add = {k: amount * base[k] / total_base for k in sorted(active)}
        for k in sorted(add):
            add[k] = min(add[k], item_cap - weights.get(k, Decimal(0)))
        for g in sorted({g for k in add for g in group_keys(k)}):
            members = [k for k in add if g in group_keys(k)]
            want = sum((add[k] for k in members), Decimal(0))
            room = group_cap(g) - used.get(g, Decimal(0))
            if want > room:
                scale = max(room, Decimal(0)) / want if want > 0 else Decimal(0)
                for k in members:
                    add[k] *= scale
        placed = Decimal(0)
        for k in sorted(add):
            if add[k] > 0:
                weights[k] = weights.get(k, Decimal(0)) + add[k]
                placed += add[k]
        amount -= placed
        # Drop instruments that are full or whose sector/class is full.
        for k in sorted(active):
            full = item_cap - weights.get(k, Decimal(0)) <= eps or any(
                group_cap(g)
                - sum((w for j, w in weights.items() if g in group_keys(j)), Decimal(0))
                <= eps
                for g in group_keys(k)
            )
            if full:
                active.discard(k)
        if placed <= eps:
            break
    return amount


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
    if expiring_holdings(state, snapshot, mandate, instruments, period):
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
    buffers: bool = True,
    strategic: Mapping[str, Decimal] | None = None,
    rev: Revision | None = None,
) -> dict[str, Decimal] | None:
    """Optimiser target, or None if it fails (caller falls back to a cure or holds).

    `buffers=False` is for the idle-cash diagnosis only: it measures what the buffers cost.
    `rev` is a revision requested by risk or compliance: a lower volatility target, frozen
    instruments (weight may not rise) and a partial step from current weights.
    """
    rev = rev or Revision()
    pos_buf, grp_buf = (POS_BUFFER, GROUP_BUFFER) if buffers else (Decimal(0), Decimal(0))
    vol_buf, reserve = (VOL_BUFFER, CASH_RESERVE) if buffers else (Decimal(1), Decimal(0))
    ids = list(snapshot.cov_ids)
    idx = {iid: k for k, iid in enumerate(ids)}
    lim = mandate.limits
    s_dec = (
        strategic
        if strategic is not None
        else strategic_weights(mandate, snapshot, instruments, period)
    )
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
        elif holdable(ins, mandate, period):
            hi[k] = float(lim.max_position - pos_buf)
            if i in rev.freeze:
                hi[k] = min(hi[k], w0[k])
    groups = []
    for key, cap in _group_caps(mandate, instruments).items():
        members = np.array([idx[i] for i in ids if _in_group(instruments[i], key)], dtype=np.intp)
        if members.size:
            groups.append((members, float(cap - grp_buf)))
    cov = np.array([[float(x) for x in row] for row in snapshot.cov])
    vol_cap = float(lim.max_vol * vol_buf * rev.vol_scale)
    prob = Problem(s, w0, cov, lo, hi, float(1 - reserve), groups, vol_cap)
    w = solve(prob)
    if w is None:
        return None
    if rev.step != 1:
        # Partial step: a convex combination of two feasible points stays feasible for the
        # linear caps; the volatility of the blend is at most the larger of the two.
        f = float(rev.step)
        w = w0 + f * (w - w0)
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
    """Deterministic sell-only fallback that reduces every violated limit it can, and exits
    holdings the mandate calendar makes unsuitable at the next decision."""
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
    for iid in expiring_holdings(state, snapshot, mandate, instruments, period):
        want(iid, Decimal(1))
    lines = []
    for iid, frac in sorted(sell_frac.items()):
        q = state.qty(iid)
        n = q if frac >= 1 else min(q, int((frac * q).to_integral_value(rounding=ROUND_CEILING)))
        if n > 0:
            lines.append(OrderLine(iid, Side.SELL, n))
    return lines
