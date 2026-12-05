"""Compliance kernel at its boundaries (no database)."""

from __future__ import annotations

from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from helpers import INSTRUMENTS, mandate, snapshot
from portfoguard.compliance.kernel import evaluate
from portfoguard.domain.basket import apply_fills, plan_fills
from portfoguard.domain.types import (
    CostModel,
    Decision,
    Limits,
    OrderLine,
    PortfolioState,
    Side,
)

FREE = CostModel(Decimal(0), Decimal(0), Decimal(0))
WIDE = Limits(
    Decimal(1), Decimal(1), {"equity": Decimal(1), "bond": Decimal(1)}, Decimal(5), Decimal(5)
)


def ev(
    pre: PortfolioState, lines: list[OrderLine], costs: CostModel = FREE, **m: object
) -> Decision:
    return evaluate(pre, lines, snapshot(), mandate(**m), INSTRUMENTS, 0, costs)


def buy(i: str, q: int) -> OrderLine:
    return OrderLine(i, Side.BUY, q)


def sell(i: str, q: int) -> OrderLine:
    return OrderLine(i, Side.SELL, q)


CASH = PortfolioState(Decimal("10000.00"))


def test_i2_position_limit_exact_boundary_approved() -> None:
    assert ev(CASH, [buy("AAA", 30)]).approved  # weight exactly 0.30


def test_i2_position_limit_plus_one_unit_rejected() -> None:
    d = ev(CASH, [buy("AAA", 31)])
    assert not d.approved and "R09_POSITION_LIMIT" in d.failed_codes


def test_i2_sector_and_class_limits() -> None:
    lim = Limits(
        Decimal(1),
        Decimal("0.40"),
        {"equity": Decimal("0.60"), "bond": Decimal(1)},
        Decimal(5),
        Decimal(5),
    )
    assert ev(CASH, [buy("AAA", 40)], limits=lim).approved
    assert "R10_SECTOR_LIMIT" in ev(CASH, [buy("AAA", 41)], limits=lim).failed_codes
    lim2 = Limits(
        Decimal(1),
        Decimal(1),
        {"equity": Decimal("0.60"), "bond": Decimal(1)},
        Decimal(5),
        Decimal(5),
    )
    d = ev(CASH, [buy("AAA", 40), buy("BBB", 41)], limits=lim2)  # 0.40 + 0.205 = 0.605
    assert "R11_CLASS_LIMIT" in d.failed_codes


def test_i2_volatility_ceiling() -> None:
    # Single asset with 20% vol at weight w has portfolio vol 0.2*w.
    lim = Limits(
        Decimal(1),
        Decimal(1),
        {"equity": Decimal(1), "bond": Decimal(1)},
        Decimal("0.10"),
        Decimal(5),
    )
    assert ev(CASH, [buy("AAA", 50)], limits=lim).approved  # vol exactly 0.10
    assert "R12_VOL_CEILING" in ev(CASH, [buy("AAA", 51)], limits=lim).failed_codes


def test_i3_cash_exactly_enough_approved_and_one_paisa_short_rejected() -> None:
    assert ev(CASH, [buy("GOV", 1000)], limits=WIDE).approved
    fee = CostModel(Decimal(0), Decimal(0), Decimal("0.01"))
    d = ev(CASH, [buy("GOV", 1000)], fee, limits=WIDE)
    assert not d.approved and "R13_CASH_NEGATIVE" in d.failed_codes


def test_i4_oversell_rejected() -> None:
    pre = PortfolioState(Decimal("100.00"), {"GOV": 10})
    assert ev(pre, [sell("GOV", 10)], limits=WIDE).approved
    assert "R14_OVERSELL" in ev(pre, [sell("GOV", 11)], limits=WIDE).failed_codes
    assert "R14_OVERSELL" in ev(pre, [sell("AAA", 1)], limits=WIDE).failed_codes


def test_i1_suitability_rules() -> None:
    assert "R06_BANNED_SECTOR" in ev(CASH, [buy("SIN", 1)]).failed_codes
    assert "R07_RISK_RATING" in ev(CASH, [buy("BBB", 1)], risk_score=3).failed_codes
    assert "R08_HORIZON" in ev(CASH, [buy("BBB", 1)], horizon_months=24).failed_codes
    d = ev(CASH, [buy("GOV", 1)], allowed_classes=frozenset({"equity"}))
    assert "R05_CLASS_NOT_ALLOWED" in d.failed_codes


def test_structural_rules_and_fail_closed() -> None:
    assert "R01_UNKNOWN_INSTRUMENT" in ev(CASH, [buy("NOPE", 1)]).failed_codes
    assert "R03_BAD_QUANTITY" in ev(CASH, [buy("GOV", 0)]).failed_codes
    assert "R03_BAD_QUANTITY" in ev(CASH, [buy("GOV", -3)]).failed_codes
    assert "R03_BAD_QUANTITY" in ev(CASH, [buy("GOV", True)]).failed_codes
    assert "R04_DUPLICATE_INSTRUMENT" in ev(CASH, [buy("GOV", 1), sell("GOV", 1)]).failed_codes
    assert "R00_EMPTY_BASKET" in ev(CASH, []).failed_codes
    halted = evaluate(
        CASH, [buy("GOV", 1)], snapshot(tradable={"AAA"}), mandate(), INSTRUMENTS, 0, FREE
    )
    assert "R02_NOT_TRADABLE" in halted.failed_codes
    # Held position with no mark at all: exposure cannot be measured -> reject, never approve.
    pre = PortfolioState(Decimal("100.00"), {"ZZZ": 1})
    d = evaluate(pre, [buy("GOV", 1)], snapshot(), mandate(), INSTRUMENTS, 0, FREE)
    assert not d.approved and d.failed_codes == ("R99_INTERNAL_ERROR",)


def test_cure_mode_allows_reduction_only() -> None:
    pre = PortfolioState(Decimal("6000.00"), {"AAA": 40})  # AAA weight 0.40 > 0.30
    partial = ev(pre, [sell("AAA", 5)])
    assert partial.approved and partial.cure_mode
    nothing = ev(pre, [buy("GOV", 10)])
    assert "R16_CURE_PROGRESS" in nothing.failed_codes
    worse = ev(pre, [sell("GOV", 0)])
    assert not worse.approved


def test_turnover_cap_exempts_sell_only() -> None:
    lim = Limits(
        Decimal(1),
        Decimal(1),
        {"equity": Decimal(1), "bond": Decimal(1)},
        Decimal(5),
        Decimal("0.5"),
    )
    assert "R15_TURNOVER" in ev(CASH, [buy("GOV", 501)], limits=lim).failed_codes
    pre = PortfolioState(Decimal(0), {"GOV": 1000})
    assert ev(pre, [sell("GOV", 900)], limits=lim).approved


# ---- property test: approval implies an independently recomputed clean post-state ----


def _independent_excess(state: PortfolioState, m) -> dict[str, Decimal]:  # type: ignore[no-untyped-def]
    marks = snapshot().marks
    total = state.cash + sum(marks[i] * q for i, q in state.positions.items())
    out: dict[str, Decimal] = {}
    if total <= 0:
        return out
    sec: dict[str, Decimal] = {}
    cls: dict[str, Decimal] = {}
    for i, q in state.positions.items():
        w = marks[i] * q / total
        ins = INSTRUMENTS[i]
        out["p" + i] = w - m.limits.max_position
        sec[ins.sector] = sec.get(ins.sector, Decimal(0)) + w
        cls[ins.asset_class] = cls.get(ins.asset_class, Decimal(0)) + w
    out |= {"s" + k: v - m.limits.max_sector for k, v in sec.items()}
    out |= {"c" + k: v - m.limits.class_caps.get(k, Decimal(0)) for k, v in cls.items()}
    return out


ids = st.sampled_from([*sorted(INSTRUMENTS), "FAKE"])
lines_st = st.lists(
    st.builds(OrderLine, ids, st.sampled_from(list(Side)), st.integers(-5, 400)), max_size=5
)


@settings(max_examples=400, deadline=None)
@given(
    cash=st.integers(0, 50_000),
    pos=st.dictionaries(st.sampled_from(sorted(INSTRUMENTS)), st.integers(0, 200), max_size=4),
    lines=lines_st,
    score=st.integers(1, 5),
    horizon=st.integers(1, 60),
    cap=st.integers(5, 100),
)
def test_i1_i2_property_approved_basket_is_clean(cash, pos, lines, score, horizon, cap) -> None:  # type: ignore[no-untyped-def]
    lim = Limits(
        Decimal(cap) / 100,
        Decimal(cap + 10) / 100,
        {"equity": Decimal("0.7"), "bond": Decimal(1)},
        Decimal(5),
        Decimal(5),
    )
    m = mandate(risk_score=score, horizon_months=horizon, limits=lim)
    pre = PortfolioState(Decimal(cash), {k: v for k, v in pos.items() if v})
    costs = CostModel(Decimal(3), Decimal(5), Decimal("1.00"))
    d = evaluate(pre, lines, snapshot(), m, INSTRUMENTS, 0, costs)
    if not d.approved:
        return
    post = apply_fills(pre, plan_fills(lines, snapshot(), costs))
    assert post.cash >= 0
    assert all(q >= 0 for q in post.positions.values())
    for line in lines:
        if line.side is Side.BUY:
            ins = INSTRUMENTS[line.instrument_id]
            assert ins.sector not in m.banned_sectors and ins.risk_rating <= score
            assert ins.min_horizon_months <= horizon and ins.asset_class in m.allowed_classes
    before = _independent_excess(pre, m)
    after = _independent_excess(post, m)
    for k, v in after.items():
        assert v <= max(before.get(k, Decimal(0)), Decimal(0))
