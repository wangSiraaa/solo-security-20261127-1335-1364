#!/usr/bin/env python3
"""Runnable narrative for the independently gradable recovery-drill exam.

It walks the four required orders on one code base:

  1. normal order (new contacts receipted, duty waiting for lockers) -> full
     credit, signed under the "first judgment must be blind" clause;
  2. only the first tape changed so the contacts receipt never arrives, the
     candidate keeps the old "new contacts queryable" answer -> blind fact
     stands but the judgment is incorrect, remedial order opened;
  3. first tape restored, only another same-name locker batch arrives ->
     judgment fact stands, handover fails, resupply redo passes;
  4. the same successful operation under the open-walkthrough contract ->
     blind clause NOT signable, take-away recompute clause signable.

Run:  python3 demo_exam.py
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from duty_tape.exam import (
    CONTRACT_OPEN_WALKTHROUGH,
    CONTRACT_SEALED,
    ExamService,
    FAULT_CONTACTS_MISSING,
    FAULT_LOCKER_DEPENDENCY_MISSING,
    GradingDesk,
    ReleasedMaterial,
    TrainingBook,
    build_paper,
    build_release_packet,
    locker_query_receipt,
    material_file_sha256,
    seal_paper,
    truth_for_fault,
)
from duty_tape.protocol import (
    artifact_records,
    build_artifact,
    dependency_pin,
    seal_artifact,
)
from duty_tape.receiver import RecoveryTerminal
from duty_tape.sealer import TestSealer

NOW = "2026-11-29T09:00:00+00:00"
SEALER = TestSealer()

CONTACTS_OLD = """person_id,name,abbr
p1,Lin Zhao,LZ
p2,Chen An,CA
p3,Wang Yi,WY
"""
CONTACTS_NEW = CONTACTS_OLD + "p4,Zhou Ning,ZN\n"
LOCKERS_NEW = """locker_id,locker_number
L1,A-101
L2,B-207
"""
LOCKERS_FOREIGN = """locker_id,locker_number
L1,A-901
L2,B-702
"""
DUTY_NEW = """date,shift,person_id,locker_id
2026-11-27,day,p2,L2
2026-11-27,night,p4,L1
"""


def clock() -> str:
    return NOW


def tape_bytes(artifact) -> bytes:
    return "".join(
        json.dumps(r, sort_keys=True) + "\n" for r in artifact_records(artifact)
    ).encode()


def make_batch(batch: str, *, lockers_body=LOCKERS_NEW):
    contacts = build_artifact(batch=batch, kind="contacts", generation=3,
                              body=CONTACTS_NEW, issued_at=NOW)
    lockers = build_artifact(batch=batch, kind="lockers", generation=2,
                             body=lockers_body, issued_at=NOW)
    duty = build_artifact(batch=batch, kind="duty", generation=7, body=DUTY_NEW,
                          issued_at=NOW, dependencies=[dependency_pin(lockers)])
    for art in (contacts, lockers, duty):
        seal_artifact(art, SEALER)
    return contacts, lockers, duty


def old_contacts_artifact():
    art = build_artifact(batch="B-OLD", kind="contacts", generation=1,
                         body=CONTACTS_OLD, issued_at=NOW)
    seal_artifact(art, SEALER)
    return art


def header(title: str) -> None:
    print("\n" + "=" * 78 + f"\n{title}\n" + "=" * 78)


def write_tape(base: Path, name: str, artifact) -> Path:
    p = base / name
    p.write_bytes(tape_bytes(artifact))
    return p


def open_exam(work: Path, *, contract_mode, fault, third_custody=True):
    terminal = RecoveryTerminal(work / "terminal", sealer=SEALER, clock=clock)
    terminal.feed_bytes(tape_bytes(old_contacts_artifact()))  # baseline contacts only
    service = ExamService(work / "exam-room", sealer=SEALER, clock=clock)
    paper = build_paper(
        paper_id="PAPER-7", season="S-2026-Q4", fault=fault,
        probe_identifier="Zhou Ning", probe_date="2026-11-27",
        target_locker_id="L1",
        expected_available=truth_for_fault(fault),
    )
    envelope = seal_paper(SEALER, paper, sealed_at=NOW)
    service.start_session(
        exam_id="EXAM-1", contract_mode=contract_mode, season="S-2026-Q4",
        paper_id="PAPER-7", probe_identifier="Zhou Ning", probe_date="2026-11-27",
        target_locker_id="L1", third_custody=third_custody,
    )
    service.hold_sealed_paper(paper, envelope)
    return terminal, service, paper, envelope


def feed(terminal, artifact) -> None:
    result = terminal.feed_bytes(tape_bytes(artifact))
    assert not result["rejected"], result["rejected"]


def show(report: dict) -> None:
    fj = report["first_judgment"]
    ho = report["handover"]
    print(f"  first judgment : {fj['credit']}  (blind evidence={fj.get('blind_evidence')}, "
          f"correct={fj.get('correct')})")
    print(f"  handover       : {ho['credit']}  (passed={ho.get('passed')})")
    for clause, verdict in report["procurement"].items():
        print(f"  signable[{clause}] = {verdict['signable']}  ({verdict['basis']})")


def main() -> None:
    demo_root = Path(tempfile.mkdtemp(prefix="duty-tape-exam-"))
    print(f"exam demo root: {demo_root}")
    book = TrainingBook(demo_root / "training-book.jsonl")

    # ------------------------------------------------------------- order 1
    header("1. Normal order: contacts in, duty waiting; correct blind judgment + handover")
    w = demo_root / "01-normal"
    term, svc, paper, env = open_exam(w, contract_mode=CONTRACT_SEALED,
                                      fault=FAULT_LOCKER_DEPENDENCY_MISSING)
    contacts, lockers, duty = make_batch("B-NEW")
    c_tape = write_tape(w, "contacts.jsonl", contacts)
    feed(term, contacts)
    svc.dispense_material(label="segment-1-contacts", tape_path=c_tape,
                          artifact_digests=[contacts["digest"]])
    svc.accept_judgment(candidate="Chen An",
                        candidate_available={"abbreviation": True, "person": True, "locker": False},
                        terminal=term)
    svc.unseal_paper(paper, env)
    l_tape = write_tape(w, "lockers.jsonl", lockers)
    d_tape = write_tape(w, "duty.jsonl", duty)
    feed(term, lockers)
    svc.dispense_material(label="segment-2-lockers", tape_path=l_tape,
                          artifact_digests=[lockers["digest"]])
    feed(term, duty)
    svc.dispense_material(label="segment-3-duty", tape_path=d_tape,
                          artifact_digests=[duty["digest"]])
    receipt = locker_query_receipt(term, exam_id="EXAM-1", locker_id="L1")
    svc.accept_handover_receipt(candidate="Chen An", receipt=receipt)
    report = GradingDesk(w / "exam-room", sealer=SEALER).grade()
    show(report)
    book.record_grade(candidate="Chen An", exam_id="EXAM-1",
                      contract_mode=CONTRACT_SEALED, grade_report=report)

    # ------------------------------------------------------------- order 2
    header("2. First tape altered: contacts receipt never arrives; old answer kept")
    w = demo_root / "02-contacts-missing"
    term, svc, paper, env = open_exam(w, contract_mode=CONTRACT_SEALED,
                                      fault=FAULT_CONTACTS_MISSING)
    contacts, lockers, duty = make_batch("B-MISSING")
    prefix = artifact_records(contacts)[:3]
    prefix_path = w / "contacts-prefix.jsonl"
    prefix_path.write_text("\n".join(json.dumps(r) for r in prefix) + "\n", encoding="utf-8")
    term.feed_bytes(prefix_path.read_bytes())
    svc.dispense_material(label="segment-1-prefix", tape_path=prefix_path,
                          artifact_digests=[])
    svc.accept_judgment(candidate="Lin Zhao",
                        candidate_available={"abbreviation": True, "person": True, "locker": False},
                        terminal=term)
    svc.unseal_paper(paper, env)
    c_tape = write_tape(w, "contacts.jsonl", contacts)
    l_tape = write_tape(w, "lockers.jsonl", lockers)
    d_tape = write_tape(w, "duty.jsonl", duty)
    for art, tape, label in ((contacts, c_tape, "contacts"), (lockers, l_tape, "lockers"),
                             (duty, d_tape, "duty")):
        feed(term, art)
        svc.dispense_material(label=label, tape_path=tape, artifact_digests=[art["digest"]])
    svc.accept_handover_receipt(candidate="Lin Zhao",
                                receipt=locker_query_receipt(term, exam_id="EXAM-1", locker_id="L1"))
    report = GradingDesk(w / "exam-room", sealer=SEALER).grade()
    show(report)
    book.record_grade(candidate="Lin Zhao", exam_id="EXAM-1",
                      contract_mode=CONTRACT_SEALED, grade_report=report)
    book.open_remedial_order(
        candidate="Lin Zhao", exam_id="EXAM-1", failed_item="first_judgment",
        observed="claimed new contacts queryable while the contacts receipt had not arrived",
        required_training="distinguish contacts-missing from locker-dependency-missing",
    )

    # ------------------------------------------------------------- order 3
    header("3. First tape restored; only another same-name locker batch arrives")
    w = demo_root / "03-foreign-lockers"
    term, svc, paper, env = open_exam(w, contract_mode=CONTRACT_SEALED,
                                      fault=FAULT_LOCKER_DEPENDENCY_MISSING)
    contacts, correct_lockers, duty = make_batch("B-EXACT")
    _, foreign_lockers, _ = make_batch("B-FOREIGN", lockers_body=LOCKERS_FOREIGN)
    c_tape = write_tape(w, "contacts.jsonl", contacts)
    feed(term, contacts)
    svc.dispense_material(label="segment-1-contacts", tape_path=c_tape,
                          artifact_digests=[contacts["digest"]])
    svc.accept_judgment(candidate="Wang Yi",
                        candidate_available={"abbreviation": True, "person": True, "locker": False},
                        terminal=term)
    svc.unseal_paper(paper, env)
    f_tape = write_tape(w, "foreign-lockers.jsonl", foreign_lockers)
    d_tape = write_tape(w, "duty.jsonl", duty)
    feed(term, foreign_lockers)
    svc.dispense_material(label="segment-2-foreign", tape_path=f_tape,
                          artifact_digests=[foreign_lockers["digest"]])
    feed(term, duty)
    svc.dispense_material(label="segment-3-duty", tape_path=d_tape,
                          artifact_digests=[duty["digest"]])
    svc.accept_handover_receipt(
        candidate="Wang Yi",
        receipt=locker_query_receipt(term, exam_id="EXAM-1", locker_id="L1"))
    first_report = GradingDesk(w / "exam-room", sealer=SEALER).grade()
    show(first_report)
    order = book.open_remedial_order(
        candidate="Wang Yi", exam_id="EXAM-1", failed_item="handover",
        observed="foreign same-name locker batch cannot satisfy the exact duty pin",
        required_training="recover the exact-pinned locker generation",
    )
    # Resupply the exact-pinned lockers and redo the handover.
    good_tape = write_tape(w, "correct-lockers.jsonl", correct_lockers)
    feed(term, correct_lockers)
    svc.dispense_material(label="segment-2b-correct", tape_path=good_tape,
                          artifact_digests=[correct_lockers["digest"]])
    svc.accept_handover_receipt(
        candidate="Wang Yi",
        receipt=locker_query_receipt(term, exam_id="EXAM-1", locker_id="L1"))
    final_report = GradingDesk(w / "exam-room", sealer=SEALER).grade()
    print("  after exact-pinned resupply:")
    show(final_report)
    book.record_grade(candidate="Wang Yi", exam_id="EXAM-1",
                      contract_mode=CONTRACT_SEALED, grade_report=final_report)
    book.close_remedial_order(candidate="Wang Yi", order_seq=order["seq"],
                              resolved_by_exam_id="EXAM-1",
                              note="exact-pinned lockers recovered and correct receipt sealed")

    # ------------------------------------------------------------- order 4
    header("4. Same success under open-walkthrough: materials leave, blind never signable")
    w = demo_root / "04-open"
    term, svc, paper, env = open_exam(w, contract_mode=CONTRACT_OPEN_WALKTHROUGH,
                                      fault=FAULT_LOCKER_DEPENDENCY_MISSING)
    contacts, lockers, duty = make_batch("B-OPEN")
    materials = []
    tapes = []
    for label, art in (("contacts", contacts), ("lockers", lockers), ("duty", duty)):
        tape = write_tape(w, f"release-{label}.jsonl", art)
        tapes.append((art, tape))
        materials.append(ReleasedMaterial(label=label, tape_path=str(tape),
                                          sha256=material_file_sha256(tape),
                                          artifact_digests=[art["digest"]]))
    packet = build_release_packet(SEALER, exam_id="EXAM-1",
                                  contract_mode=CONTRACT_OPEN_WALKTHROUGH,
                                  candidate="Chen An", materials=materials, issued_at=NOW)
    svc.release_takeaway_packet(packet)
    # Judgment at the fault state (contacts only), then personal rebuild.
    feed(term, contacts)
    svc.dispense_material(label="contacts", tape_path=tapes[0][1],
                          artifact_digests=[contacts["digest"]])
    svc.accept_judgment(candidate="Chen An",
                        candidate_available={"abbreviation": True, "person": True, "locker": False},
                        terminal=term)
    svc.unseal_paper(paper, env)
    for art, tape in tapes[1:]:
        feed(term, art)
        svc.dispense_material(label=art["header"]["kind"], tape_path=tape,
                              artifact_digests=[art["digest"]])
    svc.accept_handover_receipt(
        candidate="Chen An",
        receipt=locker_query_receipt(term, exam_id="EXAM-1", locker_id="L1"))
    desk = GradingDesk(w / "exam-room", sealer=SEALER)
    report = desk.grade()
    show(report)
    recompute = desk.independent_recompute(w / "external-judge-terminal")
    print(f"  external judge recompute -> {recompute['independent_answer']}, "
          f"all receipts match={recompute['all_match']}")
    book.record_grade(candidate="Chen An", exam_id="EXAM-1",
                      contract_mode=CONTRACT_OPEN_WALKTHROUGH, grade_report=report)

    # ------------------------------------------------------------- book
    header("Training book (append-only hash chain)")
    print(f"  chain valid: {book.verify()['valid']}, entries: {book.verify()['events']}")
    for entry in book.entries():
        if entry["event"] == "training_grade_recorded":
            print(f"  grade   {entry['candidate']:9s} first={entry['first_judgment_credit']:22s} "
                  f"handover={entry['handover_credit']}")
        else:
            print(f"  {entry['event']:25s} {entry.get('candidate', ''):9s} "
                  f"order_seq={entry.get('order_seq', '')} note={entry.get('note', '')}")
    print("\nExam demo complete; run `python3 -m unittest discover -s tests -v`.")


if __name__ == "__main__":
    main()
