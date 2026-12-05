"""Typed messages exchanged by the agents in one client decision.

allocation -> Proposal -> risk -> RiskReview -> (accepted) compliance -> Verdict.
An objection from risk or a rejection from compliance goes back to allocation, which
produces a revised Proposal under a tighter Revision. Every message is logged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from portfoguard.domain.types import OrderLine


@dataclass(frozen=True)
class Objection:
    source: str  # "risk" or "compliance"
    code: str  # risk: POS/SEC/CLS/VOL/SUIT/CASH; compliance: a rule code
    subject: str  # instrument, sector, class or "portfolio"; "" if the rule names none
    detail: str


@dataclass(frozen=True)
class Revision:
    """How allocation constrains its next proposal. The default is the unconstrained proposal."""

    vol_scale: Decimal = Decimal(1)  # multiplies the volatility target
    freeze: frozenset[str] = frozenset()  # instruments whose weight may not increase
    step: Decimal = Decimal(1)  # fraction of the way from current weights to the target


@dataclass(frozen=True)
class Proposal:
    attempt: int
    lines: tuple[OrderLine, ...]
    revision: Revision
    note: str


@dataclass(frozen=True)
class RiskReview:
    attempt: int
    accepted: bool
    objections: tuple[Objection, ...] = ()


@dataclass(frozen=True)
class Verdict:
    attempt: int
    approved: bool
    failed_codes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Outcome:
    approved: bool
    attempts: int
    final: str  # approved | risk_veto | compliance_veto | no_proposal


@dataclass
class MessageLog:
    """Messages of one client for one day, in order."""

    rows: list[tuple[str, str, Any]] = field(default_factory=list)

    def record(self, agent: str, kind: str, body: Any) -> None:
        self.rows.append((agent, kind, to_json(body)))


def to_json(x: Any) -> Any:
    if isinstance(x, OrderLine):
        return [x.instrument_id, getattr(x.side, "value", str(x.side)), x.qty]
    if isinstance(x, Decimal):
        return str(x)
    if isinstance(x, (frozenset, set)):
        return sorted(to_json(v) for v in x)
    if isinstance(x, (list, tuple)):
        return [to_json(v) for v in x]
    if isinstance(x, dict):
        return {str(k): to_json(v) for k, v in sorted(x.items())}
    if hasattr(x, "__dataclass_fields__"):
        return {k: to_json(getattr(x, k)) for k in x.__dataclass_fields__}
    return x
