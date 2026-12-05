"""Phase 4: the return gap to the rebalanced baseline is split exactly into costs, idle cash,
implementation (drift band, whole units), the volatility ceiling, limits and suitability,
and a residual for intra-month trades. Confidence intervals are deterministic."""

from __future__ import annotations

import math

from portfoguard.quant.attribution import TERMS, ci95, period_terms

R = {"A": 0.04, "B": -0.02, "C": 0.01}


def test_terms_reconcile_exactly_with_the_realised_gap() -> None:
    t = period_terms(
        returns=R,
        held={"A": 0.30, "B": 0.40},  # post-trade weights; 30% cash
        strategic={"A": 0.5, "B": 0.3, "C": 0.2},
        target_vol={"A": 0.2, "B": 0.5, "C": 0.2},
        target_free={"A": 0.4, "B": 0.4, "C": 0.15},
        cost=0.001,
        realised=0.0031,
    )
    bench = 0.5 * 0.04 + 0.3 * -0.02 + 0.2 * 0.01
    assert set(t) == set(TERMS)
    assert math.isclose(sum(t.values()), 0.0031 - bench, abs_tol=1e-15)
    assert t["costs"] == -0.001


def test_a_portfolio_equal_to_the_baseline_has_no_gap_terms() -> None:
    s = {"A": 0.5, "B": 0.3, "C": 0.2}
    bench = sum(s[i] * R[i] for i in s)
    t = period_terms(R, s, s, s, s, 0.0, bench)
    assert all(abs(v) < 1e-15 for v in t.values()), t


def test_idle_cash_term_is_cash_above_the_baseline_valued_at_baseline_returns() -> None:
    s = {"A": 0.5, "B": 0.5}
    half = {"A": 0.25, "B": 0.25}  # same mix, half in cash
    t = period_terms(R, half, s, s, s, 0.0, 0.5 * (0.5 * 0.04 + 0.5 * -0.02))
    assert math.isclose(t["idle_cash"], -0.5 * (0.5 * 0.04 + 0.5 * -0.02))
    assert abs(t["vol_ceiling"]) < 1e-15 and abs(t["limits_suitability"]) < 1e-15


def test_ci95_is_deterministic_and_degenerate_for_constant_data() -> None:
    xs = [0.1, 0.12, 0.08, 0.15, 0.11, 0.09, 0.13, 0.1, 0.14, 0.07]
    a, b = ci95(xs), ci95(xs)
    assert a == b
    assert a["t_lo"] < a["mean"] < a["t_hi"]
    assert a["boot_lo"] < a["mean"] < a["boot_hi"]
    c = ci95([0.0] * 30)
    assert c["t_lo"] == c["t_hi"] == c["boot_lo"] == c["boot_hi"] == 0.0
