"""Command line surface for the operation examination and grading desk.

The grading commands only read the sealed exam room (journal, invigilator
envelope, archived tapes and sealed receipts); they never open the candidate's
live terminal directory.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List

from ..sealer import TestSealer
from .grading import GradingDesk
from .paper import (
    CONTRACT_OPEN_WALKTHROUGH,
    CONTRACT_SEALED,
    FAULT_CONTACTS_MISSING,
    FAULT_LOCKER_DEPENDENCY_MISSING,
    VALID_FAULTS,
    build_paper,
    seal_paper,
)
from .receipts import build_release_packet, material_file_sha256, ReleasedMaterial
from .service import ExamService
from .training import TrainingBook


def _sealer(args: argparse.Namespace) -> TestSealer:
    return TestSealer.from_key_file(getattr(args, "seal_key_file", None))


def _print_json(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True))


def _read_json(path: str) -> Dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _write_json(path: str, obj: Dict[str, Any]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                 encoding="utf-8")


def cmd_paper_seal(args: argparse.Namespace) -> int:
    sealer = _sealer(args)
    fault = args.fault
    if fault == "contacts_missing":
        fault = FAULT_CONTACTS_MISSING
    elif fault == "locker_dependency_missing":
        fault = FAULT_LOCKER_DEPENDENCY_MISSING
    if fault not in VALID_FAULTS:
        raise SystemExit(f"unknown fault {args.fault!r}")
    from .paper import truth_for_fault

    paper = build_paper(
        paper_id=args.paper_id,
        season=args.season,
        fault=fault,
        probe_identifier=args.probe_identifier,
        probe_date=args.probe_date,
        target_locker_id=args.target_locker_id,
        expected_available=truth_for_fault(fault),
        notes=args.notes or "",
    )
    envelope = seal_paper(sealer, paper, sealed_at=args.now)
    _write_json(args.paper_out, paper)
    _write_json(args.envelope_out, envelope)
    _print_json({"paper": args.paper_out, "envelope": args.envelope_out,
                 "paper_digest": paper["paper_digest"], "fault": fault})
    return 0


def cmd_exam_start(args: argparse.Namespace) -> int:
    sealer = _sealer(args)
    svc = ExamService(args.exam_root, sealer=sealer)
    svc.start_session(
        exam_id=args.exam_id,
        contract_mode=args.contract,
        season=args.season,
        paper_id=args.paper_id,
        probe_identifier=args.probe_identifier,
        probe_date=args.probe_date,
        target_locker_id=args.target_locker_id,
        third_custody=not args.no_third_custody,
    )
    svc.hold_sealed_paper(_read_json(args.paper), _read_json(args.envelope))
    _print_json({"started": args.exam_id, "contract": args.contract, "exam_root": args.exam_root})
    return 0


def cmd_exam_dispense(args: argparse.Namespace) -> int:
    svc = ExamService(args.exam_root, sealer=_sealer(args))
    digests = args.artifact_digests or []
    event = svc.dispense_material(
        label=args.label, tape_path=args.tape,
        artifact_digests=digests, take_away=args.take_away,
    )
    _print_json(event)
    return 0


def cmd_exam_judgment(args: argparse.Namespace) -> int:
    from ..receiver import RecoveryTerminal

    sealer = _sealer(args)
    svc = ExamService(args.exam_root, sealer=sealer)
    terminal = RecoveryTerminal(args.terminal_root, sealer=sealer)
    available = {
        "abbreviation": bool(args.abbreviation),
        "person": bool(args.person),
        "locker": bool(args.locker),
    }
    event = svc.accept_judgment(
        candidate=args.candidate, candidate_available=available, terminal=terminal
    )
    _print_json({"accepted_seq": event["seq"], "claimed_available": available,
                 "machine_view": event["machine_view"]["probes"]})
    return 0


def cmd_exam_unseal(args: argparse.Namespace) -> int:
    svc = ExamService(args.exam_root, sealer=_sealer(args))
    payload = svc.unseal_paper(_read_json(args.paper), _read_json(args.envelope))
    _print_json(payload)
    return 0


def cmd_exam_receipt(args: argparse.Namespace) -> int:
    from ..receiver import RecoveryTerminal
    from .receipts import locker_query_receipt, person_query_receipt

    sealer = _sealer(args)
    terminal = RecoveryTerminal(args.terminal_root, sealer=sealer)
    if args.query_kind == "locker":
        receipt = locker_query_receipt(terminal, exam_id=args.exam_id, locker_id=args.identifier)
    else:
        receipt = person_query_receipt(
            terminal, exam_id=args.exam_id, identifier=args.identifier, date=args.date
        )
    _write_json(args.out, receipt)
    _print_json({"receipt": args.out, "status": receipt["status"]})
    return 0


def cmd_exam_handover(args: argparse.Namespace) -> int:
    svc = ExamService(args.exam_root, sealer=_sealer(args))
    event = svc.accept_handover_receipt(
        candidate=args.candidate, receipt=_read_json(args.receipt)
    )
    _print_json({"accepted_seq": event["seq"]})
    return 0


def cmd_exam_release_packet(args: argparse.Namespace) -> int:
    sealer = _sealer(args)
    materials: List[ReleasedMaterial] = []
    for spec in args.material or []:
        label, tape, digest = spec.split("|", 2)
        materials.append(ReleasedMaterial(
            label=label, tape_path=tape, sha256=material_file_sha256(tape),
            artifact_digests=[digest],
        ))
    packet = build_release_packet(
        sealer, exam_id=args.exam_id, contract_mode=CONTRACT_OPEN_WALKTHROUGH,
        candidate=args.candidate, materials=materials, issued_at=args.now,
    )
    _write_json(args.out, packet)
    svc = ExamService(args.exam_root, sealer=sealer)
    payload = svc.release_takeaway_packet(packet)
    _print_json({"packet": args.out, "packet_digest": payload["packet_digest"]})
    return 0


def cmd_exam_grade(args: argparse.Namespace) -> int:
    desk = GradingDesk(args.exam_root, sealer=_sealer(args))
    report = desk.grade()
    if args.out:
        _write_json(args.out, report)
    _print_json(report)
    return 0


def cmd_exam_recompute(args: argparse.Namespace) -> int:
    desk = GradingDesk(args.exam_root, sealer=_sealer(args))
    _print_json(desk.independent_recompute(args.work_root))
    return 0


def cmd_exam_book(args: argparse.Namespace) -> int:
    book = TrainingBook(args.book)
    if args.book_action == "verify":
        _print_json(book.verify())
    elif args.book_action == "entries":
        _print_json(book.entries())
    elif args.book_action == "record-grade":
        desk = GradingDesk(args.exam_root, sealer=_sealer(args))
        report = desk.grade()
        event = book.record_grade(
            candidate=args.candidate, exam_id=report["exam_id"],
            contract_mode=report["contract_mode"], grade_report=report,
        )
        _print_json({"recorded_seq": event["seq"], "entry_digest": event["entry_digest"]})
    elif args.book_action == "remedial":
        event = book.open_remedial_order(
            candidate=args.candidate, exam_id=args.exam_id,
            failed_item=args.failed_item, observed=args.observed,
            required_training=args.required_training,
        )
        _print_json({"order_seq": event["seq"], "order_digest": event["order_digest"]})
    elif args.book_action == "close-remedial":
        event = book.close_remedial_order(
            candidate=args.candidate, order_seq=args.order_seq,
            resolved_by_exam_id=args.exam_id, note=args.note or "",
        )
        _print_json({"closed_seq": event["seq"]})
    return 0


def build_exam_parser(sub: argparse._SubParsersAction) -> None:
    exam = sub.add_parser("exam", help="operation examination and independent grading")
    exam.add_argument("--exam-root", required=True)
    exam.add_argument("--seal-key-file", default=None)
    esub = exam.add_subparsers(dest="exam_command", required=True)

    p = esub.add_parser("paper-seal", help="invigilator: build and seal a reusable paper")
    p.add_argument("--paper-id", required=True)
    p.add_argument("--season", required=True)
    p.add_argument("--fault", required=True,
                   choices=["contacts_missing", "locker_dependency_missing"])
    p.add_argument("--probe-identifier", required=True)
    p.add_argument("--probe-date")
    p.add_argument("--target-locker-id", required=True)
    p.add_argument("--paper-out", required=True)
    p.add_argument("--envelope-out", required=True)
    p.add_argument("--notes")
    p.add_argument("--now", default="2026-11-29T09:00:00+00:00")
    p.set_defaults(func=cmd_paper_seal)

    p = esub.add_parser("start", help="start an exam session under one contract")
    p.add_argument("--exam-id", required=True)
    p.add_argument("--contract", required=True, choices=[CONTRACT_SEALED, CONTRACT_OPEN_WALKTHROUGH])
    p.add_argument("--season", required=True)
    p.add_argument("--paper-id", required=True)
    p.add_argument("--probe-identifier", required=True)
    p.add_argument("--probe-date")
    p.add_argument("--target-locker-id", required=True)
    p.add_argument("--no-third-custody", action="store_true")
    p.add_argument("--paper", required=True)
    p.add_argument("--envelope", required=True)
    p.set_defaults(func=cmd_exam_start)

    p = esub.add_parser("dispense", help="record a tape segment given to the candidate")
    p.add_argument("--label", required=True)
    p.add_argument("--tape", required=True)
    p.add_argument("--artifact-digests", nargs="*")
    p.add_argument("--take-away", action="store_true")
    p.set_defaults(func=cmd_exam_dispense)

    p = esub.add_parser("judgment", help="accept a signed pre-unseal prediction")
    p.add_argument("--candidate", required=True)
    p.add_argument("--terminal-root", required=True)
    p.add_argument("--abbreviation", type=int, choices=[0, 1], required=True)
    p.add_argument("--person", type=int, choices=[0, 1], required=True)
    p.add_argument("--locker", type=int, choices=[0, 1], required=True)
    p.set_defaults(func=cmd_exam_judgment)

    p = esub.add_parser("unseal", help="open the invigilator envelope")
    p.add_argument("--paper", required=True)
    p.add_argument("--envelope", required=True)
    p.set_defaults(func=cmd_exam_unseal)

    p = esub.add_parser("receipt", help="issue a sealed terminal query receipt")
    p.add_argument("--exam-id", required=True)
    p.add_argument("--terminal-root", required=True)
    p.add_argument("--query-kind", required=True, choices=["locker", "person"])
    p.add_argument("--identifier", required=True)
    p.add_argument("--date")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_exam_receipt)

    p = esub.add_parser("handover", help="accept a sealed handover receipt")
    p.add_argument("--candidate", required=True)
    p.add_argument("--receipt", required=True)
    p.set_defaults(func=cmd_exam_handover)

    p = esub.add_parser("release-packet", help="open contract: release take-away materials")
    p.add_argument("--exam-id", required=True)
    p.add_argument("--candidate", required=True)
    p.add_argument("--material", action="append",
                   help="label|tape-path|artifact-digest (repeatable)")
    p.add_argument("--out", required=True)
    p.add_argument("--now", default="2026-11-29T09:00:00+00:00")
    p.set_defaults(func=cmd_exam_release_packet)

    p = esub.add_parser("grade", help="independent grading desk report")
    p.add_argument("--out")
    p.set_defaults(func=cmd_exam_grade)

    p = esub.add_parser("recompute", help="external judge: rebuild on a fresh terminal")
    p.add_argument("--work-root", required=True)
    p.set_defaults(func=cmd_exam_recompute)

    p = esub.add_parser("book", help="training book entries")
    p.add_argument("--book", required=True)
    p.add_argument("book_action",
                   choices=["verify", "entries", "record-grade", "remedial", "close-remedial"])
    p.add_argument("--candidate")
    p.add_argument("--exam-id")
    p.add_argument("--failed-item", choices=["first_judgment", "handover"])
    p.add_argument("--observed")
    p.add_argument("--required-training")
    p.add_argument("--order-seq", type=int)
    p.add_argument("--note")
    p.set_defaults(func=cmd_exam_book)
