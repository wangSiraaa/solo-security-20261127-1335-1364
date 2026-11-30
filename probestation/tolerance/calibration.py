"""Piecewise calibration over exact rationals, with revision bookkeeping.

A curve maps the probe bench's *small integer* reading to an engineering value
through piecewise-linear interpolation between integer test points whose
engineering values are fractions.  All arithmetic is :class:`Fraction`, so the
interpolation can be independently rerun from the raw integer and the two
endpoints of the containing segment -- no float, no hidden table lookup.

The registry keeps each curve revision.  A revision is either *current* (new
certified readings may be issued under it) or *historical* (kept only so old
attachments can be re-verified).  Correcting a calibration never edits an old
revision in place: it issues a new revision and retires the old one, which is
what lets "same paper print, same order, different calibration" change the
release decision while every historical piece stays reproducible.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Dict, List, Optional, Sequence, Tuple

Point = Tuple[int, Fraction]


@dataclass(frozen=True)
class Segment:
    """The one segment of a curve that contains a raw reading.

    ``index`` picks the segment (between point ``index`` and ``index+1``);
    a reading clamped to an endpoint uses the adjacent segment and the exact
    clamped value, so the verifier can always redo the interpolation from
    just these two endpoints.
    """

    index: int
    x0: int
    y0: Fraction
    x1: int
    y1: Fraction

    def as_dict(self) -> dict:
        return {
            "index": self.index,
            "x0": self.x0,
            "y0": {"num": self.y0.numerator, "den": self.y0.denominator},
            "x1": self.x1,
            "y1": {"num": self.y1.numerator, "den": self.y1.denominator},
        }


def _points(points: Sequence[Tuple[int, object]]) -> List[Point]:
    pts = sorted((int(x), Fraction(y)) for x, y in points)
    if len(pts) < 2:
        raise ValueError("a calibration curve needs at least two points")
    if any(a[0] == b[0] for a, b in zip(pts, pts[1:])):
        raise ValueError("duplicate raw test point")
    return pts


class RationalCurve:
    """A named, versioned piecewise-linear curve over exact rationals."""

    def __init__(self, probe_id: str, revision: str, points: Sequence[Tuple[int, object]]):
        self.probe_id = probe_id
        self.revision = revision
        self.points: List[Point] = _points(points)

    def segment_for(self, raw: int) -> Segment:
        pts = self.points
        if raw <= pts[0][0]:
            (x0, y0), (x1, y1) = pts[0], pts[1]
            return Segment(0, x0, y0, x1, y1)
        if raw >= pts[-1][0]:
            (x0, y0), (x1, y1) = pts[-2], pts[-1]
            return Segment(len(pts) - 2, x0, y0, x1, y1)
        for i, ((x0, y0), (x1, y1)) in enumerate(zip(pts, pts[1:])):
            if x0 <= raw <= x1:
                return Segment(i, x0, y0, x1, y1)
        raise AssertionError("unreachable")  # pragma: no cover

    def convert(self, raw: int) -> Fraction:
        seg = self.segment_for(raw)
        if raw <= seg.x0:
            return seg.y0
        if raw >= seg.x1:
            return seg.y1
        # exact interpolation: y0 + (y1-y0) * (raw-x0) / (x1-x0)
        return seg.y0 + (seg.y1 - seg.y0) * Fraction(raw - seg.x0, seg.x1 - seg.x0)

    def interpolate_segment(self, seg: Segment, raw: int) -> Fraction:
        """Recompute a value from an enclosed segment description alone."""
        if not (seg.x0 <= raw <= seg.x1):
            raise ValueError("raw reading outside its stated segment")
        return seg.y0 + (seg.y1 - seg.y0) * Fraction(raw - seg.x0, seg.x1 - seg.x0)

    def as_dict(self) -> dict:
        return {
            "probe_id": self.probe_id,
            "revision": self.revision,
            "points": [[x, {"num": y.numerator, "den": y.denominator}] for x, y in self.points],
        }


@dataclass(frozen=True)
class CalibratedValue:
    """Result of applying a current, authorised curve to one raw reading."""

    probe_id: str
    raw: int
    value: Fraction
    unit: str
    revision: str
    segment: Segment


class CalibrationRegistry:
    """Holds every curve revision and which one is current.

    Access control lives in the sampling station; this class only guarantees
    that a revision, once registered, is immutable and that exactly one
    revision per probe is current at any time.
    """

    def __init__(self) -> None:
        self._curves: Dict[Tuple[str, str], RationalCurve] = {}
        self._current: Dict[str, str] = {}
        self._units: Dict[Tuple[str, str], str] = {}

    def register(self, curve: RationalCurve, unit: str, current: bool = True) -> None:
        key = (curve.probe_id, curve.revision)
        if key in self._curves:
            raise ValueError("revisions are immutable; register a new one instead")
        self._curves[key] = curve
        self._units[key] = unit
        if current:
            self._current[curve.probe_id] = curve.revision

    def retire(self, probe_id: str) -> None:
        """Drop the 'current' pointer without deleting the historical curve."""
        self._current.pop(probe_id, None)

    def is_current(self, probe_id: str, revision: str) -> bool:
        return self._current.get(probe_id) == revision

    def current_revision(self, probe_id: str) -> Optional[str]:
        return self._current.get(probe_id)

    def curve(self, probe_id: str, revision: str) -> RationalCurve:
        return self._curves[(probe_id, revision)]

    def has_revision(self, probe_id: str, revision: str) -> bool:
        return (probe_id, revision) in self._curves

    def unit_of(self, probe_id: str, revision: str) -> str:
        return self._units[(probe_id, revision)]

    def calibrate(self, probe_id: str, raw: int) -> CalibratedValue:
        revision = self._current[probe_id]
        curve = self._curves[(probe_id, revision)]
        return CalibratedValue(
            probe_id=probe_id,
            raw=raw,
            value=curve.convert(raw),
            unit=self._units[(probe_id, revision)],
            revision=revision,
            segment=curve.segment_for(raw),
        )
