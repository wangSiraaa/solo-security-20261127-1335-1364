"""Exact rational helpers shared by the external work-station side.

Every geometric quantity in the bench is kept as :class:`fractions.Fraction`,
so a challenge can be replayed bit-for-bit without floating point drift.  The
test bench never imports the geometry code; it only sees signed readings whose
canonical JSON encoding is defined here.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any, Iterable

JsonValue = Any


def frac(value: Any) -> Fraction:
    """Accept ints, Fractions, or canonical ``"p/q"`` / ``"p"`` strings."""
    if isinstance(value, Fraction):
        return value
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, str):
        return Fraction(value)
    raise TypeError(f"cannot interpret {value!r} as an exact rational")


def frac_json(value: Fraction) -> str:
    """Canonical wire encoding for a rational."""
    value = Fraction(value)
    if value.denominator == 1:
        return str(value.numerator)
    return f"{value.numerator}/{value.denominator}"


def frac_tuple_json(values: Iterable[Fraction]) -> list[str]:
    return [frac_json(Fraction(v)) for v in values]
