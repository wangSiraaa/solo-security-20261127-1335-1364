"""Worked exercises: the calibration room's end-to-end runs on fictional rigs.

These functions build a disposable rig, run a strategy, verify the hand-off,
reconstruct, and calibrate.  They are used by the demo and the tests, and
they double as the "answer sheets" for the two required cases:

* ``scenario_a_unique_from_bijection`` -- a slot that is *individually*
  consistent with two probes, but the reliable reads in the other slots plus
  the one-probe-per-slot fact pin it uniquely.
* ``scenario_b_genuine_swap`` -- two slots really may be swapped, everything
  else is named.  The report keeps the two raw and emits no guessed identity.

It also covers:

* a *complete* recovery sheet within the beat budget (fewer beats than probes,
  so one-at-a-time calling cannot fit), with the per-slot single-erasure
  guarantee;
* degrading the same record (remove one cell; swap one receipt for last
  shift's) and asking *which probes still have grounds*;
* restoring attestation material and changing only the room's curves, proving
  attribution is unchanged while converted values change;
* a wiring-sheet for the beyond-guarantee part that leaves checkable
  ambiguity instead of a guess.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Dict, List, Optional, Sequence, Tuple

from .calibrate import (
    SlotReading,
    alt_curves,
    default_curves,
    issue_report,
)
from .entities import ProbeRegistry
from .plan import (
    PRESET_CODEWORDS,
    RollcallStrategy,
    preset_beats,
    verify_injectivity,
)
from .reconstruct import Reconstruction, ValidBeat, reconstruct, swap_witnesses
from .rig import SLOT_LABELS, Rig, SamplingLog, Session

PIDS_DEFAULT = ("P-A1", "P-B2", "P-C3", "P-D4", "P-E5", "P-F6")

# Identity orders used as *physical insertions* in the exercises.  Note these
# are positions chosen by the repair technician; they are never used as an
# identity key by the verifier.
INSERTION_A = dict(zip(SLOT_LABELS, ("P-B2", "P-A1", "P-C3", "P-D4", "P-E5", "P-F6")))
INSERTION_B = dict(zip(SLOT_LABELS, ("P-A1", "P-B2", "P-C3", "P-D4", "P-E5", "P-F6")))


# --------------------------------------------------------------------------
# Harness
# --------------------------------------------------------------------------
@dataclass
class WorkedRun:
    registry: ProbeRegistry
    rig: Rig
    session: Session
    bench_key: bytes
    log: SamplingLog
    valid: List[ValidBeat]
    rejected: List[object]
    reconstruction: Reconstruction

    def readings(self, raws: Dict[str, int]) -> List[SlotReading]:
        return [SlotReading(s, raws[s]) for s in SLOT_LABELS]


def _new_rig(exercise: str, insertion: Dict[str, str], bench_key: Optional[bytes] = None):
    reg = ProbeRegistry(PIDS_DEFAULT)
    reg.start_exercise(exercise)
    rig = Rig(reg)
    rig.insert(insertion)
    bench = rig.make_bench()
    return reg, rig, bench


def run_preplan(
    insertion: Dict[str, str],
    session: Session,
    exercise: str,
    missing_per_beat: Optional[Dict[int, Sequence[str]]] = None,
    receipts_override: Optional[Dict[int, Dict[str, dict]]] = None,
    bench_key: Optional[bytes] = None,
) -> WorkedRun:
    """Run the fixed parallel schedule and reconstruct from the verified log."""
    reg, rig, bench = _new_rig(exercise, insertion, bench_key)
    missing_per_beat = missing_per_beat or {}
    overrides = receipts_override or {}
    log = SamplingLog()
    for beat, call in preset_beats():
        kwargs = {}
        if overrides.get(beat) is not None:
            kwargs["receipts_override"] = overrides[beat]
        log.add(
            bench.record_beat(
                beat,
                call,
                session,
                missing_slots=missing_per_beat.get(beat, ()),
                **kwargs,
            )
        )
    vlog = log.verify(session, reg, bench.sign_key())
    recon = reconstruct(vlog.beats, reg.probe_ids, SLOT_LABELS, vlog.authenticated)
    return WorkedRun(reg, rig, session, bench.sign_key(), log, vlog.beats, vlog.rejected, recon)


def run_rollcall(
    insertion: Dict[str, str],
    session: Session,
    exercise: str,
    budget: int = 5,
    missing_by_beat: Optional[Dict[int, Sequence[str]]] = None,
) -> Tuple[object, WorkedRun]:
    """Run the adaptive on-site roll-caller."""
    reg, rig, bench = _new_rig(exercise, insertion)
    strat = RollcallStrategy(reg.probe_ids, SLOT_LABELS)
    missfn = lambda b: set(missing_by_beat.get(b, ())) if missing_by_beat else set()
    result = strat.run(bench, session, reg, budget, missfn)
    # Re-verify the full stack independently.
    vlog = SamplingLog([t.rec for t in result.turns]).verify(session, reg, bench.sign_key())
    recon = reconstruct(vlog.beats, reg.probe_ids, SLOT_LABELS, vlog.authenticated)
    run = WorkedRun(reg, rig, session, bench.sign_key(), SamplingLog([t.rec for t in result.turns]),
                    vlog.beats, vlog.rejected, recon)
    return result, run


# --------------------------------------------------------------------------
# The recovery sheet (complete within budget) + guarantee
# --------------------------------------------------------------------------
@dataclass
class RecoverySheet:
    beats: List[Tuple[int, Tuple[str, ...]]]
    n_beats: int
    n_probes: int
    codewords: Dict[str, str]
    guarantee: str

    def as_dict(self) -> dict:
        return {
            "beats": [(b, list(c)) for b, c in self.beats],
            "n_beats": self.n_beats,
            "n_probes": self.n_probes,
            "codewords": self.codewords,
            "guarantee": self.guarantee,
        }


def recovery_sheet() -> RecoverySheet:
    beats = preset_beats()
    return RecoverySheet(
        beats=beats,
        n_beats=len(beats),
        n_probes=len(PRESET_CODEWORDS),
        codewords=dict(PRESET_CODEWORDS),
        guarantee=(
            "并行 5 拍 < 6 支探头，逐个叫号超出预算；"
            "任一物理槽整轮至多缺读 1 格时，所有插入方式仍被唯一确定"
            "（码距>=2，缺读格对任意候选插入是同一物理格）。"
        ),
    )


def prove_sheet(sheet: Optional[RecoverySheet] = None) -> bool:
    """Heavy exhaustive proof of the single-erasure-per-slot guarantee."""
    sheet = sheet or recovery_sheet()
    ok, _witness = verify_injectivity(sheet.codewords, SLOT_LABELS, PIDS_DEFAULT, 1)
    return ok


# --------------------------------------------------------------------------
# Scenario A: individually 2-consistent, uniquely fixed by the rest + bijection
# --------------------------------------------------------------------------
SCENARIO_A_MISSING = {0: ("甲",), 1: ("甲",)}


def scenario_a_unique_from_bijection() -> WorkedRun:
    sess = Session.new()
    return run_preplan(INSERTION_A, sess, "EX-A", missing_per_beat=SCENARIO_A_MISSING)


# --------------------------------------------------------------------------
# Scenario B: a genuine two-slot (甲/乙) swap, the rest still named
# --------------------------------------------------------------------------
# Probes P-A1 (code 00001) and P-B2 (code 00010) are distinguished only by
# beats 3 and 4.  If slots 甲,乙 both lose exactly those two reads, A1 and B2
# can be exchanged between 甲/乙 with no surviving observation to tell them
# apart -- a real, irreducible swap.  Every other slot stays pinned.
SCENARIO_B_MISSING = {3: ("甲", "乙"), 4: ("甲", "乙")}


def scenario_b_genuine_swap() -> WorkedRun:
    sess = Session.new()
    return run_preplan(INSERTION_B, sess, "EX-B", missing_per_beat=SCENARIO_B_MISSING)


# --------------------------------------------------------------------------
# Degradation checks
# --------------------------------------------------------------------------
def drop_one_cell(run: WorkedRun, beat: int, slot: str) -> Reconstruction:
    """Remove one response cell from an otherwise-valid beat and re-check."""
    adjusted: List[ValidBeat] = []
    for vb in run.valid:
        bits = dict(vb.bits)
        if vb.beat == beat:
            bits[slot] = None  # explicit missing read
        adjusted.append(
            ValidBeat(vb.beat, vb.challenge_id, vb.call_set, bits, vb.trusted_call_set)
        )
    # Keep the same authenticated roster: this isolates the effect of the lost
    # *bit* alone (no receipt changes).
    auth = {p for vb in run.valid for p in vb.trusted()}
    return reconstruct(adjusted, run.registry.probe_ids, SLOT_LABELS, auth)


def stale_receipt_run(insertion: Dict[str, str], exercise: str) -> Tuple[WorkedRun, WorkedRun]:
    """Return (honest run, run with one receipt replaced by a last-shift one).

    ``P-A1`` is called only in beat 4.  Replacing that single receipt with a
    last-shift one leaves the *bits* intact but removes P-A1's only valid
    current receipt, so slot 甲 keeps its physical membership but loses its
    naming grounds (the room must not print a name).  All other slots keep
    their grounds.
    """
    cur = Session.new()
    old = Session.new()  # previous shift, different nonce
    honest = run_preplan(insertion, cur, exercise + "-honest")

    # Deterministic replacement: beat 4's call set with P-A1 answered by the
    # old session (its nonce/challenge are foreign to *this* session).
    reg, rig, bench = _new_rig(exercise + "-stale", insertion, bench_key=honest.bench_key)
    override: Dict[int, Dict[str, dict]] = {}
    for beat, call in preset_beats():
        if beat == 4 and "P-A1" in call:
            override[beat] = {
                p: (
                    rig.probe(p).answer(cur.nonce, cur.challenge(beat))
                    if p != "P-A1"
                    else rig.probe("P-A1").answer(old.nonce, old.challenge(beat))
                )
                for p in call
            }
    stale = run_preplan(
        insertion, cur, exercise + "-stale", receipts_override=override, bench_key=honest.bench_key
    )
    return honest, stale


def grounds(rec: Reconstruction) -> Dict[str, Tuple[str, ...]]:
    """Which identities still have grounds per slot after a degradation."""
    return rec.grounds()


def reenroll_same_roster(insertion: Dict[str, str]) -> Tuple[WorkedRun, WorkedRun]:
    """Restore / re-issue attestation material for the same roster.

    Start from the degraded state (slot 甲 lost naming grounds via a stale
    receipt), then "restore" the material by obtaining a valid current
    receipt for P-A1.  Restoring the paper only re-adds the *name*; it does
    not move the physical attribution, which was already P-A1 by the bits.
    """
    _honest, degraded = stale_receipt_run(insertion, "EX-RESTORE")
    session = degraded.session
    reg = degraded.registry

    # Restore: re-issue this session's proof for P-A1 (the probe answers again).
    # Work on copies so the degraded run's log stays intact for comparison.
    ch = session.challenge(4)
    fresh = reg.probe("P-A1").answer(session.nonce, ch)
    restored_records = []
    for rec in degraded.log.records:
        if rec.beat == 4 and "P-A1" in rec.receipts:
            receipts = dict(rec.receipts)
            receipts["P-A1"] = fresh
            rec = replace(rec, receipts=receipts)
        restored_records.append(rec)
    restored_log = SamplingLog(restored_records)
    vlog = restored_log.verify(session, reg, degraded.bench_key)
    recon = reconstruct(vlog.beats, reg.probe_ids, SLOT_LABELS, vlog.authenticated)
    restored = WorkedRun(
        reg, degraded.rig, session, degraded.bench_key, restored_log,
        vlog.beats, vlog.rejected, recon,
    )
    return degraded, restored


# --------------------------------------------------------------------------
# Curve-only change: attribution fixed, values change
# --------------------------------------------------------------------------
RAWS = {"甲": 150, "乙": 200, "丙": 175, "丁": 140, "戊": 220, "己": 160}


def curve_only_change(run: WorkedRun) -> Tuple[object, object]:
    """Issue the report under default curves, then under alternate curves.

    Attribution must be identical; converted values must differ for every
    named slot.
    """
    readings = run.readings(RAWS)
    rep_default = issue_report(readings, run.reconstruction, default_curves())
    rep_alt = issue_report(readings, run.reconstruction, alt_curves())
    return rep_default, rep_alt


# --------------------------------------------------------------------------
# Wiring sheet for the beyond-guarantee part: documented ambiguity
# --------------------------------------------------------------------------
def sheet_with_checkable_ambiguity(insertion: Dict[str, str], missing: Dict[int, Sequence[str]]) -> Tuple[WorkedRun, Dict[str, object]]:
    """Run under a deliberately over-budget erasure; keep only the part that
    can be guaranteed, and document the local ambiguity with witnesses."""
    sess = Session.new()
    run = run_preplan(insertion, sess, "EX-OVER", missing_per_beat=missing)
    witnesses = swap_witnesses(run.reconstruction)
    return run, witnesses


# =========================================================================
# Card acceptance / coverage / issuance scenarios
#
# These build on the probe-attribution bench above: a card's *sampling* is
# simulated first (one CardAcceptance per card), then routed through either
# ledger discipline, closed, and offered to the issuer.  The probe
# attribution (which probe sits where) is orthogonal to a card's coverage,
# so the card exercises use a fixed, already-complete attribution run purely
# to mirror the "certified session + probe ownership" precondition.
# =========================================================================
from .crypto import mac  # noqa: E402  (local imports keep the top clean)
from .issuance import (  # noqa: E402
    ABSENT,
    CardAcceptance,
    CardIssuer,
    CardOrder,
    CardStock,
    CoverageReceipt,
    MISSING,
    REAL,
    Sample,
    verify_receipt,
)
from .ledger import IntakeLedger, LEDGER_NAME  # noqa: E402
from .segments import SegmentClosure, make_segment, CLOSURE_NAME  # noqa: E402

# Fixed signing material for the worked card scenarios so the demo is
# reproducible (the real system draws these fresh per shift).
BENCH_KEY = mac(b"demo-issuance", "bench-seed").encode()
INTAKE_KEY = mac(b"demo-issuance", "intake-seed").encode()
CLOSURE_KEY = mac(b"demo-issuance", "closure-seed").encode()

CARD_SCHEDULE = (1, 2, 3, 4)
CARD_ID = "CARD-C4"
ORDER_ID = "ORDER-C4"


def certified_session_precondition() -> WorkedRun:
    """A fully-certified attribution run (the 'sampling station' precondition).

    The card's coverage does not depend on *which* probe sits where, but the
    bench is only allowed to sample in an authenticated session with
    established probe ownership.  This returns the canonical complete run so
    callers can show that precondition is satisfied before card work begins.
    """
    return run_preplan(INSERTION_B, Session.new(), "CARD-SESSION")


def make_card_samples(
    *,
    real: Dict[int, int],
    missing: Sequence[int] = (),
    omit: Sequence[int] = (),
) -> Dict[int, Sample]:
    """Build a per-slot sample map for a card.

    ``real`` maps slot->int (``0`` is a genuine zero); ``missing`` lists slots
    with an explicit missing-read declaration; ``omit`` lists slots with
    *no record at all* (the unknown-gap case).
    """
    out: Dict[int, Sample] = {}
    for slot, value in real.items():
        out[int(slot)] = Sample.real(int(value))
    for slot in missing:
        out[int(slot)] = Sample.missing()
    for slot in omit:
        out.pop(int(slot), None)
    return out


def build_acceptance(
    samples: Dict[int, Sample],
    card_id: str = CARD_ID,
    order_id: str = ORDER_ID,
    schedule: Sequence[int] = CARD_SCHEDULE,
    bench_key: bytes = BENCH_KEY,
    seal: bool = True,
) -> CardAcceptance:
    """Record the given samples into a fresh :class:`CardAcceptance`."""
    acc = CardAcceptance(card_id, order_id, schedule, bench_key)
    for slot in sorted(samples):
        s = samples[slot]
        if s.kind == REAL:
            acc.record_real(slot, s.value)
        else:
            acc.declare_missing(slot)
    if seal:
        acc.seal()
    return acc


@dataclass
class IssueAttempt:
    """One end-to-end card attempt: acceptance -> ledger -> close -> issue."""

    card_id: str
    order_id: str
    acceptance: CardAcceptance
    coverage: object            # CardCoverage
    receipt: CoverageReceipt
    reconciliation: object      # Reconciliation (mode A) or list of segment receipts
    outcome: object             # IssuedCard or Withheld
    mode: str

    @property
    def issued(self) -> bool:
        return type(self.outcome).__name__ == "IssuedCard"


def issue_via_intake(
    samples: Dict[int, Sample],
    order: CardOrder,
    stock: CardStock,
    *,
    card_id: str = CARD_ID,
    order_id: str = ORDER_ID,
    schedule: Sequence[int] = CARD_SCHEDULE,
    drop_submission: Sequence[int] = (),
    drop_evidence: Sequence[int] = (),
    simulate_power_loss: bool = False,
    issuer: Optional[CardIssuer] = None,
) -> IssueAttempt:
    """Full path A: bench acceptance -> sequential intake ledger -> issuer.

    ``drop_submission`` skips submitting those slots to the ledger (their
    intake receipt is missing).  ``drop_evidence`` deletes the ledger's copied
    observation for those slots *after* accepting them (a recoverable-log
    loss).  ``simulate_power_loss`` snapshots the acceptance+ledger after
    acceptance and restores them before close, proving the evidence survives
    a restart.
    """
    acc = build_acceptance(samples, card_id, order_id, schedule)
    coverage = acc.coverage()
    led = IntakeLedger(key=INTAKE_KEY)
    led.attach_bench_key(BENCH_KEY)
    led.open(card_id, order_id, schedule)

    for slot in schedule:
        if slot in drop_submission:
            continue
        rec = acc.record_for(slot)
        if rec is not None:
            led.submit(card_id, order_id, slot, rec)
    for slot in drop_evidence:
        led._evidence.pop(int(slot), None)  # simulate a lost log segment

    if simulate_power_loss:
        # Power dies here, after intake and before close.  Restart both
        # components from their durable snapshots; the accepted, copied
        # evidence must survive (the bench's live list would not be reliable).
        acc = CardAcceptance.restore(acc.snapshot(), BENCH_KEY)
        led = IntakeLedger.restore(led.snapshot(), INTAKE_KEY)
        led.attach_bench_key(BENCH_KEY)

    receipt, recon = led.close(card_id, order_id, schedule, acc)
    iss = issuer or CardIssuer(INTAKE_KEY, LEDGER_NAME, stock=stock)
    outcome = iss.issue(order, receipt)
    return IssueAttempt(card_id, order_id, acc, acc.coverage(), receipt, recon, outcome, "intake")


def make_segments_from_acceptance(
    acc: CardAcceptance,
    groups: Dict[str, Tuple[int, int]],
    bench_key: bytes = BENCH_KEY,
    *,
    unterminated: Sequence[str] = (),
) -> List[Tuple[object, str]]:
    """Slice an acceptance into local raw segments ``{id: (lo, hi)}``."""
    out = []
    for sid, (lo, hi) in groups.items():
        rows = [acc.record_for(s) for s in range(lo, hi + 1) if acc.record_for(s) is not None]
        closed = sid not in tuple(unterminated)
        seg, tag = make_segment(
            sid, acc.card_id, acc.order_id, lo, rows, closed, bench_key, end_slot=hi
        )
        out.append((seg, tag))
    return out


def issue_via_closure(
    samples: Dict[int, Sample],
    order: CardOrder,
    stock: CardStock,
    *,
    groups: Optional[Dict[str, Tuple[int, int]]] = None,
    card_id: str = CARD_ID,
    order_id: str = ORDER_ID,
    schedule: Sequence[int] = CARD_SCHEDULE,
    unterminated: Sequence[str] = (),
    late_segment: Optional[Tuple[str, int, int]] = None,
    conflict_slot: Optional[int] = None,
    issuer: Optional[CardIssuer] = None,
) -> IssueAttempt:
    """Full path B: bench acceptance -> local segments -> closure -> issuer.

    ``groups`` defines the local raw segments (default two halves).  A
    segment listed in ``unterminated`` never gets its end marker.  A
    ``late_segment`` is submitted *after* close (must be refused).
    ``conflict_slot`` adds a second segment claiming that slot with a
    different, freshly-signed value (a same-beat overlap conflict).
    """
    acc = build_acceptance(samples, card_id, order_id, schedule)
    coverage = acc.coverage()
    groups = groups or {"a": (schedule[0], schedule[1]), "b": (schedule[2], schedule[-1])}
    closure = SegmentClosure(BENCH_KEY, CLOSURE_NAME, key=CLOSURE_KEY)
    for seg, tag in make_segments_from_acceptance(acc, groups, BENCH_KEY, unterminated=unterminated):
        closure.submit(seg, tag)
    if conflict_slot is not None:
        alternate = CardAcceptance(card_id, order_id, schedule, BENCH_KEY)
        alt_val = 999 if (samples.get(conflict_slot) and samples[conflict_slot].value != 999) else 111
        alternate.record_real(conflict_slot, alt_val)
        alt_rec = alternate.record_for(conflict_slot)
        seg, tag = make_segment(
            "conflict", card_id, order_id, conflict_slot, [alt_rec], True,
            BENCH_KEY, end_slot=conflict_slot,
        )
        closure.submit(seg, tag)
    receipt, seg_receipts = closure.close(card_id, order_id, schedule, coverage=coverage)
    iss = issuer or CardIssuer(CLOSURE_KEY, CLOSURE_NAME, stock=stock)
    outcome = iss.issue(order, receipt)
    late_result = None
    if late_segment is not None:
        sid, lo, hi = late_segment
        rows = [acc.record_for(s) for s in range(lo, hi + 1) if acc.record_for(s) is not None]
        seg, tag = make_segment(sid, card_id, order_id, lo, rows, True, BENCH_KEY, end_slot=hi)
        late_result = closure.submit(seg, tag)
    return IssueAttempt(card_id, order_id, acc, acc.coverage(), receipt, seg_receipts, outcome, "closure")


def card_order(
    allowed_missing: int = 1,
    limit: float = 40,
    *,
    order_id: str = ORDER_ID,
    card_id: str = CARD_ID,
) -> CardOrder:
    return CardOrder(order_id, card_id, allowed_missing, limit)
