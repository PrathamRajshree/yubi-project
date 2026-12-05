"""Phase 4 optimisation: the float pre-screen used by the daily monitor may only skip the exact
Decimal check when the portfolio is clearly inside every limit. It must never hide a breach."""

from __future__ import annotations

from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from helpers import INSTRUMENTS, mandate, snapshot
from portfoguard.compliance.exposure import excess, violations
from portfoguard.domain.types import Limits, PortfolioState
from portfoguard.orchestrator.screen import DayBlock, clear_days

LIM = Limits(
    Decimal("0.30"),
    Decimal("0.40"),
    {"equity": Decimal("0.60"), "bond": Decimal("1.00")},
    Decimal("0.10"),
    Decimal(2),
)


@settings(max_examples=400, deadline=None)
@given(
    cash=st.integers(0, 20_000),
    aaa=st.integers(0, 60),
    bbb=st.integers(0, 120),
    gov=st.integers(0, 1500),
)
def test_screen_never_hides_a_breach(cash: int, aaa: int, bbb: int, gov: int) -> None:
    m = mandate(limits=LIM)
    snap = snapshot()
    state = PortfolioState(Decimal(cash), {"AAA": aaa, "BBB": bbb, "GOV": gov})
    if clear_days(state, DayBlock.of([snap]), m, INSTRUMENTS, 0)[0]:
        assert not violations(excess(state, snap, m, INSTRUMENTS, 0))


def test_screen_defers_at_the_exact_limit_and_on_unsuitable_holdings() -> None:
    m = mandate(limits=LIM)
    block = DayBlock.of([snapshot(), snapshot(marks={"AAA": Decimal("100.0000")})])
    at_cap = PortfolioState(Decimal("7000.00"), {"AAA": 30})  # exactly 30%
    assert not clear_days(at_cap, block, m, INSTRUMENTS, 0).any()
    banned = PortfolioState(Decimal("9000.00"), {"SIN": 1})
    assert not clear_days(banned, block, m, INSTRUMENTS, 0).any()
    calm = PortfolioState(Decimal("9000.00"), {"GOV": 10})
    # Day 2 has no GOV price: the screen must defer to the exact check that day.
    assert clear_days(calm, block, m, INSTRUMENTS, 0).tolist() == [True, False]
