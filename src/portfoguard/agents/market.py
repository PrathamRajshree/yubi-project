"""Market agent: turns raw prices into a Snapshot for one decision day, reading rows <= day only."""

from __future__ import annotations

from decimal import Decimal

import numpy as np

from portfoguard.domain.money import price_from_float
from portfoguard.domain.types import Snapshot
from portfoguard.market.loader import DAYS_PER_PERIOD, WARMUP_DAYS, MarketData
from portfoguard.quant.stats import shrunk_covariance

COV_QUANTUM = Decimal("1e-10")


def decision_day(period: int) -> int:
    return WARMUP_DAYS + period * DAYS_PER_PERIOD


def build_snapshot(
    data: MarketData, period: int, spread_multiplier: Decimal = Decimal(1)
) -> Snapshot:
    return build_day_snapshot(data, period, decision_day(period), spread_multiplier)


def build_day_snapshot(
    data: MarketData, period: int, day: int, spread_multiplier: Decimal = Decimal(1)
) -> Snapshot:
    """Snapshot of any trading day, labelled with the period whose mandate applies.

    Used by the daily monitor between decision days; same look-ahead boundary as above.
    """
    hist = data.prices[: day + 1]  # the look-ahead boundary: nothing after `day` is visible
    marks: dict[str, Decimal] = {}
    tradable: set[str] = set()
    for j, iid in enumerate(data.ids):
        col = hist[:, j]
        ok = np.flatnonzero(np.isfinite(col) & (col > 0))
        if ok.size == 0:
            continue
        marks[iid] = price_from_float(float(col[ok[-1]]))
        if ok[-1] == day:  # a stale last price values the position but cannot be traded on
            tradable.add(iid)
    cov_ids = tuple(i for i in data.ids if i in marks)
    cols = [data.ids.index(i) for i in cov_ids]
    window = hist[-(WARMUP_DAYS + 1) :, cols]
    # Forward-fill gaps inside the window (halts). This understates a halted asset's variance;
    # documented in DECISIONS.md.
    filled = window.copy()
    for j in range(filled.shape[1]):
        last = np.nan
        for t in range(filled.shape[0]):
            if np.isfinite(filled[t, j]) and filled[t, j] > 0:
                last = filled[t, j]
            else:
                filled[t, j] = last
    first_valid = np.isfinite(filled).all(axis=1).argmax()
    cov = shrunk_covariance(filled[first_valid:])
    cov_dec = tuple(
        tuple(Decimal(repr(float(x))).quantize(COV_QUANTUM) for x in row) for row in cov
    )
    return Snapshot(period, day, marks, frozenset(tradable), cov_ids, cov_dec, spread_multiplier)
