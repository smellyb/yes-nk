"""Plausible ranges for numbers read by OCR.

A value outside its range is refused, never guessed: the caller reads it
again or stops without spending anything.
"""

from __future__ import annotations


def pool_amount(
    amount: int,
    top: int,
    *,
    top_range: tuple[int, int] = (1, 999),
    amount_max: int | None = None,
) -> int | None:
    """``amount`` of an "amount/top" pool, or None when it cannot be real."""
    high = top if amount_max is None else amount_max
    if not top_range[0] <= top <= top_range[1] or not 0 <= amount <= high:
        return None
    return amount


def within(value: int | None, low: int, high: int) -> int | None:
    """``value`` when it lies in [low, high], else None."""
    if value is None or not low <= value <= high:
        return None
    return value


__all__ = ["pool_amount", "within"]
