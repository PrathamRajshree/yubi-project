"""Phase 1: holdings that the mandate calendar will make unsuitable are exited (and not bought)
one decision earlier. Only the mandate's horizon and the period count are used: no prices."""

from __future__ import annotations

from decimal import Decimal

from helpers import INSTRUMENTS, mandate, snapshot
from portfoguard.agents.allocation import (
    expiring_holdings,
    holdable,
    needs_rebalance,
    strategic_weights,
    target_weights,
)
from portfoguard.domain.types import PortfolioState

# BBB needs 36 months. Horizon 48: suitable through period 12, unsuitable from period 13.
M = mandate(horizon_months=48)


def test_holdable_looks_one_decision_ahead() -> None:
    bbb = INSTRUMENTS["BBB"]
    assert holdable(bbb, M, 11)
    assert not holdable(bbb, M, 12)  # still suitable at 12, but not at the next decision


def test_strategic_and_target_skip_an_instrument_that_ages_out_next_period() -> None:
    assert "BBB" in strategic_weights(M, snapshot(11), INSTRUMENTS, 11)
    assert "BBB" not in strategic_weights(M, snapshot(12), INSTRUMENTS, 12)
    state = PortfolioState(Decimal("5000.00"), {"BBB": 20})
    target = target_weights(state, snapshot(12), M, INSTRUMENTS, 12)
    assert target is not None
    assert target.get("BBB", Decimal(0)) == 0


def test_expiring_holding_forces_a_rebalance() -> None:
    state = PortfolioState(Decimal("5000.00"), {"BBB": 20})
    assert expiring_holdings(state, snapshot(11), M, INSTRUMENTS, 11) == []
    assert expiring_holdings(state, snapshot(12), M, INSTRUMENTS, 12) == ["BBB"]
    assert needs_rebalance(state, snapshot(12), M, INSTRUMENTS, 12, False)


def test_untradable_expiring_holding_is_not_reported_as_exitable() -> None:
    state = PortfolioState(Decimal("5000.00"), {"BBB": 20})
    snap = snapshot(12, tradable={"AAA", "GOV", "SIN"})
    assert expiring_holdings(state, snap, M, INSTRUMENTS, 12) == []


def test_cure_basket_also_exits_expiring_holdings() -> None:
    """If the rebalance is rejected or the solver fails, the sell-only fallback still exits
    what the calendar is about to make unsuitable."""
    from portfoguard.agents.allocation import cure_basket
    from portfoguard.domain.types import OrderLine, Side

    state = PortfolioState(Decimal("5000.00"), {"BBB": 20, "GOV": 10})
    lines = cure_basket(state, snapshot(12), M, INSTRUMENTS, 12)
    assert lines == [OrderLine("BBB", Side.SELL, 20)]
