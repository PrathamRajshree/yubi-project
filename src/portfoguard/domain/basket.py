"""The effect of a basket on a portfolio. Compliance checks this result and execution writes
exactly this result, so the state that was approved is the state that is committed."""

from __future__ import annotations

from collections.abc import Sequence

from portfoguard.domain.money import BPS, money
from portfoguard.domain.types import CostModel, FillPlan, OrderLine, PortfolioState, Side, Snapshot


def plan_fills(
    lines: Sequence[OrderLine], snapshot: Snapshot, costs: CostModel
) -> tuple[FillPlan, ...]:
    """Price every line at today's mark. Caller must have validated instruments and qty."""
    plans: list[FillPlan] = []
    for no, line in enumerate(lines):
        price = snapshot.marks[line.instrument_id]
        notional = money(price * line.qty)
        bps = costs.commission_bps + costs.half_spread_bps * snapshot.spread_multiplier
        cost = money(notional * bps / BPS + costs.fixed_fee)
        if line.side is Side.BUY:
            cash_delta, qty_delta = -(notional + cost), line.qty
        else:
            cash_delta, qty_delta = notional - cost, -line.qty
        plans.append(
            FillPlan(
                no,
                line.instrument_id,
                line.side,
                line.qty,
                price,
                notional,
                cost,
                cash_delta,
                qty_delta,
            )
        )
    return tuple(plans)


def apply_fills(state: PortfolioState, plans: Sequence[FillPlan]) -> PortfolioState:
    """Post-trade state. May contain negative cash or quantities: compliance rejects those."""
    cash = state.cash
    positions = dict(state.positions)
    for p in plans:
        cash += p.cash_delta
        positions[p.instrument_id] = positions.get(p.instrument_id, 0) + p.qty_delta
    return PortfolioState(cash=cash, positions={k: v for k, v in positions.items() if v != 0})
