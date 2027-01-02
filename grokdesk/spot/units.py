"""Token constants and exact integer unit conversions (no floats)."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
SOL_DECIMALS = 9
USDC_DECIMALS = 6
LAMPORTS_PER_SOL = 10 ** SOL_DECIMALS
MICRO_PER_USDC = 10 ** USDC_DECIMALS


class UnitError(ValueError):
    pass


def to_base(amount: str | int | Decimal, decimals: int) -> int:
    """Convert a human amount ("5", "0.25") to integer base units.

    Rejects floats, non-finite values, negatives, zero and anything more
    precise than the token supports, rather than rounding silently.
    """
    if isinstance(amount, float):
        raise UnitError("pass amounts as strings, not floats")
    try:
        d = Decimal(str(amount).strip())
    except InvalidOperation as exc:
        raise UnitError(f"not a number: {amount!r}") from exc
    if not d.is_finite() or d <= 0:
        raise UnitError(f"amount must be a positive finite number: {amount!r}")
    scaled = d.scaleb(decimals)
    if scaled != scaled.to_integral_value():
        raise UnitError(f"{amount!r} has more than {decimals} decimal places")
    return int(scaled)


def from_base(units: int, decimals: int) -> Decimal:
    return Decimal(int(units)).scaleb(-decimals)


def usdc(units: int) -> str:
    return f"{from_base(units, USDC_DECIMALS):.6f}"


def sol(units: int) -> str:
    return f"{from_base(units, SOL_DECIMALS):.9f}"


def lamports_to_micro_usdc(lamports: int, micro_usdc_per_sol: int) -> int:
    """Value `lamports` at a price expressed in micro-USDC per 1 SOL (floor)."""
    return lamports * micro_usdc_per_sol // LAMPORTS_PER_SOL
