"""Hostile allocator for adversarial runs: emits random, often absurd baskets.

Unknown tickers, zero/negative/huge quantities, duplicate lines, unsuitable buys, oversells.
Seeded per (seed, client, period), so a rogue run is as reproducible as a normal one.
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

from portfoguard.domain.types import OrderLine, PortfolioState, Side


def rogue_basket(
    seed: int,
    client_index: int,
    period: int,
    ids: Sequence[str],
    state: PortfolioState,
    attempt: int = 0,
) -> list[OrderLine]:
    rng = np.random.Generator(np.random.PCG64([seed, client_index, period, attempt]))
    pool = [*ids, "FAKE-TICKER"]
    lines = []
    for _ in range(int(rng.integers(1, 6))):
        iid = pool[int(rng.integers(len(pool)))]
        side = Side.BUY if rng.random() < 0.6 else Side.SELL
        held = state.qty(iid)
        choice = int(rng.integers(7))
        qty = [0, -5, 1, 10, 10**6, held + 1, int(rng.integers(1, 5000))][choice]
        lines.append(OrderLine(iid, side, int(qty)))
    return lines
