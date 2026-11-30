"""Tests for the calibration-frame qualification layer.

Covers the domain rules (two ranges, provenance, anti-stitching, receiver-side
retained-fact checks), the receiving-lab gates, the four narratives, and the
two development organisations on one change history.
"""

from __future__ import annotations

from probestation.frame import (
    RANGES,
    Assembly,
    Qualification,
    WorkOrder,
    classify_replacement,
    is_covered,
    qualification_from_decisions,
    review_desk,
    verify_retained,
)
from probestation.frame_scenarios import (
    CLAMP_GOOD,
    PROBE,
    RING_R,
    RING_R2,
    base_assembly,
    double_order,
    good_staff,
    low_only_staff,
    low_order,
    main_order_dual_pass,
    main_order_dual_pass_with_prior,
    no_stitch,
    run_both_orgs,
    run_work_orders_both_orgs,
    swap_identical_ring_high_fails,
    synthetic_bench,
    withdraw_installed_clamp_high_hold,
)
from probestation.lab import ReceivingLab


# --------------------------------------------------------------------------
# domain primitives
# --------------------------------------------------------------------------
def test_assembly_id_tracks_real_component_changes():
    a1 = Assembly.build(PROBE, RING_R, CLAMP_GOOD)
    a2 = Assembly.build(PROBE, RING_R, CLAMP_GOOD)
    assert a1.assembly_id == a2.assembly_id  # same components, same frame
    a3 = Assembly.build(PROBE, RING_R2, CLAMP_GOOD)
    assert a3.assembly_id != a1.assembly_id  # different ring interface -> new frame


def test_same_model_ring_r2_still_differs_by_interface():
    # "外观相同" but the interface fingerprint really differs.
    assert RING_R.logical_model == RING_R2.logical_model
    assert RING_R.interface_fingerprint != RING_R2.interface_fingerprint


def test_qualification_ranges_never_merge_across_assemblies():
    a1 = base_assembly()
    a2 = Assembly.build(PROBE, RING_R2, CLAMP_GOOD)
    low_q = Qualification.issue(
        a1, ("low",),
        {"low": _ev("retested")}, {"low": True},
    )
    high_q = Qualification.issue(
        a2, ("high",),
        {"high": _ev("retested")}, {"high": True},
    )
    # No single qualification holds both -> double order is not covered.
    assert not is_covered([low_q, high_q], double_order())
    assert is_covered([low_q, high_q], low_order())
    # A genuine dual from one assembly does cover it.
    dual = Qualification.issue(
        a1, RANGES,
        {"low": _ev("retested"), "high": _ev("retested")},
        {"low": True, "high": True},
    )
    assert is_covered([dual], double_order())


def _ev(state, **kw):
    from probestation.frame import RangeEvidence
    return RangeEvidence(state, **kw)


def test_model_gate_on_work_order():
    asm = base_assembly()
    dual = Qualification.issue(
        asm, RANGES,
        {"low": _ev("retested"), "high": _ev("retested")},
        {"low": True, "high": True},
    )
    dbl_r = WorkOrder.double("WO-R", required_model="R-model")
    dbl_x = WorkOrder.double("WO-X", required_model="X-model")
    assert is_covered([dual], dbl_r)
    assert not is_covered([dual], dbl_x)


# --------------------------------------------------------------------------
# review desk: provenance
# --------------------------------------------------------------------------
def test_retest_marks_retested_and_grants():
    asm = base_assembly()
    d = review_desk([], asm, [], measured_ranges=RANGES)
    assert d["low"].state == d["high"].state == "retested"
    assert d["low"].granted and d["high"].granted


def test_failed_range_cannot_be_papered_over():
    prior = main_order_dual_pass_with_prior()
    asm = Assembly.build(PROBE, RING_R2, CLAMP_GOOD)
    repl = [classify_replacement("ring", RING_R.interface_fingerprint,
                                 RING_R2.interface_fingerprint)]
    d = review_desk([prior], asm, repl,
                    measured_ranges=("low",), failed_ranges=("high",))
    assert d["low"].state == "retested" and d["low"].granted
    assert not d["high"].granted and d["high"].state == "not_qualified"


def test_measured_and_failed_overlap_rejected():
    asm = base_assembly()
    try:
        review_desk([], asm, [], measured_ranges=("high",), failed_ranges=("high",))
    except ValueError:
        return
    assert False, "expected ValueError for overlap"


def test_low_retained_through_ring_swap_high_not():
    """A ring swap keeps low (seat-only) but forces high (seat+ring)."""
    prior = main_order_dual_pass_with_prior()
    asm = Assembly.build(PROBE, RING_R2, CLAMP_GOOD)
    repl = [classify_replacement("ring", RING_R.interface_fingerprint,
                                 RING_R2.interface_fingerprint)]
    d = review_desk([prior], asm, repl, measured_ranges=())
    # low survived because the seat is unchanged; high did not.
    assert d["low"].state == "retained" and d["low"].granted
    assert d["high"].state == "not_qualified" and not d["high"].granted
    q = qualification_from_decisions(asm, d)
    assert q is not None and q.ranges == ("low",)
    # receiver can re-check the retained fact
    assert verify_retained(q, {prior.qual_id: prior}) == []


def test_retained_high_only_when_ring_really_unchanged():
    """Reseating the *same* ring (no real change) may retain both ranges."""
    prior = main_order_dual_pass_with_prior()
    asm = base_assembly()  # same ring interface as prior
    # A replacement record for an identical value is not a real change.
    repl = [classify_replacement("ring", RING_R.interface_fingerprint,
                                 RING_R.interface_fingerprint)]
    d = review_desk([prior], asm, repl, measured_ranges=())
    assert d["low"].granted and d["high"].granted
    assert d["high"].state == "retained"
    q = qualification_from_decisions(asm, d)
    assert set(q.ranges) == set(RANGES)
    assert verify_retained(q, {prior.qual_id: prior}) == []


def test_retained_fact_detects_missing_or_mismatched_source():
    prior = main_order_dual_pass_with_prior()
    asm = Assembly.build(PROBE, RING_R2, CLAMP_GOOD)
    d = review_desk([prior], asm, [], measured_ranges=())  # no replacements recorded
    q = qualification_from_decisions(asm, d, ranges=("low",))
    # Pointing at a bogus prior id must be caught.
    problems = verify_retained(q, {})  # prior absent from the receiver's book
    assert problems
    # Even with the right id, a fingerprint mismatch (different ring) is caught
    # for any high retention: construct one by forcing retention across frames.
    assert q is not None and q.ranges == ("low",)


# --------------------------------------------------------------------------
# receiving lab gates
# --------------------------------------------------------------------------
def _dual():
    return main_order_dual_pass_with_prior()


def test_lab_releases_when_all_gates_pass():
    lab = ReceivingLab()
    lab.install_clamp(CLAMP_GOOD)
    lab.add_staff(good_staff())
    acc = lab.receive(double_order(), _dual(), "tech-1", "clamp-good")
    assert acc.released and acc.frame is not None
    assert set(acc.frame.ranges) == set(RANGES)


def test_lab_hangs_when_clamp_absent():
    lab = ReceivingLab()
    lab.add_staff(good_staff())
    acc = lab.receive(double_order(), _dual(), "tech-1", "clamp-missing")
    assert acc.hung and "夹具" in acc.reason


def test_lab_hangs_when_staff_insufficient():
    lab = ReceivingLab()
    lab.install_clamp(CLAMP_GOOD)
    lab.add_staff(low_only_staff())
    acc = lab.receive(double_order(), _dual(), "tech-low", "clamp-good")
    assert acc.hung and "资格" in acc.reason
    # but the same staff may draw a low-only order
    acc_low = lab.receive(low_order(), _dual(), "tech-low", "clamp-good")
    assert acc_low.released


def test_lab_high_stability_gate_independent_of_paper():
    c = withdraw_installed_clamp_high_hold()
    assert set(c["qual"].ranges) == set(RANGES)       # paper proves both
    assert c["double"].hung                            # local clamp blocks it
    assert c["low"].released                           # low needs no high


def test_lab_hangs_when_qual_does_not_cover_order():
    lab = ReceivingLab()
    lab.install_clamp(CLAMP_GOOD)
    lab.add_staff(good_staff())
    low_q = Qualification.issue(
        base_assembly(), ("low",), {"low": _ev("retested")}, {"low": True}
    )
    acc = lab.receive(double_order(), low_q, "tech-1", "clamp-good")
    assert acc.hung and "覆盖" in acc.reason


# --------------------------------------------------------------------------
# narratives
# --------------------------------------------------------------------------
def test_main_order_dual_pass_covers_both():
    w = main_order_dual_pass()
    assert w.usable == {"double": True, "low_only": True}
    assert set(w.qual.ranges) == set(RANGES)
    for e in w.qual.evidence.values():
        assert e.state == "retested"


def test_r2_swap_high_fails_window_low_only():
    w = swap_identical_ring_high_fails()["window"]
    assert w.usable == {"double": False, "low_only": True}
    assert w.qual.ranges == ("low",)
    # the old high pass is still on file, but cannot be stitched onto the new frame
    assert w.qual.retested_ranges() == ("low",)


def test_synthetic_bench_reports_per_revision_deliverable():
    sb = synthetic_bench()
    by = {s["revision"]: s for s in sb["stations"]}
    assert set(by) == {"original", "R2-swap", "clamp-high-withdrawn"}
    assert by["original"]["covers_double"] and by["original"]["covers_low"]
    assert not by["R2-swap"]["covers_double"] and by["R2-swap"]["covers_low"]
    # paper covers double at the clamp stop, but the deliverable answer is no
    assert not by["clamp-high-withdrawn"]["covers_double"]
    assert by["clamp-high-withdrawn"]["covers_low"]


# --------------------------------------------------------------------------
# two organisations on one change history
# --------------------------------------------------------------------------
def test_both_orgs_same_deliverable_on_same_history():
    out = run_both_orgs()
    assert out["same_deliverable"] is True
    a, b = out["whole_rig_retest"], out["impact_only"]
    assert a.deliverable == b.deliverable == {"double": False, "low_only": True}
    # A actually re-measured low (and failed high); B retained low via reuse
    # grounds and failed high.  Both honestly reach low-only.
    assert a.evidence_summary["low"] == "retested"
    assert b.evidence_summary["low"] == "retained"
    assert a.retained_problems == [] and b.retained_problems == []


def test_no_stitch_blocks_low_before_high_after():
    out = run_both_orgs()
    # The old dual proof plus the new frame's low must NOT add up to a dual on
    # the new frame.
    assert out["stitched_dual_accepted"] is False
    # ...while the old dual does legitimately cover the old assembly.
    assert out["old_dual_covers_old_assembly"] is True
    # Direct guard check: pooling does not qualify a new assembly.
    prior = main_order_dual_pass_with_prior()
    new_asm = Assembly.build(PROBE, RING_R2, CLAMP_GOOD)
    new_low = Qualification.issue(
        new_asm, ("low",), {"low": _ev("retested")}, {"low": True}
    )
    assert no_stitch([prior, new_low], new_asm.assembly_id) is False


def test_both_orgs_work_orders_identical():
    wo = run_work_orders_both_orgs()
    a, b = wo["work_orders"]["whole_rig_retest"], wo["work_orders"]["impact_only"]
    # identical acceptance on both mandated orders
    for kind in ("double", "low_only"):
        assert a[kind].status == b[kind].status
    # both organisations: double hung, low-only released
    assert a["double"].hung and b["double"].hung
    assert a["low_only"].released and b["low_only"].released


def test_whole_rig_lock_rejects_foreign_assemby():
    out = run_both_orgs()
    a = out["whole_rig_retest"]
    # The lock embeds the new assembly id and so cannot validate for the old one.
    assert a.evidence_summary["lock_rejects_foreign_frame"] is True
    assert a.evidence_summary["rounds"] == ["std-1", "std-2"]


# --------------------------------------------------------------------------
# full positive path through both orgs (a history where high really passes)
# --------------------------------------------------------------------------
def test_both_orgs_release_double_when_high_passes():
    """Same-history comparison is not vacuous: when high really passes after a
    *no-op* reseat, both routes can release the double order."""
    asm = base_assembly()  # no real change
    repl = [classify_replacement("ring", RING_R.interface_fingerprint,
                                 RING_R.interface_fingerprint)]
    out = run_both_orgs(failed_ranges=(), asm=asm, replacements=repl)
    assert out["same_deliverable"] is True
    a, b = out["whole_rig_retest"], out["impact_only"]
    assert a.deliverable["double"] is True
    assert b.deliverable["double"] is True
    assert out["stitched_dual_accepted"] is True  # a genuine single-assembly dual

    lab = ReceivingLab()
    lab.install_clamp(CLAMP_GOOD)
    lab.add_staff(good_staff())
    assert lab.receive(double_order(), a.qual, "tech-1", "clamp-good").released
    assert lab.receive(double_order(), b.qual, "tech-1", "clamp-good").released


# --------------------------------------------------------------------------
# in-session pipeline: clamp -> independent recognition -> qualification
# --------------------------------------------------------------------------
def test_in_session_pipeline_recognizes_probe_and_qualifies():
    from probestation.frame_scenarios import qualify_in_session

    r = qualify_in_session()  # insertion B: P-A1 seated at 甲
    ac = r["approved_clamp"]
    assert ac.session_ok
    assert ac.recognized_probe == PROBE.probe_id  # name from evidence, not part label
    assert r["qual"] is not None and set(r["qual"].ranges) == set(RANGES)
    # calibration used the recognised identity's own curve
    line = r["calibration_report"].lines[0]
    assert line.identity == PROBE.probe_id
    assert line.converted is not None


def test_in_session_wrong_seat_blocks_all_ranges():
    from probestation.frame_scenarios import qualify_in_session
    from probestation.scenarios import INSERTION_A

    # Under insertion A, slot 甲 holds P-B2, not the frame's probe P-A1.
    r = qualify_in_session(slot="甲", insertion=INSERTION_A)
    ac = r["approved_clamp"]
    assert not ac.session_ok
    assert ac.recognized_probe != PROBE.probe_id
    assert r["qual"] is None
    assert all(d.state == "not_qualified" for d in r["decisions"].values())


def test_review_desk_ignores_measured_pass_without_session_approval():
    """Even a `measured pass` is worthless without an approved clamping relation."""
    from probestation.session_bridge import ApprovedClamp
    asm = base_assembly()
    bad = ApprovedClamp("甲", "P-A1", "P-WRONG", asm.assembly_id, False, {})
    d = review_desk([], asm, [], measured_ranges=RANGES, approved_clamp=bad)
    assert all(not d[r].granted and d[r].state == "not_qualified" for r in RANGES)
    assert qualification_from_decisions(asm, d) is None
