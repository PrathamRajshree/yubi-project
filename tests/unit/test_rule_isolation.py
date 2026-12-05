"""One targeted case per compliance rule.

For every rule there is a basket that the rule must reject (`test_rule_fires`): that test fails
as soon as the rule alone is disabled or deleted, because its code is then missing from the
decision. `test_rule_disabled_outcome` pins what happens with only that rule switched off:
either the basket is approved (the rule is the sole guard in the kernel) or a named backup
layer still rejects it. Backups outside the kernel are listed in BACKUP_OUTSIDE_KERNEL.
R17/R18 are execution-engine gates and are tested against PostgreSQL in
tests/invariants/test_state_invariants.py.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal

import pytest

from helpers import INSTRUMENTS, mandate, snapshot
from portfoguard.compliance.kernel import evaluate
from portfoguard.domain.types import (
    CostModel,
    Decision,
    Limits,
    Mandate,
    OrderLine,
    PortfolioState,
    Side,
    Snapshot,
)

FREE = CostModel(Decimal(0), Decimal(0), Decimal(0))
# Limits loose enough that only the rule under test can bind.
LOOSE = Limits(
    Decimal(2), Decimal(2), {"equity": Decimal(2), "bond": Decimal(2)}, Decimal(5), Decimal(5)
)
CASH = PortfolioState(Decimal("10000.00"))


def buy(i: str, q: int) -> OrderLine:
    return OrderLine(i, Side.BUY, q)


def sell(i: str, q: int) -> OrderLine:
    return OrderLine(i, Side.SELL, q)


@dataclass
class Case:
    lines: list[OrderLine]
    pre: PortfolioState = CASH
    m: Mandate = field(default_factory=lambda: mandate(limits=LOOSE))
    snap: Snapshot = field(default_factory=snapshot)
    costs: CostModel = FREE
    base_disabled: frozenset[str] = frozenset()  # rules off in both runs (see R20)
    # With only this rule disabled: None = approved, else the codes that still reject.
    backup: frozenset[str] | None = None

    def run(self, disabled: frozenset[str] = frozenset()) -> Decision:
        return evaluate(
            self.pre,
            self.lines,
            self.snap,
            self.m,
            INSTRUMENTS,
            0,
            self.costs,
            self.base_disabled | disabled,
        )


def lim(**kw: object) -> Limits:
    base = dict(
        max_position=LOOSE.max_position,
        max_sector=LOOSE.max_sector,
        class_caps=dict(LOOSE.class_caps),
        max_vol=LOOSE.max_vol,
        max_turnover=LOOSE.max_turnover,
    )
    base.update(kw)
    return Limits(**base)  # type: ignore[arg-type]


SUIT = frozenset({"R19_UNSUITABLE_HOLDING"})

CASES: dict[str, Callable[[], Case]] = {
    "R00_EMPTY_BASKET": lambda: Case([]),
    # R01 off: the kernel then looks up an unknown id, raises, and fails closed with R99.
    "R01_UNKNOWN_INSTRUMENT": lambda: Case(
        [buy("ZZZ", 1)], backup=frozenset({"R99_INTERNAL_ERROR"})
    ),
    "R02_NOT_TRADABLE": lambda: Case([buy("AAA", 1)], snap=snapshot(tradable={"BBB", "GOV"})),
    "R03_BAD_QUANTITY": lambda: Case([buy("AAA", 0)]),
    "R04_DUPLICATE_INSTRUMENT": lambda: Case([buy("AAA", 1), buy("AAA", 1)]),
    # Buy-time suitability (R05-R08) is backed by R19: the post-trade state holds an
    # unsuitable instrument, which is a violation of its full weight.
    "R05_CLASS_NOT_ALLOWED": lambda: Case(
        [buy("GOV", 1)], m=mandate(limits=LOOSE, allowed_classes=frozenset({"equity"})), backup=SUIT
    ),
    "R06_BANNED_SECTOR": lambda: Case([buy("SIN", 1)], backup=SUIT),
    "R07_RISK_RATING": lambda: Case(
        [buy("BBB", 1)], m=mandate(limits=LOOSE, risk_score=3), backup=SUIT
    ),
    "R08_HORIZON": lambda: Case(
        [buy("BBB", 1)], m=mandate(limits=LOOSE, horizon_months=24), backup=SUIT
    ),
    "R09_POSITION_LIMIT": lambda: Case(
        [buy("AAA", 31)], m=mandate(limits=lim(max_position=Decimal("0.30")))
    ),
    "R10_SECTOR_LIMIT": lambda: Case(
        [buy("AAA", 41)], m=mandate(limits=lim(max_sector=Decimal("0.40")))
    ),
    "R11_CLASS_LIMIT": lambda: Case(
        [buy("AAA", 31)],
        m=mandate(limits=lim(class_caps={"equity": Decimal("0.30"), "bond": Decimal(2)})),
    ),
    # Single asset at 20% vol: weight 0.26 -> portfolio vol 0.052 > 0.05.
    "R12_VOL_CEILING": lambda: Case(
        [buy("AAA", 26)], m=mandate(limits=lim(max_vol=Decimal("0.05")))
    ),
    "R13_CASH_NEGATIVE": lambda: Case([buy("GOV", 1001)]),  # 10,010 > 10,000
    # R14 off in the kernel: the post-state then holds -1 AAA, whose negative weight the
    # suitability excess (-w for a suitable holding) reads as a violation, so R19 rejects.
    # Outside the kernel the engine refuses to sell an unheld line and holding.qty has
    # CHECK (qty >= 0).
    "R14_OVERSELL": lambda: Case([sell("AAA", 1)], backup=SUIT),
    "R15_TURNOVER": lambda: Case(
        [buy("AAA", 11)], m=mandate(limits=lim(max_turnover=Decimal("0.10")))
    ),
    # Pre-state 40% AAA against a 30% cap; a basket that cures nothing.
    "R16_CURE_PROGRESS": lambda: Case(
        [buy("GOV", 1)],
        pre=PortfolioState(Decimal("6000.00"), {"AAA": 40}),
        m=mandate(limits=lim(max_position=Decimal("0.30"))),
    ),
    # R19 alone: buying an unsuitable instrument is stopped earlier by R05-R08, so the case
    # is a basket whose costs shrink NAV and make an existing banned holding (SIN, 20%)
    # heavier, while it cures something else (AAA 40% -> 39% against a 30% cap) so R16 is quiet.
    "R19_UNSUITABLE_HOLDING": lambda: Case(
        [sell("AAA", 1)],
        pre=PortfolioState(Decimal("4000.00"), {"AAA": 40, "SIN": 100}),
        m=mandate(limits=lim(max_position=Decimal("0.30"))),
        costs=CostModel(Decimal("3"), Decimal("5"), Decimal(0)),
    ),
    # NAV <= 0 is only reachable through a basket once R13 is off (cash >= 0 and positive marks
    # imply NAV >= 0), so R13 is disabled in both runs: a fixed fee drives NAV below zero.
    "R20_NAV_NON_POSITIVE": lambda: Case(
        [buy("GOV", 1)],
        pre=PortfolioState(Decimal("10.00")),
        costs=CostModel(Decimal(0), Decimal(0), Decimal("100")),
        base_disabled=frozenset({"R13_CASH_NEGATIVE"}),
    ),
}

BACKUP_OUTSIDE_KERNEL = {
    "R03_BAD_QUANTITY": "fill.qty CHECK (qty > 0): the insert fails, the transaction rolls back",
    "R14_OVERSELL": "engine guard 'sell of unheld' + holding.qty CHECK (qty >= 0)",
    "R13_CASH_NEGATIVE": "portfolio.cash CHECK (cash >= 0)",
}


@pytest.mark.parametrize("code", sorted(CASES))
def test_rule_fires(code: str) -> None:
    d = CASES[code]().run()
    assert not d.approved
    assert code in d.failed_codes, d.failed_codes


@pytest.mark.parametrize("code", sorted(CASES))
def test_rule_disabled_outcome(code: str) -> None:
    case = CASES[code]()
    d = case.run(frozenset({code}))
    assert code not in d.failed_codes
    if case.backup is None:
        assert d.approved, (code, d.failed_codes)  # this rule is the kernel's only guard here
    else:
        assert not d.approved
        assert case.backup <= set(d.failed_codes), (code, d.failed_codes)


def test_kernel_exception_fails_closed_with_r99() -> None:
    """R99 cannot be disabled: any exception inside the kernel is a rejection."""
    broken = Snapshot(0, 252, {"AAA": Decimal(100)}, frozenset({"AAA"}), ("AAA",), ())  # no cov row
    d = evaluate(CASH, [buy("AAA", 1)], broken, mandate(limits=LOOSE), INSTRUMENTS, 0, FREE)
    assert not d.approved and d.failed_codes == ("R99_INTERNAL_ERROR",)


def test_every_kernel_rule_has_a_targeted_case() -> None:
    import inspect

    from portfoguard.compliance import exposure, kernel

    src = inspect.getsource(kernel) + inspect.getsource(exposure)
    import re

    codes = set(re.findall(r"R\d\d_[A-Z_]+", src)) - {"R99_INTERNAL_ERROR"}
    assert codes <= set(CASES), sorted(codes - set(CASES))
