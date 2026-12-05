"""Limit excess of a portfolio state. Recomputed from raw holdings, marks and mandate:
nothing here trusts a number produced by the risk or allocation agents."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal

from portfoguard.domain.types import Instrument, Mandate, PortfolioState, Snapshot

ExcessKey = tuple[str, str]  # (kind, subject): POS/SEC/CLS/VOL/SUIT
ZERO = Decimal(0)


def nav(state: PortfolioState, marks: Mapping[str, Decimal]) -> Decimal:
    return state.cash + sum((marks[i] * q for i, q in sorted(state.positions.items())), ZERO)


def unsuitable_reason(ins: Instrument, mandate: Mandate, period: int) -> str | None:
    """Why holding or buying `ins` is unsuitable for this mandate at `period`, or None."""
    if ins.asset_class not in mandate.allowed_classes:
        return "R05_CLASS_NOT_ALLOWED"
    if ins.sector in mandate.banned_sectors:
        return "R06_BANNED_SECTOR"
    if ins.risk_rating > mandate.risk_score:
        return "R07_RISK_RATING"
    if ins.min_horizon_months > mandate.remaining_horizon(period):
        return "R08_HORIZON"
    return None


def excess(
    state: PortfolioState,
    snapshot: Snapshot,
    mandate: Mandate,
    instruments: Mapping[str, Instrument],
    period: int,
) -> dict[ExcessKey, Decimal]:
    """Amount by which each limit is exceeded (> 0 means violated), as weights of NAV.

    Every key that applies is present, so pre/post comparisons see the same key set.
    """
    lim = mandate.limits
    total = nav(state, snapshot.marks)
    out: dict[ExcessKey, Decimal] = {}
    if total <= 0:
        # A non-positive NAV cannot be measured in weights; treat any holding as a violation.
        held = sum((1 for q in state.positions.values() if q), 0)
        out[("NAV", "non_positive")] = Decimal(1 + held)
        return out
    weights = {i: snapshot.marks[i] * q / total for i, q in sorted(state.positions.items()) if q}
    sector: dict[str, Decimal] = {}
    klass: dict[str, Decimal] = {}
    for iid, w in weights.items():
        ins = instruments[iid]
        out[("POS", iid)] = w - lim.max_position
        sector[ins.sector] = sector.get(ins.sector, ZERO) + w
        klass[ins.asset_class] = klass.get(ins.asset_class, ZERO) + w
        reason = unsuitable_reason(ins, mandate, period)
        # An unsuitable holding is a violation of its full weight; cure means selling it.
        out[("SUIT", iid)] = w if reason else -w
    for s, w in sector.items():
        out[("SEC", s)] = w - lim.max_sector
    for c, w in klass.items():
        cap = lim.class_caps.get(c, ZERO)  # a class without a cap may not be held at all
        out[("CLS", c)] = w - cap
    out[("VOL", "portfolio")] = variance(weights, snapshot) - lim.max_vol * lim.max_vol
    return out


def variance(weights: Mapping[str, Decimal], snapshot: Snapshot) -> Decimal:
    idx = {iid: k for k, iid in enumerate(snapshot.cov_ids)}
    held = [(idx[i], w) for i, w in sorted(weights.items()) if i in idx]
    var = ZERO
    for a, wa in held:
        row = snapshot.cov[a]
        for b, wb in held:
            var += wa * wb * row[b]
    return var


def violations(ex: Mapping[ExcessKey, Decimal]) -> dict[ExcessKey, Decimal]:
    return {k: v for k, v in ex.items() if v > 0}
