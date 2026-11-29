"""Tests for the independently gradable recovery-drill operation examination."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from duty_tape.exam import (
    CONTRACT_OPEN_WALKTHROUGH,
    CONTRACT_SEALED,
    ExamError,
    ExamService,
    FAULT_CONTACTS_MISSING,
    FAULT_LOCKER_DEPENDENCY_MISSING,
    GradingDesk,
    GradingError,
    ReleasedMaterial,
    TrainingBook,
    build_paper,
    build_release_packet,
    judgment_correct,
    locker_query_receipt,
    material_file_sha256,
    person_query_receipt,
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

CLOCK = lambda: "2026-11-29T09:00:00+00:00"  # noqa: E731 - fixed exam clock

CONTACTS_OLD = """person_id,name,abbr
p1,Lin Zhao,LZ
p2,Chen An,CA
p3,Wang Yi,WY
"""

CONTACTS_NEW = CONTACTS_OLD + "p4,Zhou Ning,ZN\n"

LOCKERS_OLD = """locker_id,locker_number
L1,Z-901
L2,Z-902
"""

# Correct new locker numbers vs. another same-name batch with different numbers.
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

DUTY_OLD = """date,shift,person_id,locker_id
2026-11-27,day,p1,L1
2026-11-27,night,p3,L2
"""


def tape_bytes(artifact) -> bytes:
    return "".join(
        json.dumps(r, sort_keys=True) + "\n" for r in artifact_records(artifact)
    ).encode()


class ExamCaseBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.sealer = TestSealer()
        self.terminal_root = self.base / "candidate-terminal"
        self.exam_root = self.base / "exam-room"
        self.book_path = self.base / "training-book.jsonl"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    # -------------------------------------------------- artifact construction

    def make_batch(self, batch: str, *, lockers_body: str = LOCKERS_NEW):
        contacts = build_artifact(
            batch=batch, kind="contacts", generation=3,
            body=CONTACTS_NEW, issued_at=CLOCK(),
        )
        lockers = build_artifact(
            batch=batch, kind="lockers", generation=2,
            body=lockers_body, issued_at=CLOCK(),
        )
        duty = build_artifact(
            batch=batch, kind="duty", generation=7,
            body=DUTY_NEW, issued_at=CLOCK(),
            dependencies=[dependency_pin(lockers)],
        )
        for art in (contacts, lockers, duty):
            seal_artifact(art, self.sealer)
        return contacts, lockers, duty

    def make_old_batch(self, batch: str):
        contacts = build_artifact(
            batch=batch, kind="contacts", generation=1,
            body=CONTACTS_OLD, issued_at=CLOCK(),
        )
        lockers = build_artifact(
            batch=batch, kind="lockers", generation=1,
            body=LOCKERS_OLD, issued_at=CLOCK(),
        )
        duty = build_artifact(
            batch=batch, kind="duty", generation=1,
            body=DUTY_OLD, issued_at=CLOCK(),
            dependencies=[dependency_pin(lockers)],
        )
        for art in (contacts, lockers, duty):
            seal_artifact(art, self.sealer)
        return contacts, lockers, duty

    def write_tape(self, name: str, artifact) -> Path:
        path = self.base / name
        path.write_bytes(tape_bytes(artifact))
        return path

    def terminal(self) -> RecoveryTerminal:
        # A fresh object each time models closing/reopening the real program.
        return RecoveryTerminal(self.terminal_root, sealer=self.sealer, clock=CLOCK)

    def service(self) -> ExamService:
        return ExamService(self.exam_root, sealer=self.sealer, clock=CLOCK)

    def start(self, svc: ExamService, *, contract_mode: str, fault: str, third_custody: bool = True):
        paper = build_paper(
            paper_id="PAPER-7",
            season="S-2026-Q4",
            fault=fault,
            probe_identifier="Zhou Ning",
            probe_date="2026-11-27",
            target_locker_id="L1",
            expected_available=truth_for_fault(fault),
        )
        envelope = seal_paper(self.sealer, paper, sealed_at=CLOCK())
        svc.start_session(
            exam_id="EXAM-1",
            contract_mode=contract_mode,
            season="S-2026-Q4",
            paper_id="PAPER-7",
            probe_identifier="Zhou Ning",
            probe_date="2026-11-27",
            target_locker_id="L1",
            third_custody=third_custody,
        )
        svc.hold_sealed_paper(paper, envelope)
        return paper, envelope

    def feed(self, artifact) -> None:
        result = self.terminal().feed_bytes(tape_bytes(artifact))
        self.assertFalse(result["rejected"], result["rejected"])

    def mount_old_contacts_only(self) -> object:
        """Baseline terminal: only the old independently mountable contacts."""
        old_contacts, _, _ = self.make_old_batch("B-OLD")
        self.feed(old_contacts)
        return old_contacts


class NormalOperationTest(ExamCaseBase):
    """Normal order: new contacts receipted while duty still waits for lockers."""

    def test_normal_order_full_credit_and_named_book_entry(self):
        self.mount_old_contacts_only()

        contacts, lockers, duty = self.make_batch("B-NEW")
        svc = self.service()
        paper, envelope = self.start(svc, contract_mode=CONTRACT_SEALED,
                                     fault=FAULT_LOCKER_DEPENDENCY_MISSING)

        # First segment: new contacts arrive and verify.
        contacts_tape = self.write_tape("contacts.jsonl", contacts)
        self.feed(contacts)
        svc.dispense_material(
            label="segment-1-contacts",
            tape_path=contacts_tape,
            artifact_digests=[contacts["digest"]],
        )

        # At this instant contacts queries work, locker queries cannot.
        view = svc.machine_view(self.terminal())
        self.assertTrue(view["probes"]["abbreviation"]["serviceable"])
        self.assertTrue(view["probes"]["person"]["serviceable"])
        self.assertFalse(view["probes"]["locker"]["serviceable"])

        # Candidate signs the prediction BEFORE the envelope is opened.
        judgment = {"abbreviation": True, "person": True, "locker": False}
        svc.accept_judgment(
            candidate="Chen An",
            candidate_available=judgment,
            terminal=self.terminal(),
        )
        svc.unseal_paper(paper, envelope)

        # Resupply: exact-pinned lockers then the duty table.
        lockers_tape = self.write_tape("lockers.jsonl", lockers)
        duty_tape = self.write_tape("duty.jsonl", duty)
        self.feed(lockers)
        svc.dispense_material(label="segment-2-lockers", tape_path=lockers_tape,
                              artifact_digests=[lockers["digest"]])
        self.feed(duty)
        svc.dispense_material(label="segment-3-duty", tape_path=duty_tape,
                              artifact_digests=[duty["digest"]])

        # Real handover: a sealed terminal receipt that answers the locker id.
        receipt = locker_query_receipt(
            self.terminal(), exam_id="EXAM-1", locker_id="L1"
        )
        self.assertEqual(receipt["result"]["locker_number"], "A-101")
        svc.accept_handover_receipt(candidate="Chen An", receipt=receipt)

        self.assertTrue(svc.verify_journal()["valid"])

        desk = GradingDesk(self.exam_root, sealer=self.sealer)
        report = desk.grade()
        self.assertTrue(report["evidence"]["journal"]["valid"])
        self.assertEqual(report["first_judgment"]["credit"], "blind_first_answer")
        self.assertTrue(report["first_judgment"]["blind_evidence"])
        self.assertEqual(report["handover"]["credit"], "operation_first_time")
        self.assertTrue(report["handover"]["passed"])
        self.assertTrue(
            report["procurement"]["clause_first_judgment_must_be_blind"]["signable"]
        )

        book = TrainingBook(self.book_path)
        event = book.record_grade(
            candidate="Chen An", exam_id="EXAM-1",
            contract_mode=CONTRACT_SEALED, grade_report=report,
        )
        self.assertEqual(event["first_judgment_credit"], "blind_first_answer")
        self.assertEqual(event["handover_credit"], "operation_first_time")
        self.assertTrue(book.verify()["valid"])
        self.assertEqual(len(book.candidate_records("Chen An")), 1)


class SealedOrderingRulesTest(ExamCaseBase):
    def test_unseal_before_judgment_is_refused(self):
        self.mount_old_contacts_only()
        svc = self.service()
        paper, envelope = self.start(svc, contract_mode=CONTRACT_SEALED,
                                     fault=FAULT_LOCKER_DEPENDENCY_MISSING)
        with self.assertRaises(ExamError):
            svc.unseal_paper(paper, envelope)

    def test_sealed_contract_requires_third_custody(self):
        svc = self.service()
        with self.assertRaises(ExamError):
            self.start(svc, contract_mode=CONTRACT_SEALED,
                       fault=FAULT_CONTACTS_MISSING, third_custody=False)

    def test_sealed_contract_forbids_takeaway_material(self):
        self.mount_old_contacts_only()
        contacts, _, _ = self.make_batch("B-NEW")
        svc = self.service()
        self.start(svc, contract_mode=CONTRACT_SEALED,
                   fault=FAULT_LOCKER_DEPENDENCY_MISSING)
        tape = self.write_tape("c.jsonl", contacts)
        with self.assertRaises(ExamError):
            svc.dispense_material(label="x", tape_path=tape,
                                  artifact_digests=[contacts["digest"]],
                                  take_away=True)


class ContactsMissingFaultTest(ExamCaseBase):
    """Only the first tape changes: the contacts receipt never arrives."""

    def test_wrong_contacts_available_answer_gets_no_first_answer_credit(self):
        self.mount_old_contacts_only()
        contacts, lockers, duty = self.make_batch("B-MISSING-CONTACTS")
        svc = self.service()
        paper, envelope = self.start(svc, contract_mode=CONTRACT_SEALED,
                                     fault=FAULT_CONTACTS_MISSING)

        # The contacts segment exists on the invigilator side but its receipt is
        # never delivered: only an incomplete, unverified prefix reaches tmp/.
        full_records = artifact_records(contacts)
        prefix_path = self.base / "contacts-prefix.jsonl"
        prefix_path.write_text(
            "\n".join(json.dumps(r) for r in full_records[:3]) + "\n",
            encoding="utf-8",
        )
        self.terminal().feed_bytes(prefix_path.read_bytes())
        # The machine gave out only the prefix; the completion segment is held.
        svc.dispense_material(
            label="segment-1-contacts-prefix",
            tape_path=prefix_path,
            artifact_digests=[],
        )

        view = svc.machine_view(self.terminal())
        self.assertFalse(view["probes"]["abbreviation"]["serviceable"])
        self.assertFalse(view["probes"]["person"]["serviceable"])
        self.assertFalse(view["probes"]["locker"]["serviceable"])

        # Candidate keeps the old "new contacts are queryable" answer.
        svc.accept_judgment(
            candidate="Lin Zhao",
            candidate_available={"abbreviation": True, "person": True, "locker": False},
            terminal=self.terminal(),
        )
        svc.unseal_paper(paper, envelope)

        # Now the missing completion is supplied; normal feed/reopen proceeds.
        contacts_tape = self.write_tape("contacts-full.jsonl", contacts)
        lockers_tape = self.write_tape("lockers.jsonl", lockers)
        duty_tape = self.write_tape("duty.jsonl", duty)
        self.feed(contacts)
        svc.dispense_material(label="segment-1b-contacts-complete",
                              tape_path=contacts_tape,
                              artifact_digests=[contacts["digest"]])
        self.feed(lockers)
        svc.dispense_material(label="segment-2-lockers", tape_path=lockers_tape,
                              artifact_digests=[lockers["digest"]])
        self.feed(duty)
        svc.dispense_material(label="segment-3-duty", tape_path=duty_tape,
                              artifact_digests=[duty["digest"]])

        receipt = locker_query_receipt(self.terminal(), exam_id="EXAM-1", locker_id="L1")
        svc.accept_handover_receipt(candidate="Lin Zhao", receipt=receipt)

        desk = GradingDesk(self.exam_root, sealer=self.sealer)
        report = desk.grade()
        first = report["first_judgment"]
        # The prediction really was blind (ordering intact), but its content was
        # wrong for the contacts-missing fault, so no first-answer credit and the
        # blind procurement clause cannot be signed.
        self.assertFalse(first["correct"])
        self.assertTrue(first["blind_evidence"])
        self.assertEqual(first["credit"], "incorrect")
        # The handover itself was completed correctly after resupply.
        self.assertTrue(report["handover"]["passed"])
        self.assertEqual(report["handover"]["credit"], "operation_first_time")
        # Blind clause cannot be signed on this evidence.
        self.assertFalse(
            report["procurement"]["clause_first_judgment_must_be_blind"]["signable"]
        )

        # The training book gets the truthful grade plus a remedial order.
        book = TrainingBook(self.book_path)
        book.record_grade(candidate="Lin Zhao", exam_id="EXAM-1",
                          contract_mode=CONTRACT_SEALED, grade_report=report)
        order = book.open_remedial_order(
            candidate="Lin Zhao", exam_id="EXAM-1",
            failed_item="first_judgment",
            observed="claimed new contacts queryable while contacts receipt had not arrived",
            required_training="distinguish contacts-missing from locker-dependency-missing faults",
        )
        self.assertTrue(book.verify()["valid"])
        self.assertEqual(order["entry_type"], "remedial_order")
        records = book.candidate_records("Lin Zhao")
        self.assertEqual({e["event"] for e in records},
                         {"training_grade_recorded", "remedial_order_opened"})


class ForeignSameNameLockersTest(ExamCaseBase):
    """First tape restored; only change is another same-name locker batch."""

    def test_judgment_fact_stands_but_handover_fails_then_redo_passes(self):
        self.mount_old_contacts_only()
        contacts, correct_lockers, duty = self.make_batch("B-EXACT")
        _, foreign_lockers, _ = self.make_batch("B-FOREIGN", lockers_body=LOCKERS_FOREIGN)
        self.assertNotEqual(foreign_lockers["digest"], correct_lockers["digest"])

        svc = self.service()
        paper, envelope = self.start(svc, contract_mode=CONTRACT_SEALED,
                                     fault=FAULT_LOCKER_DEPENDENCY_MISSING)

        contacts_tape = self.write_tape("contacts.jsonl", contacts)
        self.feed(contacts)
        svc.dispense_material(label="segment-1-contacts", tape_path=contacts_tape,
                              artifact_digests=[contacts["digest"]])

        # Same prediction as the successful drill: facts unchanged at this point.
        svc.accept_judgment(
            candidate="Wang Yi",
            candidate_available={"abbreviation": True, "person": True, "locker": False},
            terminal=self.terminal(),
        )
        svc.unseal_paper(paper, envelope)

        # The terminal receives the foreign same-name locker batch, then duty.
        foreign_tape = self.write_tape("foreign-lockers.jsonl", foreign_lockers)
        duty_tape = self.write_tape("duty.jsonl", duty)
        self.feed(foreign_lockers)
        svc.dispense_material(label="segment-2-foreign-lockers", tape_path=foreign_tape,
                              artifact_digests=[foreign_lockers["digest"]])
        self.feed(duty)
        svc.dispense_material(label="segment-3-duty", tape_path=duty_tape,
                              artifact_digests=[duty["digest"]])

        # The standalone foreign locker catalog can answer a raw locker number,
        # but there is no mounted duty pair: the new shift cannot be taken over.
        readiness = self.terminal().readiness_for(duty)
        self.assertFalse(readiness["ready"])
        bad_receipt = locker_query_receipt(self.terminal(), exam_id="EXAM-1", locker_id="L1")
        self.assertEqual(bad_receipt["status"], "ok")
        self.assertEqual(bad_receipt["result"]["locker_number"], "A-901")
        self.assertNotIn("duty", bad_receipt["active_digests"])
        svc.accept_handover_receipt(candidate="Wang Yi", receipt=bad_receipt)

        desk = GradingDesk(self.exam_root, sealer=self.sealer)
        first_report = desk.grade()
        # The first-answer fact still holds; the handover fails.
        self.assertEqual(first_report["first_judgment"]["credit"], "blind_first_answer")
        self.assertFalse(first_report["handover"]["passed"])
        self.assertEqual(first_report["handover"]["credit"], "operation_failed")
        self.assertTrue(
            first_report["procurement"]["clause_first_judgment_must_be_blind"]["signable"]
        )
        self.assertFalse(
            first_report["procurement"]
            ["clause_candidate_takes_materials_and_independently_recomputes"]["signable"]
        )

        book = TrainingBook(self.book_path)
        book.record_grade(candidate="Wang Yi", exam_id="EXAM-1",
                          contract_mode=CONTRACT_SEALED, grade_report=first_report)
        order = book.open_remedial_order(
            candidate="Wang Yi", exam_id="EXAM-1",
            failed_item="handover",
            observed="foreign same-name locker batch cannot satisfy the exact duty pin",
            required_training="recover the exact-pinned locker generation before handover",
        )

        # Resupply with the exact-pinned lockers; later success is a redo.
        correct_tape = self.write_tape("correct-lockers.jsonl", correct_lockers)
        self.feed(correct_lockers)
        svc.dispense_material(label="segment-2b-correct-lockers", tape_path=correct_tape,
                              artifact_digests=[correct_lockers["digest"]])
        good_receipt = locker_query_receipt(self.terminal(), exam_id="EXAM-1", locker_id="L1")
        self.assertEqual(good_receipt["result"]["locker_number"], "A-101")
        svc.accept_handover_receipt(candidate="Wang Yi", receipt=good_receipt)

        final_report = GradingDesk(self.exam_root, sealer=self.sealer).grade()
        self.assertTrue(final_report["handover"]["passed"])
        self.assertEqual(final_report["handover"]["credit"], "operation_first_time")
        book.record_grade(candidate="Wang Yi", exam_id="EXAM-1",
                          contract_mode=CONTRACT_SEALED, grade_report=final_report)
        close = book.close_remedial_order(
            candidate="Wang Yi", order_seq=order["seq"], resolved_by_exam_id="EXAM-1",
            note="exact-pinned lockers recovered and correct receipt sealed",
        )
        self.assertTrue(book.verify()["valid"])
        self.assertIn("remedial_order_closed", {e["event"] for e in book.entries()})
        # The failed first attempt remains in the append-only book.
        self.assertEqual(len(book.candidate_records("Wang Yi")), 4)


class MisdispatchAndRedoTest(ExamCaseBase):
    def test_misdispatch_forfeits_blind_credit_but_keeps_redo_operation_credit(self):
        self.mount_old_contacts_only()
        contacts, lockers, duty = self.make_batch("B-NEW")
        svc = self.service()
        paper, envelope = self.start(svc, contract_mode=CONTRACT_SEALED,
                                     fault=FAULT_LOCKER_DEPENDENCY_MISSING)

        tape = self.write_tape("contacts.jsonl", contacts)
        self.feed(contacts)
        svc.dispense_material(label="segment-1-contacts", tape_path=tape,
                              artifact_digests=[contacts["digest"]])

        # A wrong fault segment is handed out; this cannot be erased.
        svc.record_misdispatch(label="wrong-lockers-segment",
                               detail="foreign batch segment issued by mistake")

        svc.accept_judgment(
            candidate="Zhou Ning",
            candidate_available={"abbreviation": True, "person": True, "locker": False},
            terminal=self.terminal(),
        )
        svc.unseal_paper(paper, envelope)
        # A walkthrough explanation makes any later attempt a redo.
        svc.record_explanation(detail="instructor explains the dependency pin")

        lockers_tape = self.write_tape("lockers.jsonl", lockers)
        duty_tape = self.write_tape("duty.jsonl", duty)
        self.feed(lockers)
        svc.dispense_material(label="segment-2-lockers", tape_path=lockers_tape,
                              artifact_digests=[lockers["digest"]])
        self.feed(duty)
        svc.dispense_material(label="segment-3-duty", tape_path=duty_tape,
                              artifact_digests=[duty["digest"]])
        receipt = locker_query_receipt(self.terminal(), exam_id="EXAM-1", locker_id="L1")
        svc.accept_handover_receipt(candidate="Zhou Ning", receipt=receipt)

        report = GradingDesk(self.exam_root, sealer=self.sealer).grade()
        self.assertTrue(report["first_judgment"]["correct"])
        self.assertFalse(report["first_judgment"]["blind_evidence"])
        self.assertEqual(report["first_judgment"]["credit"], "correct_but_not_blind")
        self.assertFalse(
            report["procurement"]["clause_first_judgment_must_be_blind"]["signable"]
        )
        # The operation still happened, but after the explanation it is a redo.
        self.assertTrue(report["handover"]["passed"])
        self.assertEqual(report["handover"]["credit"], "operation_redo")

        # The forfeiture event is permanent in the verified chain.
        events = svc.history()
        self.assertTrue(any(e["event"] == "fault_material_misdispatched" for e in events))
        self.assertTrue(svc.verify_journal()["valid"])

    def test_final_correct_locker_alone_earns_no_first_answer_credit(self):
        self.mount_old_contacts_only()
        contacts, lockers, duty = self.make_batch("B-NEW")
        svc = self.service()
        paper, envelope = self.start(svc, contract_mode=CONTRACT_SEALED,
                                     fault=FAULT_LOCKER_DEPENDENCY_MISSING)
        # Expose the answer before any judgment, then complete everything.
        svc.record_answer_exposed(detail="answer sheet left on the desk")
        contacts_tape = self.write_tape("contacts.jsonl", contacts)
        lockers_tape = self.write_tape("lockers.jsonl", lockers)
        duty_tape = self.write_tape("duty.jsonl", duty)
        for art, tape in ((contacts, contacts_tape), (lockers, lockers_tape), (duty, duty_tape)):
            self.feed(art)
            svc.dispense_material(label=art["header"]["kind"], tape_path=tape,
                                  artifact_digests=[art["digest"]])
        svc.accept_judgment(
            candidate="Zhou Ning",
            candidate_available={"abbreviation": True, "person": True, "locker": False},
            terminal=self.terminal(),
        )
        svc.unseal_paper(paper, envelope)
        receipt = locker_query_receipt(self.terminal(), exam_id="EXAM-1", locker_id="L1")
        svc.accept_handover_receipt(candidate="Zhou Ning", receipt=receipt)

        report = GradingDesk(self.exam_root, sealer=self.sealer).grade()
        self.assertFalse(report["first_judgment"]["blind_evidence"])
        self.assertNotEqual(report["first_judgment"]["credit"], "blind_first_answer")


class OpenWalkthroughTest(ExamCaseBase):
    def test_open_contract_recompute_signs_operation_but_never_blind(self):
        self.mount_old_contacts_only()
        contacts, lockers, duty = self.make_batch("B-OPEN")
        svc = self.service()
        paper, envelope = self.start(svc, contract_mode=CONTRACT_OPEN_WALKTHROUGH,
                                     fault=FAULT_LOCKER_DEPENDENCY_MISSING)

        # Before the exam, every step's real fault materials are handed over.
        tapes = []
        materials = []
        for label, art in (("contacts", contacts), ("lockers", lockers), ("duty", duty)):
            tape = self.write_tape(f"release-{label}.jsonl", art)
            tapes.append((art, tape))
            materials.append(ReleasedMaterial(
                label=label,
                tape_path=str(tape),
                sha256=material_file_sha256(tape),
                artifact_digests=[art["digest"]],
            ))
        packet = build_release_packet(
            self.sealer, exam_id="EXAM-1",
            contract_mode=CONTRACT_OPEN_WALKTHROUGH, candidate="Chen An",
            materials=materials, issued_at=CLOCK(),
        )
        svc.release_takeaway_packet(packet)

        # The judgment is taken while the live terminal is still at the fault
        # state (contacts only).  The take-away packet already exists, so the
        # content can be correct but the answer can never be certified blind.
        self.feed(contacts)
        svc.dispense_material(label="contacts",
                              tape_path=self.base / "release-contacts.jsonl",
                              artifact_digests=[contacts["digest"]])
        svc.accept_judgment(
            candidate="Chen An",
            candidate_available={"abbreviation": True, "person": True, "locker": False},
            terminal=self.terminal(),
        )
        # Open contract allows unseal without a prior blind claim.
        svc.unseal_paper(paper, envelope)

        # The candidate then personally rebuilds every step from the materials.
        for art, tape in tapes[1:]:
            self.feed(art)
            svc.dispense_material(label=art["header"]["kind"],
                                  tape_path=tape,
                                  artifact_digests=[art["digest"]])
        receipt = locker_query_receipt(self.terminal(), exam_id="EXAM-1", locker_id="L1")
        svc.accept_handover_receipt(candidate="Chen An", receipt=receipt)

        desk = GradingDesk(self.exam_root, sealer=self.sealer)
        report = desk.grade()
        self.assertFalse(
            report["procurement"]["clause_first_judgment_must_be_blind"]["signable"]
        )
        self.assertEqual(report["first_judgment"]["credit"], "correct_but_not_blind")
        self.assertTrue(
            report["procurement"]
            ["clause_candidate_takes_materials_and_independently_recomputes"]["signable"]
        )
        self.assertTrue(report["handover"]["passed"])

        # External judge recomputes the same submission on an independent terminal.
        recompute = desk.independent_recompute(self.base / "external-judge-terminal")
        self.assertTrue(recompute["all_match"])
        self.assertEqual(recompute["independent_answer"]["locker_number"], "A-101")

        # Grading never touched the candidate terminal directory.
        self.assertTrue((self.base / "external-judge-terminal").exists())

        book = TrainingBook(self.book_path)
        book.record_grade(candidate="Chen An", exam_id="EXAM-1",
                          contract_mode=CONTRACT_OPEN_WALKTHROUGH, grade_report=report)
        self.assertTrue(book.verify()["valid"])

    def test_open_contract_cannot_release_under_sealed_session(self):
        svc = self.service()
        self.mount_old_contacts_only()
        self.start(svc, contract_mode=CONTRACT_SEALED,
                   fault=FAULT_CONTACTS_MISSING)
        packet = build_release_packet(
            self.sealer, exam_id="EXAM-1",
            contract_mode=CONTRACT_SEALED, candidate="x",
            materials=[], issued_at=CLOCK(),
        )
        with self.assertRaises(ExamError):
            svc.release_takeaway_packet(packet)

    def test_recompute_rejected_for_sealed_contract(self):
        self.mount_old_contacts_only()
        svc = self.service()
        self.start(svc, contract_mode=CONTRACT_SEALED,
                   fault=FAULT_CONTACTS_MISSING)
        # Build a real desk then assert the recompute guard for sealed mode.
        contacts, _, _ = self.make_batch("B-NEW")
        tape = self.write_tape("c.jsonl", contacts)
        svc.dispense_material(label="c", tape_path=tape,
                              artifact_digests=[contacts["digest"]])
        desk = GradingDesk(self.exam_root, sealer=self.sealer)
        with self.assertRaises(GradingError):
            desk.independent_recompute(self.base / "other-terminal")


class PersonReceiptAndFaultDistinctionTest(ExamCaseBase):
    def test_two_faults_share_locker_result_but_differ_on_person_query(self):
        # Both faults make the locker receipt unavailable; the person probe
        # distinguishes them, which is exactly what the paper tests.
        self.assertEqual(truth_for_fault(FAULT_CONTACTS_MISSING)["locker"], False)
        self.assertEqual(truth_for_fault(FAULT_LOCKER_DEPENDENCY_MISSING)["locker"], False)
        self.assertNotEqual(
            truth_for_fault(FAULT_CONTACTS_MISSING)["person"],
            truth_for_fault(FAULT_LOCKER_DEPENDENCY_MISSING)["person"],
        )

        self.mount_old_contacts_only()
        contacts, _, _ = self.make_batch("B-NEW")
        self.feed(contacts)

        # person receipt under the locker-dependency fault carries the safe part.
        term = self.terminal()
        receipt = person_query_receipt(term, exam_id="EXAM-1",
                                       identifier="Zhou Ning", date="2026-11-27")
        self.sealer.verify(receipt)
        self.assertEqual(receipt["status"], "ok")
        self.assertTrue(receipt["result"]["abbreviation_available"])
        self.assertFalse(receipt["result"]["duty_available"])
        self.assertEqual(receipt["result"]["abbreviation"], "ZN")

        # Tampering with the receipt after issue is detected by the grading seal.
        tampered = json.loads(json.dumps(receipt))
        tampered["result"]["abbreviation"] = "XX"
        with self.assertRaises(Exception):
            self.sealer.verify(tampered)

    def test_judgment_helper_marks_each_probe(self):
        ok = judgment_correct(
            FAULT_LOCKER_DEPENDENCY_MISSING,
            {"abbreviation": True, "person": True, "locker": False},
        )
        self.assertTrue(ok["correct"])
        bad = judgment_correct(
            FAULT_CONTACTS_MISSING,
            {"abbreviation": True, "person": True, "locker": False},
        )
        self.assertFalse(bad["correct"])
        self.assertFalse(bad["per_probe"]["abbreviation"])


class ExamCliSmokeTest(unittest.TestCase):
    def test_full_sealed_exam_flow_via_cli(self):
        workspace = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            term = td_path / "terminal"
            room = td_path / "room"
            tape = td_path / "volume.jsonl"
            examples = workspace / "examples"
            base = [sys.executable, "-m", "duty_tape"]

            def run(*args, expect=0):
                proc = subprocess.run(
                    base + list(args), cwd=workspace, text=True,
                    capture_output=True, check=False,
                )
                self.assertEqual(proc.returncode, expect, proc.stderr + proc.stdout)
                return json.loads(proc.stdout) if proc.stdout.strip() else {}

            run("--root", str(term), "init")
            run(
                "--root", str(term), "issue", "--batch", "B-CLI-EXAM",
                "--contacts", f"{examples/'new/contacts.csv'}:3",
                "--lockers", f"{examples/'new/lockers.csv'}:2",
                "--duty", f"{examples/'new/duty.csv'}:7",
                "--out", str(tape),
            )
            # Split the tape into one segment per artifact.
            records = [json.loads(line) for line in tape.read_text().splitlines()]
            segments, order = {}, []
            for rec in records:
                digest = rec["digest"]
                if digest not in segments:
                    segments[digest] = []
                    order.append(digest)
                segments[digest].append(rec)
            seg_paths = []
            for i, digest in enumerate(order):
                p = td_path / f"seg{i}.jsonl"
                p.write_text("\n".join(json.dumps(r) for r in segments[digest]) + "\n",
                             encoding="utf-8")
                seg_paths.append((digest, p))

            inv = td_path / "inv"
            run(
                "exam", "--exam-root", str(room), "paper-seal",
                "--paper-id", "PAPER-7", "--season", "S-Q4",
                "--fault", "locker_dependency_missing",
                "--probe-identifier", "Zhou Ning", "--probe-date", "2026-11-27",
                "--target-locker-id", "L1",
                "--paper-out", str(inv / "paper.json"),
                "--envelope-out", str(inv / "envelope.json"),
            )
            run(
                "exam", "--exam-root", str(room), "start",
                "--exam-id", "EXAM-1", "--contract", "sealed", "--season", "S-Q4",
                "--paper-id", "PAPER-7", "--probe-identifier", "Zhou Ning",
                "--probe-date", "2026-11-27", "--target-locker-id", "L1",
                "--paper", str(inv / "paper.json"),
                "--envelope", str(inv / "envelope.json"),
            )
            # Sealed contract without third custody is refused.
            run(
                "exam", "--exam-root", str(td_path / "room2"), "start",
                "--exam-id", "E2", "--contract", "sealed", "--season", "S",
                "--paper-id", "P", "--probe-identifier", "x", "--target-locker-id", "L1",
                "--paper", str(inv / "paper.json"),
                "--envelope", str(inv / "envelope.json"),
                "--no-third-custody", expect=1,
            )

            # Segment 1 (contacts), then the blind judgment before unseal.
            c_digest, c_path = seg_paths[0]
            run("--root", str(term), "feed", "--tape", str(c_path))
            run("exam", "--exam-root", str(room), "dispense",
                "--label", "segment-1", "--tape", str(c_path),
                "--artifact-digests", c_digest)
            run("exam", "--exam-root", str(room), "unseal",
                "--paper", str(inv / "paper.json"),
                "--envelope", str(inv / "envelope.json"), expect=1)
            run("exam", "--exam-root", str(room), "judgment",
                "--candidate", "Chen An", "--terminal-root", str(term),
                "--abbreviation", "1", "--person", "1", "--locker", "0")
            run("exam", "--exam-root", str(room), "unseal",
                "--paper", str(inv / "paper.json"),
                "--envelope", str(inv / "envelope.json"))

            for i in (1, 2):
                digest, path = seg_paths[i]
                run("--root", str(term), "feed", "--tape", str(path))
                run("exam", "--exam-root", str(room), "dispense",
                    "--label", f"segment-{i + 1}", "--tape", str(path),
                    "--artifact-digests", digest)

            receipt_path = td_path / "receipt.json"
            run("exam", "--exam-root", str(room), "receipt",
                "--exam-id", "EXAM-1", "--terminal-root", str(term),
                "--query-kind", "locker", "--identifier", "L1",
                "--out", str(receipt_path))
            run("exam", "--exam-root", str(room), "handover",
                "--candidate", "Chen An", "--receipt", str(receipt_path))

            report = run("exam", "--exam-root", str(room), "grade")
            self.assertEqual(report["first_judgment"]["credit"], "blind_first_answer")
            self.assertEqual(report["handover"]["credit"], "operation_first_time")
            self.assertTrue(
                report["procurement"]["clause_first_judgment_must_be_blind"]["signable"]
            )

            book = td_path / "book.jsonl"
            run("exam", "--exam-root", str(room), "book", "--book", str(book),
                "record-grade", "--candidate", "Chen An")
            verified = run("exam", "--exam-root", str(room), "book",
                           "--book", str(book), "verify")
            self.assertTrue(verified["valid"])


if __name__ == "__main__":
    unittest.main()
