"""Pairing engine: enumerate every alignment a verified clock model admits.

The engine never pairs on local index, closeness, or value similarity.
A pressure shift is a fixed ordered set of physical events.  Each station
attempts every event: its row is either a real :class:`Sample` or an explicit
signed :class:`MissingCell`.  An admissible alignment is therefore a monotone
*bijection* between the two stations' rows -- every real reading on either
side is consumed exactly once, and a north row may meet either a compatible
south reading or one of the south missing cells.  Missing cells are a
first-class alignment choice, so one unread slot can never drag the other
pairs forward to fill its place.

The task's physical statement narrows where an unread slot can sit: the
missing attempt happens at the *start or the end of the shift*, never in the
middle of the run.  The enumerator therefore only consumes a missing cell on
the leading edge (before any real pair) or the trailing edge (after all real
south rows are matched), which keeps "missing at the start" and "missing at
the end" as the two explicit possibilities instead of inventing mid-shift
holes.

A pair is *fixed* only when every surviving alignment (across every still
admissible clock model) agrees on the same south reading, with no alignment
putting that north row on a missing cell instead.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .clock import Anchor, ClockModel, clock_from_verified_facts, models_from_approvals
from .records import MissingCell, Sample, VerifiedShift

# Alignment cap mirrors the main package's solution cap.
_MAX_ALIGNMENTS = 200_000


# --------------------------------------------------------------------------
# Result types
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class PairEdge:
    """One admissible real-real edge between the two stations."""

    north_id: str
    south_id: str
    north_time: int
    south_time: int
    combo: str
    north_probe: str
    south_probe: str
    delta: int
    clock_label: str


@dataclass(frozen=True)
class RejectedPartner:
    """Why a candidate south row was excluded for a north sample."""

    north_id: str
    south_id: str
    reason: str
    detail: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Alignment:
    """One complete monotone alignment of the two stations' rows."""

    edges: Tuple[PairEdge, ...]
    missing_used: Tuple[Tuple[str, str], ...]  # (north_id, missing_cell_id)


@dataclass
class NorthOutcome:
    """What can be concluded for one north sample, with checkable proof."""

    north_id: str
    north_time: int
    status: str  # fixed | pending | missing_only | uncovered
    partners: List[PairEdge] = field(default_factory=list)
    missing_met: List[str] = field(default_factory=list)  # south missing cell ids
    reason: Optional[str] = None
    evidence: Optional[dict] = None

    @property
    def fixed_partner(self) -> Optional[PairEdge]:
        return self.partners[0] if self.status == "fixed" and self.partners else None


@dataclass
class Pairing:
    """The full pairing result for one shift, under one or more clock models."""

    shift_id: str
    fixture_id: str
    strategy: str
    clock_labels: List[str]
    outcomes: List[NorthOutcome]
    south_unpaired: List[str]
    gaps: List[dict]
    rejected: List[RejectedPartner]
    alignments_considered: int
    truncated: bool = False

    def fixed_pairs(self) -> List[PairEdge]:
        return [o.fixed_partner for o in self.outcomes if o.fixed_partner is not None]  # type: ignore[list-item]

    def pending(self) -> List[NorthOutcome]:
        return [o for o in self.outcomes if o.status != "fixed"]

    def outcome_for(self, north_id: str) -> Optional[NorthOutcome]:
        return next((o for o in self.outcomes if o.north_id == north_id), None)


# --------------------------------------------------------------------------
# Alignment enumeration
# --------------------------------------------------------------------------
def _compatible_edge(
    n: Sample, s: Sample, model: ClockModel
) -> Tuple[bool, Optional[str], dict]:
    if n.combo != s.combo:
        return False, "fixture_combination_mismatch", {
            "north_combo": n.combo, "south_combo": s.combo,
        }
    if not model.extrapolate and not model.covers(n.local_time):
        return False, "north_time_outside_verified_clock_span", {
            "span": model.covered_span(),
        }
    if not model.delta_allowed(n.local_time, s.local_time):
        return False, "offset_outside_verified_bounds", {
            "delta": s.local_time - n.local_time, "clock": model.label,
        }
    return True, None, {}


def _enumerate_alignments(
    north: Sequence[Sample],
    south: Sequence[Sample],
    south_missing: Sequence[MissingCell],
    model: ClockModel,
    require_all_missing: bool = True,
) -> Tuple[List[Alignment], List[RejectedPartner], bool]:
    """All complete monotone alignments compatible with one clock model.

    A leaf is accepted only when every real south row has been consumed.
    Missing cells are consumed in their signed order, at most once each.  The
    top-level call also requires every signed missing cell to be placed (the
    shift is a complete row bijection).  The marker-lock strategy calls this
    per segment, where a missing cell may legitimately belong to another
    segment, so it relaxes that requirement locally.
    """
    north = sorted(north, key=lambda x: x.local_time)
    south = sorted(south, key=lambda x: x.local_time)
    missing_ids = tuple(m.cell_id for m in south_missing)
    alignments: List[Alignment] = []
    rejected: List[RejectedPartner] = []
    seen = set()
    truncated = False

    def dfs(i: int, j: int, k: int, edges: List[PairEdge], missing: List[Tuple[str, str]]) -> None:
        nonlocal truncated
        if len(alignments) >= _MAX_ALIGNMENTS:
            truncated = True
            return
        if i == len(north):
            # Every real south reading must be consumed (dropping one would
            # not be a complete alignment).  At the shift level every signed
            # missing cell must also be placed; within a marker segment an
            # unused missing cell simply belongs to another segment.
            if j != len(south):
                return
            if require_all_missing and k != len(missing_ids):
                return
            key = (
                tuple(sorted((e.north_id, e.south_id) for e in edges)),
                tuple(sorted(missing)),
            )
            if key not in seen:
                seen.add(key)
                alignments.append(Alignment(tuple(edges), tuple(sorted(missing))))
            return
        n = north[i]
        # Option 1: meet the next real south sample.  A bijection cannot skip
        # a south row (it would be silently dropped), so only the front row
        # south[j] is ever eligible; monotonicity advances both indices.
        if j < len(south):
            s = south[j]
            ok, why, detail = _compatible_edge(n, s, model)
            if ok:
                edges.append(PairEdge(
                    n.sample_id, s.sample_id, n.local_time, s.local_time,
                    n.combo, n.probe_id, s.probe_id,
                    s.local_time - n.local_time, model.label,
                ))
                dfs(i + 1, j + 1, k, edges, missing)
                edges.pop()
            else:
                rejected.append(RejectedPartner(n.sample_id, s.sample_id, why or "incompatible", detail))
        # Option 2: a signed missing cell, only at the shift edges --
        # leading edge (no real pair used yet) or trailing edge (all real
        # south rows already matched).
        if k < len(missing_ids) and (len(edges) == 0 or j == len(south)):
            missing.append((n.sample_id, missing_ids[k]))
            dfs(i + 1, j, k + 1, edges, missing)
            missing.pop()

    dfs(0, 0, 0, [], [])
    uniq: Dict[Tuple[str, str, str], RejectedPartner] = {}
    for r in rejected:
        uniq.setdefault((r.north_id, r.south_id, r.reason), r)
    return alignments, list(uniq.values()), truncated


def _aggregate(
    verified: VerifiedShift,
    strategy: str,
    models: Sequence[ClockModel],
    per_model: List[Tuple[List[Alignment], List[RejectedPartner]]],
    gaps: List[dict],
    gap_north_ids: set,
    truncated: bool,
) -> Pairing:
    north = sorted(verified.north.samples, key=lambda x: x.local_time)
    south_ids = {s.sample_id for s in verified.south.samples}

    edge_index: Dict[Tuple[str, str], PairEdge] = {}
    partner_alignments: Dict[str, Dict[str, int]] = {n.sample_id: {} for n in north}
    missing_alignments: Dict[str, Dict[str, int]] = {n.sample_id: {} for n in north}
    rejected: List[RejectedPartner] = []
    total = 0

    for alignments, rej in per_model:
        rejected.extend(rej)
        total += len(alignments)
        for al in alignments:
            for e in al.edges:
                edge_index[(e.north_id, e.south_id)] = e
                partner_alignments[e.north_id][e.south_id] = (
                    partner_alignments[e.north_id].get(e.south_id, 0) + 1
                )
            for nid, cell in al.missing_used:
                missing_alignments[nid][cell] = missing_alignments[nid].get(cell, 0) + 1

    outcomes: List[NorthOutcome] = []
    south_used: set = set()
    for n in north:
        if n.sample_id in gap_north_ids:
            outcomes.append(NorthOutcome(
                n.sample_id, n.local_time, "uncovered",
                reason="inside an interval with no jointly confirmed timing fact",
            ))
            continue
        counts = partner_alignments[n.sample_id]
        miss = missing_alignments[n.sample_id]
        if not counts and not miss:
            outcomes.append(NorthOutcome(
                n.sample_id, n.local_time, "uncovered",
                reason="no complete alignment survives the verified clock evidence",
                evidence={
                    "rejected": [
                        {"south_id": r.south_id, "reason": r.reason, "detail": r.detail}
                        for r in rejected if r.north_id == n.sample_id
                    ],
                },
            ))
            continue
        edges = [edge_index[(n.sample_id, sid)] for sid in sorted(counts)]
        if len(counts) == 1 and not miss:
            edge = edges[0]
            south_used.add(edge.south_id)
            outcomes.append(NorthOutcome(
                n.sample_id, n.local_time, "fixed",
                partners=[edge],
                evidence={
                    "kind": "single_surviving_alignment",
                    "clock": edge.clock_label,
                    "delta": edge.delta,
                    "excluded": [
                        {"south_id": r.south_id, "reason": r.reason, "detail": r.detail}
                        for r in rejected if r.north_id == n.sample_id
                    ],
                },
            ))
        elif not counts and miss:
            outcomes.append(NorthOutcome(
                n.sample_id, n.local_time, "missing_only",
                missing_met=sorted(miss),
                reason="no clock-compatible south reading; only the signed missing cell can meet it",
            ))
        else:
            reason = "multiple alignments survive under the approved timing evidence"
            if miss:
                reason = "alignments disagree: a south reading and the signed missing cell both remain possible"
            outcomes.append(NorthOutcome(
                n.sample_id, n.local_time, "pending",
                partners=edges,
                missing_met=sorted(miss),
                reason=reason,
            ))
            for e in edges:
                south_used.add(e.south_id)

    south_unpaired = sorted(south_ids - south_used)
    return Pairing(
        verified.shift_id, verified.fixture_id, strategy,
        [m.label for m in models], outcomes, south_unpaired, gaps,
        rejected, total, truncated,
    )


def _uncovered_pairing(
    verified: VerifiedShift, strategy: str, clock_labels: List[str],
    reason: str, gaps: Optional[List[dict]] = None,
) -> Pairing:
    return Pairing(
        verified.shift_id, verified.fixture_id, strategy, clock_labels,
        [NorthOutcome(
            s.sample_id, s.local_time, "uncovered", reason=reason,
        ) for s in sorted(verified.north.samples, key=lambda x: x.local_time)],
        [s.sample_id for s in verified.south.samples],
        gaps or [], [], 0, False,
    )


# --------------------------------------------------------------------------
# Strategy 1: verifiable offset bounds, one shared clock model
# --------------------------------------------------------------------------
class OffsetBoundStrategy:
    """Generate verifiable offset bounds, then check every pair in the model.

    Each station keeps its own times; the slow-drift constraint lives inside
    a piecewise-linear envelope (or an explicit set of approved alternative
    models).  Timing ambiguity that is not fully constrained is retained.
    """

    name = "offset-bound"

    def pair(self, verified: VerifiedShift) -> Pairing:
        models: List[ClockModel] = []
        if verified.approvals:
            span_n = (verified.north.refs["start"], verified.north.refs["end"])
            span_s = (verified.south.refs["start"], verified.south.refs["end"])
            models = list(models_from_approvals(verified.approvals, span_n, span_s).models)
        else:
            model = clock_from_verified_facts(verified)
            if model is None:
                return _uncovered_pairing(
                    verified, self.name, [],
                    "no verifiable offset bounds for this shift",
                )
            # The offset is only known to stay bounded and drift slowly, so
            # hold the last anchor beyond the final jointly confirmed fact.
            model = ClockModel(
                model.anchors, half_width=model.half_width,
                label=model.label, extrapolate=True,
            )
            models = [model]

        per_model: List[Tuple[List[Alignment], List[RejectedPartner]]] = []
        truncated = False
        for m in models:
            alignments, rej, trunc = _enumerate_alignments(
                verified.north.samples, verified.south.samples,
                verified.south.missing, m,
            )
            per_model.append((alignments, rej))
            truncated = truncated or trunc
        return _aggregate(verified, self.name, models, per_model, [], set(), truncated)


# --------------------------------------------------------------------------
# Strategy 2: lock joint marker order, pair only jointly confirmed spans
# --------------------------------------------------------------------------
class MarkerLockStrategy:
    """Lock jointly accepted marker order with the readings, then pair spans.

    Markers count only where both stations genuinely logged them.  Samples
    are paired segment by segment, each segment bracketed by two jointly
    confirmed facts (a joint marker, or the start/end reference instants both
    stations measured).  A segment missing a joint boundary is reported as a
    gap and its rows are left unpaired -- never paired across unconfirmed
    ground.
    """

    name = "marker-lock"

    def pair(self, verified: VerifiedShift) -> Pairing:
        refs_n, refs_s = verified.north.refs, verified.south.refs
        anchor_pts: List[Tuple[int, int]] = [
            (m.north_time, m.south_time) for m in verified.markers
        ]
        for kind in ("start", "end"):
            if kind in refs_n and kind in refs_s:
                anchor_pts.append((refs_n[kind], refs_s[kind]))
        anchor_pts = sorted(set(anchor_pts))

        if len(anchor_pts) < 2:
            return _uncovered_pairing(
                verified, self.name, [],
                "no jointly confirmed segment brackets this reading",
                gaps=[{"reason": "fewer than two jointly confirmed timing facts"}],
            )

        north = sorted(verified.north.samples, key=lambda x: x.local_time)
        gaps: List[dict] = []
        gap_ids: set = set()
        per_model: List[Tuple[List[Alignment], List[RejectedPartner]]] = []
        models: List[ClockModel] = []
        truncated = False
        missing_available = list(verified.south.missing)
        covered_times: set = set()

        for (n0, s0), (n1, s1) in zip(anchor_pts, anchor_pts[1:]):
            model = ClockModel(
                (Anchor(n0, s0), Anchor(n1, s1)),
                label=f"seg[{n0},{n1}]",
            )
            models.append(model)
            seg_north = [s for s in north if n0 < s.local_time < n1]
            seg_south = [
                s for s in verified.south.samples
                if s0 < s.local_time < s1
            ]
            alignments, rej, trunc = _enumerate_alignments(
                seg_north, seg_south, missing_available, model,
                require_all_missing=False,
            )
            if any(al.missing_used for al in alignments):
                missing_available = []  # the signed gap is consumed in this segment
            per_model.append((alignments, rej))
            truncated = truncated or trunc
            covered_times.update(s.local_time for s in seg_north)

        # Rows not lying inside any bracketed segment are beyond the jointly
        # confirmed ground: leave an explicit gap instead of pairing them.
        for s in north:
            if s.local_time not in covered_times:
                gaps.append({
                    "north_time": s.local_time,
                    "reason": "outside every jointly confirmed segment",
                })
                gap_ids.add(s.sample_id)

        return _aggregate(verified, self.name, models, per_model, gaps, gap_ids, truncated)


def pair_shift(verified: VerifiedShift, strategy: str = "offset-bound") -> Pairing:
    """Entry point: run one of the two reviewed strategies on a verified shift."""
    if strategy == "offset-bound":
        return OffsetBoundStrategy().pair(verified)
    if strategy == "marker-lock":
        return MarkerLockStrategy().pair(verified)
    raise ValueError(f"unknown pairing strategy: {strategy!r}")
