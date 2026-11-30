"""Tests for the integer-paper / exact-rational attachment subsystem.

Each test maps to a requirement in the task: the 49/10 vs 51/10 pair printing
the same integer 5, the inclusive boundary at exactly 5, the calibration
correction that flips a release, scope revocation, exact equivalent-unit
verdicts, the preserved paper lookup, and the two attachment designs agreeing.
"""

from __future__ import annotations

import copy
from fractions import Fraction

from probestation.tolerance.calibration import CalibrationRegistry
from probestation.tolerance.credential import MODE_RAW, MODE_STANDARD
from probestation.tolerance.factory import (
    CURVE_R1,
    PROBE,
    REV_BOUND,
    REV_R1,
    REV_R2,
    SCOPE,
    UNIT_U,
    UNIT_V,
    mode_a_window,
    mode_b_window,
    order_in_u,
    order_in_v,
    policy,
    registry_r1_current,
    registry_r2_current,
    registry_with_boundary,
    station,
    unit_table,
)
from probestation.tolerance.rational import nearest_integer
from probestation.tolerance.sampling import AccessDenied, Role
from probestation.tolerance.window import RejectReason


# --------------------------------------------------------------------------
# exact arithmetic foundations
# --------------------------------------------------------------------------
def test_piecewise_interpolation_is_exact():
    reg = registry_r1_current()
    r1 = reg.calibrate(PROBE, 5)
    assert r1.value == Fraction(49, 10)
    assert r1.revision == REV_R1 and r1.unit == UNIT_U
    # same small integer under the corrected revision
    r2 = registry_r2_current().calibrate(PROBE, 5)
    assert r2.value == Fraction(51, 10) and r2.raw == r1.raw == 5


def test_paper_rounds_both_values_to_same_integer():
    assert nearest_integer(Fraction(49, 10)) == 5
    assert nearest_integer(Fraction(51, 10)) == 5
    assert nearest_integer(Fraction(5)) == 5
    # the tie rule is fixed and exact
    assert nearest_integer(Fraction(11, 2)) == 6


def test_equivalent_unit_factor_is_exact():
    t = unit_table()
    assert t.to_standard(Fraction(15, 7), UNIT_V) == Fraction(5)
    assert t.from_standard(Fraction(5), UNIT_V) == Fraction(15, 7)
    assert t.to_standard(Fraction(49, 10), UNIT_U) == Fraction(49, 10)


# --------------------------------------------------------------------------
# the headline pair: same paper integer, opposite verdicts
# --------------------------------------------------------------------------
def _admit(window, st, reading, order):
    # The window verifies the attachment HMAC itself; the station call below is
    # an independent cross-check kept in the tamper tests.
    assert st.verify_attachment(Role.WINDOW, reading.token)
    return window.evaluate(Role.WINDOW, reading.token, order, reading.item_id)


def test_same_integer_forty_nine_admits_fifty_one_rejects():
    reg = registry_r1_current()
    st = station(reg)
    win_a = mode_a_window(reg, policy(), st)
    win_b = mode_b_window(reg, policy(), st)
    order = order_in_u(Fraction(5))

    first = st.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-49", MODE_STANDARD)
    second = st.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-51", MODE_RAW)
    # R1 alone gives 49/10; build the 51/10 piece under the corrected curve.
    reg2 = registry_r2_current()
    st2 = station(reg2)
    other = st2.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-51B", MODE_STANDARD)

    assert first.card.printed_integer == second.card.printed_integer == other.card.printed_integer == 5
    assert first.value.value == Fraction(49, 10)
    assert other.value.value == Fraction(51, 10)

    v_first = _admit(win_a, st, first, order)
    v_other = _admit(mode_a_window(reg2, policy(), st2), st2, other, order)
    assert v_first.admitted and not v_other.admitted
    assert v_other.reason == RejectReason.OUT_OF_TOLERANCE

    # the 51/10 raw-evidence attachment must agree on the verdict
    raw_token_win = mode_b_window(reg2, policy(), st2)
    v_raw = _admit(raw_token_win, st2, other, order)
    assert v_raw.reason == RejectReason.WRONG_MODE  # A-window/B-mode separation
    other_raw = st2.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-51C", MODE_RAW)
    assert not _admit(raw_token_win, st2, other_raw, order).admitted


def test_boundary_exactly_five_is_admitted_when_inclusive():
    reg = registry_with_boundary()
    assert reg.current_revision(PROBE) == REV_BOUND
    st = station(reg)
    win = mode_a_window(reg, policy(), st)
    reading = st.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-EDGE", MODE_STANDARD)
    assert reading.value.value == Fraction(5)
    verdict = _admit(win, st, reading, order_in_u(Fraction(5), inclusive=True))
    assert verdict.admitted
    # flipping only the order's equality policy, same physical value, rejects
    exclusive = _admit(win, st, reading, order_in_u(Fraction(5), inclusive=False))
    assert not exclusive.admitted and exclusive.reason == RejectReason.OUT_OF_TOLERANCE


# --------------------------------------------------------------------------
# calibration correction: same paper, same order, decision must change
# --------------------------------------------------------------------------
def test_calibration_correction_flips_release_but_keeps_paper_five():
    order = order_in_u(Fraction(5))

    st1 = station(registry_r1_current())
    reading_r1 = st1.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-X", MODE_STANDARD)
    win1 = mode_a_window(registry_r1_current(), policy(), st1)
    assert _admit(win1, st1, reading_r1, order).admitted

    # sampling side corrects the current calibration to the 51/10 revision
    reg2 = registry_r2_current()
    st2 = station(reg2)
    reading_r2 = st2.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-Y", MODE_STANDARD)
    win2 = mode_a_window(reg2, policy(), st2)
    verdict = _admit(win2, st2, reading_r2, order)
    assert reading_r1.card.printed_integer == reading_r2.card.printed_integer == 5
    assert not verdict.admitted and verdict.reason == RejectReason.OUT_OF_TOLERANCE


def test_attachment_under_retired_revision_refused_for_new_admission():
    st1 = station(registry_r1_current())
    old = st1.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-OLD", MODE_STANDARD)
    # the window now knows only R2 as current; the R1 attachment is stale.
    reg2 = registry_r2_current()
    win = mode_a_window(reg2, policy(), st1)
    verdict = win.evaluate(Role.WINDOW, old.token, order_in_u(Fraction(5)), "ITEM-OLD")
    assert not verdict.admitted and verdict.reason == RejectReason.SUPERSEDED_REVISION


def test_mode_b_historical_piece_remains_recheckable_but_new_use_refused():
    # a piece delivered historically under R1 stays re-verifiable when the
    # window retains that segment interpretation; the curve segment must match.
    reg1 = registry_r1_current()
    st1 = station(reg1)
    historical = st1.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-HIST", MODE_RAW)
    reg2 = registry_r2_current()
    pol = policy()
    keep = mode_b_window(reg2, pol, st1, historical={(PROBE, REV_R1)})
    drop = mode_b_window(reg2, pol, st1, historical=set())
    order = order_in_u(Fraction(5))
    assert _admit(keep, st1, historical, order).admitted
    v = _admit(drop, st1, historical, order)
    assert not v.admitted and v.reason == RejectReason.SUPERSEDED_REVISION


def test_mode_b_rejects_wrong_historical_segment():
    # An R1 token meets a window that retained only the R2 rule version but
    # still lists R1 as a deliverable historical piece.  It has no R1 segment
    # interpretation to reproduce, so the resealed evidence cannot match and
    # the wrong historical version is refused (never silently applied).
    from probestation.tolerance.factory import registry_r2_only

    st1 = station(registry_r1_current())
    token = st1.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-SEG", MODE_RAW).token
    reg_r2_only = registry_r2_only()
    win = mode_b_window(reg_r2_only, policy(), st1,
                        historical={(PROBE, REV_R1), (PROBE, REV_R2)})
    verdict = win.evaluate(Role.WINDOW, token, order_in_u(Fraction(5)), "ITEM-SEG")
    assert not verdict.admitted and verdict.reason == RejectReason.RAW_MISMATCH


# --------------------------------------------------------------------------
# scope revocation is independent of measurement validity
# --------------------------------------------------------------------------
def test_scope_revocation_blocks_an_otherwise_good_piece():
    reg = registry_r1_current()
    st = station(reg)
    reading = st.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-SCOPE", MODE_STANDARD)
    granted = mode_a_window(reg, policy(True), st)
    revoked = mode_a_window(reg, policy(False), st)
    order = order_in_u(Fraction(5))
    assert _admit(granted, st, reading, order).admitted
    v = _admit(revoked, st, reading, order)
    assert not v.admitted and v.reason == RejectReason.SCOPE_REVOKED


# --------------------------------------------------------------------------
# equivalent units: same physical verdict, exact boundary
# --------------------------------------------------------------------------
def test_equivalent_unit_order_gives_same_physical_verdict():
    reg = registry_r2_current()
    st = station(reg)
    reading = st.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-V", MODE_STANDARD)
    win = mode_a_window(reg, policy(), st)
    # 5 U = 15/7 V exactly; 51/10 U = 357/70 V > 150/70 V
    order_v = order_in_v(Fraction(15, 7))
    v = _admit(win, st, reading, order_v)
    assert not v.admitted and v.reason == RejectReason.OUT_OF_TOLERANCE
    assert v.limit_standard == Fraction(5)
    assert v.measured_standard == Fraction(51, 10)

    # an in-tolerance piece in V units admits with the identical standard numbers
    reg1 = registry_r1_current()
    st1 = station(reg1)
    good = st1.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-V-OK", MODE_STANDARD)
    win1 = mode_a_window(reg1, policy(), st1)
    assert _admit(win1, st1, good, order_v).admitted


def test_unauthorised_unit_rejected():
    reg = registry_r1_current()
    st = station(reg)
    reading = st.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-BADUNIT", MODE_STANDARD)
    win = mode_a_window(reg, policy(), st)
    bad_order = order_in_u(Fraction(5))
    object.__setattr__(bad_order, "unit", "Z")  # a unit nobody authorised
    v = _admit(win, st, reading, bad_order)
    assert not v.admitted and v.reason == RejectReason.UNIT_UNAUTHORISED


# --------------------------------------------------------------------------
# bindings: no borrowing another piece's software precision
# --------------------------------------------------------------------------
def test_attachment_is_bound_to_one_physical_piece():
    reg = registry_r1_current()
    st = station(reg)
    win = mode_a_window(reg, policy(), st)
    a = st.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-A", MODE_STANDARD)
    st.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-B", MODE_STANDARD)
    # present A's attachment while claiming B's physical piece
    v = win.evaluate(Role.WINDOW, a.token, order_in_u(Fraction(5)), "ITEM-B")
    assert not v.admitted and v.reason == RejectReason.ITEM_MISMATCH


def test_tampered_token_fails_signature_in_both_modes():
    reg = registry_r1_current()
    st = station(reg)
    reading = st.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-TAMPER", MODE_STANDARD)
    forged = copy.deepcopy(reading.token)
    forged["payload"]["standard_value"] = {"num": 1, "den": 100}
    win_a = mode_a_window(reg, policy(), st)
    assert not st.verify_attachment(Role.WINDOW, forged)
    v = win_a.evaluate(Role.WINDOW, forged,
                       order_in_u(Fraction(5)), "ITEM-TAMPER")
    assert not v.admitted and v.reason == RejectReason.BAD_SIGNATURE

    raw = st.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-TAMPER2", MODE_RAW)
    forged_raw = copy.deepcopy(raw.token)
    forged_raw["payload"]["raw"] = 6
    win_b = mode_b_window(reg, policy(), st)
    v2 = win_b.evaluate(Role.WINDOW, forged_raw,
                        order_in_u(Fraction(5)), "ITEM-TAMPER2")
    assert not v2.admitted and v2.reason == RejectReason.BAD_SIGNATURE


# --------------------------------------------------------------------------
# preserved paper flow and the teller's restricted view
# --------------------------------------------------------------------------
def test_legacy_paper_lookup_still_works_and_is_card_bound():
    reg = registry_r1_current()
    st = station(reg)
    reading = st.take_reading(Role.TELLER, PROBE, 5, "ITEM-PAPER", MODE_STANDARD)
    entry = st.legacy_lookup(Role.TELLER, reading.card)
    assert entry.item_id == "ITEM-PAPER"
    assert entry.paper_integer == 5 and entry.value == Fraction(49, 10)

    # a card claiming another piece cannot use this slip's filed result
    from probestation.tolerance.credential import PaperCard
    foreign = PaperCard(reading.card.card_serial, "ITEM-SOMEBODY-ELSE", 5)
    try:
        st.legacy_lookup(Role.TELLER, foreign)
    except AccessDenied:
        pass
    else:  # pragma: no cover
        raise AssertionError("cross-piece lookup must be denied")


def test_teller_cannot_view_calibration_or_make_arbitrary_queries():
    reg = registry_r1_current()
    st = station(reg)
    for blocked in (
        lambda: st.inspect_curve(Role.TELLER, PROBE, REV_R1),
        lambda: st.arbitrary_reading(Role.TELLER, PROBE, 5),
    ):
        try:
            blocked()
        except AccessDenied:
            pass
        else:  # pragma: no cover
            raise AssertionError("teller precision query must be denied")
    # the metrologist can, and the window role cannot take readings at all
    assert st.inspect_curve(Role.METROLOGIST, PROBE, REV_R1).revision == REV_R1
    try:
        st.take_reading(Role.WINDOW, PROBE, 5, "ITEM-X")
    except AccessDenied:
        pass
    else:  # pragma: no cover
        raise AssertionError("window must not query the bench as a precision service")


def test_admission_interface_is_not_a_general_precision_query():
    reg = registry_r1_current()
    st = station(reg)
    reading = st.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-Q", MODE_STANDARD)
    win = mode_a_window(reg, policy(), st)
    try:
        win.evaluate(Role.TELLER, reading.token, order_in_u(Fraction(5)), "ITEM-Q")
    except AccessDenied:
        pass
    else:  # pragma: no cover
        raise AssertionError("only the window role runs the admission interface")


# --------------------------------------------------------------------------
# the two attachment designs agree on physical verdicts
# --------------------------------------------------------------------------
def test_mode_a_and_mode_b_reach_identical_verdicts():
    cases = [
        (registry_r1_current(), "ITEM-1", True),   # 49/10 <= 5
        (registry_r2_current(), "ITEM-2", False),  # 51/10 > 5
    ]
    for reg, item, expected_admit in cases:
        st = station(reg)
        pol = policy()
        wa = mode_a_window(reg, pol, st)
        wb = mode_b_window(reg, pol, st)
        order = order_in_u(Fraction(5))
        ra = st.take_reading(Role.METROLOGIST, PROBE, 5, item + "-A", MODE_STANDARD)
        rb = st.take_reading(Role.METROLOGIST, PROBE, 5, item + "-B", MODE_RAW)
        va = _admit(wa, st, ra, order)
        vb = _admit(wb, st, rb, order)
        assert va.admitted == vb.admitted == expected_admit
        assert va.measured_standard == vb.measured_standard
        assert va.limit_standard == vb.limit_standard == Fraction(5)


def test_mode_b_interpolation_is_independently_reproducible():
    reg = registry_r1_current()
    curve = reg.curve(PROBE, REV_R1)
    st = station(reg)
    reading = st.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-RE", MODE_RAW)
    seg_payload = reading.token["payload"]["segment"]
    from probestation.tolerance.calibration import Segment
    from probestation.tolerance.codec import as_fraction
    seg = Segment(seg_payload["index"], seg_payload["x0"], as_fraction(seg_payload["y0"]),
                  seg_payload["x1"], as_fraction(seg_payload["y1"]))
    # recompute from the segment endpoints and the raw integer alone
    assert curve.interpolate_segment(seg, 5) == Fraction(49, 10)


def test_physical_delivery_requires_checked_out_tool():
    reg = registry_r1_current()
    st = station(reg)
    reading = st.take_reading(Role.METROLOGIST, PROBE, 5, "ITEM-TOOL", MODE_STANDARD)
    order = order_in_u(Fraction(5), tools=("gauge-G7",))
    empty = mode_a_window(reg, policy(), st, checked_out_tools=set())
    equipped = mode_a_window(reg, policy(), st, checked_out_tools={"gauge-G7"})
    v_missing = _admit(empty, st, reading, order)
    assert not v_missing.admitted and v_missing.reason == RejectReason.TOOL_MISSING
    assert _admit(equipped, st, reading, order).admitted


def test_revisions_are_immutable_correction_issues_new_one():
    from probestation.tolerance.calibration import RationalCurve

    reg = CalibrationRegistry()
    reg.register(RationalCurve(PROBE, REV_R1, CURVE_R1), UNIT_U)
    try:
        reg.register(RationalCurve(PROBE, REV_R1, CURVE_R1), UNIT_U)
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("re-registering a revision must be refused")
    assert reg.is_current(PROBE, REV_R1)
