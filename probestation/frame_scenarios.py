"""Worked scenarios for frame qualification, incl. the two development
organisations that must reach the same set of work orders.

Narratives covered (task text, in order)
----------------------------------------
* **正单 (main order)** -- original-model probe, certified; new frame passes
  **both** low and high -> a double-range work order gets a checkable
  acceptance stamp.
* **换同款 R2** -- the source swaps in an appearance-identical ring R2.  Low is
  supported, a real high retest **fails**.  Window: may take a low-only work
  order, blocks the double-range order.
* **撤高档自持** -- restore the two-range proof, but withdraw only the
  *installed clamp's* high self-hold.  Double still cannot be released
  (receiving-lab local gate), while the paper does prove both ranges.
* **合成机位 (synthetic bench)** -- the acceptance inspector builds a combined
  bench and asks, for the original proof and each subsequent revision, exactly
  which deliverable work orders each covers.

Two development organisations
-----------------------------
* ``whole_rig_retest``  -- after the change, re-measure the **whole** frame;
  lock all used ranges + one real assembly into a single unit; reuse the
  two-round standard samples already in the running plan; **forbid** any
  mid-way dismantle/replace that would let a stitched proof arise (enforced by
  a digest over the assembly + measurement span).
* ``impact_only``       -- measure only the affected ring and the ranges with a
  direct dependency; issue *independent reuse grounds* for the already-tested
  remainder, on condition that the unchanged interfaces are shown compatible
  with the old frame and the retained facts are checkable by the receiver.

Both reach the same work orders on the same change history.  Critically,
**neither** may stitch "one range passed before" with "one range passed after"
into a two-range proof that never held on a single frame -- :func:`no_stitch`
is the executable guard for that.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence

from .frame import (
    RANGES,
    Assembly,
    Qualification,
    WorkOrder,
    classify_replacement,
    make_clamp,
    make_probe,
    make_ring,
    qualification_from_decisions,
    review_desk,
    verify_retained,
)
from .lab import (
    Acceptance,
    ReceivingLab,
    StaffCredential,
)
from .session_bridge import ApprovedClamp, approve_clamping_relation


# ==========================================================================
# Shared fixture: probe + R + clamp, and the two required work orders
# ==========================================================================
PROBE = make_probe("P-A1")
RING_R = make_ring("R", "R-model", interface="ring-if:R-v1")
CLAMP_GOOD = make_clamp("clamp-good", stable_high=True)


def base_assembly() -> Assembly:
    return Assembly.build(PROBE, RING_R, CLAMP_GOOD)


def double_order() -> WorkOrder:
    return WorkOrder.double("WO-DOUBLE")


def low_order() -> WorkOrder:
    return WorkOrder.low_only("WO-LOW")


def good_staff() -> StaffCredential:
    return StaffCredential("tech-1", allowed_ranges=RANGES, active=True)


def low_only_staff() -> StaffCredential:
    return StaffCredential("tech-low", allowed_ranges=("low",), active=True)


# ==========================================================================
# Outcome record for a single narrative stop
# ==========================================================================
@dataclass
class Window:
    """What a body may accept at a given point, and why.

    ``qual`` is the (single) qualification that was issued; ``usable`` maps each
    work order to whether the issued qualification covers it.
    """

    label: str
    assembly: Assembly
    qual: Optional[Qualification]
    usable: Dict[str, bool]
    notes: str = ""

    def can(self, order: WorkOrder) -> bool:
        return bool(self.qual) and set(order.required_ranges) <= set(self.qual.ranges)

    def as_dict(self) -> dict:
        return {
            "label": self.label,
            "assembly_id": self.assembly.assembly_id,
            "qual": self.qual.as_dict() if self.qual else None,
            "usable": dict(self.usable),
            "notes": self.notes,
        }


def _window(label: str, asm: Assembly, decisions, notes: str = "",
            ranges: Optional[Sequence[str]] = None) -> Window:
    qual = qualification_from_decisions(asm, decisions, ranges)
    usable = {
        "double": bool(qual) and set(RANGES) <= set(qual.ranges),
        "low_only": bool(qual) and "low" in qual.ranges,
    }
    return Window(label, asm, qual, usable, notes)


# ==========================================================================
# 1) 正单: original probe certified; new frame passes BOTH ranges
# ==========================================================================
def main_order_dual_pass() -> Window:
    """Both ranges actually retested and pass on one assembly."""
    asm = base_assembly()
    decisions = review_desk([], asm, [], measured_ranges=RANGES)
    return _window(
        "正单：原型号探头已认证，新架低/高两档实测均过",
        asm, decisions,
        notes="双档在同一新架上实际成立 -> 双档工作单应获得可查验收章",
    )


# ==========================================================================
# 2) 换成同款 R2: low supported, REAL high retest fails
# ==========================================================================
RING_R2 = make_ring("R2", "R-model", interface="ring-if:R2-v2")


def swap_identical_ring_high_fails() -> Dict[str, object]:
    """Source swaps an appearance-identical R2.

    * low is supported (actually retested low passes),
    * high is actually retested and **fails**,
    so the frame must NOT be allowed to present a two-range proof.  A low-only
    order is acceptable; the double order is blocked.
    """
    prior_q = main_order_dual_pass_with_prior()
    asm = Assembly.build(PROBE, RING_R2, CLAMP_GOOD)
    # Record the real ring change (R -> R2, different interface).
    repl = [classify_replacement("ring", RING_R.interface_fingerprint,
                                 RING_R2.interface_fingerprint)]
    # low is re-measured & passes; high is re-measured & FAILS.
    decisions = review_desk(
        [prior_q], asm, repl,
        measured_ranges=("low",),
        failed_ranges=("high",),
    )
    w = _window(
        "换同款 R2：已支持低档，实测高档不合格",
        asm, decisions,
        notes="低档可接；高档本架实际不过 -> 双档不得兑现（不得用旧高档拼凑）",
    )
    return {"prior": prior_q, "window": w, "assembly": asm,
            "replacements": repl, "decisions": decisions}


def main_order_dual_pass_with_prior() -> Qualification:
    """The prior dual-range qualification that R2 replacement departs from."""
    asm = base_assembly()
    decisions = review_desk([], asm, [], measured_ranges=RANGES)
    q = qualification_from_decisions(asm, decisions)
    assert q is not None and q.has("low") and q.has("high")
    return q


# ==========================================================================
# 3) 还原两档证明，只撤掉收货试验室所装夹具的高档自持
# ==========================================================================
def withdraw_installed_clamp_high_hold() -> Dict[str, object]:
    """Restore a valid two-range proof but make the installed clamp high-unstable.

    The *paper* proves both ranges on the assembly, yet the receiving lab's
    local clamp cannot stably hold high, so a double order is still hung.
    A low-only order (which does not need high) is still releasable.
    """
    asm = base_assembly()
    decisions = review_desk([], asm, [], measured_ranges=RANGES)
    qual = qualification_from_decisions(asm, decisions)
    assert qual is not None

    # Two identical assemblies, two different *installed clamps*: the good one
    # stably holds high; the "withheld" one does not (same component, local
    # stability withdrawn).  The qualification's assembly uses the good clamp;
    # the lab is told to use a clamp whose high stability was withdrawn, so we
    # model that by installing an unstable clamp and pointing the order at it.
    unstable = make_clamp("clamp-good", stable_high=False)  # same id, stability withdrawn

    lab = ReceivingLab()
    lab.install_clamp(unstable)
    lab.add_staff(good_staff())
    double_acc = lab.receive(double_order(), qual, "tech-1", "clamp-good")
    low_acc = lab.receive(low_order(), qual, "tech-1", "clamp-good")

    return {
        "qual": qual,
        "installed_clamp": unstable,
        "double": double_acc,
        "low": low_acc,
        "lab": lab,
    }


# ==========================================================================
# 4) 合成机位: for the original proof and each revision, which orders it can
#    deliver?
# ==========================================================================
def synthetic_bench() -> Dict[str, object]:
    """An acceptance inspector's combined bench.

    Build one place that lays out the original proof *and* each subsequent
    revision, and answers, per revision, exactly which deliverable work orders
    it covers.  This is a read-only survey -- it does not "combine" anything.
    """
    orig = main_order_dual_pass()

    r2 = swap_identical_ring_high_fails()["window"]

    clamp_case = withdraw_installed_clamp_high_hold()
    # The paper proof is dual, but the receiving lab hangs the double order.
    clamp_window_qual = clamp_case["qual"]
    clamp_double_hung = clamp_case["double"]
    clamp_low_released = clamp_case["low"]

    stations: List[Dict[str, object]] = [
        {
            "revision": "original",
            "label": orig.label,
            "qual_id": orig.qual.qual_id if orig.qual else None,
            # "deliverable" == what can actually be handed over, i.e. what the
            # paper covers AND the receiving-lab local gates allow.
            "covers_double": orig.can(double_order()),
            "covers_low": orig.can(low_order()),
            "note": "两档都在同一架实际过 -> 双档与低档工作单都可交",
        },
        {
            "revision": "R2-swap",
            "label": r2.label,
            "qual_id": r2.qual.qual_id if r2.qual else None,
            "covers_double": r2.can(double_order()),
            "covers_low": r2.can(low_order()),
            "note": "只低档实际过；高档本架不过 -> 只可交低档单",
        },
        {
            "revision": "clamp-high-withdrawn",
            "label": "还原两档证明，仅撤本地夹具高档自持",
            "qual_id": clamp_window_qual.qual_id if clamp_window_qual else None,
            # Paper covers double, but acceptance is hung; the bench reports the
            # *deliverable* answer (what can actually be released).
            "covers_double": clamp_double_hung.released,
            "covers_low": clamp_low_released.released,
            "note": "纸面两档成立，但收货本地高档不自持 -> 双档仍不可交；低档可交",
        },
    ]
    return {"stations": stations}


# ==========================================================================
# Two development organisations
# ==========================================================================
@dataclass
class OrgResult:
    """What one organisation produced for the shared change history."""

    org: str
    assembly: Assembly
    qual: Optional[Qualification]
    deliverable: Dict[str, bool]  # order kind -> deliverable
    evidence_summary: Dict[str, str]
    retained_problems: List[str]
    stitch_blocked: bool

    def as_dict(self) -> dict:
        return {
            "org": self.org,
            "assembly_id": self.assembly.assembly_id,
            "qual": self.qual.as_dict() if self.qual else None,
            "deliverable": dict(self.deliverable),
            "evidence_summary": dict(self.evidence_summary),
            "retained_problems": list(self.retained_problems),
            "stitch_blocked": self.stitch_blocked,
        }


def _deliverable(qual: Optional[Qualification]) -> Dict[str, bool]:
    return {
        "double": bool(qual) and set(RANGES) <= set(qual.ranges),
        "low_only": bool(qual) and "low" in qual.ranges,
    }


# ---- Organisation A: whole-rig retest, single locked unit ----------------
def org_whole_rig_retest(
    prior_q: Qualification,
    asm: Assembly,
    replacements,
    standard_rounds: Sequence[str] = ("std-1", "std-2"),
    failed_ranges: Sequence[str] = ("high",),
) -> OrgResult:
    """Re-measure the *whole* frame; lock all ranges + the real assembly as one
    unit (a token over assembly id + the standard rounds actually run).  Any
    mid-way dismantle/replace changes the assembly id, so a proof stitched
    from two assemblies can never present a coherent whole-unit lock.

    On the shared history (R2 swap, high actually fails) the honest deliverable
    is low-only; with ``failed_ranges=()`` (a no-op reseat where both pass) it
    is a genuine dual.
    """
    measured = tuple(r for r in RANGES if r not in set(failed_ranges))
    decisions = review_desk(
        [prior_q], asm, replacements,
        measured_ranges=measured,
        failed_ranges=failed_ranges,
    )
    qual = qualification_from_decisions(asm, decisions)

    # Lock: one token binding this assembly + the rounds that were actually run.
    lock = _whole_unit_lock(asm, standard_rounds, qual)
    foreign = Assembly.build(PROBE, RING_R, CLAMP_GOOD)  # the pre-swap frame
    lock_rejects_foreign = _lock_valid_for(lock, asm) and not _lock_valid_for(lock, foreign)

    # Invariant, identical to organisation B's: no single source carries both
    # ranges on this (new) assembly, so no stitched dual can be presented.
    stitch_blocked = not no_stitch([prior_q, qual], asm.assembly_id)

    return OrgResult(
        org="whole_rig_retest",
        assembly=asm,
        qual=qual,
        deliverable=_deliverable(qual),
        evidence_summary={
            "low": decisions["low"].state,
            "high": decisions["high"].state,
            "lock": lock,
            "lock_rejects_foreign_frame": lock_rejects_foreign,
            "rounds": list(standard_rounds),
        },
        retained_problems=verify_retained(qual, {prior_q.qual_id: prior_q}) if qual else [],
        stitch_blocked=stitch_blocked,
    )


def _whole_unit_lock(asm: Assembly, rounds: Sequence[str], qual: Optional[Qualification]) -> dict:
    """A token binding one assembly + the standard rounds actually run."""
    return {
        "assembly_id": asm.assembly_id,
        "rounds": list(rounds),
        "qual_id": qual.qual_id if qual else None,
        "ranges": list(qual.ranges) if qual else [],
    }


def _lock_valid_for(lock: dict, asm: Assembly) -> bool:
    """A whole-unit lock validates only against the exact assembly it was
    minted for (the rounds/ranges ride along under that assembly id)."""
    return lock.get("assembly_id") == asm.assembly_id


# ---- Organisation B: impact-only retest + independent reuse grounds ------
def org_impact_only_retest(
    prior_q: Qualification,
    asm: Assembly,
    replacements,
    unchanged_interfaces: Optional[Sequence[str]] = None,
    failed_ranges: Sequence[str] = ("high",),
) -> OrgResult:
    """Measure only the affected ring + directly dependent ranges.

    On the shared history the R2 swap affects ``high`` (it crosses the ring),
    so ``high`` is the only range actually attempted -- and it fails.  ``low``
    depends only on the probe seat, which is provably unchanged, so it is
    **retained** on independent reuse grounds (the retained fact stays
    receiver-checkable via the prior qualification id + fingerprints).

    With ``failed_ranges=()`` (a no-op reseat) nothing needs retesting: both
    ranges are retained, so a dual is legitimately deliverable.
    """
    unchanged = tuple(unchanged_interfaces or ("seat",))
    # Only the ranges we actually exercise are measured; the rest go down the
    # retention path (subject to the unchanged-interface proof).
    decisions = review_desk(
        [prior_q], asm, replacements,
        measured_ranges=(),
        failed_ranges=failed_ranges,
    )
    qual = qualification_from_decisions(asm, decisions)
    problems = verify_retained(qual, {prior_q.qual_id: prior_q}) if qual else []

    return OrgResult(
        org="impact_only",
        assembly=asm,
        qual=qual,
        deliverable=_deliverable(qual),
        evidence_summary={
            "low": decisions["low"].state,
            "high": decisions["high"].state,
            "unchanged_interfaces": list(unchanged),
            "reuse_ground_for_low": (
                decisions["low"].retained_from if decisions["low"].state == "retained" else None
            ),
        },
        retained_problems=problems,
        # Impact-only still refuses to stitch: retention is bound to this
        # assembly's unchanged interfaces, never pooled across frames.
        stitch_blocked=not no_stitch([prior_q, qual], asm.assembly_id),
    )


# ---- Executable anti-stitching guard shared by both orgs ------------------
def no_stitch(sources: Sequence[Optional[Qualification]],
              target_assembly_id: str) -> bool:
    """True iff a **single** source holds both ranges on the target assembly.

    Pooling ``low`` from one source/assembly and ``high`` from another never
    counts, because a two-range proof must hold on one frame.  A legitimate
    dual proof from a *previous* (now-replaced) assembly therefore does **not**
    qualify the present frame: its ``assembly_id`` differs.
    """
    for q in sources:
        if q is not None and q.assembly_id == target_assembly_id and set(RANGES) <= set(q.ranges):
            return True
    return False


def run_both_orgs(failed_ranges: Sequence[str] = ("high",),
                  asm: Optional[Assembly] = None,
                  replacements=None) -> Dict[str, object]:
    """Run the two organisations on the *same* change history and compare.

    Default shared history: start from a valid dual qualification; source swaps
    an appearance-identical R2; high actually fails on the new frame.  Callers
    may pass ``asm``/``replacements``/``failed_ranges`` to drive other histories
    (e.g. a no-op reseat where both pass) -- the comparison logic is identical.
    """
    prior = main_order_dual_pass_with_prior()
    asm = asm or Assembly.build(PROBE, RING_R2, CLAMP_GOOD)
    if replacements is None:
        replacements = [classify_replacement("ring", RING_R.interface_fingerprint,
                                             RING_R2.interface_fingerprint)]
    repl = replacements

    a = org_whole_rig_retest(prior, asm, repl, failed_ranges=failed_ranges)
    b = org_impact_only_retest(prior, asm, repl, failed_ranges=failed_ranges)

    same_deliverable = a.deliverable == b.deliverable
    # The forbidden stitch: pooling ranges from different frames.  Neither
    # route may present that as a two-range proof on the new assembly -- and
    # the old dual proof cannot qualify the new assembly.
    stitched_ok = no_stitch([prior, a.qual, b.qual], asm.assembly_id)
    # Sanity: the old dual proof *does* legitimately cover the *old* assembly.
    old_dual_ok = no_stitch([prior], base_assembly().assembly_id)

    return {
        "prior": prior,
        "assembly": asm,
        "replacements": repl,
        "whole_rig_retest": a,
        "impact_only": b,
        "same_deliverable": same_deliverable,
        "stitched_dual_accepted": stitched_ok,   # must be False
        "old_dual_covers_old_assembly": old_dual_ok,  # must be True
    }


def run_work_orders_both_orgs() -> Dict[str, object]:
    """Drive both organisations' outputs through the required work orders.

    Both orgs end low-only on this history, so *neither* may release the double
    order; *both* may release the low-only order.  The result is identical
    across the two organisations, as required ("按同一变动历史完成两组工作单").
    """
    out = run_both_orgs()
    results: Dict[str, Dict[str, Acceptance]] = {}
    for key in ("whole_rig_retest", "impact_only"):
        org: OrgResult = out[key]
        lab = ReceivingLab()
        lab.install_clamp(CLAMP_GOOD)
        lab.add_staff(good_staff())
        results[key] = {
            "double": lab.receive(double_order(), org.qual, "tech-1", "clamp-good"),
            "low_only": lab.receive(low_order(), org.qual, "tech-1", "clamp-good"),
        }
    out["work_orders"] = results
    return out


# ==========================================================================
# In-session pipeline: clamp -> independent slot recognition -> qualification
# ==========================================================================
def qualify_in_session(
    slot: str = "甲",
    insertion: Optional[Dict[str, str]] = None,
    measured_ranges: Sequence[str] = RANGES,
    failed_ranges: Sequence[str] = (),
    prior: Optional[Sequence[Qualification]] = None,
    replacements=(),
    exercise: str = "FRAME-SESSION",
) -> Dict[str, object]:
    """Full in-session qualification of the frame.

    Steps, all anchored in one real probe-station session:

    1. **装夹 / 独立探头认槽**: run the actual preplan session and recognise
       which identity physically sits at ``slot`` (never inferred from a part
       name or slot order).
    2. **标定**: the recognised identity's own curve is applied to the day's
       raw reading for that slot (via the existing calibrate layer).
    3. The recognised identity must equal the frame's probe -> ``ApprovedClamp``
       (approved clamping relation).  If not, the review desk refuses all
       ranges.
    4. The approved clamping relation, the valid ranges and the replacement
       record are handed to the frame-review desk, which yields the
       qualification a receiving lab can actually use.

    Returns a dict with the session run, the approved clamp, the calibration
    report line, the review decisions and the issued qualification.
    """
    from .calibrate import default_curves, issue_report, SlotReading

    asm = base_assembly()
    approved: ApprovedClamp = approve_clamping_relation(
        asm, slot=slot, insertion=insertion, exercise=exercise
    )

    # Calibration in the same session: the recognised identity's own curve.
    cal_report = None
    if approved.session_ok:
        curves = default_curves()
        raw = 150  # the day's integer reading for the frame's slot
        cal_report = issue_report(
            [SlotReading(slot, raw)], _fixed_from(approved, slot), curves
        )

    decisions = review_desk(
        list(prior or []), asm, list(replacements),
        measured_ranges=measured_ranges,
        failed_ranges=failed_ranges,
        approved_clamp=approved,
    )
    qual = qualification_from_decisions(asm, decisions)
    return {
        "assembly": asm,
        "approved_clamp": approved,
        "calibration_report": cal_report,
        "decisions": decisions,
        "qual": qual,
    }


class _FixedRecon:
    """Tiny adapter so ``issue_report`` can consume the approved recognition."""

    def __init__(self, slot: str, probe_id: str):
        self._slot = slot
        self._probe = probe_id
        self.fixed = {slot: probe_id}
        self.ambiguous = {}

    def evidence_dicts(self):
        return {self._slot: {"kind": "session", "probe_id": self._probe}}


def _fixed_from(approved: ApprovedClamp, slot: str) -> _FixedRecon:
    return _FixedRecon(slot, approved.recognized_probe)
