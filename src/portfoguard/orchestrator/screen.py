"""Exact-only-when-needed limit check for the daily monitor.

The monitor checks every client on every trading day; most client-days are far from every
cap, and the exact Decimal check (compliance.exposure.excess) dominated the profile. Between
two decisions a client's holdings only change if the monitor itself trades, so the days of a
month are screened together in float: one pass per client per month. A day is skipped only if
it is clearly inside every limit; any other day, any unsuitable holding or missing price goes
to the exact check. Faster, never different: tests/unit/test_screen.py and
test_monitor_screen_changes_speed_not_results.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from portfoguard.compliance.exposure import unsuitable_reason
from portfoguard.domain.types import Instrument, Mandate, PortfolioState, Snapshot
from portfoguard.quant.screen import inside_days


@dataclass(frozen=True)
class DayBlock:
    """Marks and covariances of several days as floats (NaN where absent), built once per
    month and shared by all clients."""

    ids: tuple[str, ...]
    prices: np.ndarray  # D x N
    cov: np.ndarray  # D x N x N

    @staticmethod
    def of(days: Sequence[Snapshot]) -> DayBlock:
        ids = tuple(sorted({i for s in days for i in s.marks}))
        pos = {i: k for k, i in enumerate(ids)}
        n = len(ids)
        prices = np.full((len(days), n), np.nan)
        cov = np.full((len(days), n, n), np.nan)
        for d, s in enumerate(days):
            for i, p in s.marks.items():
                prices[d, pos[i]] = float(p)
            k = [pos[i] for i in s.cov_ids]
            cov[d][np.ix_(k, k)] = np.array([[float(x) for x in r] for r in s.cov], dtype=float)
        return DayBlock(ids, prices, cov)


def clear_days(
    state: PortfolioState,
    block: DayBlock,
    mandate: Mandate,
    instruments: Mapping[str, Instrument],
    period: int,
) -> np.ndarray:
    """Boolean per day of the block: True = clearly inside, the exact check may be skipped."""
    days = block.prices.shape[0]
    held = [(i, q) for i, q in sorted(state.positions.items()) if q]
    pos = {i: k for k, i in enumerate(block.ids)}
    if any(i not in pos for i, _ in held) or any(
        unsuitable_reason(instruments[i], mandate, period) for i, _ in held
    ):
        return np.zeros(days, dtype=bool)
    lim = mandate.limits
    groups: dict[str, list[int]] = {}
    caps: dict[str, float] = {}
    for k, (i, _) in enumerate(held):
        ins = instruments[i]
        for key, cap in (
            (f"SEC:{ins.sector}", lim.max_sector),
            (f"CLS:{ins.asset_class}", lim.class_caps.get(ins.asset_class, 0)),
        ):
            groups.setdefault(key, []).append(k)
            caps[key] = float(cap)
    cols = [pos[i] for i, _ in held]
    qty = np.array([float(q) for _, q in held])
    return inside_days(
        block.prices[:, cols] * qty,
        float(state.cash),
        block.cov[:, cols][:, :, cols],
        groups,
        float(lim.max_position),
        caps,
        float(lim.max_vol) ** 2,
    )
