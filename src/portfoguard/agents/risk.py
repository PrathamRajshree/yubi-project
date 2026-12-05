"""Risk agent: challenges a proposed basket before compliance sees it.

It sits between the allocator's buffers and compliance's hard limits: it objects when the
whole-unit basket (after rounding and cash trimming, which the optimiser never saw) would
leave a position or group within half the allocator's buffer of its cap, or the portfolio
above 95% of its volatility ceiling, and only if the basket makes that measure worse.
It never approves anything: an accepted basket still goes to the compliance kernel.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal

from portfoguard.compliance.exposure import excess
from portfoguard.domain.basket import apply_fills, plan_fills
from portfoguard.domain.messages import Objection, RiskReview
from portfoguard.domain.types import (
    CostModel,
    Instrument,
    Mandate,
    OrderLine,
    PortfolioState,
    Snapshot,
)

POS_MARGIN = Decimal("0.005")  # allocator keeps 0.01 below a position cap
GROUP_MARGIN = Decimal("0.01")  # allocator keeps 0.02 below sector and class caps
VOL_FRACTION = Decimal("0.95")
FREE = CostModel(Decimal(0), Decimal(0), Decimal(0))


def review_basket(
    pre: PortfolioState,
    lines: Sequence[OrderLine],
    snapshot: Snapshot,
    mandate: Mandate,
    instruments: Mapping[str, Instrument],
    period: int,
    costs: CostModel = FREE,
    attempt: int = 1,
) -> RiskReview:
    post = apply_fills(pre, plan_fills(lines, snapshot, costs))
    if post.cash < 0:
        return RiskReview(attempt, False, (Objection("risk", "CASH", "portfolio", "cash < 0"),))
    ex_pre = excess(pre, snapshot, mandate, instruments, period)
    ex_post = excess(post, snapshot, mandate, instruments, period)
    cap2 = mandate.limits.max_vol * mandate.limits.max_vol
    vol_margin = cap2 - (mandate.limits.max_vol * VOL_FRACTION) ** 2
    margins = {"POS": POS_MARGIN, "SEC": GROUP_MARGIN, "CLS": GROUP_MARGIN, "SUIT": Decimal(0)}
    out = []
    for key in sorted(ex_post):
        kind, subj = key
        margin = vol_margin if kind == "VOL" else margins.get(kind)
        if margin is None:
            continue
        after = ex_post[key]
        before = ex_pre.get(key, Decimal("-Infinity"))
        if after > -margin and after > before:
            out.append(Objection("risk", kind, subj, f"excess {after:.6f} > -{margin}"))
    return RiskReview(attempt, not out, tuple(out))
