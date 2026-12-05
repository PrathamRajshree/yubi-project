"""Shared vocabulary. Immutable, no I/O, no floats except where noted as data passed through."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


@dataclass(frozen=True, slots=True)
class Instrument:
    id: str
    name: str
    asset_class: str
    sector: str
    issuer: str
    risk_rating: int  # 1 (safest) .. 5
    min_horizon_months: int


@dataclass(frozen=True, slots=True)
class Limits:
    max_position: Decimal  # max weight of one instrument in NAV
    max_sector: Decimal
    class_caps: Mapping[str, Decimal]  # hard upper caps; cash is never capped
    max_vol: Decimal  # annualised volatility ceiling
    max_turnover: Decimal  # traded notional / NAV per basket (sell-only baskets exempt)


@dataclass(frozen=True, slots=True)
class Mandate:
    client_id: str
    version: int
    effective_period: int
    risk_score: int
    horizon_months: int  # measured from period 0
    allowed_classes: frozenset[str]
    banned_sectors: frozenset[str]
    limits: Limits
    target_class_weights: Mapping[str, Decimal]  # soft strategic targets, incl. "cash"

    def remaining_horizon(self, period: int) -> int:
        return self.horizon_months - period


@dataclass(frozen=True, slots=True)
class Client:
    id: str
    name: str
    capital: Decimal
    mandates: tuple[Mandate, ...]  # sorted by effective_period

    def mandate_at(self, period: int) -> Mandate:
        current = self.mandates[0]
        for m in self.mandates:
            if m.effective_period <= period:
                current = m
        return current


@dataclass(frozen=True, slots=True)
class CostModel:
    commission_bps: Decimal
    half_spread_bps: Decimal
    fixed_fee: Decimal


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Market state at decision day `day` of `period`, built only from data dated <= day."""

    period: int
    day: int
    marks: Mapping[str, Decimal]  # last valid close for every instrument with history
    tradable: frozenset[str]  # fresh, positive, finite price today
    cov_ids: tuple[str, ...]
    cov: tuple[tuple[Decimal, ...], ...]  # annualised covariance, Decimal at the boundary
    spread_multiplier: Decimal = Decimal(1)


@dataclass(frozen=True, slots=True)
class PortfolioState:
    cash: Decimal
    positions: Mapping[str, int] = field(default_factory=dict)

    def qty(self, instrument_id: str) -> int:
        return self.positions.get(instrument_id, 0)


@dataclass(frozen=True, slots=True)
class OrderLine:
    instrument_id: str
    side: Side
    qty: int


@dataclass(frozen=True, slots=True)
class RuleResult:
    code: str
    passed: bool
    detail: str = ""


@dataclass(frozen=True, slots=True)
class Decision:
    approved: bool
    cure_mode: bool
    results: tuple[RuleResult, ...]

    @property
    def failed_codes(self) -> tuple[str, ...]:
        return tuple(r.code for r in self.results if not r.passed)


@dataclass(frozen=True, slots=True)
class FillPlan:
    line_no: int
    instrument_id: str
    side: Side
    qty: int
    price: Decimal
    notional: Decimal
    cost: Decimal
    cash_delta: Decimal
    qty_delta: int
