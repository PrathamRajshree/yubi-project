"""Strategic water-fill: redistributes unplaceable weight without relaxing any limit."""

from __future__ import annotations

from decimal import Decimal

from helpers import INSTRUMENTS, mandate, snapshot
from portfoguard.agents.allocation import GROUP_BUFFER, POS_BUFFER, strategic_weights
from portfoguard.compliance.exposure import unsuitable_reason
from portfoguard.domain.types import Limits


def _check(weights: dict[str, Decimal], m) -> None:  # type: ignore[no-untyped-def]
    lim = m.limits
    assert sum(weights.values()) <= 1 - m.target_class_weights.get("cash", Decimal(0))
    sec: dict[str, Decimal] = {}
    cls: dict[str, Decimal] = {}
    for iid, w in weights.items():
        ins = INSTRUMENTS[iid]
        assert unsuitable_reason(ins, m, 0) is None
        assert w <= lim.max_position - POS_BUFFER
        sec[ins.sector] = sec.get(ins.sector, Decimal(0)) + w
        cls[ins.asset_class] = cls.get(ins.asset_class, Decimal(0)) + w
    assert all(v <= lim.max_sector - GROUP_BUFFER + Decimal("1e-12") for v in sec.values())
    assert all(
        v <= lim.class_caps.get(c, Decimal(0)) - GROUP_BUFFER + Decimal("1e-12")
        for c, v in cls.items()
    )


def test_unplaceable_class_weight_is_redistributed_within_limits() -> None:
    # Risk score 2: no equity is suitable (AAA is rated 3, BBB 4). The equity target must not
    # silently become cash if the bond can take it under its caps.
    lim = Limits(
        Decimal("0.80"),
        Decimal(1),
        {"equity": Decimal("0.6"), "bond": Decimal(1)},
        Decimal(1),
        Decimal(2),
    )
    m = mandate(
        risk_score=2,
        limits=lim,
        target_class_weights={
            "equity": Decimal("0.5"),
            "bond": Decimal("0.4"),
            "cash": Decimal("0.1"),
        },
    )
    w = strategic_weights(m, snapshot(), INSTRUMENTS, 0)
    _check(w, m)
    assert set(w) == {"GOV"}
    assert w["GOV"] == Decimal("0.79")  # position cap 0.80 minus buffer: the rest stays cash


def test_overflow_flows_to_other_suitable_instruments() -> None:
    m = mandate(target_class_weights={"equity": Decimal("0.9"), "cash": Decimal("0.1")})
    w = strategic_weights(m, snapshot(), INSTRUMENTS, 0)
    _check(w, m)
    # Equity capped at 0.60 - 0.02; the surplus reaches the zero-target bond class.
    assert sum(v for k, v in w.items() if INSTRUMENTS[k].asset_class == "equity") <= Decimal("0.58")
    assert w.get("GOV", Decimal(0)) > 0
    # AAA, BBB and GOV each stop at the 0.29 position cap: 0.87 placed, 0.03 stays cash.
    assert sum(w.values()) == Decimal("0.87")


def test_no_suitable_instrument_means_cash() -> None:
    m = mandate(allowed_classes=frozenset({"commodity"}))
    assert strategic_weights(m, snapshot(), INSTRUMENTS, 0) == {}
