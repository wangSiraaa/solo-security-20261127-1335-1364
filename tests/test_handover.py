"""Tests for the warehouse hand-over / correction subsystem."""

from __future__ import annotations

import threading

from probestation.handover import (
    HOLD,
    LEGACY_PASS,
    PASS,
    PREP_CLEARED,
    PREP_RECALLED,
    PREP_REJECTED,
    PREP_STUCK,
    QUEUED,
    WAITING,
    WITHDRAWN,
    HANDED_OVER,
    NOTICE_PENDING,
    Warehouse,
    HandoverError,
)
from probestation.workshops import (
    CORRECTED_PROBE,
    INSERTION,
    RAW_R1,
    RAW_R2,
    dual_route_workshop,
    make_station,
    scope_move_and_restore_workshop,
    three_operation_workshop,
    tray_receipt_recovery_workshop,
    withdraw_permit_workshop,
)


def _fresh_wh(rounds=(("R1", RAW_R1), ("R2", RAW_R2))):
    st = make_station(list(rounds))
    return st, Warehouse(st)


def _book(wh, tray, probes, buyer):
    wh.register_tray(tray, probes, buyer_id=buyer)


# --------------------------------------------------------------------------
# Station: rounds, attribution, coincident display values
# --------------------------------------------------------------------------
def test_rounds_get_fresh_session_and_full_attribution():
    st, wh = _fresh_wh()
    r1 = st.rounds["R1"]
    r2 = st.rounds["R2"]
    assert r1.reconstruction.fixed == INSERTION
    assert r2.reconstruction.fixed == INSERTION
    assert r1.session.nonce != r2.session.nonce


def test_same_reading_two_rounds_not_merged():
    """P-B2 reads the identical integer in R1 and R2 but tickets differ by round."""
    st, wh = _fresh_wh()
    t1 = st.ticket_for(CORRECTED_PROBE, "R1")
    t2 = st.ticket_for(CORRECTED_PROBE, "R2")
    assert t1.raw == t2.raw == 200
    assert t1.ticket_id != t2.ticket_id
    assert (t1.round, t2.round) == ("R1", "R2")
    # holding one round must not hold the other
    wh_holds(st, ["R1"])
    assert st.is_effective_hold(CORRECTED_PROBE, "R1")
    assert not st.is_effective_hold(CORRECTED_PROBE, "R2")


def wh_holds(st, rounds):
    st.mark_effective_hold([CORRECTED_PROBE], rounds)


# --------------------------------------------------------------------------
# The three stepwise operations
# --------------------------------------------------------------------------
def test_three_operation_workshop_states():
    w = three_operation_workshop()
    wh = w.warehouse
    # first: genuinely handed over before the correction, kept, only notified
    assert w.first_tray.status == HANDED_OVER
    st = wh.delivery_status(w.first_delivery_no)
    assert st.status == "HANDED_OVER"
    assert st.correction_notice == NOTICE_PENDING
    assert wh.receipt_kept(w.first_delivery_no)
    # stock was not re-deducted for the notice: exactly two deductions, both
    # from actual hand-overs (first + next-round), none for the notice.
    assert len(wh.deductions) == 2
    assert {d["delivery_no"] for d in wh.deductions} == {
        w.first_delivery_no, w.next_round_tray.delivery_no
    }
    # second: scanned only; correction effective; buyer confirmation refused
    assert w.second_tray.status == WITHDRAWN
    # next round: same display value, pass untouched, loaded normally
    assert w.next_round_tray.status == HANDED_OVER


def test_second_tray_buyer_confirmation_reaches_no_old_pass():
    w = three_operation_workshop()
    wh = w.warehouse
    try:
        wh.settle_handover(
            w.second_tray, buyer_signature="x", signed_at="t", operator="clerk"
        )
    except HandoverError as exc:
        assert "withdrawn" in str(exc) or "hold" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("second tray must not hand over")


def test_first_tray_notice_does_not_touch_receipt():
    w = three_operation_workshop()
    wh = w.warehouse
    dv = wh.deliveries[w.first_delivery_no]
    # the receipt body is present and verifies; notice is a separate field
    assert dv.receipt["buyer_signature"] == "BUYER-X/sig"
    assert wh.receipt_kept(w.first_delivery_no)


def test_effective_book_is_append_only():
    w = three_operation_workshop()
    wh = w.warehouse
    rows = list(wh.effective)
    assert any(r.verdict == HOLD and r.probe_id == CORRECTED_PROBE for r in rows)
    assert any(r.action == "hold" for r in rows)


def test_r2_ticket_remains_legacy_pass_in_r1_only_correction():
    w = three_operation_workshop()
    st = w.station
    assert not st.is_effective_hold(CORRECTED_PROBE, "R2")
    assert st.ticket_for(CORRECTED_PROBE, "R2").verdict == LEGACY_PASS


# --------------------------------------------------------------------------
# Correction document / reissue
# --------------------------------------------------------------------------
def test_reissue_document_reuses_attribution_and_tags_revision():
    w = three_operation_workshop()
    wh = w.warehouse
    report, doc = wh.reissue_correction_report(w.correction_id)
    assert doc["correction_id"] == w.correction_id
    assert doc["affected_rounds"] == ["R1"]
    assert doc["independent_revision"] == f"correction:{w.correction_id}"
    # attribution is unchanged from the original session
    attr = doc["attribution"]["R1"]
    assert attr["probe_slot"][CORRECTED_PROBE] is not None
    assert attr["attribution_complete"] is True
    # the affected probe's ticket is tagged with the correction revision
    entry = doc["round_entries"][0]
    assert entry["curve_revision"] == f"correction:{w.correction_id}"
    assert entry["old_verdict"] == LEGACY_PASS
    assert entry["new_verdict"] == HOLD
    assert "doc_tag" in doc


def test_reissue_does_not_merge_rounds():
    st, wh = _fresh_wh()
    _book(wh, "T1", [CORRECTED_PROBE], "B")
    wh.scan_by_receiver("T1", [CORRECTED_PROBE], "R1", scanned_by="r")
    wh.open_work("T1", "B", "R1")
    corr = wh.compose_correction([CORRECTED_PROBE], ["R1", "R2"])
    wh.apply_correction(corr)
    _report, doc = wh.reissue_correction_report(corr.correction_id)
    assert set(doc["attribution"]) == {"R1", "R2"}
    rounds = {e["round"] for e in doc["round_entries"]}
    assert rounds == {"R1", "R2"}


# --------------------------------------------------------------------------
# Scope move and restore
# --------------------------------------------------------------------------
def test_scope_move_unholds_second_tray():
    w = scope_move_and_restore_workshop()
    wh = w.warehouse
    assert w.second_tray.status == HANDED_OVER
    assert w.second_delivery_no is not None
    # moving the scope to R3 appended a restore row for R1's probe
    assert any(r.action == "restore" and r.round == "R1" for r in wh.effective)


def test_restore_returns_to_original_and_is_append_only():
    w = scope_move_and_restore_workshop()
    wh = w.warehouse
    base = wh._find_correction(w.correction_id)
    assert base.active is False
    # history preserved: earlier hold rows are still in the book
    assert any(r.action == "hold" for r in wh.effective)
    assert any(r.action == "restore" for r in wh.effective)


# --------------------------------------------------------------------------
# Permit withdrawal under the next round's buyer
# --------------------------------------------------------------------------
def test_withdraw_permit_keeps_tray_in_warehouse():
    w = withdraw_permit_workshop()
    assert w.work.status == WITHDRAWN
    assert w.warehouse.tray_location("TR-3") == "yard"
    ok, why = w.warehouse.check_permit(w.work)
    assert not ok


# --------------------------------------------------------------------------
# Locating an old delivery from the tray receipt
# --------------------------------------------------------------------------
def test_tray_receipt_locates_after_paper_lost():
    w = tray_receipt_recovery_workshop()
    found = w.warehouse.locate_tray("TR-1")
    assert len(found) == 1
    assert found[0]["delivery_no"] == w.delivery_no
    assert found[0]["status"] == "HANDED_OVER"
    assert found[0]["paper_receipt_lost"] is True
    assert found[0]["receipt_present"] is True


def test_delivery_status_survives_correction_notice():
    w = three_operation_workshop()
    wh = w.warehouse
    dv = wh.deliveries[w.first_delivery_no]
    st = wh.delivery_status(w.first_delivery_no)
    assert st.receipt == dv.receipt  # receipt kept verbatim
    assert st.correction_notice == NOTICE_PENDING


# --------------------------------------------------------------------------
# Both legal routes share the same promise
# --------------------------------------------------------------------------
def test_dual_route_controlled_and_advisory_refuse_holds():
    w = dual_route_workshop()
    assert w.controlled_delivery_no is not None  # clean tray goes out
    assert w.controlled_error and "withdrawn" in w.controlled_error
    assert w.advisory_held_label_status == PREP_REJECTED
    assert w.advisory_delivery_no is None


def test_advisory_clean_tray_loads_and_label_cleared():
    st, wh = _fresh_wh(rounds=[("R1", RAW_R1)])
    _book(wh, "ADV", ["P-A1"], "B")
    wh.scan_by_receiver("ADV", ["P-A1"], "R1", scanned_by="r")
    work = wh.open_work("ADV", "B", "R1")
    lab = wh.make_prep_label(work)
    assert lab.status == PREP_STUCK
    assert wh.gate_check(lab.label_id).status == PREP_CLEARED
    no = wh.advisory_delivery(
        work, buyer_signature="B/sig", signed_at="t", operator="clerk"
    )
    assert wh.delivery_status(no).status == "HANDED_OVER"


def test_advisory_delayed_recall_receipt_still_refused_on_hold():
    st, wh = _fresh_wh(rounds=[("R1", RAW_R1)])
    _book(wh, "ADV", [CORRECTED_PROBE], "B")
    wh.scan_by_receiver("ADV", [CORRECTED_PROBE], "R1", scanned_by="r")
    work = wh.open_work("ADV", "B", "R1")
    lab = wh.make_prep_label(work)
    corr = wh.compose_correction([CORRECTED_PROBE], ["R1"])
    wh.apply_correction(corr)
    # label recalled by effectiveness
    assert wh.prep_labels[lab.label_id].status == PREP_RECALLED
    # recall receipt is "late": the clerk re-checks at the gate anyway
    assert wh.gate_check(lab.label_id).status == PREP_REJECTED
    try:
        wh.advisory_delivery(
            work, buyer_signature="B/sig", signed_at="t", operator="clerk"
        )
    except HandoverError:
        pass
    else:  # pragma: no cover
        raise AssertionError("held tray must not leave at the gate")


# --------------------------------------------------------------------------
# Controlled window: must be called; correction between call and hand-over
# --------------------------------------------------------------------------
def test_controlled_requires_window_call():
    st, wh = _fresh_wh(rounds=[("R1", RAW_R1)])
    _book(wh, "T", ["P-A1"], "B")
    wh.scan_by_receiver("T", ["P-A1"], "R1", scanned_by="r")
    work = wh.open_work("T", "B", "R1")
    try:
        wh.controlled_delivery(
            work, buyer_signature="B/s", signed_at="t", operator="c"
        )
    except HandoverError as exc:
        assert "call" in str(exc).lower()
    else:  # pragma: no cover
        raise AssertionError("must require a window call")


def test_controlled_window_closes_when_correction_lands_between():
    """Call the number, then a correction lands; hand-over must refuse."""
    st, wh = _fresh_wh(rounds=[("R1", RAW_R1)])
    _book(wh, "T", [CORRECTED_PROBE], "B")
    wh.scan_by_receiver("T", [CORRECTED_PROBE], "R1", scanned_by="r")
    work = wh.open_work("T", "B", "R1")
    wh.call_to_window(work)
    assert work.status == WAITING
    corr = wh.compose_correction([CORRECTED_PROBE], ["R1"])
    wh.apply_correction(corr)
    assert work.status == WITHDRAWN
    try:
        wh.controlled_delivery(
            work, buyer_signature="B/s", signed_at="t", operator="c"
        )
    except HandoverError as exc:
        assert "withdraw" in str(exc).lower()
    else:  # pragma: no cover
        raise AssertionError("closed window must refuse")


# --------------------------------------------------------------------------
# Role separation
# --------------------------------------------------------------------------
def test_buyer_signature_required_for_hand_over():
    st, wh = _fresh_wh(rounds=[("R1", RAW_R1)])
    _book(wh, "T", ["P-A1"], "B")
    wh.scan_by_receiver("T", ["P-A1"], "R1", scanned_by="r")
    work = wh.open_work("T", "B", "R1")
    try:
        wh.settle_handover(work, buyer_signature="", signed_at="t", operator="c")
    except HandoverError as exc:
        assert "signature" in str(exc).lower()
    else:  # pragma: no cover
        raise AssertionError("clerk alone cannot close a hand-over")


def test_roles_are_distinct_entrypoints():
    """Scan, prep-label and hand-over are separate calls."""
    assert hasattr(Warehouse, "scan_by_receiver")
    assert hasattr(Warehouse, "make_prep_label")
    assert hasattr(Warehouse, "settle_handover")
    assert hasattr(Warehouse, "hand_over")


# --------------------------------------------------------------------------
# One tray, one round (no crossing by coincident reading)
# --------------------------------------------------------------------------
def test_one_tray_one_round_guard():
    st, wh = _fresh_wh(rounds=[("R1", RAW_R1)])
    _book(wh, "T", ["P-A1"], "B")
    wh.scan_by_receiver("T", ["P-A1"], "R1", scanned_by="r")
    wh.open_work("T", "B", "R1")
    try:
        wh.open_work("T", "B", "R1")
    except HandoverError as exc:
        assert "already used" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("same tray/round must be refused")


def test_two_rounds_same_tray_allowed():
    st, wh = _fresh_wh(rounds=[("R1", RAW_R1), ("R2", RAW_R2)])
    _book(wh, "T", [CORRECTED_PROBE], "B")
    w1 = wh.open_work("T", "B", "R1")
    w2 = wh.open_work("T", "B", "R2")
    assert w1.ticket_id != w2.ticket_id
    assert w1.round == "R1" and w2.round == "R2"


# --------------------------------------------------------------------------
# Withdrawal bookkeeping and re-permitting
# --------------------------------------------------------------------------
def test_correction_withdraws_waiting_permit_and_can_be_reissued():
    st, wh = _fresh_wh(rounds=[("R1", RAW_R1), ("R2", RAW_R2)])
    _book(wh, "T", [CORRECTED_PROBE], "B")
    wh.scan_by_receiver("T", [CORRECTED_PROBE], "R1", scanned_by="r")
    work = wh.open_work("T", "B", "R1")
    corr = wh.compose_correction([CORRECTED_PROBE], ["R1"])
    wh.apply_correction(corr)
    assert work.status == WITHDRAWN
    # re-permit in a clean round: same tray, no new stock deduction
    n = len(wh.deductions)
    new = wh.make_restored_work(work, new_round="R2")
    assert new.status == QUEUED
    assert new.round == "R2"
    assert len(wh.deductions) == n  # notification, not a new deduction


def test_compose_is_not_effective_until_applied():
    st, wh = _fresh_wh(rounds=[("R1", RAW_R1)])
    _book(wh, "T", [CORRECTED_PROBE], "B")
    wh.scan_by_receiver("T", [CORRECTED_PROBE], "R1", scanned_by="r")
    work = wh.open_work("T", "B", "R1")
    corr = wh.compose_correction([CORRECTED_PROBE], ["R1"])
    assert corr.active is False
    ok, _ = wh.check_permit(work)
    assert ok  # still clear: composed but not effective
    wh.apply_correction(corr)
    ok2, _ = wh.check_permit(work)
    assert not ok2


def test_correction_alert_message_only_still_makes_effective():
    """A message-only alert is a separate fact from effectiveness; applying it
    still makes the hold effective (no auto-operation coins both)."""
    st, wh = _fresh_wh(rounds=[("R1", RAW_R1)])
    _book(wh, "T", [CORRECTED_PROBE], "B")
    wh.scan_by_receiver("T", [CORRECTED_PROBE], "R1", scanned_by="r")
    work = wh.open_work("T", "B", "R1")
    corr = wh.compose_correction(
        [CORRECTED_PROBE], ["R1"], alert_status="message-only"
    )
    assert work.status == QUEUED  # composing alone changes nothing
    wh.apply_correction(corr)
    assert work.status == WITHDRAWN
    assert wh._find_correction(corr.correction_id).alert_status == "message-only"


# --------------------------------------------------------------------------
# Concurrency: the lock makes label+hand-over atomic vs. a correction
# --------------------------------------------------------------------------
def _race_handover_vs_correction(order: str):
    """Call the window, then order hand-over and correction deterministically.

    ``order == "ho-first"`` : hand-over acquires the lock, correction waits.
    ``order == "corr-first"``: correction acquires the lock, hand-over waits.
    Returns the outcome dict and the warehouse.
    """
    st, wh = _fresh_wh(rounds=[("R1", RAW_R1)])
    _book(wh, "T", [CORRECTED_PROBE], "B")
    wh.scan_by_receiver("T", [CORRECTED_PROBE], "R1", scanned_by="r")
    work = wh.open_work("T", "B", "R1")
    wh.call_to_window(work)
    results = {}

    def do_handover():
        try:
            results["no"] = wh.controlled_delivery(
                work, buyer_signature="B/s", signed_at="t", operator="c"
            )
        except HandoverError as exc:
            results["err"] = str(exc)

    def do_correction():
        wh.apply_correction(wh.compose_correction([CORRECTED_PROBE], ["R1"]))

    first, second = (
        (do_handover, do_correction)
        if order == "ho-first"
        else (do_correction, do_handover)
    )
    t1 = threading.Thread(target=first)
    t1.start()
    t1.join()                 # serialise the *ordering* deterministically
    t2 = threading.Thread(target=second)
    t2.start()
    t2.join()
    return results, wh, work


def test_controlled_delivery_atomic_both_orderings():
    # hand-over first: the tray genuinely leaves before the hold lands.
    results, wh, work = _race_handover_vs_correction("ho-first")
    assert "no" in results
    assert work.status == HANDED_OVER
    assert wh.receipt_kept(results["no"])
    # correction effective afterwards just attaches a notice; receipt intact.
    assert wh.delivery_status(results["no"]).correction_notice == NOTICE_PENDING

    # correction first: the window closes; hand-over is refused, no half-state.
    results2, wh2, work2 = _race_handover_vs_correction("corr-first")
    assert "no" not in results2 and "err" in results2
    assert work2.status == WITHDRAWN
    assert work2.delivery_no is None
    assert wh2.deliveries == {}


def test_controlled_delivery_is_atomic_against_correction():
    """Randomised interleaving: every outcome is consistent -- handed over with
    a verifying receipt, or refused with the work withdrawn -- never a
    half-state and never a hold-affected hand-over."""
    seen = set()
    for _ in range(60):
        st, wh = _fresh_wh(rounds=[("R1", RAW_R1)])
        _book(wh, "T", [CORRECTED_PROBE], "B")
        wh.scan_by_receiver("T", [CORRECTED_PROBE], "R1", scanned_by="r")
        work = wh.open_work("T", "B", "R1")
        wh.call_to_window(work)
        started = threading.Barrier(2)
        results = {}

        def do_handover():
            started.wait()
            try:
                results["no"] = wh.controlled_delivery(
                    work, buyer_signature="B/s", signed_at="t", operator="c"
                )
            except HandoverError as exc:
                results["err"] = str(exc)

        def do_correction():
            started.wait()
            wh.apply_correction(wh.compose_correction([CORRECTED_PROBE], ["R1"]))

        t1 = threading.Thread(target=do_handover)
        t2 = threading.Thread(target=do_correction)
        t1.start(); t2.start(); t1.join(); t2.join()

        if "no" in results:
            seen.add("handover")
            assert wh.receipt_kept(results["no"])
            assert work.status == HANDED_OVER
        else:
            seen.add("refused")
            assert "err" in results
            assert work.status == WITHDRAWN
            assert work.delivery_no is None
    assert seen  # at least one branch observed (GIL scheduling may favour one)



# --------------------------------------------------------------------------
# The metrology change to the live curve is a SEPARATE fact from the
# warehouse's already-received paper slip.
# --------------------------------------------------------------------------
def test_live_curve_change_is_not_an_automatic_handover_operation():
    st, wh = _fresh_wh(rounds=[("R1", RAW_R1)])
    _book(wh, "T", [CORRECTED_PROBE], "B")
    wh.scan_by_receiver("T", [CORRECTED_PROBE], "R1", scanned_by="r")
    work = wh.open_work("T", "B", "R1")

    # 1) metrology modifies the *live* curve
    st.override_curve(
        CORRECTED_PROBE,
        [(128, 9.9), (180, 19.9), (250, 39.9)],
        revision="cal-live-2",
    )
    # the paper slip in the warehouse has NOT been recomputed, and no permit
    # has been pulled: changing the live curve alone changes nothing here.
    assert work.status == QUEUED
    assert wh.tickets[work.ticket_id].curve_revision != "cal-live-2"
    ok, _ = wh.check_permit(work)
    assert ok

    # 2) the correction must still be *composed* and *applied* explicitly
    corr = wh.compose_correction([CORRECTED_PROBE], ["R1"])
    assert work.status == QUEUED          # compose alone still does nothing
    wh.apply_correction(corr)
    assert work.status == WITHDRAWN       # only effectiveness pulls the permit


def test_reissue_report_has_real_lines_with_attribution_unchanged():
    w = three_operation_workshop()
    wh = w.warehouse
    rep, doc = wh.reissue_correction_report(w.correction_id)
    assert len(rep.lines) == 6
    assert rep.unresolved_slots == []
    # attribution identical to the original round's attribution
    orig = w.station.rounds["R1"].reconstruction.fixed
    by_slot = {ln.slot: ln.identity for ln in rep.lines}
    assert by_slot == orig
    # the corrected probe's line is present and converted (not raw-only)
    pb2 = next(ln for ln in rep.lines if ln.identity == CORRECTED_PROBE)
    assert pb2.converted is not None
    assert pb2.basis == "read+certified"


def test_open_work_ticket_reflects_already_effective_hold():
    """A work opened after a hold is already effective must carry a hold ticket."""
    st, wh = _fresh_wh(rounds=[("R1", RAW_R1)])
    _book(wh, "T", ["P-A1", CORRECTED_PROBE], "B")
    wh.scan_by_receiver("T", ["P-A1", CORRECTED_PROBE], "R1", scanned_by="r")
    wh.apply_correction(wh.compose_correction([CORRECTED_PROBE], ["R1"]))
    work = wh.open_work("T", "B", "R1")
    assert wh.tickets[work.ticket_id].verdict == HOLD
    ok, _ = wh.check_permit(work)
    assert not ok


def test_open_work_ticket_updated_after_hold_then_restore():
    st, wh = _fresh_wh(rounds=[("R1", RAW_R1), ("R2", RAW_R2)])
    _book(wh, "T", [CORRECTED_PROBE], "B")
    wh.scan_by_receiver("T", [CORRECTED_PROBE], "R1", scanned_by="r")
    work = wh.open_work("T", "B", "R1")
    assert wh.tickets[work.ticket_id].verdict == PASS
    corr = wh.compose_correction([CORRECTED_PROBE], ["R1"])
    wh.apply_correction(corr)
    assert wh.tickets[work.ticket_id].verdict == HOLD
    assert work.status == WITHDRAWN
    wh.move_correction_scope(corr.correction_id, new_rounds=["R2"])
    assert wh.tickets[work.ticket_id].verdict == PASS
    assert work.status == QUEUED
