"""Return-gap attribution against the monthly-rebalanced baseline, and confidence intervals.

Per month, with post-trade risky weights h (cash w_c = 1 - sum h), baseline strategic weights
s (cash s_c), asset returns r, and two counterfactual optimiser targets computed on the same
state (one with the volatility ceiling, one without it; neither is traded):

  realised - baseline = costs + idle_cash + implementation + vol_ceiling + limits_suitability
                        + residual
  costs              = -cost / NAV
  idle_cash          = (s_c - w_c) * R(u)                  cash above the baseline's, valued
                                                           at the baseline's risky return
  implementation     = (1 - w_c) * (R(v) - R(t_vol))       drift band, whole units, buffers
  vol_ceiling        = (1 - w_c) * (R(t_vol) - R(t_free))  what the ceiling changes in the mix
  limits_suitability = (1 - w_c) * (R(t_free) - R(u))      caps, suitability, horizon exits
  residual           = whatever is left (intra-month monitor trades, cost/NAV timing)

where u, v, t_* are the weights normalised to sum to one (risky mix only) and R(x) = sum x r.
The identity holds exactly by construction; the split is a standard sequential attribution,
so the order of the steps matters and is stated, not hidden.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np
from scipy import stats

TERMS = ("costs", "idle_cash", "implementation", "vol_ceiling", "limits_suitability", "residual")


def _mix_return(w: Mapping[str, float], r: Mapping[str, float]) -> float:
    total = sum(w.values())
    if total <= 0:
        return 0.0
    return sum(w[i] * r.get(i, 0.0) for i in sorted(w)) / total


def period_terms(
    returns: Mapping[str, float],
    held: Mapping[str, float],
    strategic: Mapping[str, float],
    target_vol: Mapping[str, float],
    target_free: Mapping[str, float],
    cost: float,
    realised: float,
) -> dict[str, float]:
    s_inv = sum(strategic.values())
    w_inv = sum(held.values())
    r_u = _mix_return(strategic, returns)
    bench = s_inv * r_u
    r_h, r_v, r_f = (_mix_return(x, returns) for x in (held, target_vol, target_free))
    t = {
        "costs": -cost,
        "idle_cash": ((1 - s_inv) - (1 - w_inv)) * r_u,
        "implementation": w_inv * (r_h - r_v),
        "vol_ceiling": w_inv * (r_v - r_f),
        "limits_suitability": w_inv * (r_f - r_u),
    }
    t["residual"] = realised - bench - sum(t.values())
    return t


def ci95(xs: Sequence[float], resamples: int = 10_000, seed: int = 20261206) -> dict[str, float]:
    """Mean with a Student-t interval and a seeded percentile-bootstrap interval."""
    a = np.asarray(xs, dtype=float)
    n = a.size
    mean = float(a.mean())
    sd = float(a.std(ddof=1)) if n > 1 else 0.0
    half = float(stats.t.ppf(0.975, n - 1)) * sd / np.sqrt(n) if n > 1 and sd > 0 else 0.0
    rng = np.random.Generator(np.random.PCG64(seed))
    boots = a[rng.integers(0, n, size=(resamples, n))].mean(axis=1)
    lo, hi = np.percentile(boots, [2.5, 97.5])
    return {
        "n": n,
        "mean": round(mean, 6),
        "sd": round(sd, 6),
        "t_lo": round(mean - half, 6),
        "t_hi": round(mean + half, 6),
        "boot_lo": round(float(lo), 6),
        "boot_hi": round(float(hi), 6),
    }
