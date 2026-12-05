"""Independent risk-model recomputation for the verifier.

Implements the same model *specification* as the market agent (trailing 252-day daily log
returns, gaps forward-filled, 20% shrinkage to the diagonal, annualised by 252) but is coded
separately and shares no function with it, so a bug in one is not silently copied into the
other. Float maths lives here, in quant/, per the project rules.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np
from numpy.typing import NDArray

WINDOW_DAYS = 252
SHRINK = 0.2


def annual_covariance(prices: NDArray[np.float64], day: int) -> NDArray[np.float64]:
    """prices: (days, n) with NaN gaps; uses only rows <= day."""
    win = np.array(prices[max(0, day - WINDOW_DAYS) : day + 1], dtype=np.float64)
    win[~(np.isfinite(win) & (win > 0))] = np.nan
    # Forward-fill each column (vectorised): index of the last valid row so far.
    idx = np.where(np.isfinite(win), np.arange(win.shape[0])[:, None], 0)
    np.maximum.accumulate(idx, axis=0, out=idx)
    filled = win[idx, np.arange(win.shape[1])]
    complete = np.isfinite(filled).all(axis=1)
    start = int(np.argmax(complete)) if complete.any() else filled.shape[0]
    rets = np.diff(np.log(filled[start:]), axis=0)
    if rets.shape[0] < 2:
        return np.full((win.shape[1], win.shape[1]), np.nan)
    c = np.atleast_2d(np.cov(rets.T, ddof=1))
    return np.asarray(((1 - SHRINK) * c + SHRINK * np.diag(np.diag(c))) * 252.0, dtype=np.float64)


def portfolio_variance(
    weights: Mapping[str, float], ids: Sequence[str], cov: NDArray[np.float64]
) -> float:
    pos = {iid: k for k, iid in enumerate(ids)}
    w = np.zeros(len(ids))
    for iid, x in weights.items():
        w[pos[iid]] = x
    return float(w @ cov @ w)
