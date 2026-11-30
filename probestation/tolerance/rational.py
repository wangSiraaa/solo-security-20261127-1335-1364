"""Exact rational helpers: paper rounding, units, ordered comparison.

Everything here is integer/fraction arithmetic -- no float ever enters a
verdict.  The bench only deals in small integer test points and fractions, so
every result can be recomputed by hand and independently rerun.
"""

from __future__ import annotations

from fractions import Fraction


def nearest_integer(value: Fraction) -> int:
    """Round an exact rational to the integer the old paper card can print.

    Half away from zero (a fixed, documented tie rule).  Two different
    rationals may print the same integer -- that is exactly why the paper alone
    is not enough for the tolerance decision.
    """
    n, d = value.numerator, value.denominator
    q, r = divmod(abs(n), d)
    if 2 * r >= d:
        q += 1
    return q if n >= 0 else -q


class UnitTable:
    """Authorised exact unit names and conversion factors.

    ``factor(unit)`` is the *exact* rational that multiplies a value expressed
    in ``unit`` to obtain the standard unit.  Converting a limit through the
    inverse factor and comparing in the original unit therefore stays exact:
    no decimal rounding is introduced anywhere in the chain.
    """

    def __init__(self, standard_unit: str, factors: dict | None = None):
        self.standard_unit = standard_unit
        self._factors: dict[str, Fraction] = {standard_unit: Fraction(1)}
        for unit, factor in (factors or {}).items():
            self._factors[unit] = Fraction(factor)

    def declare(self, unit: str, factor) -> None:
        self._factors[unit] = Fraction(factor)

    def factor(self, unit: str) -> Fraction:
        if unit not in self._factors:
            raise KeyError(f"unit {unit!r} is not authorised")
        return self._factors[unit]

    def to_standard(self, value: Fraction, unit: str) -> Fraction:
        return value * self.factor(unit)

    def from_standard(self, standard_value: Fraction, unit: str) -> Fraction:
        return standard_value / self.factor(unit)

    def knows(self, unit: str) -> bool:
        return unit in self._factors


def within_upper(value: Fraction, limit: Fraction, inclusive: bool) -> bool:
    """Exact upper-bound comparison; equality policy comes from the order."""
    return value <= limit if inclusive else value < limit
