"""Clock models: verifiable south-minus-north offset boundaries.

Two stations keep independent local clocks.  No single true time is ever
reconstructed; instead the verified timing signals are turned into a *model*
of the offset

    delta(t) = south_local_time - north_local_time

for the same physical instant.  A model is a piecewise-linear envelope:
between two jointly confirmed anchors the offset may drift, and an additive
``half_width`` keeps the timing uncertainty explicit.

Inputs are only the outputs of :mod:`records` verification -- local
reference instants (shift start/end) and jointly accepted marker facts.
Nothing here reads wiring, ordering on a sheet, or the values being paired.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from .records import VerifiedApproval, VerifiedShift


@dataclass(frozen=True)
class Anchor:
    """One jointly confirmed correspondence (north time, south time)."""

    north_time: int
    south_time: int

    @property
    def delta(self) -> int:
        return self.south_time - self.north_time


@dataclass(frozen=True)
class ClockModel:
    """A piecewise-linear offset envelope plus additive uncertainty.

    At any north time inside the covered span the allowed south-minus-north
    delta is the linearly interpolated anchor delta plus/minus ``half_width``.
    Anchors must be strictly increasing in north time and must keep the same
    order in south time (verified upstream).

    When ``extrapolate`` is set, the end-anchor delta (and uncertainty) is
    held constant beyond the last anchor: the shift's offset is only known to
    stay bounded and change slowly, so a reading past the last joint fact is
    still checkable, but the pairing layer marks the region beyond the last
    jointly confirmed anchor as an open gap where its strategy requires it.
    """

    anchors: Tuple[Anchor, ...]
    half_width: int = 0
    label: str = "clock"
    extrapolate: bool = False

    def _interp(self, t_n: int) -> Tuple[float, float]:
        """Allowed south-minus-north delta envelope at north time ``t_n``."""
        anchors = sorted(self.anchors, key=lambda a: a.north_time)
        if t_n <= anchors[0].north_time:
            d = float(anchors[0].delta)
        elif t_n >= anchors[-1].north_time:
            d = float(anchors[-1].delta)
        else:
            d = float(anchors[-1].delta)
            for a0, a1 in zip(anchors, anchors[1:]):
                if a0.north_time <= t_n <= a1.north_time:
                    span = a1.north_time - a0.north_time
                    if span == 0:
                        d = float(a1.delta)
                    else:
                        d = a0.delta + (a1.delta - a0.delta) * (
                            t_n - a0.north_time
                        ) / span
                    break
        w = self.half_width
        return d - w, d + w

    def delta_allowed(self, t_n: int, t_s: int) -> bool:
        if not self.extrapolate and not self.covers(t_n):
            return False
        lo, hi = self._interp(t_n)
        return lo <= float(t_s - t_n) <= hi

    def covers(self, t_n: int) -> bool:
        if not self.anchors:
            return False
        return self.anchors[0].north_time <= t_n <= self.anchors[-1].north_time

    def covered_span(self) -> Optional[Tuple[int, int]]:
        if not self.anchors:
            return None
        return self.anchors[0].north_time, self.anchors[-1].north_time


@dataclass(frozen=True)
class DiscreteModelSet:
    """Two or more models that are *each* consistent with the approved facts.

    This is the unresolved-clock case (e.g. "delta may be -2 or +2").  A
    sample pair is admissible only if *some* model admits it; pairings are
    enumerated per model, so ambiguity is preserved rather than averaged away.
    """

    models: Tuple[ClockModel, ...]
    label: str = "discrete"

    def delta_allowed(self, t_n: int, t_s: int) -> bool:
        return any(m.delta_allowed(t_n, t_s) for m in self.models)

    def covers(self, t_n: int) -> bool:
        return any(m.covers(t_n) for m in self.models)

    def covered_span(self) -> Optional[Tuple[int, int]]:
        covered = [m.covered_span() for m in self.models]
        covered = [s for s in covered if s is not None]
        if not covered:
            return None
        return min(s[0] for s in covered), max(s[1] for s in covered)


# --------------------------------------------------------------------------
# Builders
# --------------------------------------------------------------------------
def clock_from_verified_facts(
    verified: VerifiedShift,
    half_width: int = 0,
    use_refs: bool = True,
    label: str = "shift-clock",
) -> Optional[ClockModel]:
    """Build one envelope from this shift's jointly confirmed facts.

    Markers supply the anchors.  When no marker is available, the locally
    measured start/end reference instants supply them, but only when the two
    ends' reference windows agree on some common constant offset; otherwise
    no model is returned and the caller must keep the timing ambiguous.
    """
    anchors: List[Anchor] = [Anchor(m.north_time, m.south_time) for m in verified.markers]
    refs_n = verified.north.refs
    refs_s = verified.south.refs

    # Locally measured start/end reference instants are the same physical
    # instant on the two clocks.  They anchor the envelope even when no joint
    # marker covers the corresponding region; without them a single in-window
    # marker would leave the shift tails outside the verified span.
    ref_anchors: List[Anchor] = []
    for kind in ("start", "end"):
        if kind in refs_n and kind in refs_s:
            ref_anchors.append(Anchor(refs_n[kind], refs_s[kind]))

    if not anchors:
        if not use_refs or not ref_anchors:
            return None
        d0 = ref_anchors[0].delta
        if len(ref_anchors) == 2 and ref_anchors[1].delta != d0:
            return None  # references disagree beyond a constant offset
        anchors = list(ref_anchors)
    elif use_refs and ref_anchors:
        # Every reference must be consistent with the marker anchors within
        # the allowed timing uncertainty, otherwise the facts do not support
        # one envelope and the clock stays unresolved.
        for ra in ref_anchors:
            if any(abs(ra.delta - a.delta) > half_width for a in anchors):
                return None
        anchors.extend(a for a in ref_anchors if a not in anchors)

    anchors.sort(key=lambda a: a.north_time)
    return ClockModel(tuple(anchors), half_width=half_width, label=label)


def models_from_approvals(
    approvals: Sequence[VerifiedApproval],
    default_span_north: Tuple[int, int],
    default_span_south: Tuple[int, int],
) -> DiscreteModelSet:
    """Turn approved offset statements into one model per distinct statement.

    Each statement spans the whole shift window; the approval's own anchor,
    when present, is preferred over the default reference window.  Conflicting
    statements therefore yield *several* models, never a merged average.
    """
    models: List[ClockModel] = []
    for ap in approvals:
        if ap.anchor is not None:
            t_n, t_s = ap.anchor
            anchors = (Anchor(t_n, t_s),)
        else:
            n0, n1 = default_span_north
            s0, s1 = default_span_south
            anchors = (Anchor(n0, s0), Anchor(n1, s1))
        w = ap.half_width
        # Clamp the envelope to the actually approved interval everywhere.
        if ap.offset_min == ap.offset_max:
            d = ap.offset_min
            if ap.anchor is not None:
                t_n, _t_s = ap.anchor
                anchors = (Anchor(t_n, t_n + d),)
            else:
                n0, n1 = default_span_north
                anchors = (Anchor(n0, n0 + d), Anchor(n1, n1 + d))
        models.append(ClockModel(anchors, half_width=w, label=ap.label))
    if not models:
        raise ValueError("at least one approved offset statement is required")
    return DiscreteModelSet(tuple(models), label="approved-offsets")
