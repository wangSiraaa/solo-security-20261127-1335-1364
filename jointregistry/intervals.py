"""Discrete, half-open integer intervals [start, end)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional


@dataclass(frozen=True)
class Interval:
    start: int
    end: int

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise ValueError(f"inverted interval: {self.start}..{self.end}")

    @property
    def is_empty(self) -> bool:
        return self.start == self.end

    def slots(self) -> range:
        return range(self.start, self.end)

    def intersect(self, other: "Interval") -> Optional["Interval"]:
        lo, hi = max(self.start, other.start), min(self.end, other.end)
        return Interval(lo, hi) if lo < hi else None

    def contains(self, other: "Interval") -> bool:
        return self.start <= other.start and other.end <= self.end

    def touches(self, other: "Interval") -> bool:
        return max(self.start, other.start) <= min(self.end, other.end)

    def as_pair(self) -> list[int]:
        return [self.start, self.end]


def merge_intervals(intervals: Iterable[Interval]) -> list[Interval]:
    """Merge overlapping or touching intervals into a sorted disjoint list."""
    ordered = sorted((iv for iv in intervals if not iv.is_empty),
                     key=lambda iv: (iv.start, iv.end))
    merged: list[Interval] = []
    for iv in ordered:
        if merged and iv.start <= merged[-1].end:
            merged[-1] = Interval(merged[-1].start, max(merged[-1].end, iv.end))
        else:
            merged.append(iv)
    return merged


def uncovered(window: Interval, covered: Iterable[Interval]) -> list[Interval]:
    """Return the parts of ``window`` not covered by ``covered`` intervals."""
    gaps: list[Interval] = []
    cursor = window.start
    for iv in merge_intervals(covered):
        iv = iv.intersect(window)
        if iv is None:
            continue
        if iv.start > cursor:
            gaps.append(Interval(cursor, iv.start))
        cursor = max(cursor, iv.end)
    if cursor < window.end:
        gaps.append(Interval(cursor, window.end))
    return gaps
