"""Small-print rate cards: turn real engine meter integers into billable units.

The compositor already counts every physical action with integers:

* ``work_used`` increments once per declaration dispatch and once per cell paint;
* ``cell_writes`` increments once per painted cell.

A rate card is declarative data signed at purchase time.  It maps the meter of
one *attempt* (a real sandbox draw, including a failed trial whose private stage
is discarded, and including the approved substitution drawn afterwards) onto
non-negative billable units::

    units(attempt) = work_coefficient * work_used
                   + cell_coefficient * cell_writes
                   + dispatch_per_attempt

Every coefficient is a non-negative integer, so a billable amount is always an
integer and can be recomputed by anyone who can read the meter.  Swapping in
another card (or another font pack, whose glyphs draw different meter totals)
re-prices the same public order without changing the engine.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .canonical import canonical_hash


@dataclass(frozen=True)
class RateCard:
    """Public, machine-readable small print for one pricing regime."""

    card_id: str
    title: str
    work_coefficient: int = 1
    cell_coefficient: int = 0
    dispatch_per_attempt: int = 0

    def __post_init__(self) -> None:
        for name in ("work_coefficient", "cell_coefficient", "dispatch_per_attempt"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.units_per_attempt(work_used=0, cell_writes=0) < 0:
            raise ValueError("rate card must never produce negative units")

    def units_per_attempt(self, *, work_used: int, cell_writes: int) -> int:
        return (
            self.work_coefficient * work_used
            + self.cell_coefficient * cell_writes
            + self.dispatch_per_attempt
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_id": self.card_id,
            "title": self.title,
            "work_coefficient": self.work_coefficient,
            "cell_coefficient": self.cell_coefficient,
            "dispatch_per_attempt": self.dispatch_per_attempt,
            "metering": (
                "units = work_coefficient * sum(work_used over every attempt) "
                "+ cell_coefficient * sum(cell_writes over every attempt) "
                "+ dispatch_per_attempt * number_of_attempts; "
                "failed trial draws and substitution draws are counted"
            ),
        }


# Default small print: one unit per engine work point.  Under this card a glyph
# whose whole lock costs 3 work bills 3 units, and one costing 7 work bills 7.
WORK_POINT_CARD = RateCard(
    card_id="smallprint-work-v1",
    title="每机时工作点 1 单位（试画与替代字同计）",
    work_coefficient=1,
)

# Alternative small print priced on ink: one unit per cell actually painted,
# plus one flat unit per attempt.  Re-running the same order under this card
# recomputes the bill from the same meters and yields different totals.
INK_CELL_CARD = RateCard(
    card_id="smallprint-ink-v1",
    title="每写入格 1 单位，每次试画另收 1 单位",
    work_coefficient=0,
    cell_coefficient=1,
    dispatch_per_attempt=1,
)


def rate_card_fingerprint(card: RateCard) -> str:
    """Stable hash covering the pricing formula, used on every receipt."""

    return "rc_" + canonical_hash(
        {
            "card_id": card.card_id,
            "work_coefficient": card.work_coefficient,
            "cell_coefficient": card.cell_coefficient,
            "dispatch_per_attempt": card.dispatch_per_attempt,
        }
    )[:16]
