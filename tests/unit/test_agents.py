"""Phase 3: agents exchange typed messages. Risk can challenge a proposal, allocation revises
a bounded number of times, compliance keeps the final veto, and every message is logged."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from helpers import INSTRUMENTS, mandate, snapshot
from portfoguard.agents.risk import review_basket
from portfoguard.domain.messages import Objection, Proposal, Revision, RiskReview, Verdict
from portfoguard.domain.types import Limits, OrderLine, PortfolioState, Side
from portfoguard.orchestrator.negotiation import MAX_REVISIONS, negotiate, revise

LINE = (OrderLine("GOV", Side.BUY, 1),)


class Script:
    """Scripted agents: risk and compliance answers are queued per attempt."""

    def __init__(self, risk: list[bool], comp: list[bool]) -> None:
        self.risk, self.comp = list(risk), list(comp)
        self.log: list[tuple[str, str, Any]] = []
        self.revisions: list[Revision] = []
        self.submitted: list[int] = []

    def propose(self, attempt: int, rev: Revision) -> Proposal:
        self.revisions.append(rev)
        return Proposal(attempt, LINE, rev, "test")

    def review(self, p: Proposal) -> RiskReview:
        ok = self.risk.pop(0)
        obj = () if ok else (Objection("risk", "VOL", "portfolio", "too volatile"),)
        return RiskReview(p.attempt, ok, obj)

    def submit(self, p: Proposal) -> Verdict:
        self.submitted.append(p.attempt)
        ok = self.comp.pop(0)
        return Verdict(p.attempt, ok, () if ok else ("R12_VOL_CEILING",))

    def record(self, agent: str, kind: str, body: Any) -> None:
        self.log.append((agent, kind, body))

    def run(self) -> Any:
        return negotiate(self.propose, self.review, self.submit, self.record)


def test_first_proposal_accepted_goes_straight_to_compliance() -> None:
    s = Script(risk=[True], comp=[True])
    out = s.run()
    assert out.approved and out.attempts == 1 and out.final == "approved"
    assert [(a, k) for a, k, _ in s.log] == [
        ("allocation", "proposal"),
        ("risk", "review"),
        ("compliance", "verdict"),
    ]


def test_risk_challenge_makes_allocation_revise_before_compliance_sees_it() -> None:
    s = Script(risk=[False, True], comp=[True])
    out = s.run()
    assert out.approved and out.attempts == 2
    assert s.submitted == [2]  # the challenged proposal never reached compliance
    assert s.revisions[1].vol_scale < s.revisions[0].vol_scale


def test_compliance_rejection_triggers_a_revision_and_keeps_the_veto() -> None:
    s = Script(risk=[True, True], comp=[False, True])
    out = s.run()
    assert out.approved and out.attempts == 2 and s.submitted == [1, 2]
    s = Script(risk=[True] * 9, comp=[False] * 9)
    out = s.run()
    assert not out.approved and out.final == "compliance_veto"
    assert len(s.submitted) == MAX_REVISIONS + 1  # bounded


def test_risk_that_never_agrees_ends_in_a_bounded_veto() -> None:
    s = Script(risk=[False] * 9, comp=[])
    out = s.run()
    assert not out.approved and out.final == "risk_veto"
    assert out.attempts == MAX_REVISIONS + 1 and s.submitted == []


def test_revise_tightens_from_objections() -> None:
    r0 = Revision()
    r1 = revise(
        r0, (Objection("risk", "POS", "AAA", ""), Objection("risk", "VOL", "portfolio", ""))
    )
    assert "AAA" in r1.freeze and r1.vol_scale < r0.vol_scale
    r2 = revise(r1, (Objection("compliance", "R15_TURNOVER", "", ""),))
    assert r2.step < r1.step


def test_risk_objects_to_a_basket_that_raises_vol_past_its_buffer() -> None:
    # Single 20%-vol asset. Ceiling 6%: 0.30 weight -> 6.0% vol, inside the hard ceiling but
    # above the 95% buffer the risk agent aims for.
    m = mandate(
        limits=Limits(
            Decimal(1),
            Decimal(1),
            {"equity": Decimal(1), "bond": Decimal(1)},
            Decimal("0.06"),
            Decimal(5),
        )
    )
    cash = PortfolioState(Decimal("10000.00"))
    big = [OrderLine("AAA", Side.BUY, 29)]
    small = [OrderLine("AAA", Side.BUY, 20)]
    rv = review_basket(cash, big, snapshot(), m, INSTRUMENTS, 0)
    assert not rv.accepted and {o.code for o in rv.objections} == {"VOL"}
    assert review_basket(cash, small, snapshot(), m, INSTRUMENTS, 0).accepted


def test_risk_does_not_object_to_a_basket_that_reduces_an_existing_excess() -> None:
    m = mandate(
        limits=Limits(
            Decimal("0.30"),
            Decimal(1),
            {"equity": Decimal(1), "bond": Decimal(1)},
            Decimal(5),
            Decimal(5),
        )
    )
    pre = PortfolioState(Decimal("6000.00"), {"AAA": 40})  # 40% against a 30% cap
    assert review_basket(
        pre, [OrderLine("AAA", Side.SELL, 5)], snapshot(), m, INSTRUMENTS, 0
    ).accepted
