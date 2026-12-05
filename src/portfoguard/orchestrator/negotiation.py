"""Bounded negotiation between allocation, risk and compliance for one client decision.

The agents are passed in as functions, so the protocol is tested without a database.
Compliance keeps the final veto: nothing executes unless `submit` (the execution engine,
which runs the compliance kernel under the portfolio lock) approves it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace
from decimal import Decimal
from typing import Any

from portfoguard.domain.messages import Objection, Outcome, Proposal, Revision, RiskReview, Verdict

MAX_REVISIONS = 2  # at most 3 proposals per decision; then the caller's fallback runs
VOL_TIGHTEN = Decimal("0.9")
STEP_SHRINK = Decimal("0.5")
INSTRUMENT_KINDS = {"POS", "SUIT"}


def revise(rev: Revision, objections: Iterable[Objection]) -> Revision:
    """Tighten the next proposal in response to objections. Never loosens anything."""
    vol, freeze, step = rev.vol_scale, set(rev.freeze), rev.step
    for o in objections:
        if o.code in ("VOL", "R12_VOL_CEILING"):
            vol *= VOL_TIGHTEN
        elif o.code in INSTRUMENT_KINDS and o.subject:
            freeze.add(o.subject)
        else:  # group caps, turnover, cash or any other rule: trade less
            step *= STEP_SHRINK
    return replace(rev, vol_scale=vol, freeze=frozenset(freeze), step=step)


def negotiate(
    propose: Callable[[int, Revision], Proposal | None],
    review: Callable[[Proposal], RiskReview],
    submit: Callable[[Proposal], Verdict],
    record: Callable[[str, str, Any], None],
) -> Outcome:
    rev = Revision()
    for attempt in range(1, MAX_REVISIONS + 2):
        last = attempt > MAX_REVISIONS
        prop = propose(attempt, rev)
        record("allocation", "proposal", prop if prop else {"attempt": attempt, "lines": []})
        if prop is None or not prop.lines:
            return Outcome(False, attempt, "no_proposal")
        rv = review(prop)
        record("risk", "review", rv)
        if not rv.accepted:
            if last:
                return Outcome(False, attempt, "risk_veto")
            rev = revise(rev, rv.objections)
            continue
        verdict = submit(prop)
        record("compliance", "verdict", verdict)
        if verdict.approved:
            return Outcome(True, attempt, "approved")
        if last:
            return Outcome(False, attempt, "compliance_veto")
        rev = revise(rev, (Objection("compliance", c, "", "") for c in verdict.failed_codes))
    raise AssertionError("unreachable")
