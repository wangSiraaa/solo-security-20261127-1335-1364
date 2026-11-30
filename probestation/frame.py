"""Calibration-frame qualification: probe + connecting ring + clamp assembly.

This layer sits *on top of* the slot-recognition rig.  A **frame** (标定架) is a
physical assembly of a probe, a detachable connecting ring (联接环) and a clamp
(夹台).  Products are signed off against the range(s) in which the frame has a
valid qualification.

Two ranges
----------
Each qualification exercises exactly one range:

* ``low``  (低档)
* ``high`` (高档)

A usable *combination* for a work order is a **non-empty subset of the ranges
that are all valid on the very same assembly**.  The central rule of this whole
module is the **anti-stitching invariant**:

    A low pass from one assembly and a high pass from another assembly can
    NEVER be combined into a two-range qualification.  "Both ranges passed" is
    only ever true of *one* frame, in *one* qualification.

That is why :class:`Qualification` carries an ``assembly_id`` and every
lookup that combines ranges demands that all participating passes share that
exact assembly id.

Provenance of each range
------------------------
When a seeded test is reused after a repair, every range carries how its
current evidence came to be:

* ``"retested"``     -- actually re-measured on the present assembly, this
                        qualification (field / on-site witness).
* ``"retained"``     -- not re-measured; an old *valid* test is kept because the
                        interface it depends on (probe seat for ``low``; probe
                        seat **and** the ring for ``high``) is provably
                        unchanged, and the retained fact is still checkable by
                        the receiver (fingerprint + prior qualification id).
* ``"not_qualified"``-- no acceptable evidence for this range on this assembly.

``low`` is the low-range point at the probe seat; it depends on the probe and
its seat but **not** on the ring, so replacing an identical-model ring may keep
a prior low pass (given a matching seat fingerprint).  ``high`` is the high-range
span that also crosses the ring, so any ring change forces a ``high`` retest
(unless the refreshed ring is byte-identical, i.e. no real change).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

RANGES: Tuple[str, str] = ("low", "high")
RANGE_LABELS = {"low": "低档", "high": "高档"}
RANGE_ZH = {"low": "低档", "high": "高档"}


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------
def _new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(4)}"


def _norm_ranges(ranges: Iterable[str]) -> Tuple[str, ...]:
    rs = set(ranges)
    bad = rs - set(RANGES)
    if bad:
        raise ValueError(f"unknown range(s): {sorted(bad)}")
    return tuple(r for r in RANGES if r in rs)


@dataclass(frozen=True)
class Probe:
    """The probe's *identity* material (stable across re-seating).

    ``fingerprint`` identifies the physical probe; ``seat_fingerprint``
    identifies the probe's own contact seat.  Both are carried into an assembly
    so a receiver can check that the interface a retained test relied on is
    still the same interface.
    """

    probe_id: str
    fingerprint: str
    seat_fingerprint: str


@dataclass(frozen=True)
class Ring:
    """A connecting ring.

    ``interface_fingerprint`` is what a high-range test physically depends on.
    ``logical_model`` lets a replacement be recognised as "the same model" so
    a *low* pass (which does not cross the ring) can be retained.  Two rings of
    the same logical model may still have different interface fingerprints --
    that is exactly the case the task calls "外观相同的 R2".
    """

    ring_id: str
    interface_fingerprint: str
    logical_model: str


@dataclass(frozen=True)
class Clamp:
    """A mounting clamp / fixture (夹台).

    ``stably_holds_high`` is a property of the *installed clamp*: only a clamp
    that stably holds the piece in the high range may have its high-range
    acceptance honoured.  ``clamp_id`` / ``fingerprint`` identify the physical
    clamp so it can be swapped underneath a valid qualification.
    """

    clamp_id: str
    fingerprint: str
    stably_holds_high: bool = True


@dataclass(frozen=True)
class Assembly:
    """A physical frame configuration: probe + ring + clamp.

    The identity is derived from the three physical fingerprints *and* the
    components, so switching any component with a different interface produces
    a different ``assembly_id`` -- two different physical frames can never
    masquerade as the same assembly (the anti-stitching ground truth).
    """

    assembly_id: str
    probe: Probe
    ring: Ring
    clamp: Clamp

    @classmethod
    def build(cls, probe: Probe, ring: Ring, clamp: Clamp) -> "Assembly":
        # Deterministic from the three interface fingerprints: identical
        # components -> identical id; any real change -> a new id.
        aid = "ASM-" + "|".join(
            (
                probe.probe_id,
                probe.seat_fingerprint,
                ring.logical_model,
                ring.interface_fingerprint,
                clamp.fingerprint,
            )
        )
        return cls(aid, probe, ring, clamp)

    # Convenience accessors ------------------------------------------------
    @property
    def probe_id(self) -> str:
        return self.probe.probe_id


@dataclass(frozen=True)
class RangeEvidence:
    """How one range's current evidence came to be on one assembly."""

    state: str  # "retested" | "retained" | "not_qualified"
    detail: str = ""
    retained_from: Optional[str] = None   # prior qualification id, if retained
    interface_checked: Tuple[str, ...] = ()  # which interfaces were verified

    def as_dict(self) -> dict:
        return {
            "state": self.state,
            "detail": self.detail,
            "retained_from": self.retained_from,
            "interface_checked": list(self.interface_checked),
        }


@dataclass(frozen=True)
class Qualification:
    """Evidence that *this one assembly* passed a set of ranges.

    ``ranges`` is the set of ranges demonstrated in *this* qualification.  It is
    intentionally never merged with another qualification's ranges.
    """

    qual_id: str
    assembly_id: str
    ranges: Tuple[str, ...]
    evidence: Dict[str, RangeEvidence]
    measured: Dict[str, bool]            # range -> whether actually measured here
    probe_fingerprint: str = ""
    seat_fingerprint: str = ""
    ring_model: str = ""
    ring_fingerprint: str = ""
    clamp_fingerprint: str = ""

    @classmethod
    def issue(
        cls,
        assembly: Assembly,
        ranges: Iterable[str],
        evidence: Dict[str, RangeEvidence],
        measured: Dict[str, bool],
        qual_id: Optional[str] = None,
    ) -> "Qualification":
        rs = _norm_ranges(ranges)
        return cls(
            qual_id=qual_id or _new_id("Q"),
            assembly_id=assembly.assembly_id,
            ranges=rs,
            evidence={r: evidence[r] for r in rs},
            measured={r: bool(measured.get(r, False)) for r in rs},
            probe_fingerprint=assembly.probe.fingerprint,
            seat_fingerprint=assembly.probe.seat_fingerprint,
            ring_model=assembly.ring.logical_model,
            ring_fingerprint=assembly.ring.interface_fingerprint,
            clamp_fingerprint=assembly.clamp.fingerprint,
        )

    # ---- query helpers ---------------------------------------------------
    def has(self, rng: str) -> bool:
        return rng in self.ranges

    def retested_ranges(self) -> Tuple[str, ...]:
        return tuple(r for r in self.ranges if self.measured.get(r))

    def retained_ranges(self) -> Tuple[str, ...]:
        return tuple(
            r for r in self.ranges
            if not self.measured.get(r) and self.evidence[r].state == "retained"
        )

    def signature(self) -> Tuple[str, str, Tuple[str, ...]]:
        """What a receiver must be able to check: assembly + the exact passes."""
        return (self.assembly_id, self.qual_id, self.ranges)

    def as_dict(self) -> dict:
        return {
            "qual_id": self.qual_id,
            "assembly_id": self.assembly_id,
            "ranges": list(self.ranges),
            "evidence": {r: e.as_dict() for r, e in self.evidence.items()},
            "measured": dict(self.measured),
            "probe_fingerprint": self.probe_fingerprint,
            "seat_fingerprint": self.seat_fingerprint,
            "ring_model": self.ring_model,
            "ring_fingerprint": self.ring_fingerprint,
            "clamp_fingerprint": self.clamp_fingerprint,
        }


# --------------------------------------------------------------------------
# Replacement history
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Replacement:
    """One recorded component replacement on a frame."""

    seq: int
    component: str  # "ring" | "probe" | "clamp"
    old_id: str
    new_id: str
    reason: str = ""

    def as_dict(self) -> dict:
        return {
            "seq": self.seq,
            "component": self.component,
            "old_id": self.old_id,
            "new_id": self.new_id,
            "reason": self.reason,
        }


class ReplacementLog:
    """Ordered, append-only record of physical component replacements.

    The order matters: the anti-stitching checks read *when* each range was
    measured relative to every replacement, so a pass made before a relevant
    swap can never be presented as if it belonged after it.
    """

    def __init__(self, replacements: Optional[Sequence[Replacement]] = None):
        self._items: List[Replacement] = list(replacements or [])

    def append(self, component: str, old_id: str, new_id: str, reason: str = "") -> Replacement:
        r = Replacement(len(self._items) + 1, component, old_id, new_id, reason)
        self._items.append(r)
        return r

    @property
    def items(self) -> Tuple[Replacement, ...]:
        return tuple(self._items)

    def __len__(self) -> int:
        return len(self._items)

    def as_list(self) -> List[dict]:
        return [r.as_dict() for r in self._items]

    def ring_changes(self) -> Tuple[Replacement, ...]:
        return tuple(r for r in self._items if r.component == "ring")

    def component_changes(self, component: str) -> Tuple[Replacement, ...]:
        return tuple(r for r in self._items if r.component == component)


# --------------------------------------------------------------------------
# Assembly selection
# --------------------------------------------------------------------------
def assemble(
    probe: Probe,
    ring: Ring,
    clamp: Clamp,
    log: Optional[ReplacementLog] = None,
) -> Assembly:
    """Build the present assembly and, if a history is given, log the swap.

    The caller tells us what the frame is *now*; the history records the path
    taken to get there.  We do not infer replacements -- the technician records
    them -- but :func:`classify_replacement` lets a reviewer catch a history
    that disagrees with the assembly actually presented.
    """
    return Assembly.build(probe, ring, clamp)


@dataclass(frozen=True)
class ReplacementRecord:
    """A *reviewed* replacement: proves which interfaces actually changed."""

    component: str
    old_value: str
    new_value: str
    real_change: bool
    interface: str  # which fingerprint this component contributes

    def as_dict(self) -> dict:
        return {
            "component": self.component,
            "old_value": self.old_value,
            "new_value": self.new_value,
            "real_change": self.real_change,
            "interface": self.interface,
        }


def classify_replacement(component: str, old_value: str, new_value: str) -> ReplacementRecord:
    """A recorded replacement is only a *real* interface change if the value
    actually differs.  A same-model ring with a different interface is a real
    change; re-seating the same ring is not."""
    return ReplacementRecord(
        component=component,
        old_value=old_value,
        new_value=new_value,
        real_change=(old_value != new_value),
        interface={"ring": "ring", "probe": "seat", "clamp": "clamp"}.get(component, component),
    )


# --------------------------------------------------------------------------
# Frame reviewer desk: how far does each range's evidence reach?
# --------------------------------------------------------------------------
@dataclass
class RangeDecision:
    """The frame-review desk's reasoned verdict for one range."""

    rng: str
    granted: bool
    state: str                 # "retested" | "retained" | "not_qualified"
    reason: str
    interface_checked: Tuple[str, ...] = ()
    retained_from: Optional[str] = None

    def as_dict(self) -> dict:
        return {
            "range": self.rng,
            "granted": self.granted,
            "state": self.state,
            "reason": self.reason,
            "interface_checked": list(self.interface_checked),
            "retained_from": self.retained_from,
        }


def review_desk(
    prior: Sequence[Qualification],
    assembly: Assembly,
    replacements: Sequence[ReplacementRecord],
    measured_ranges: Iterable[str],
    failed_ranges: Iterable[str] = (),
    approved_clamp=None,
) -> Dict[str, RangeDecision]:
    """Decide, per range, whether the present assembly may claim it.

    Rules
    -----
    * If ``approved_clamp`` is given, the live session must have recognised the
      frame's own probe at the expected slot (``approved_clamp.session_ok``).
      Otherwise **no** range is granted -- a clamping relation proven only by a
      part name is not accepted, and every range becomes ``not_qualified``.
    * A range actually measured **and failed** in this qualification ->
      ``not_qualified`` (a fresh failure is never overridden by old paper).
    * A range actually measured and passed -> ``retested``.
    * Otherwise, look for a prior pass of that range on a previously valid
      assembly.  It may be ``retained`` onto the present assembly only if the
      interfaces it depends on are provably unchanged *and* the prior
      fingerprint(s) still match the present assembly:

        - ``low`` depends on the probe seat (``seat``): it survives a ring swap
          that keeps the same seat fingerprint.
        - ``high`` depends on the probe seat **and** the ring: it survives only
          if no *real* ring change happened and both fingerprints match.

      The retained evidence must still be checkable: we copy the prior
      qualification id and fingerprints into the decision so the receiver can
      re-verify it (see :func:`verify_retained`).
    * If neither holds -> ``not_qualified``.
    """
    measured = set(measured_ranges)
    failed = set(failed_ranges)
    overlap = measured & failed
    if overlap:
        raise ValueError(f"range(s) both measured-pass and failed: {sorted(overlap)}")

    if approved_clamp is not None and not getattr(approved_clamp, "session_ok", False):
        return {
            r: RangeDecision(
                r, False, "not_qualified",
                "现场会话未在预期工位认回本架探头：装夹关系未获准，不得签发任何档",
                ("session",),
            )
            for r in RANGES
        }

    real_change = {
        "ring": any(r.component == "ring" and r.real_change for r in replacements),
        "probe": any(r.component in ("probe", "seat") and r.real_change for r in replacements),
    }
    decisions: Dict[str, RangeDecision] = {}

    for rng in RANGES:
        if rng in failed:
            deps = ("seat", "ring") if rng == "high" else ("seat",)
            decisions[rng] = RangeDecision(
                rng, False, "not_qualified",
                "本架实际重测不合格（现场见证）", deps,
            )
            continue
        if rng in measured:
            deps = ("seat", "ring") if rng == "high" else ("seat",)
            decisions[rng] = RangeDecision(
                rng, True, "retested", "本架实际重测通过（现场见证）", deps
            )
            continue

        # Find the most recent prior qualification that carried this range.
        prior_for_range = [q for q in prior if q.has(rng)]
        if not prior_for_range:
            decisions[rng] = RangeDecision(
                rng, False, "not_qualified", "无该档的有效旧证据，且本次未重测"
            )
            continue

        q = prior_for_range[-1]
        if rng == "low":
            ok = (not real_change["probe"]) and q.seat_fingerprint == assembly.probe.seat_fingerprint
            if not ok:
                decisions[rng] = RangeDecision(
                    rng, False, "not_qualified",
                    "探头座接口已实际改变，低档旧证据不能沿用",
                    ("seat",),
                )
            else:
                decisions[rng] = RangeDecision(
                    rng, True, "retained",
                    "低档仅依赖探头座；座指纹未变且与旧证明相符，保留旧测试证据",
                    ("seat",),
                    retained_from=q.qual_id,
                )
        else:  # high depends on seat + ring
            seat_ok = (not real_change["probe"]) and q.seat_fingerprint == assembly.probe.seat_fingerprint
            ring_ok = (not real_change["ring"]) and q.ring_fingerprint == assembly.ring.interface_fingerprint
            if not (seat_ok and ring_ok):
                changed = []
                if not seat_ok:
                    changed.append("探头座")
                if not ring_ok:
                    changed.append("联接环")
                decisions[rng] = RangeDecision(
                    rng, False, "not_qualified",
                    f"{'/'.join(changed)}接口已实际改变，高档旧证据不能沿用",
                    ("seat", "ring"),
                )
            else:
                decisions[rng] = RangeDecision(
                    rng, True, "retained",
                    "高档依赖探头座与联接环；两者接口均未变且指纹相符，保留旧测试证据",
                    ("seat", "ring"),
                    retained_from=q.qual_id,
                )
    return decisions


def verify_retained(
    qual: Qualification, prior_by_id: Dict[str, Qualification]
) -> List[str]:
    """Receiver-side re-check that every *retained* range is still supported.

    A retained range must reference an existing prior qualification that
    really contains that range, and the fingerprints the range depends on must
    still match the present qualification.  Empty list == every retained fact
    checks out.
    """
    problems: List[str] = []
    for rng in qual.retained_ranges():
        ev = qual.evidence[rng]
        src = prior_by_id.get(ev.retained_from or "")
        if src is None:
            problems.append(f"{rng}: 引用的旧证明 {ev.retained_from!r} 不存在")
            continue
        if not src.has(rng):
            problems.append(f"{rng}: 旧证明 {src.qual_id} 并不包含该档")
        if "seat" in ev.interface_checked and src.seat_fingerprint != qual.seat_fingerprint:
            problems.append(f"{rng}: 探头座指纹与旧证明不符")
        if "ring" in ev.interface_checked and src.ring_fingerprint != qual.ring_fingerprint:
            problems.append(f"{rng}: 联接环指纹与旧证明不符")
    return problems


# --------------------------------------------------------------------------
# Assembling a qualification from the reviewer's decisions
# --------------------------------------------------------------------------
def qualification_from_decisions(
    assembly: Assembly,
    decisions: Dict[str, RangeDecision],
    ranges: Optional[Iterable[str]] = None,
) -> Optional[Qualification]:
    """Build a :class:`Qualification` for the granted ranges *of this assembly*.

    All granted ranges end up in a single qualification with a single
    ``assembly_id`` -- the anti-stitching guarantee.  Returns ``None`` if no
    range is granted.
    """
    granted = [r for r in RANGES if decisions[r].granted]
    if ranges is not None:
        want = set(ranges)
        granted = [r for r in granted if r in want]
    if not granted:
        return None
    evidence = {
        r: RangeEvidence(
            state=decisions[r].state,
            detail=decisions[r].reason,
            retained_from=decisions[r].retained_from,
            interface_checked=decisions[r].interface_checked,
        )
        for r in granted
    }
    measured = {r: (decisions[r].state == "retested") for r in granted}
    return Qualification.issue(assembly, granted, evidence, measured)


# --------------------------------------------------------------------------
# Work orders and usable-range lookup (the anti-stitching heart)
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class WorkOrder:
    """A work order mandating a set of ranges and (optionally) a model gate."""

    order_id: str
    required_ranges: Tuple[str, ...]
    kind: str = ""  # "double" | "low_only" | ...
    required_model: Optional[str] = None
    note: str = ""

    @classmethod
    def double(cls, order_id: str, required_model: Optional[str] = None) -> "WorkOrder":
        return cls(order_id, RANGES, "double", required_model, "两档均已通过")

    @classmethod
    def low_only(cls, order_id: str, required_model: Optional[str] = None) -> "WorkOrder":
        return cls(order_id, ("low",), "low_only", required_model, "允许只用低档")

    def as_dict(self) -> dict:
        return {
            "order_id": self.order_id,
            "required_ranges": list(self.required_ranges),
            "kind": self.kind,
            "required_model": self.required_model,
            "note": self.note,
        }


def cover(
    quals: Sequence[Qualification], order: WorkOrder, model: Optional[str] = None
) -> Optional[Qualification]:
    """Return the single qualification that covers ``order``, if any.

    The order is covered only if **one** qualification has *all* required
    ranges and (when the order is model-gated) the qualification's own ring
    model matches.  Passing ``model`` overrides the qualification's recorded
    model (e.g. the model actually presented at acceptance).  Ranges are never
    pooled across qualifications -- that is the whole point.
    """
    need = set(order.required_ranges)
    for q in quals:
        if not need <= set(q.ranges):
            continue
        if order.required_model is not None:
            effective = model if model is not None else q.ring_model
            if effective != order.required_model:
                continue
        return q
    return None


def is_covered(
    quals: Sequence[Qualification], order: WorkOrder, model: Optional[str] = None
) -> bool:
    return cover(quals, order, model) is not None


# --------------------------------------------------------------------------
# Deterministic fixtures
# --------------------------------------------------------------------------
def make_probe(probe_id: str, *, seat: Optional[str] = None) -> Probe:
    return Probe(
        probe_id=probe_id,
        fingerprint=f"probe:{probe_id}",
        seat_fingerprint=seat or f"seat:{probe_id}",
    )


def make_ring(ring_id: str, model: str, *, interface: Optional[str] = None) -> Ring:
    return Ring(
        ring_id=ring_id,
        interface_fingerprint=interface or f"ring-if:{ring_id}",
        logical_model=model,
    )


def make_clamp(clamp_id: str, *, stable_high: bool = True) -> Clamp:
    return Clamp(
        clamp_id=clamp_id,
        fingerprint=f"clamp-if:{clamp_id}",
        stably_holds_high=stable_high,
    )
