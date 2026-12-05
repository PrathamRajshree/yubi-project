"""Compliance kernel: decides whether a basket may execute against a locked portfolio state.

Pure function of (pre-state, basket, snapshot, mandate). Fails closed: any exception rejects.
Evaluates the FINAL post-basket state including costs, never line by line.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal

from portfoguard.compliance.exposure import ExcessKey, excess, nav, unsuitable_reason
from portfoguard.domain.basket import apply_fills, plan_fills
from portfoguard.domain.types import (
    CostModel,
    Decision,
    Instrument,
    Mandate,
    OrderLine,
    PortfolioState,
    RuleResult,
    Side,
    Snapshot,
)

LIMIT_RULE = {
    "POS": "R09_POSITION_LIMIT",
    "SEC": "R10_SECTOR_LIMIT",
    "CLS": "R11_CLASS_LIMIT",
    "VOL": "R12_VOL_CEILING",
    "SUIT": "R19_UNSUITABLE_HOLDING",
    "NAV": "R20_NAV_NON_POSITIVE",
}

# Bump when rule semantics change; stored with every decision.
POLICY_VERSION = "2026-12-06.1"
POLICY_HASH = hashlib.sha256(POLICY_VERSION.encode()).hexdigest()[:16]

Kernel = Callable[..., Decision]


def _fail(code: str, detail: str) -> RuleResult:
    return RuleResult(code, False, detail)


def _structural(
    lines: Sequence[OrderLine], snapshot: Snapshot, instruments: Mapping[str, Instrument]
) -> list[RuleResult]:
    out: list[RuleResult] = []
    seen: set[str] = set()
    for n, line in enumerate(lines):
        iid = line.instrument_id
        if iid not in instruments:
            out.append(_fail("R01_UNKNOWN_INSTRUMENT", f"line {n}: {iid}"))
            continue
        if iid not in snapshot.tradable or iid not in snapshot.marks:
            out.append(_fail("R02_NOT_TRADABLE", f"line {n}: {iid}"))
        # bool is an int subclass; reject it explicitly.
        if type(line.qty) is not int or line.qty <= 0:
            out.append(_fail("R03_BAD_QUANTITY", f"line {n}: {line.qty!r}"))
        if not isinstance(line.side, Side):
            out.append(_fail("R03_BAD_QUANTITY", f"line {n}: side {line.side!r}"))
        if iid in seen:
            out.append(_fail("R04_DUPLICATE_INSTRUMENT", f"line {n}: {iid}"))
        seen.add(iid)
    if not lines:
        out.append(_fail("R00_EMPTY_BASKET", "no lines"))
    return out


def evaluate(
    pre: PortfolioState,
    lines: Sequence[OrderLine],
    snapshot: Snapshot,
    mandate: Mandate,
    instruments: Mapping[str, Instrument],
    period: int,
    costs: CostModel,
    disabled_rules: frozenset[str] = frozenset(),
) -> Decision:
    """`disabled_rules` exists only for the mutation test, which proves the verifier notices."""
    try:
        return _evaluate(pre, lines, snapshot, mandate, instruments, period, costs, disabled_rules)
    except Exception as e:  # fail closed: an error is a rejection, never an approval
        return Decision(False, False, (_fail("R99_INTERNAL_ERROR", type(e).__name__),))


def _evaluate(
    pre: PortfolioState,
    lines: Sequence[OrderLine],
    snapshot: Snapshot,
    mandate: Mandate,
    instruments: Mapping[str, Instrument],
    period: int,
    costs: CostModel,
    disabled: frozenset[str],
) -> Decision:
    results = [r for r in _structural(lines, snapshot, instruments) if r.code not in disabled]
    if results:
        return Decision(False, False, tuple(results))

    for n, line in enumerate(lines):
        if line.side is Side.BUY:
            reason = unsuitable_reason(instruments[line.instrument_id], mandate, period)
            if reason and reason not in disabled:
                results.append(_fail(reason, f"line {n}: buy {line.instrument_id}"))

    plans = plan_fills(lines, snapshot, costs)
    post = apply_fills(pre, plans)
    if post.cash < 0 and "R13_CASH_NEGATIVE" not in disabled:
        results.append(_fail("R13_CASH_NEGATIVE", f"post cash {post.cash}"))
    for iid, q in sorted(post.positions.items()):
        if q < 0 and "R14_OVERSELL" not in disabled:
            results.append(_fail("R14_OVERSELL", f"{iid}: post qty {q}"))
    if results:
        return Decision(False, False, tuple(results))

    pre_nav = nav(pre, snapshot.marks)
    traded = sum((p.notional for p in plans), Decimal(0))
    sell_only = all(p.side is Side.SELL for p in plans)
    if (
        not sell_only
        and pre_nav > 0
        and traded / pre_nav > mandate.limits.max_turnover
        and "R15_TURNOVER" not in disabled
    ):
        results.append(_fail("R15_TURNOVER", f"turnover {traded / pre_nav:.4f}"))

    pre_ex = excess(pre, snapshot, mandate, instruments, period)
    post_ex = excess(post, snapshot, mandate, instruments, period)
    cure_mode = any(v > 0 for v in pre_ex.values())
    keys: list[ExcessKey] = sorted(set(pre_ex) | set(post_ex))
    improved = False
    for k in keys:
        before = max(pre_ex.get(k, Decimal(0)), Decimal(0))
        after = max(post_ex.get(k, Decimal(0)), Decimal(0))
        code = LIMIT_RULE[k[0]]
        if code in disabled:
            continue
        # Trade-induced breach: the post-state violates a limit more than the pre-state did.
        if after > before:
            results.append(_fail(code, f"{k[1]}: {before:.6f} -> {after:.6f}"))
        elif after < before:
            improved = True
    if cure_mode and not improved and "R16_CURE_PROGRESS" not in disabled:
        results.append(_fail("R16_CURE_PROGRESS", "pre-state in breach and basket cures nothing"))

    if results:
        return Decision(False, cure_mode, tuple(results))
    return Decision(True, cure_mode, (RuleResult("ALL", True, f"{len(lines)} lines"),))
