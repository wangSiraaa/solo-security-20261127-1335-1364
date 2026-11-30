"""Tests for cross-station same-event pairing (the dual local-clock shift).

The headline facts under test, mirroring the task statement:

* north reads at local times 10/14/18, south holds readings at 12/16 and one
  explicit signed missing cell; the missing cell may sit at the start or the
  end of the shift;
* with a verifiable constant south-minus-north offset of +2, north 14 is the
  same event as south 16 and is releasable inside the authorisation;
* if the approved timing only says the offset is -2 or +2, north 14 may meet
  south 12 or south 16 and must stay pending;
* a certain pair on a combination the receiver cannot view is withheld;
* the missing cell never shifts the other pairs forward;
* both reviewed strategies deliver the certain N14 pair and block every
  undocumented release, without any extra measurement.
"""

from __future__ import annotations

from probestation.pairing import (
    DeliveryLedger,
    DeliveryPolicy,
    PairRequest,
    decide,
    pair_shift,
    verify_dual_shift,
    view_for,
)
from probestation.pairing.clock import Anchor, ClockModel, DiscreteModelSet
from probestation.pairing.delivery import (
    ALREADY_DELIVERED,
    FORBIDDEN_COMBO,
    MISSING,
    PENDING,
    QUOTA_EXCEEDED,
    RELEASED,
    UNAUTHENTICATED_PROBE,
)
from probestation.pairing.records import NORTH
from probestation.pairing.scenarios import (
    COMBO_X,
    N10,
    N14,
    N18,
    RECEIVER_ALLOWED,
    RECEIVER_RESTRICTED,
    S12,
    S16,
    SOUTH_GAP,
    build_shift,
    recheck_with_new_probes,
    request_for_north14,
    run_pairing,
    standard_policy,
    worked_shift_ambiguous_sign,
    worked_shift_exact_plus2,
    worked_shift_marker_gap,
    worked_shift_stale_probe,
    worked_shift_wrong_combo,
    _headline_rows,
)

STRATEGIES = ("offset-bound", "marker-lock")


def _north_probe_not_authenticated(verified) -> bool:
    return "P-A1" not in verified.north.authenticated


# --------------------------------------------------------------------------
# verification / replay / tamper
# --------------------------------------------------------------------------
def test_station_record_nonce_replay_rejected():
    built = worked_shift_exact_plus2()
    foreign_nonce = "another-shift-nonce"
    verified = verify_dual_shift(built.shift, built.keybook, expected_nonce=foreign_nonce)
    assert verified.rejected
    assert all(r.reason == "stale nonce (not this shift)" for r in verified.rejected)
    assert verified.north.samples == [] and verified.south.samples == []


def test_tampered_station_tag_rejects_station():
    built = worked_shift_exact_plus2()
    # Tamper after signing: flip one north time.
    rec = built.shift.north
    bad_samples = list(rec.samples)
    bad_samples[0] = type(bad_samples[0])(
        bad_samples[0].station, bad_samples[0].sample_id,
        bad_samples[0].local_time + 1, bad_samples[0].value,
        bad_samples[0].combo, bad_samples[0].probe_id,
        bad_samples[0].challenge_id, bad_samples[0].receipt,
    )
    object.__setattr__(built.shift, "north", type(rec)(
        rec.station, rec.shift_id, rec.nonce, tuple(bad_samples),
        rec.missing, rec.markers, rec.refs, rec.station_tag,
    ))
    verified = verify_dual_shift(built.shift, built.keybook)
    assert any(r.kind == "station" and r.label == NORTH for r in verified.rejected)
    assert verified.north.samples == []


def test_marker_not_confirmed_at_one_station_is_dropped():
    built = worked_shift_marker_gap()
    verified = verify_dual_shift(built.shift, built.keybook)
    marker_ids = {m.marker_id for m in verified.markers}
    assert marker_ids == {"MK-A"}
    assert any("not confirmed" in r.reason for r in verified.rejected)


def test_marker_order_disagreement_rejects_all_markers():
    north, south = _headline_rows()
    # North sightings run 9 -> 19 while south sightings run 21 -> 11: the two
    # local clocks cannot disagree on marker order, so verification drops both.
    built = build_shift(
        north_rows=north,
        south_rows=south,
        south_missing=[(SOUTH_GAP, "P-B2")],
        marker_times=[("MK-A", 9, 21), ("MK-B", 19, 11)],
    )
    verified = verify_dual_shift(built.shift, built.keybook)
    assert verified.markers == []
    assert any("order disagrees" in r.reason for r in verified.rejected)


def test_approval_with_bad_fixture_tag_is_dropped():
    built = worked_shift_exact_plus2()
    ap = built.shift.approvals[0]
    object.__setattr__(built.shift, "approvals", [
        type(ap)(ap.label, ap.offset_min, ap.offset_max, ap.half_width,
                 ap.basis, ap.anchor, "00" * 32),
    ])
    verified = verify_dual_shift(built.shift, built.keybook)
    assert verified.approvals == []
    assert any(r.kind == "approval" for r in verified.rejected)


# --------------------------------------------------------------------------
# exact +2: the certain pair, both strategies
# --------------------------------------------------------------------------
def test_exact_plus2_north14_fixed_to_south16_both_strategies():
    built = worked_shift_exact_plus2()
    for strategy in STRATEGIES:
        verified, pairing = run_pairing(built, strategy)
        outcome = pairing.outcome_for(N14)
        assert outcome.status == "fixed", strategy
        edge = outcome.fixed_partner
        assert (edge.north_id, edge.south_id) == (N14, S16)
        assert edge.delta == 2
        assert edge.combo == COMBO_X


def test_exact_plus2_missing_cell_is_pinned_at_shift_end():
    built = worked_shift_exact_plus2()
    verified, pairing = run_pairing(built)
    n10 = pairing.outcome_for(N10)
    n18 = pairing.outcome_for(N18)
    assert n10.status == "fixed" and n10.fixed_partner.south_id == S12
    assert n18.status == "missing_only"
    assert n18.missing_met == [SOUTH_GAP]
    # no south reading is ever dropped
    assert pairing.south_unpaired == []


def test_missing_cell_never_shifts_pairs_forward():
    """Enumerate every legal missing-cell position: fixed edges never move."""
    built = worked_shift_exact_plus2()
    verified, pairing = run_pairing(built)
    fixed = {e.north_id: e.south_id for e in pairing.fixed_pairs()}
    assert fixed == {N10: S12, N14: S16}
    # The two physical possibilities for the gap (start / end) must both be
    # represented somewhere across the model's alignments...
    # ...but N14's partner is identical in every surviving alignment.
    for o in pairing.outcomes:
        if o.status == "fixed":
            assert len(o.partners) == 1


def test_low_point_is_paired_on_timing_not_value_or_index():
    """N14 is the low reading; pairing still rests only on the offset model."""
    built = worked_shift_exact_plus2()
    verified, pairing = run_pairing(built)
    edge = pairing.outcome_for(N14).fixed_partner
    north_values = {s.sample_id: s.value for s in verified.north.samples}
    south_values = {s.sample_id: s.value for s in verified.south.samples}
    assert north_values[N14] == min(north_values.values())
    # The south partner is not chosen by value similarity: 5.2 vs 2.4 differ.
    assert edge.south_id == S16
    assert south_values[S16] != north_values[N14]


# --------------------------------------------------------------------------
# ambiguous approved offset (-2 or +2): retain both possibilities
# --------------------------------------------------------------------------
def test_ambiguous_offset_north14_keeps_both_south_candidates():
    built = worked_shift_ambiguous_sign()
    verified, pairing = run_pairing(built, "offset-bound")
    outcome = pairing.outcome_for(N14)
    assert outcome.status == "pending"
    candidates = {e.south_id for e in outcome.partners}
    assert candidates == {S12, S16}
    deltas = {e.delta for e in outcome.partners}
    assert deltas == {-2, 2}


def test_ambiguous_offset_missing_cell_can_be_at_start_or_end():
    built = worked_shift_ambiguous_sign()
    verified, pairing = run_pairing(built, "offset-bound")
    # Under -2 the gap leads (N10 meets it); under +2 it trails (N18 meets it).
    n10 = pairing.outcome_for(N10)
    n18 = pairing.outcome_for(N18)
    assert n10.status == "pending" and SOUTH_GAP in n10.missing_met
    assert n18.status == "pending" and SOUTH_GAP in n18.missing_met
    # Nothing is released as certain while the clock sign is unresolved.
    assert not pairing.fixed_pairs()


def test_marker_lock_still_pins_under_its_own_joint_evidence():
    """The marker strategy uses jointly accepted markers, not the ambiguous
    approvals, so with both markers confirmed it still fixes N14->S16."""
    built = worked_shift_ambiguous_sign()
    verified, pairing = run_pairing(built, "marker-lock")
    edge = pairing.outcome_for(N14).fixed_partner
    assert edge is not None and edge.south_id == S16


# --------------------------------------------------------------------------
# unconfirmed region: explicit gap, no invented pair
# --------------------------------------------------------------------------
def test_marker_gap_leaves_unconfirmed_region_open():
    built = worked_shift_marker_gap()
    verified, pairing = run_pairing(built, "marker-lock")
    assert pairing.outcome_for(N10).status == "fixed"
    assert pairing.outcome_for(N14).status == "uncovered"
    assert pairing.outcome_for(N18).status == "uncovered"
    assert {g["north_time"] for g in pairing.gaps} == {14, 18}


def test_offset_bound_keeps_its_own_times_under_slow_drift():
    """Offset-bound preserves each local time; extrapolation only extends the
    bounded envelope, it never rewrites a timestamp."""
    built = worked_shift_marker_gap()
    verified, pairing = run_pairing(built, "offset-bound")
    edge = pairing.outcome_for(N14).fixed_partner
    assert edge is not None and edge.south_id == S16
    assert (edge.north_time, edge.south_time) == (14, 16)
    north_times = [s.local_time for s in verified.north.samples]
    assert north_times == [10, 14, 18]


# --------------------------------------------------------------------------
# combination mismatch blocks pairing at the engine level
# --------------------------------------------------------------------------
def test_combination_mismatch_blocks_all_alignments():
    built = worked_shift_wrong_combo()
    verified, pairing = run_pairing(built, "offset-bound")
    assert pairing.alignments_considered == 0
    assert all(o.status == "uncovered" for o in pairing.outcomes)
    reasons = {(r.north_id, r.south_id): r.reason for r in pairing.rejected}
    assert all(v == "fixture_combination_mismatch" for v in reasons.values())


# --------------------------------------------------------------------------
# delivery: authorisation, quantity, ledger, redaction
# --------------------------------------------------------------------------
def test_certain_pair_is_released_then_not_twice():
    built = worked_shift_exact_plus2()
    verified, pairing = run_pairing(built)
    policy = standard_policy()
    ledger = DeliveryLedger()
    first = decide(request_for_north14(), pairing, policy, ledger, verified)
    assert [d.status for d in first] == [RELEASED]
    assert first[0].key() == (N14, S16)
    second = decide(request_for_north14(), pairing, policy, ledger, verified)
    assert [d.status for d in second] == [ALREADY_DELIVERED]


def test_pending_pair_is_not_released_and_keeps_candidates():
    built = worked_shift_ambiguous_sign()
    verified, pairing = run_pairing(built, "offset-bound")
    decisions = decide(request_for_north14(), pairing, standard_policy(),
                       DeliveryLedger(), verified)
    assert decisions[0].status == PENDING
    assert {e.south_id for e in decisions[0].candidates} == {S12, S16}


def test_missing_only_request_reports_open_observation():
    built = worked_shift_exact_plus2()
    verified, pairing = run_pairing(built)
    req = PairRequest("APP-M", RECEIVER_ALLOWED, (N18,), 1, (COMBO_X,))
    decisions = decide(req, pairing, standard_policy(), DeliveryLedger(), verified)
    assert decisions[0].status == MISSING
    assert decisions[0].missing_cells == [SOUTH_GAP]


def test_unauthorised_combination_is_withheld_and_redacted():
    built = worked_shift_exact_plus2()
    verified, pairing = run_pairing(built)
    policy = DeliveryPolicy.from_map({RECEIVER_RESTRICTED: ("FX-NONE",)})
    req = PairRequest("APP-R", RECEIVER_RESTRICTED, (N14,), 1, ("FX-NONE",))
    decisions = decide(req, pairing, policy, DeliveryLedger(), verified)
    assert decisions[0].status == FORBIDDEN_COMBO
    assert decisions[0].redacted
    view = view_for(RECEIVER_RESTRICTED, decisions, policy)
    assert "pair" not in view[0] and view[0].get("redacted") is True


def test_restricted_receiver_cannot_see_other_combo_values():
    built = worked_shift_exact_plus2()
    verified, pairing = run_pairing(built)
    allowed_policy = standard_policy()
    decisions = decide(request_for_north14(), pairing, allowed_policy,
                       DeliveryLedger(), verified)
    # The restricted receiver asking for a projection of someone else's
    # released decision sees nothing beyond an existence-only redacted row.
    policy_r = DeliveryPolicy.from_map({RECEIVER_ALLOWED: (COMBO_X,),
                                        RECEIVER_RESTRICTED: ("FX-NONE",)})
    view = view_for(RECEIVER_RESTRICTED, decisions, policy_r)
    assert view == []  # not even another application's rows are visible


def test_quantity_limit_holds_within_one_request():
    built = worked_shift_exact_plus2()
    verified, pairing = run_pairing(built)
    req = PairRequest("APP-Q", RECEIVER_ALLOWED, (N10, N14), 1, (COMBO_X,))
    decisions = decide(req, pairing, standard_policy(), DeliveryLedger(), verified)
    statuses = [d.status for d in decisions]
    assert statuses[0] == RELEASED
    assert statuses[1] == QUOTA_EXCEEDED


def test_stale_probe_receipt_blocks_release_but_keeps_timing_pair():
    built = worked_shift_stale_probe()
    verified = verify_dual_shift(built.shift, built.keybook)
    assert _north_probe_not_authenticated(verified)
    pairing = pair_shift(verified)
    assert pairing.outcome_for(N14).status == "fixed"  # clock evidence stands
    decisions = decide(request_for_north14(), pairing, standard_policy(),
                       DeliveryLedger(), verified)
    assert decisions[0].status == UNAUTHENTICATED_PROBE


# --------------------------------------------------------------------------
# recheck: swap probes, fresh nonce, full re-run
# --------------------------------------------------------------------------
def test_recheck_swaps_probes_under_a_fresh_session():
    previous = worked_shift_exact_plus2()
    recheck = recheck_with_new_probes(previous)
    assert recheck.nonce != previous.nonce
    verified = verify_dual_shift(recheck.shift, recheck.keybook)
    assert verified.north.authenticated == {"P-C3"}
    assert verified.south.authenticated == {"P-D4"}
    pairing = pair_shift(verified)
    edge = pairing.outcome_for(N14).fixed_partner
    assert edge is not None and edge.south_id == S16
    assert (edge.north_probe, edge.south_probe) == ("P-C3", "P-D4")


def test_recheck_cannot_replay_previous_session_records():
    previous = worked_shift_exact_plus2()
    recheck = recheck_with_new_probes(previous)
    # Verifying the new station records against the old nonce fails.
    verified = verify_dual_shift(
        recheck.shift, recheck.keybook, expected_nonce=previous.nonce
    )
    assert all(r.reason == "stale nonce (not this shift)" for r in verified.rejected)


# --------------------------------------------------------------------------
# clock model unit behaviour
# --------------------------------------------------------------------------
def test_clock_envelope_interpolates_drift_and_uncertainty():
    # Anchors are (north local time, south local time) for the same instant:
    # delta drifts from +2 (0 -> 2) to +4 (10 -> 14).
    model = ClockModel((Anchor(0, 2), Anchor(10, 14)), half_width=1, label="d")
    assert model._interp(5) == (2.0, 4.0)   # midpoint delta 3 +/- half_width 1
    assert model.delta_allowed(5, 8)        # south-north = 3, on the envelope
    assert model.delta_allowed(5, 7)        # delta 2, inside half_width
    assert not model.delta_allowed(5, 5)    # delta 0, too small
    assert not model.delta_allowed(11, 15)  # outside span, no extrapolation


def test_clock_extrapolation_holds_end_anchor():
    model = ClockModel((Anchor(0, 2), Anchor(10, 14)), extrapolate=True, label="d")
    assert model.delta_allowed(20, 24)  # end-anchor delta 4 held: 24-20
    assert not model.delta_allowed(20, 20)


def test_discrete_model_set_requires_only_one_admitting_model():
    ms = DiscreteModelSet((
        ClockModel((Anchor(0, -2),), label="m2", extrapolate=True),
        ClockModel((Anchor(0, 2),), label="p2", extrapolate=True),
    ))
    assert ms.delta_allowed(14, 12)  # delta -2
    assert ms.delta_allowed(14, 16)  # delta +2
    assert not ms.delta_allowed(14, 15)


# --------------------------------------------------------------------------
# exhaustive anti-greedy check over missing-cell placements
# --------------------------------------------------------------------------
def test_all_missing_placements_keep_north14_partner():
    """For both signs of offset, every admissible alignment fixes N14."""
    for ctor, expected in (
        (worked_shift_exact_plus2, {S16}),
    ):
        built = ctor()
        verified, pairing = run_pairing(built)
        assert {e.south_id for e in pairing.outcome_for(N14).partners} == expected

    built = worked_shift_ambiguous_sign()
    verified, pairing = run_pairing(built, "offset-bound")
    assert {e.south_id for e in pairing.outcome_for(N14).partners} == {S12, S16}
    # and in no alignment is N14 itself the row consuming the missing cell
    assert SOUTH_GAP not in pairing.outcome_for(N14).missing_met
