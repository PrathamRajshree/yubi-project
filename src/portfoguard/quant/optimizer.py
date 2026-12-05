"""Constrained tracking optimiser (SLSQP, ~20 variables).

min (w-s)'(S + eta*I)(w-s) + zeta*(sum w - sum s)^2 + kappa * sum sqrt((w-w0)^2 + eps)
s.t. lo_i <= w_i <= hi_i ; sum(w) <= invest_max ; group sums <= caps ; w'Sw <= vol_cap^2
Cash is 1 - sum(w). The smoothed absolute value keeps the turnover penalty differentiable.
All inputs and outputs are floats; callers convert at the boundary.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from scipy.optimize import minimize

FloatArray = NDArray[np.float64]
ETA = 0.05
KAPPA = 0.002
ZETA = 1.0  # weight of the cash-tracking term
EPS = 1e-8
FEAS_TOL = 1e-7


@dataclass(frozen=True)
class Problem:
    s: FloatArray
    w0: FloatArray
    cov: FloatArray
    lo: FloatArray
    hi: FloatArray
    invest_max: float
    groups: Sequence[tuple[NDArray[np.intp], float]]
    vol_cap: float


def feasible(p: Problem, w: FloatArray) -> bool:
    if np.any(w < p.lo - FEAS_TOL) or np.any(w > p.hi + FEAS_TOL):
        return False
    if w.sum() > p.invest_max + FEAS_TOL:
        return False
    if any(w[idx].sum() > cap + FEAS_TOL for idx, cap in p.groups):
        return False
    return bool(w @ p.cov @ w <= p.vol_cap**2 + FEAS_TOL)


def solve(p: Problem) -> FloatArray | None:
    """Return optimal weights, or None if the solver fails or returns an infeasible point."""
    n = p.s.shape[0]
    q = p.cov + ETA * np.eye(n)

    # Cash is tracked too: (invested - strategic invested)^2. Without it, a binding volatility
    # ceiling scales every weight toward cash instead of substituting low-vol suitable assets.
    s_inv = float(p.s.sum())

    def f(w: FloatArray) -> float:
        d = w - p.s
        t = w - p.w0
        gap = w.sum() - s_inv
        return float(d @ q @ d + ZETA * gap * gap + KAPPA * np.sqrt(t * t + EPS).sum())

    def g(w: FloatArray) -> FloatArray:
        t = w - p.w0
        gap = w.sum() - s_inv
        return np.asarray(
            2 * q @ (w - p.s) + 2 * ZETA * gap + KAPPA * t / np.sqrt(t * t + EPS), dtype=np.float64
        )

    cons: list[dict[str, object]] = [
        {"type": "ineq", "fun": lambda w: p.invest_max - w.sum(), "jac": lambda w: -np.ones(n)},
        {
            "type": "ineq",
            "fun": lambda w: p.vol_cap**2 - w @ p.cov @ w,
            "jac": lambda w: -2 * p.cov @ w,
        },
    ]
    for idx, cap in p.groups:
        row = np.zeros(n)
        row[idx] = 1.0
        cons.append(
            {"type": "ineq", "fun": lambda w, r=row, c=cap: c - r @ w, "jac": lambda w, r=row: -r}
        )
    x0 = np.clip(np.minimum(p.s, p.w0), p.lo, p.hi)
    if not feasible(p, x0):
        x0 = p.lo.copy()
    res = minimize(
        f,
        x0,
        jac=g,
        bounds=list(zip(p.lo, p.hi, strict=True)),
        constraints=cons,
        method="SLSQP",
        options={"maxiter": 200, "ftol": 1e-10},
    )
    w = np.clip(np.asarray(res.x, dtype=np.float64), p.lo, p.hi)
    # Round before sizing so tiny float noise cannot change integer quantities across runs.
    w = np.round(w, 6)
    return w if feasible(p, w) else None
