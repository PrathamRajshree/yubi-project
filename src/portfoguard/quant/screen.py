"""Float pre-screen for the daily monitor (see orchestrator/screen.py)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np

# Far above float64 error on weights and variances (~1e-15) and far below any economic
# difference: a portfolio this close to a cap is handed to the exact Decimal check.
MARGIN = 1e-9


def inside_days(
    values: np.ndarray,
    cash: float,
    cov: np.ndarray,
    groups: Mapping[str, Sequence[int]],
    pos_cap: float,
    group_caps: Mapping[str, float],
    var_cap: float,
) -> np.ndarray:
    """For D days at once: True where every position, group and the variance is below its
    cap by MARGIN. values: D x H holding values; cov: D x H x H. NaN anywhere -> False."""
    nav = cash + values.sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        w = values / nav[:, None]
        ok = (nav > 0) & np.isfinite(w).all(axis=1)
        if w.shape[1]:
            ok &= np.nan_to_num(w, nan=np.inf).max(axis=1) <= pos_cap - MARGIN
        for g, members in groups.items():
            ok &= w[:, list(members)].sum(axis=1) <= group_caps[g] - MARGIN
        var = np.einsum("di,dij,dj->d", w, cov, w)
        ok &= np.isfinite(var) & (var <= var_cap - MARGIN)
    return np.asarray(ok, dtype=bool)
