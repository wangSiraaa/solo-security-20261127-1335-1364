"""Training book: durable, append-only record of named results.

The book is a separate hash chain from both the recovery terminal ledger and
the examination journal.  Only facts the grading desk actually certified may be
entered:

* a named grade entry references the sealed grade-report digest;
* a remedial work order records exactly which graded item failed and what
  retraining is required, and stays in the chain when the candidate later passes.

Entries are never rewritten or deleted; later outcomes are appended.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from ..canonical import canonical_bytes, sha256_bytes
from .eventlog import ChainedEventLog

BOOK_SCHEMA = "duty-tape.exam.training-book/v1"


class TrainingBook:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.log = ChainedEventLog(self.path)

    def record_grade(
        self,
        *,
        candidate: str,
        exam_id: str,
        contract_mode: str,
        grade_report: Dict[str, Any],
    ) -> Dict[str, Any]:
        first = grade_report["first_judgment"]
        handover = grade_report["handover"]
        entry = {
            "schema": BOOK_SCHEMA,
            "entry_type": "grade",
            "candidate": candidate,
            "exam_id": exam_id,
            "contract_mode": contract_mode,
            "first_judgment_credit": first.get("credit"),
            "first_judgment_blind": first.get("blind_evidence", False),
            "handover_credit": handover.get("credit"),
            "handover_passed": handover.get("passed", False),
            "procurement": grade_report.get("procurement"),
            "grade_report_digest": grade_report["report_digest"],
        }
        entry["entry_digest"] = sha256_bytes(canonical_bytes(entry))
        return self.log.append("training_grade_recorded", **entry)

    def open_remedial_order(
        self,
        *,
        candidate: str,
        exam_id: str,
        failed_item: str,
        observed: str,
        required_training: str,
    ) -> Dict[str, Any]:
        if failed_item not in ("first_judgment", "handover"):
            raise ValueError("failed_item must be 'first_judgment' or 'handover'")
        order = {
            "schema": BOOK_SCHEMA,
            "entry_type": "remedial_order",
            "candidate": candidate,
            "exam_id": exam_id,
            "failed_item": failed_item,
            "observed": observed,
            "required_training": required_training,
            "status": "open",
        }
        order["order_digest"] = sha256_bytes(canonical_bytes(order))
        return self.log.append("remedial_order_opened", **order)

    def close_remedial_order(
        self,
        *,
        candidate: str,
        order_seq: int,
        resolved_by_exam_id: str,
        note: str = "",
    ) -> Dict[str, Any]:
        matching = [
            e for e in self.log.history({"remedial_order_opened"}) if e["seq"] == order_seq
        ]
        if not matching:
            raise KeyError(f"no remedial order at seq {order_seq}")
        return self.log.append(
            "remedial_order_closed",
            candidate=candidate,
            order_seq=order_seq,
            resolved_by_exam_id=resolved_by_exam_id,
            note=note,
        )

    def entries(self) -> List[Dict[str, Any]]:
        return self.log.history()

    def verify(self) -> Dict[str, Any]:
        return self.log.verify()

    def candidate_records(self, candidate: str) -> List[Dict[str, Any]]:
        return [e for e in self.entries() if e.get("candidate") == candidate]
