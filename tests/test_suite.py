"""Tests for the probe certification station simulation."""

from __future__ import annotations

import itertools
import random

from probestation.calibrate import (
    alt_curves,
    default_curves,
    issue_report,
    piecewise_linear,
)
from probestation.crypto import mac, verify_mac
from probestation.entities import ProbeRegistry
from probestation.plan import (
    PRESET_CODEWORDS,
    PreplanStrategy,
    preset_beats,
    schedule_from_codewords,
)
from probestation.reconstruct import (
    reconstruct,
    swap_witnesses,
)
from probestation.rig import (
    SLOT_LABELS,
    Rig,
    SamplingLog,
    Session,
)
from probestation.scenarios import (
    INSERTION_A,
    INSERTION_B,
    PIDS_DEFAULT,
    curve_only_change,
    drop_one_cell,
    recovery_sheet,
    run_preplan,
    run_rollcall,
    scenario_a_unique_from_bijection,
    scenario_b_genuine_swap,
    sheet_with_checkable_ambiguity,
    stale_receipt_run,
)

SLOTS = SLOT_LABELS
PIDS = PIDS_DEFAULT


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def _fresh(insertion=INSERTION_B, exercise="T"):
    reg = ProbeRegistry(PIDS)
    reg.start_exercise(exercise)
    rig = Rig(reg)
    rig.insert(insertion)
    bench = rig.make_bench()
    return reg, rig, bench


def _run(insertion, missing=None):
    sess = Session.new()
    return run_preplan(insertion, sess, "T", missing_per_beat=missing or {})


# --------------------------------------------------------------------------
# crypto / entities
# --------------------------------------------------------------------------
def test_mac_roundtrip_and_tamper():
    key = b"k"
    obj = {"a": 1, "b": [2, 3]}
    tag = mac(key, obj)
    assert verify_mac(key, obj, tag)
    assert not verify_mac(key, {"a": 1, "b": [2, 4]}, tag)
    assert not verify_mac(b"other", obj, tag)


def test_attestation_has_no_slot():
    reg = ProbeRegistry(PIDS)
    reg.start_exercise("EX")
    att = reg.attestation("P-A1").as_dict()
    assert set(att) == {"probe_id", "fingerprint", "mgmt_tag"}
    for bad in SLOTS + ("slot", "bed", "index"):
        assert bad not in att


def test_answer_requires_current_nonce():
    reg = ProbeRegistry(PIDS)
    reg.start_exercise("EX")
    p = reg.probe("P-A1")
    nonce = "this-session"
    good = p.answer(nonce, "c1")
    assert reg.verify_answer(good, nonce, "c1")
    # old / foreign nonce
    assert not reg.verify_answer(good, "last-shift", "c1")
    # wrong challenge
    assert not reg.verify_answer(good, nonce, "c2")
    # forged tag
    forged = dict(good)
    forged["tag"] = "00" * 32
    assert not reg.verify_answer(forged, nonce, "c1")


def test_answer_is_named_only():
    """A probe answers only when named (callers name probes); no slot in it."""
    reg = ProbeRegistry(PIDS)
    reg.start_exercise("EX")
    ans = reg.probe("P-A1").answer("n", "c")
    assert set(ans) == {"probe_id", "nonce", "challenge_id", "tag", "fingerprint"}
    assert ans["probe_id"] == "P-A1"


# --------------------------------------------------------------------------
# rig / wiring isolation
# --------------------------------------------------------------------------
def test_certify_never_touches_wiring():
    """Corrupting the wiring after recording must not change any result."""
    reg, rig, bench = _fresh()
    sess = Session.new()
    log = SamplingLog()
    for b, call in preset_beats():
        log.add(bench.record_beat(b, call, sess))
    before = log.as_dicts()
    vlog = log.verify(sess, reg, bench.sign_key())
    r1 = reconstruct(vlog.beats, PIDS, SLOTS, vlog.authenticated)

    rig.bus.corrupt()  # hardware wiring is now broken
    # Everything below runs only on already-recorded data.
    vlog2 = SamplingLog([r for r in log.records]).verify(sess, reg, bench.sign_key())
    r2 = reconstruct(vlog2.beats, PIDS, SLOTS, vlog2.authenticated)
    assert r1.fixed == r2.fixed == INSERTION_B
    assert before == log.as_dicts()  # records untouched


def test_bits_are_per_slot_only():
    """A beat carries one bit per slot and, beyond the asked call set, no
    identity-per-slot mapping."""
    reg, rig, bench = _fresh()
    sess = Session.new()
    b, call = preset_beats()[0]
    rec = bench.record_beat(b, call, sess)
    assert set(rec.bits) == set(SLOTS)
    assert all(v in (0, 1, None) for v in rec.bits.values())
    # the record exposes physical insertions only as per-slot bits; the
    # slip carries the asked call set (which the room already knows) and
    # per-probe receipts, but never a probe->slot association.
    d = rec.as_dict()
    assert set(d) >= {"beat", "nonce", "challenge_id", "call_set", "bits", "receipts", "bench_tag"}
    assert "slots" not in d and "perm" not in d and "mapping" not in d


# --------------------------------------------------------------------------
# verification / replay
# --------------------------------------------------------------------------
def test_stale_record_rejected():
    reg, rig, bench = _fresh()
    old = Session.new()
    log = SamplingLog()
    for b, call in preset_beats():
        log.add(bench.record_beat(b, call, old))
    # Hand the old log to a *new* session.
    cur = Session.new()
    vlog = log.verify(cur, reg, bench.sign_key())
    assert vlog.beats == []
    assert len(vlog.rejected) == len(preset_beats())


def test_tampered_bit_rejected():
    reg, rig, bench = _fresh()
    sess = Session.new()
    rec = bench.record_beat(0, preset_beats()[0][1], sess)
    # flip a bit after signing
    rec.bits["甲"] = 1 - (rec.bits["甲"] or 0)
    vlog = SamplingLog([rec]).verify(sess, reg, bench.sign_key())
    assert vlog.beats == []
    assert vlog.rejected[0].beat == 0


# --------------------------------------------------------------------------
# reconstruction correctness
# --------------------------------------------------------------------------
def test_full_recovery_no_missing():
    run = _run(INSERTION_B)
    assert run.reconstruction.complete
    assert run.reconstruction.fixed == INSERTION_B


def test_all_insertions_recovered_without_missing():
    """Every physical insertion is uniquely recovered (720 cases)."""
    sess = Session.new()
    for pm in itertools.permutations(PIDS):
        perm = dict(zip(SLOTS, pm))
        reg = ProbeRegistry(PIDS)
        reg.start_exercise("U")
        rig = Rig(reg)
        rig.insert(perm)
        bench = rig.make_bench()
        log = SamplingLog()
        for b, call in preset_beats():
            log.add(bench.record_beat(b, call, sess))
        vlog = log.verify(sess, reg, bench.sign_key())
        r = reconstruct(vlog.beats, PIDS, SLOTS, vlog.authenticated)
        assert r.complete and r.fixed == perm


def test_identity_not_from_position():
    """Re-insert the same identities in a different order: names follow."""
    sess = Session.new()
    perm = dict(zip(SLOTS, ("P-C3", "P-F6", "P-A1", "P-E5", "P-B2", "P-D4")))
    reg = ProbeRegistry(PIDS)
    reg.start_exercise("U")
    rig = Rig(reg)
    rig.insert(perm)
    bench = rig.make_bench()
    log = SamplingLog()
    for b, call in preset_beats():
        log.add(bench.record_beat(b, call, sess))
    vlog = log.verify(sess, reg, bench.sign_key())
    r = reconstruct(vlog.beats, PIDS, SLOTS, vlog.authenticated)
    assert r.fixed == perm


def test_missing_cells_tolerated():
    """<=1 lost read per slot is always uniquely recovered (sampled)."""
    random.seed(7)
    sess = Session.new()
    for _ in range(40):
        pm = random.choice(list(itertools.permutations(PIDS)))
        perm = dict(zip(SLOTS, pm))
        missing = {}
        for s in SLOTS:
            if random.random() < 0.6:
                b = random.randrange(len(preset_beats()))
                missing.setdefault(b, []).append(s)
        reg, rig, bench = _fresh(perm, "M")
        log = SamplingLog()
        for b, call in preset_beats():
            log.add(bench.record_beat(b, call, sess, missing_slots=missing.get(b, ())))
        vlog = log.verify(sess, reg, bench.sign_key())
        r = reconstruct(vlog.beats, PIDS, SLOTS, vlog.authenticated)
        assert r.complete and r.fixed == perm, (pm, missing, r.ambiguous)


def test_empty_domain_never_from_missing():
    """Missing reads can never create an inconsistency."""
    sess = Session.new()
    reg, rig, bench = _fresh(INSERTION_B)
    log = SamplingLog()
    # make the first two beats fully dark
    for b, call in preset_beats():
        log.add(bench.record_beat(b, call, sess, missing_slots=SLOTS if b < 2 else ()))
    vlog = log.verify(sess, reg, bench.sign_key())
    r = reconstruct(vlog.beats, PIDS, SLOTS, vlog.authenticated)
    assert r.rejected_reason is None


# --------------------------------------------------------------------------
# schedule properties
# --------------------------------------------------------------------------
def test_schedule_budget_and_balance():
    beats = preset_beats()
    assert len(beats) < len(PIDS)  # fewer beats than probes
    cols = [0] * 5
    for b, call in beats:
        for p in call:
            cols[b] += 1
    assert all(2 <= c <= 4 for c in cols), cols


def test_schedule_min_distance_two():
    codes = [int(c, 2) for c in PRESET_CODEWORDS.values()]
    for a, b in itertools.combinations(codes, 2):
        assert bin(a ^ b).count("1") >= 2


def test_codeword_schedule_builder():
    cw = {"P-A1": "100", "P-B2": "010", "P-C3": "001"}
    beats, width = schedule_from_codewords(cw)
    assert width == 3
    assert beats[0][1] == ("P-A1",)
    assert beats[2][1] == ("P-C3",)


def test_recovery_sheet_guarantee_text():
    sheet = recovery_sheet()
    assert sheet.n_beats < sheet.n_probes
    assert "唯一确定" in sheet.guarantee


# --------------------------------------------------------------------------
# required narrative scenarios
# --------------------------------------------------------------------------
def test_scenario_a_unique_via_bijection():
    run = scenario_a_unique_from_bijection()
    r = run.reconstruction
    assert r.complete
    assert r.fixed == INSERTION_A
    # slot 甲, alone, is still 2-consistent...
    assert len(r.raw_domains["甲"]) == 2
    # ...but the other slots + one-per-slot bijection pin it uniquely.
    assert r.evidence["甲"].kind == "bijection"
    # every other slot is directly pinned
    others = [s for s in SLOTS if s != "甲"]
    assert all(r.evidence[s].kind == "direct" for s in others)


def test_scenario_b_genuine_swap():
    run = scenario_b_genuine_swap()
    r = run.reconstruction
    # exactly two slots (甲/乙) may swap; all other slots are named and correct
    assert set(r.ambiguous) == {"甲", "乙"}
    assert r.ambiguous["甲"] == r.ambiguous["乙"] == ("P-A1", "P-B2")
    named = list(r.fixed)
    assert set(named) == {"丙", "丁", "戊", "己"}
    for s in named:
        assert r.fixed[s] == INSERTION_B[s]
    wit = swap_witnesses(r)
    assert set(wit["completions"][0]) == {"甲", "乙"}


def test_unresolved_slot_gets_no_name_in_report():
    run = scenario_b_genuine_swap()
    rep = issue_report(run.readings({s: 150 for s in SLOTS}), run.reconstruction, default_curves())
    lines = {ln.slot: ln for ln in rep.lines}
    for s in ("甲", "乙"):
        assert lines[s].identity is None
        assert lines[s].converted is None
        assert lines[s].basis == "unresolved-raw-only"
        assert lines[s].raw == 150
    assert rep.unresolved_slots == ["甲", "乙"]
    for s in ("丙", "丁", "戊", "己"):
        assert lines[s].identity is not None
        assert lines[s].converted is not None


# --------------------------------------------------------------------------
# degradation
# --------------------------------------------------------------------------
def test_drop_one_cell_keeps_grounds():
    run = scenario_a_unique_from_bijection()
    # remove the second missing cell's read (make it *another* missing) -> still complete
    d = drop_one_cell(run, 2, "甲")
    assert d.complete
    assert d.fixed == INSERTION_A


def test_drop_one_cell_from_complete_run_keeps_grounds():
    full = _run(INSERTION_B)
    assert full.reconstruction.complete
    d = drop_one_cell(full, 4, "甲")
    # still has grounds for every slot; 甲 stays pinned to P-A1
    assert d.grounds()["甲"] == ("P-A1",)


def test_stale_receipt_removes_naming_grounds():
    honest, stale = stale_receipt_run(INSERTION_B, "ST")
    assert honest.reconstruction.complete
    # stale run: bits still pin 甲's physical membership, but no valid current
    # receipt -> cannot name it.
    assert not stale.reconstruction.complete
    assert stale.reconstruction.reasons.get("甲")
    # the pin is still P-A1: grounds are not lost, only the printable name
    assert stale.reconstruction.grounds()["甲"] == ("P-A1",)
    # other slots unaffected
    named = stale.reconstruction.fixed
    assert set(named) == {"乙", "丙", "丁", "戊", "己"}
    for s in named:
        assert named[s] == INSERTION_B[s]


def test_physically_pinned_but_unnamed_stays_raw():
    """A slot pinned by bits but lacking a current receipt keeps raw, no name."""
    from probestation.calibrate import SlotReading
    from probestation.scenarios import RAWS

    _honest, stale = stale_receipt_run(INSERTION_B, "ST2")
    rep = issue_report(
        [SlotReading(s, RAWS[s]) for s in SLOTS],
        stale.reconstruction,
        default_curves(),
    )
    line = next(l for l in rep.lines if l.slot == "甲")
    assert line.identity is None
    assert line.converted is None
    assert line.raw == RAWS["甲"]
    assert line.basis == "unresolved-raw-only"
    assert line.evidence["ambiguous_candidates"] == ["P-A1"]


def test_stale_receipt_record_itself_not_rejected():
    """A stale *receipt* does not reject the beat's bits (only its naming)."""
    honest, stale = stale_receipt_run(INSERTION_B, "ST")
    assert stale.rejected == []
    assert stale.reconstruction.rejected_reason is None


# --------------------------------------------------------------------------
# curve-only change
# --------------------------------------------------------------------------
def test_reenroll_preserves_attribution():
    from probestation.scenarios import reenroll_same_roster

    degraded, restored = reenroll_same_roster(INSERTION_B)
    # degraded: 甲 unnamed (only physical pin), everything else named
    assert not degraded.reconstruction.complete
    assert degraded.reconstruction.grounds()["甲"] == ("P-A1",)
    # restored: fresh receipt re-adds the name; attribution identical
    assert restored.reconstruction.complete
    assert restored.reconstruction.fixed == INSERTION_B
    for s in SLOTS:
        assert restored.reconstruction.fixed[s] == INSERTION_B[s]


def test_curve_change_keeps_attribution_changes_values():
    run = _run(INSERTION_B)
    rep_def, rep_alt = curve_only_change(run)
    assert [ln.identity for ln in rep_def.lines] == [ln.identity for ln in rep_alt.lines]
    for a, b in zip(rep_def.lines, rep_alt.lines):
        if a.identity is not None:
            assert a.converted != b.converted
            assert a.raw == b.raw
    assert rep_def.curve_revision != rep_alt.curve_revision


def test_piecewise_linear_clamps_and_interpolates():
    curve = [(100, 1.0), (200, 3.0)]
    assert piecewise_linear(curve, 50) == 1.0
    assert piecewise_linear(curve, 250) == 3.0
    assert abs(piecewise_linear(curve, 150) - 2.0) < 1e-9


# --------------------------------------------------------------------------
# beyond guarantee: documented ambiguity, never a guess
# --------------------------------------------------------------------------
def test_beyond_guarantee_keeps_ambiguity_with_witness():
    run, wit = sheet_with_checkable_ambiguity(INSERTION_B, {0: ("甲", "丁"), 2: ("甲", "丁")})
    assert not run.reconstruction.complete
    assert set(run.reconstruction.ambiguous) == {"甲", "丁"}
    # never a wrong name
    for s in run.reconstruction.fixed:
        assert run.reconstruction.fixed[s] == INSERTION_B[s]
    assert wit["completions"]


def test_beyond_guarantee_never_wrong_on_exhaustive_scan():
    """On a heavier erasure, any named slot is still correct for *every* insertion."""
    mc = {0: ("甲", "丁", "乙"), 1: ("甲", "丁", "乙"), 2: ("甲", "丁", "乙")}
    sess = Session.new()
    for pm in itertools.permutations(PIDS):
        perm = dict(zip(SLOTS, pm))
        reg, rig, bench = _fresh(perm, "BG")
        log = SamplingLog()
        for b, call in preset_beats():
            log.add(bench.record_beat(b, call, sess, missing_slots=mc.get(b, ())))
        vlog = log.verify(sess, reg, bench.sign_key())
        r = reconstruct(vlog.beats, PIDS, SLOTS, vlog.authenticated)
        for s in r.fixed:
            assert r.fixed[s] == perm[s], (pm, s)


# --------------------------------------------------------------------------
# adaptive rollcall
# --------------------------------------------------------------------------
def test_rollcall_no_missing():
    res, run = run_rollcall(INSERTION_B, Session.new(), "R", budget=5)
    assert run.reconstruction.complete
    assert run.reconstruction.fixed == INSERTION_B
    assert len(res.turns) <= 5


def test_rollcall_survives_full_dark_beat():
    res, run = run_rollcall(
        INSERTION_B, Session.new(), "R", budget=5, missing_by_beat={0: SLOTS}
    )
    assert run.reconstruction.complete
    assert run.reconstruction.fixed == INSERTION_B


def test_rollcall_all_insertions_within_budget():
    """The adaptive roll-caller recovers every physical insertion in 5 beats."""
    sess = Session.new()
    for pm in itertools.permutations(PIDS):
        perm = dict(zip(SLOTS, pm))
        res, run = run_rollcall(perm, sess, "REX", budget=5)
        assert run.reconstruction.complete and run.reconstruction.fixed == perm, pm
        assert len(res.turns) <= 5


def test_rollcall_only_asks_still_ambiguous():
    res, run = run_rollcall(INSERTION_B, Session.new(), "R", budget=5)
    # Each later call is drawn only from probes that were still candidates for
    # some ambiguous slot at the previous turn -- never from already-pinned
    # probes (wasteful re-asking).
    for prev, cur in zip(res.turns, res.turns[1:]):
        candidate_pool = {p for s in prev.recon.ambiguous for p in prev.recon.ambiguous[s]}
        assert set(cur.call) <= candidate_pool, (cur.call, candidate_pool)
        assert prev.recon.ambiguous  # it only asked because something remained


# --------------------------------------------------------------------------
# budget / impossibility
# --------------------------------------------------------------------------
def test_budget_smaller_than_probes():
    beats = preset_beats()
    assert len(beats) == 5 and len(PIDS) == 6
    # A naive one-probe-per-beat schedule would need 6 beats.
    assert len(beats) < len(PIDS)


def test_preplan_schedule_is_fixed():
    """The preplanned strategy exposes its schedule and never adapts."""
    s = PreplanStrategy()
    bs1 = s.schedule()
    bs2 = s.schedule()
    assert bs1 == bs2 == preset_beats()


# ------------------------------------------------------------------------------------------
# wiring sheet over-budget: recovery sheet plus documented ambiguity
# ------------------------------------------------------------------------------------------
def test_recovery_sheet_then_overrun():
    """Guarantee holds in-contract; beyond it we emit ambiguity, not a guess."""
    # in contract: one cell per slot
    run_in = _run({"甲": "P-A1", "乙": "P-B2", "丙": "P-C3", "丁": "P-D4", "戊": "P-E5", "己": "P-F6"})
    assert run_in.reconstruction.complete
    # beyond: documented
    run_out, wit = sheet_with_checkable_ambiguity(INSERTION_B, {0: ("甲", "丁"), 2: ("甲", "丁")})
    assert not run_out.reconstruction.complete
    assert wit["ambiguous_slots"]


# ==========================================================================
# Card acceptance / coverage / issuance (the task's issuance half)
# ==========================================================================
from probestation.issuance import (  # noqa: E402
    ABSENT,
    CardAcceptance,
    CardIssuer,
    CardOrder,
    CardStock,
    MISSING,
    REAL,
    Sample,
    receipt_agrees_with_coverage,
    slot_view,
    verify_receipt,
)
from probestation.ledger import IntakeLedger, LEDGER_NAME  # noqa: E402
from probestation.segments import CLOSURE_NAME, SegmentClosure, make_segment  # noqa: E402
from probestation.scenarios import (  # noqa: E402
    BENCH_KEY,
    CLOSURE_KEY,
    INTAKE_KEY,
    card_order,
    certified_session_precondition,
    issue_via_closure,
    issue_via_intake,
    make_card_samples,
)
from probestation.calibrate import (  # noqa: E402
    MISSING_READ,
    TRUE_ZERO,
    UNCONFIRMED,
    classify_confirmation,
    prior_statuses,
)


def _sample_map():
    """1,2,4 real (2 is a genuine zero), 3 explicit missing read."""
    return make_card_samples(real={1: 10, 2: 0, 4: 7}, missing=[3])


def test_zero_is_a_real_value_not_a_gap():
    """A genuine zero is a real observation, counted as a value, not absence."""
    acc = CardAcceptance("C", "O", (1, 2, 3, 4), BENCH_KEY)
    acc.record_real(2, 0)
    acc.declare_missing(3)
    cov = acc.coverage()
    assert 2 in cov.real_slots and 2 not in cov.missing_slots
    assert cov.values[2] == 0
    assert cov.real_zero_slots == (2,)
    assert cov.unaccounted == (1, 4)   # 2 and 3 are *covered*; 1 and 4 are gaps
    assert not cov.complete


def test_zero_is_checked_against_limit_like_any_value():
    """A real zero counts for coverage; a zero below a lower limit must stop."""
    samples = make_card_samples(real={1: 10, 2: 0, 3: 5, 4: 7})
    order = CardOrder("O-BAD", "CARD-BAD", allowed_missing=0, limit=3, limit_name="lower")
    attempt = issue_via_intake(samples, order, CardStock(["S-1"]), card_id="CARD-BAD", order_id="O-BAD")
    assert not attempt.issued
    assert attempt.outcome.reason == "unsafe-value"   # the zero (0 < 3) trips it


def test_missing_read_is_absence_and_covers_its_slot():
    samples = _sample_map()
    attempt = issue_via_intake(samples, card_order(1, 40), CardStock(["S-1", "S-2"]))
    assert attempt.issued
    assert attempt.receipt.declared_missing_slots == (3,)
    assert 3 not in attempt.receipt.values            # absence carries no value
    assert 2 in attempt.receipt.real_zero_slots        # but zero is a real value
    assert attempt.receipt.complete and attempt.receipt.gaps == ()


def test_retracted_missing_declaration_leaves_unknown_gap():
    """Same three real reads, but no missing-read declaration for slot 3."""
    samples = make_card_samples(real={1: 10, 2: 0, 4: 7})   # slot 3 absent
    attempt = issue_via_intake(samples, card_order(1, 40), CardStock(["S-1"]))
    assert not attempt.issued
    assert attempt.outcome.reason == "incomplete-coverage"
    assert attempt.receipt.gaps == (3,)
    assert attempt.receipt.per_slot[3] == ABSENT
    # a gap is never silently a zero
    assert 3 not in attempt.receipt.values


def test_missing_read_never_converted_to_zero():
    acc = CardAcceptance("C", "O", (1, 2), BENCH_KEY)
    acc.declare_missing(1)
    assert acc.record_for(1)["value"] is None
    assert acc.record_for(1)["kind"] == "missing"
    assert 1 not in acc.coverage().values


def test_issue_happy_path_one_missing_read():
    """1,2,4 real (2 zero), 3 explicit missing, allowance 1 -> card."""
    attempt = issue_via_intake(_sample_map(), card_order(1, 40), CardStock(["S-1", "S-2"]))
    assert attempt.issued
    assert attempt.outcome.serial in ("S-1", "S-2")
    assert attempt.outcome.missing_slots == (3,)
    assert attempt.outcome.values[2] == 0


def test_full_material_but_zero_missing_order_withholds():
    """Same complete material, but the dedicated order requires zero missing."""
    attempt = issue_via_intake(_sample_map(), card_order(0, 40), CardStock(["S-1"]))
    assert not attempt.issued
    assert attempt.outcome.reason == "over-allowance"


def test_four_real_reads_issue():
    samples = make_card_samples(real={1: 10, 2: 0, 3: 5, 4: 7})
    attempt = issue_via_intake(samples, card_order(1, 40), CardStock(["S-1"]))
    assert attempt.issued
    assert attempt.receipt.missing_count == 0


def test_two_missing_reads_over_allowance():
    samples = make_card_samples(real={1: 10, 4: 7}, missing=[2, 3])
    attempt = issue_via_intake(samples, card_order(1, 40), CardStock(["S-1"]))
    assert not attempt.issued
    assert attempt.outcome.reason == "over-allowance"


def test_unsafe_value_withholds():
    samples = make_card_samples(real={1: 10, 2: 0, 3: 99, 4: 7})
    attempt = issue_via_intake(samples, card_order(1, 40), CardStock(["S-1"]))
    assert not attempt.issued
    assert attempt.outcome.reason == "unsafe-value"


def test_stock_exhaustion_withholds():
    samples = _sample_map()
    issuer = CardIssuer(INTAKE_KEY, LEDGER_NAME, stock=CardStock([]))
    attempt = issue_via_intake(samples, card_order(1, 40), CardStock([]), issuer=issuer)
    assert not attempt.issued
    assert attempt.outcome.reason == "no-stock"


def test_same_order_not_double_issued():
    """One physical card per dedicated order."""
    samples = _sample_map()
    stock = CardStock(["S-1", "S-2"])
    issuer = CardIssuer(INTAKE_KEY, LEDGER_NAME, stock=stock)
    first = issue_via_intake(samples, card_order(1, 40), stock, issuer=issuer)
    assert first.issued
    acc2 = CardAcceptance("CARD-C4", "ORDER-C4", (1, 2, 3, 4), BENCH_KEY)
    for slot in (1, 2, 3, 4):
        acc2.record_real(slot, 5)
    acc2.seal()
    led = IntakeLedger(key=INTAKE_KEY)
    led.attach_bench_key(BENCH_KEY)
    led.open("CARD-C4", "ORDER-C4", (1, 2, 3, 4))
    for slot in (1, 2, 3, 4):
        led.submit("CARD-C4", "ORDER-C4", slot, acc2.record_for(slot))
    receipt, _ = led.close("CARD-C4", "ORDER-C4", (1, 2, 3, 4), acc2)
    second = issuer.issue(card_order(1, 40), receipt)
    assert not isinstance(second, type(first.outcome))
    assert second.reason == "already-discharged"


def test_unauthenticated_receipt_withholds():
    samples = _sample_map()
    ledger_attempt = issue_via_intake(samples, card_order(1, 40), CardStock(["S-1"]))
    wrong = CardIssuer(b"not-the-ledger-key", LEDGER_NAME, stock=CardStock(["S-9"]))
    out = wrong.issue(card_order(1, 40), ledger_attempt.receipt)
    assert out.reason == "unauthenticated-receipt"


def test_deleting_bench_evidence_after_intake_does_not_retract():
    """After intake copies the evidence, deleting the bench's list changes nothing."""
    samples = _sample_map()
    acc = CardAcceptance("CARD-C4", "ORDER-C4", (1, 2, 3, 4), BENCH_KEY)
    for slot in sorted(samples):
        s = samples[slot]
        acc.record_real(slot, s.value) if s.kind == REAL else acc.declare_missing(slot)
    acc.seal()
    led = IntakeLedger(key=INTAKE_KEY)
    led.attach_bench_key(BENCH_KEY)
    led.open("CARD-C4", "ORDER-C4", (1, 2, 3, 4))
    for slot in (1, 2, 3, 4):
        led.submit("CARD-C4", "ORDER-C4", slot, acc.record_for(slot))
    acc._records.clear()   # the bench loses its live list entirely
    receipt, recon = led.close("CARD-C4", "ORDER-C4", (1, 2, 3, 4), acc)
    issuer = CardIssuer(INTAKE_KEY, LEDGER_NAME, stock=CardStock(["S-1"]))
    from probestation.issuance import IssuedCard
    assert isinstance(issuer.issue(card_order(1, 40), receipt), IssuedCard)
    assert receipt.complete and receipt.gaps == ()
    assert receipt.values[2] == 0


def test_overwrite_of_accepted_observation_rejected():
    acc = CardAcceptance("C", "O", (1,), BENCH_KEY)
    acc.record_real(1, 5)
    try:
        acc.record_real(1, 6)
        raise AssertionError("overwrite should be rejected")
    except ValueError:
        pass
    # idempotent resubmission of the same value is fine
    assert acc.record_real(1, 5)["value"] == 5


def test_power_loss_restart_keeps_evidence_and_issues():
    """Accepted data survives a simulated restart before close."""
    attempt = issue_via_intake(_sample_map(), card_order(1, 40), CardStock(["S-1"]),
                              simulate_power_loss=True)
    assert attempt.issued
    assert attempt.receipt.complete and attempt.receipt.values[2] == 0


def test_intake_missing_receipt_yields_gap():
    samples = _sample_map()
    attempt = issue_via_intake(samples, card_order(1, 40), CardStock(["S-1"]),
                              drop_submission=[3])
    assert not attempt.issued
    assert attempt.receipt.gaps == (3,)
    assert "no intake receipt" in " ".join(attempt.reconciliation.detail)


def test_intake_lost_copied_evidence_yields_gap():
    attempt = issue_via_intake(_sample_map(), card_order(1, 40), CardStock(["S-1"]),
                              drop_evidence=[2])
    assert not attempt.issued
    assert 2 in attempt.receipt.gaps


def test_intake_reservation_recovers_from_durable_snapshot():
    led = IntakeLedger(key=INTAKE_KEY)
    led.attach_bench_key(BENCH_KEY)
    led.open("CARD-C4", "ORDER-C4", (1, 2, 3, 4))
    acc = CardAcceptance("CARD-C4", "ORDER-C4", (1, 2, 3, 4), BENCH_KEY)
    for s in (1, 2, 3, 4):
        acc.record_real(s, 5)
    acc.seal()
    for s in (1, 2, 3, 4):
        led.submit("CARD-C4", "ORDER-C4", s, acc.record_for(s))
    led._consumed = {}                  # lose the live reservation view
    led.resync_reservation()            # re-derive from durable snapshot
    assert led.reservation_reachable()
    assert led.is_accepted(3)
    receipt, _ = led.close("CARD-C4", "ORDER-C4", (1, 2, 3, 4), acc)
    assert receipt.complete


def test_receipt_reagrees_with_true_coverage():
    attempt = issue_via_intake(_sample_map(), card_order(1, 40), CardStock(["S-1"]))
    assert receipt_agrees_with_coverage(attempt.receipt, attempt.coverage)
    # a receipt that turns the gap into a zero does not agree
    bad = make_card_samples(real={1: 10, 2: 0, 4: 7})
    gap_attempt = issue_via_intake(bad, card_order(1, 40), CardStock(["S-1"]))
    forged = gap_attempt.receipt
    assert not forged.complete and not receipt_agrees_with_coverage(attempt.receipt, gap_attempt.coverage)


# -- segment / closure discipline -------------------------------------------
def test_closure_two_segments_issue():
    attempt = issue_via_closure(_sample_map(), card_order(1, 40), CardStock(["S-1"]))
    assert attempt.issued
    assert attempt.receipt.complete and attempt.receipt.real_zero_slots == (2,)


def test_closure_gap_withheld():
    samples = make_card_samples(real={1: 10, 2: 0, 4: 7})
    attempt = issue_via_closure(samples, card_order(1, 40), CardStock(["S-1"]))
    assert not attempt.issued
    assert attempt.receipt.gaps == (3,)


def test_closure_unterminated_segment_not_trusted():
    attempt = issue_via_closure(_sample_map(), card_order(1, 40), CardStock(["S-1"]),
                               unterminated=["b"])
    assert not attempt.issued
    assert attempt.receipt.gaps == (3, 4)
    assert any(not r.trusted for r in attempt.reconciliation)


def test_closure_same_slot_conflict_is_gap():
    attempt = issue_via_closure(_sample_map(), card_order(1, 40), CardStock(["S-1"]),
                               conflict_slot=2)
    assert not attempt.issued
    assert 2 in attempt.receipt.gaps


def test_closure_identical_overlap_dedups():
    """The same slot claimed with identical evidence by two segments is fine."""
    acc = CardAcceptance("CARD-C4", "ORDER-C4", (1, 2, 3, 4), BENCH_KEY)
    for s in (1, 2, 3, 4):
        acc.record_real(s, 5)
    acc.seal()
    cl = SegmentClosure(BENCH_KEY, CLOSURE_NAME, key=CLOSURE_KEY)
    for sid, (lo, hi) in {"a": (1, 2), "b": (2, 3), "c": (4, 4)}.items():
        rows = [acc.record_for(s) for s in range(lo, hi + 1)]
        seg, tag = make_segment(sid, "CARD-C4", "ORDER-C4", lo, rows, True, BENCH_KEY, end_slot=hi)
        cl.submit(seg, tag)
    receipt, _ = cl.close("CARD-C4", "ORDER-C4", (1, 2, 3, 4), coverage=acc.coverage())
    assert receipt.complete and receipt.gaps == ()


def test_closure_late_resubmission_refused_after_seal():
    acc = CardAcceptance("CARD-C4", "ORDER-C4", (1, 2, 3, 4), BENCH_KEY)
    for s in (1, 2, 3, 4):
        acc.record_real(s, 5)
    acc.seal()
    cl = SegmentClosure(BENCH_KEY, CLOSURE_NAME, key=CLOSURE_KEY)
    seg, tag = make_segment("a", "CARD-C4", "ORDER-C4", 1,
                            [acc.record_for(s) for s in (1, 2, 3, 4)], True, BENCH_KEY, end_slot=4)
    cl.submit(seg, tag)
    cl.close("CARD-C4", "ORDER-C4", (1, 2, 3, 4), coverage=acc.coverage())
    r = cl.submit(seg, tag)
    assert not r.trusted and "sealed" in r.reason


def test_closure_identical_resubmission_idempotent():
    acc = CardAcceptance("CARD-C4", "ORDER-C4", (1,), BENCH_KEY)
    acc.record_real(1, 5)
    acc.seal()
    cl = SegmentClosure(BENCH_KEY, CLOSURE_NAME, key=CLOSURE_KEY)
    seg, tag = make_segment("a", "CARD-C4", "ORDER-C4", 1, [acc.record_for(1)], True,
                            BENCH_KEY, end_slot=1)
    assert cl.submit(seg, tag).trusted
    assert cl.submit(seg, tag).trusted


def test_closure_lying_segment_refused():
    """A segment that invents a value where the bench saw a gap is refused."""
    samples = make_card_samples(real={1: 10, 2: 0, 4: 7})   # slot 3 is a gap
    acc = build_acceptance_local(samples)
    # Fabricate a *bench-signed* record for slot 3 (the bench would never).
    forged = _fabricate_real_record(acc, 3, 5)
    cl = SegmentClosure(BENCH_KEY, CLOSURE_NAME, key=CLOSURE_KEY)
    rows = [acc.record_for(1), acc.record_for(2), forged, acc.record_for(4)]
    seg, tag = make_segment("all", "CARD-C4", "ORDER-C4", 1, rows, True, BENCH_KEY, end_slot=4)
    cl.submit(seg, tag)
    receipt, _ = cl.close("CARD-C4", "ORDER-C4", (1, 2, 3, 4), coverage=acc.coverage())
    assert not receipt.complete     # refused against true coverage
    assert receipt.gaps == (1, 2, 3, 4)


def build_acceptance_local(samples):
    acc = CardAcceptance("CARD-C4", "ORDER-C4", (1, 2, 3, 4), BENCH_KEY)
    for slot in sorted(samples):
        s = samples[slot]
        acc.record_real(slot, s.value) if s.kind == REAL else acc.declare_missing(slot)
    acc.seal()
    return acc


def _fabricate_real_record(acc, slot, value):
    from probestation.issuance import slot_digest, bench_sign
    body = {
        "card_id": acc.card_id, "order_id": acc.order_id, "slot": slot,
        "kind": "real", "value": value, "slot_digest": slot_digest(slot),
        "bench": "independent-sampling-bench",
    }
    return {**body, "bench_tag": bench_sign(body, BENCH_KEY)}


# -- distinguished prior confirmations --------------------------------------
def test_prior_confirmations_distinguish_zero_missing_unconfirmed():
    recs = [
        {"kind": "real", "value": 0},      # a true zero
        {"kind": "missing", "value": None},  # explicit missing read
        {"kind": "real", "value": 9},      # ordinary nonzero read
        None,                               # no confirmation at all
    ]
    assert classify_confirmation(recs[0]) == TRUE_ZERO
    assert classify_confirmation(recs[1]) == MISSING_READ
    assert classify_confirmation(recs[2]) == UNCONFIRMED
    assert classify_confirmation(recs[3]) == UNCONFIRMED
    statuses = prior_statuses(recs)
    assert statuses[TRUE_ZERO] == "present"
    assert statuses[MISSING_READ] == "present"
    assert statuses[UNCONFIRMED] == "present"


def test_certified_session_precondition_complete():
    run = certified_session_precondition()
    assert run.reconstruction.complete
    assert run.reconstruction.fixed == INSERTION_B


def test_slot_view_keeps_zero_and_absence_distinct():
    attempt = issue_via_intake(_sample_map(), card_order(1, 40), CardStock(["S-1"]))
    assert "genuine zero" in slot_view(attempt.receipt, 2)
    assert "missing_read" in slot_view(attempt.receipt, 3)
    gap_attempt = issue_via_intake(make_card_samples(real={1: 10, 2: 0, 4: 7}),
                                   card_order(1, 40), CardStock(["S-1"]))
    v = slot_view(gap_attempt.receipt, 3)
    assert "unknown_gap" in v and "not-a-zero" in v


def test_power_loss_accepted_order_honored_exactly_once():
    """Pre-outage accepted-but-undelivered order: after restart it can still
    witness completeness and be honored once -- and not a second time."""
    samples = _sample_map()
    order = card_order(1, 40)
    stock = CardStock(["S-1", "S-2"])
    issuer = CardIssuer(INTAKE_KEY, LEDGER_NAME, stock=stock)
    first = issue_via_intake(samples, order, stock, issuer=issuer, simulate_power_loss=True)
    assert first.issued and first.receipt.complete
    assert issuer.already_discharged("ORDER-C4")
    # Replaying the very same receipt must be refused as already discharged.
    replay = issuer.issue(order, first.receipt)
    assert replay.reason == "already-discharged"
    # And no second serial was consumed from stock.
    assert issuer.stock.remaining() == 1


def test_new_order_via_normal_intake_counter():
    """A fresh four-read order walks through the normal intake counter."""
    samples = make_card_samples(real={1: 11, 2: 0, 3: 6, 4: 8})
    stock = CardStock(["T-1", "T-2"])
    issuer = CardIssuer(INTAKE_KEY, LEDGER_NAME, stock=stock)
    attempt = issue_via_intake(
        samples, card_order(0, 40, order_id="ORDER-NEW", card_id="CARD-NEW"),
        stock, order_id="ORDER-NEW", card_id="CARD-NEW", issuer=issuer,
    )
    assert attempt.issued
    assert attempt.receipt.missing_count == 0
    assert attempt.receipt.real_zero_slots == (2,)
    assert not issuer.already_discharged("ORDER-C4")   # a different order
