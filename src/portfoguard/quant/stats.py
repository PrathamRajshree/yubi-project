"""Covariance estimation and performance metrics (floats; callers convert at the boundary)."""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
from numpy.typing import NDArray

from portfoguard.quant.factor_model import TRADING_DAYS

FloatArray = NDArray[np.float64]
SHRINKAGE = 0.2  # fixed intensity toward the diagonal: stable with ~20 assets and 252 obs


def shrunk_covariance(prices: FloatArray, window: int = TRADING_DAYS) -> FloatArray:
    """Annualised covariance of daily log returns over the trailing window.

    `prices` holds only rows dated <= the decision day (caller slices), each column free of NaN.
    """
    p = prices[-(window + 1) :]
    r = np.diff(np.log(p), axis=0)
    if r.shape[0] < 2:
        raise ValueError("not enough history for covariance")
    sample = np.cov(r, rowvar=False, ddof=1).reshape(r.shape[1], r.shape[1])
    target = np.diag(np.diag(sample))
    cov = (1 - SHRINKAGE) * sample + SHRINKAGE * target
    return np.asarray(cov * TRADING_DAYS, dtype=np.float64)


def annualised_vol(monthly_returns: Sequence[float]) -> float:
    if len(monthly_returns) < 2:
        return 0.0
    return float(np.std(np.asarray(monthly_returns), ddof=1) * math.sqrt(12))


def sharpe(monthly_returns: Sequence[float], rf_annual: float) -> float:
    if len(monthly_returns) < 2:
        return 0.0
    ex = np.asarray(monthly_returns) - rf_annual / 12
    sd = float(np.std(ex, ddof=1))
    return 0.0 if sd == 0 else float(np.mean(ex) / sd * math.sqrt(12))


def max_drawdown(navs: Sequence[float]) -> float:
    peak = -math.inf
    worst = 0.0
    for v in navs:
        peak = max(peak, v)
        if peak > 0:
            worst = min(worst, v / peak - 1)
    return worst


def tracking_error(port: Sequence[float], bench: Sequence[float]) -> float:
    if len(port) < 2:
        return 0.0
    d = np.asarray(port) - np.asarray(bench)
    return float(np.std(d, ddof=1) * math.sqrt(12))


def percentile(values: Sequence[float], q: float) -> float:
    return float(np.percentile(np.asarray(values, dtype=np.float64), q)) if values else 0.0
