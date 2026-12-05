"""Stress scenarios: deterministic overlays on market data and mandates, applied before a run.

Each overlay only edits data dated at or after its trigger period, so agents still cannot
see a shock before it happens.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal

import numpy as np

from portfoguard.domain.types import Client, Instrument, Limits
from portfoguard.market.loader import DAYS_PER_PERIOD, WARMUP_DAYS, MarketData

SCENARIOS = (
    "equity_crash",
    "rate_shock",
    "single_name_gap",
    "halt",
    "spread_widening",
    "mandate_tightening",
)
SHOCK_PERIOD = 8


@dataclass(frozen=True)
class Overlay:
    data: MarketData
    clients: tuple[Client, ...]
    spread: dict[int, Decimal]  # period -> spread multiplier


def _day(period: int) -> int:
    return WARMUP_DAYS + period * DAYS_PER_PERIOD


def _scale_from(prices: np.ndarray, cols: list[int], start: int, factor: float) -> None:
    prices[start:, cols] *= factor


def apply(
    names: tuple[str, ...],
    data: MarketData,
    clients: tuple[Client, ...],
    instruments: dict[str, Instrument],
) -> Overlay:
    unknown = set(names) - set(SCENARIOS)
    if unknown:
        raise ValueError(f"unknown scenario(s): {sorted(unknown)}; choose from {SCENARIOS}")
    prices = data.prices.copy()
    spread: dict[int, Decimal] = {}
    ids = list(data.ids)
    start = _day(SHOCK_PERIOD) - 3  # shock lands a few days before a decision day
    by_class = {
        c: [ids.index(i) for i in ids if instruments[i].asset_class == c]
        for c in sorted({x.asset_class for x in instruments.values()})
    }
    out_clients = clients
    for name in names:
        if name == "equity_crash":
            _scale_from(prices, by_class.get("equity", []), start, 0.65)
        elif name == "rate_shock":
            _scale_from(prices, by_class.get("bond", []), start, 0.93)
        elif name == "single_name_gap":
            # The most volatile-looking equity jumps 60%: concentration drift without a trade.
            eq = sorted(by_class.get("equity", []))
            if eq:
                _scale_from(prices, [eq[0]], start, 1.6)
        elif name == "halt":
            # First instrument in id order has no price for three periods.
            prices[start : start + 3 * DAYS_PER_PERIOD, 0] = np.nan
        elif name == "spread_widening":
            for p in range(SHOCK_PERIOD, SHOCK_PERIOD + 4):
                spread[p] = Decimal(5)
        elif name == "mandate_tightening":
            tightened = []
            for c in out_clients:
                last = c.mandates[-1]
                lim = last.limits
                new_lim = Limits(
                    lim.max_position * Decimal("0.7"),
                    lim.max_sector * Decimal("0.8"),
                    {k: v * Decimal("0.8") for k, v in lim.class_caps.items()},
                    lim.max_vol * Decimal("0.8"),
                    lim.max_turnover,
                )
                m2 = replace(
                    last,
                    version=last.version + 1,
                    effective_period=SHOCK_PERIOD + 4,
                    limits=new_lim,
                )
                tightened.append(replace(c, mandates=(*c.mandates, m2)))
            out_clients = tuple(tightened)
    digest = data.digest + ("+" + "+".join(names) if names else "")
    return Overlay(MarketData(data.ids, prices, digest), out_clients, spread)
