"""Money arithmetic. Every amount is a Decimal; rounding is explicit and half-even."""

from __future__ import annotations

from decimal import ROUND_FLOOR, ROUND_HALF_EVEN, Decimal

CENT = Decimal("0.01")
PRICE_TICK = Decimal("0.0001")
BPS = Decimal("10000")
ZERO = Decimal("0")


def money(value: Decimal | int | str) -> Decimal:
    """Round to paisa (2 dp), banker's rounding."""
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_EVEN)


def price_from_float(value: float) -> Decimal:
    """The float to Decimal boundary for prices: via repr, then 4 dp half-even."""
    return Decimal(repr(value)).quantize(PRICE_TICK, rounding=ROUND_HALF_EVEN)


def floor_units(value: Decimal, price: Decimal) -> int:
    """Whole units affordable for `value` at `price`; never rounds up."""
    if price <= 0:
        raise ValueError("price must be positive")
    return int((value / price).to_integral_value(rounding=ROUND_FLOOR))
