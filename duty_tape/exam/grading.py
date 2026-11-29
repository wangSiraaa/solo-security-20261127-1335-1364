"""Independent grading desk.

The desk never touches the candidate's live terminal.  It works only from:

* the tamper-evident examination journal (hash chain verified);
* the invigilator-held paper and its sealed envelope (seal verified);
* sealed terminal receipts and take-away release packets (seals verified);
* the dispensed tape files archived under the exam directory (located by the
  hashes recorded in the journal), used to rebuild sealed artifacts and, under
  the open-walkthrough contract, to recompute the scenario on a fresh terminal.

Because the journal stores the machine-side snapshot taken at the instant each
prediction was accepted, the desk can decide whether a first answer was truly
blind and whether it matched what the machine could really serve at that time.
A later correct answer after an explanation/unseal is graded as a redo and can
never earn first-answer credit.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from ..canonical import canonical_bytes, sha256_bytes
from ..protocol import Dependency, read_jsonl_records, verify_artifact
from ..query import QueryEndpoint, QueryError, TableUnavailable
from ..receiver import RecoveryTerminal
from ..sealer import TestSealer
from .eventlog import ChainedEventLog
from .paper import (
    CONTRACT_OPEN_WALKTHROUGH,
    CONTRACT_SEALED,
    judgment_correct,
    open_envelope,
)

GRADE_SCHEMA = "duty-tape.exam.grade-report/v1"

FORFEIT_EVENTS = (
    "fault_material_misdispatched",
    "answer_exposed_before_judgment",
    "materials_released_to_candidate",
)


class GradingError(RuntimeError):
    pass


class GradingDesk:
    def __init__(self, exam_root: str | Path, *, sealer: TestSealer | None = None) -> None:
        self.root = Path(exam_root)
        self.sealer = sealer or TestSealer()
        self.journal = ChainedEventLog(self.root / "exam-journal.jsonl")
        self.session = json.loads((self.root / "session.json").read_text(encoding="utf-8"))
        inv = self.root / "invigilator"
        self.paper = json.loads((inv / "paper.held.json").read_text(encoding="utf-8"))
        self.envelope = json.loads((inv / "envelope.sealed.json").read_text(encoding="utf-8"))

    # ------------------------------------------------------------- evidence

    def verify_evidence(self) -> Dict[str, Any]:
        chain = self.journal.verify()
        envelope = open_envelope(self.sealer, self.paper, self.envelope)
        events = self.journal.history()
        verified_receipts = 0
        for event in events:
            if event.get("event") == "handover_receipt_accepted":
                self.sealer.verify(event["receipt"])
                verified_receipts += 1
        return {
            "journal": chain,
            "envelope": envelope,
            "handover_receipts_verified": verified_receipts,
        }

    def _forfeited(self, events: List[Dict[str, Any]]) -> Dict[str, Any]:
        for event in events:
            if event.get("event") in FORFEIT_EVENTS and event.get("blind_credit_forfeited"):
                return {"forfeited": True, "event": event["event"], "seq": event["seq"]}
        return {"forfeited": False, "event": None, "seq": None}

    # ------------------------------------------------------------- first answer

    def grade_first_judgment(self) -> Dict[str, Any]:
        events = self.journal.history()
        judgments = [e for e in events if e.get("event") == "judgment_accepted"]
        unseals = [e for e in events if e.get("event") == "paper_unsealed"]
        if not judgments:
            return {
                "item": "first_judgment",
                "present": False,
                "blind_evidence": False,
                "correct": False,
                "credit": "none",
                "reasons": ["no judgment was accepted"],
            }

        first = judgments[0]
        later = judgments[1:]
        reasons: List[str] = []

        # 1. Ordering proof: the first judgment is an earlier chained event
        #    than the unseal, and was not taken after an explanation.
        blind_by_order = bool(unseals) and first["seq"] < unseals[0]["seq"]
        if not unseals:
            reasons.append("paper was never unsealed in the journal")
        elif not blind_by_order:
            reasons.append("first judgment was accepted after the paper was unsealed")
        if first.get("after_explanation"):
            blind_by_order = False
            reasons.append("first judgment followed a recorded explanation")
        if first.get("after_unseal"):
            blind_by_order = False
            reasons.append("journal flags the first judgment as post-unseal")

        # 2. No misdispatch / pre-answer exposure / take-away release before it.
        forfeit = self._forfeited([e for e in events if e["seq"] <= first["seq"]])
        blind = blind_by_order and not forfeit["forfeited"]
        if forfeit["forfeited"]:
            reasons.append(f"blind credit forfeited by {forfeit['event']} at seq {forfeit['seq']}")
        if self.session["contract_mode"] == CONTRACT_OPEN_WALKTHROUGH:
            blind = False
            reasons.append("open-walkthrough contract can never sign blind first answers")

        # 3. Correctness against the machine snapshot and the sealed paper.
        snapshot = first["machine_view"]
        snapshot_truth = {
            probe: snapshot["probes"][probe]["serviceable"] for probe in snapshot["probes"]
        }
        claimed = first["claimed_available"]
        matches_machine = all(bool(claimed.get(k)) == bool(v) for k, v in snapshot_truth.items())
        paper_check = judgment_correct(self.paper["fault"], claimed)
        if not matches_machine:
            reasons.append("judgment does not match what the terminal actually served then")
        if not paper_check["correct"]:
            reasons.append("judgment does not match the sealed paper's fault truth")

        correct = matches_machine and paper_check["correct"]
        if blind and correct:
            credit = "blind_first_answer"
        elif correct:
            credit = "correct_but_not_blind"
        else:
            credit = "incorrect"

        return {
            "item": "first_judgment",
            "present": True,
            "event_seq": first["seq"],
            "blind_evidence": blind,
            "ordering": {
                "first_judgment_seq": first["seq"],
                "unseal_seq": unseals[0]["seq"] if unseals else None,
            },
            "claimed_available": claimed,
            "machine_truth_at_judgment": snapshot_truth,
            "paper_truth": paper_check["truth"],
            "correct": correct,
            "credit": credit,
            "redo_count": len(later),
            "reasons": reasons,
        }

    # ------------------------------------------------------------- handover

    def grade_handover(self) -> Dict[str, Any]:
        events = self.journal.history()
        accepted = [e for e in events if e.get("event") == "handover_receipt_accepted"]
        if not accepted:
            return {
                "item": "handover",
                "present": False,
                "passed": False,
                "credit": "none",
                "reasons": ["no terminal receipt was handed over"],
            }

        explanation_seqs = [e["seq"] for e in events if e.get("event") == "explanation_recorded"]
        # A redo means the candidate had been taught or already held the real
        # materials (open walkthrough).  The ordinary sealed-contract unseal,
        # which happens after the blind prediction, is not teaching and does
        # not turn the subsequent handover into a redo.
        first_teaching = min(explanation_seqs, default=None)

        chosen = None
        redo = self.session["contract_mode"] == CONTRACT_OPEN_WALKTHROUGH
        reasons: List[str] = []
        for event in accepted:
            receipt = self.sealer.verify(event["receipt"])
            if self._receipt_answers_target(receipt):
                chosen = (event, receipt)
                if first_teaching is not None and event["seq"] > first_teaching:
                    redo = True
                break

        if chosen is None:
            # A receipt was handed over but none proves a mounted duty/locker
            # pair that answers the target: the shift handover itself failed.
            return {
                "item": "handover",
                "present": True,
                "passed": False,
                "credit": "operation_failed",
                "receipts": len(accepted),
                "reasons": [
                    "no sealed receipt proves a mounted duty/locker pair answering the target locker id"
                ],
            }

        event, receipt = chosen
        accounted = self._active_digests_accounted(receipt, events)
        if not accounted["ok"]:
            reasons.extend(accounted["reasons"])
        pin_ok = self._duty_pin_satisfied(receipt)
        if not pin_ok["ok"]:
            reasons.extend(pin_ok["reasons"])

        passed = not reasons
        if passed and redo:
            credit = "operation_redo"
        elif passed:
            credit = "operation_first_time"
        else:
            credit = "operation_failed"
        return {
            "item": "handover",
            "present": True,
            "passed": passed,
            "credit": credit,
            "after_explanation_or_unseal": redo,
            "receipt_event_seq": event["seq"],
            "locker_number": receipt["result"].get("locker_number"),
            "ledger_tip": receipt.get("ledger_tip"),
            "reasons": reasons,
        }

    def _receipt_answers_target(self, receipt: Dict[str, Any]) -> bool:
        if receipt.get("status") != "ok" or receipt.get("query_kind") != "locker":
            return False
        if receipt.get("query_input", {}).get("locker_id") != self.session["target_locker_id"]:
            return False
        if not bool(receipt.get("result", {}).get("locker_number")):
            return False
        # A standalone same-name locker catalog is not a successful handover:
        # the new shift cannot be taken over until a duty/locker pair is mounted.
        active = receipt.get("active_digests", {})
        return "duty" in active and "lockers" in active

    def _active_digests_accounted(
        self, receipt: Dict[str, Any], events: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        claimed = receipt.get("active_digests", {})
        dispensed = set()
        for event in events:
            if event.get("event") == "material_dispensed":
                dispensed.update(event.get("artifact_digests", []))
        # New (non-contacts) digests the receipt relies on must correspond to a
        # dispensed segment; the pre-exam baseline catalog is exempt.
        unknown = [d for kind, d in claimed.items() if kind != "contacts" and d not in dispensed]
        if unknown:
            return {
                "ok": False,
                "reasons": [f"receipt relies on undispensed digest {d}" for d in unknown],
            }
        return {"ok": True, "reasons": []}

    def _duty_pin_satisfied(self, receipt: Dict[str, Any]) -> Dict[str, Any]:
        """Rebuild sealed artifacts from dispensed tapes and check the pin offline."""
        active = receipt.get("active_digests", {})
        mounted_locker = active.get("lockers")
        mounted_duty = active.get("duty")
        if mounted_duty is None or mounted_locker is None:
            return {"ok": False, "reasons": ["receipt catalog has no mounted duty/locker pair"]}
        for artifact in self._load_receipted_artifacts():
            if artifact["digest"] != mounted_duty:
                continue
            verify_artifact(artifact, self.sealer)
            locker_pins = [
                Dependency.from_header(d)
                for d in artifact["header"].get("dependencies", [])
                if d.get("kind") == "lockers"
            ]
            if not locker_pins:
                return {"ok": False, "reasons": ["mounted duty table has no locker dependency pin"]}
            pin = locker_pins[0]
            if pin.digest != mounted_locker:
                return {
                    "ok": False,
                    "reasons": [
                        f"served locker {mounted_locker} is not the pinned {pin.artifact_id} "
                        f"({pin.digest}); a same-name foreign batch cannot satisfy the duty"
                    ],
                }
            return {"ok": True, "reasons": []}
        return {
            "ok": False,
            "reasons": [f"mounted duty {mounted_duty} is not among receipted artifacts"],
        }

    def _load_receipted_artifacts(self) -> List[Dict[str, Any]]:
        """Reconstruct sealed artifacts solely from archived dispensed tapes."""
        out: List[Dict[str, Any]] = []
        seen = set()
        for event in self.journal.history({"material_dispensed"}):
            tape_file = self._find_tape(event["tape_sha256"])
            if tape_file is None:
                continue
            state: Dict[str, Dict[str, Any]] = {}
            for record in read_jsonl_records(tape_file):
                digest = record["digest"]
                kind = record.get("record")
                if kind == "head":
                    state[digest] = {"head": record, "lines": {}}
                elif kind == "line":
                    state.setdefault(digest, {"head": None, "lines": {}})
                    state[digest]["lines"][record["index"]] = record["text"]
                elif kind == "receipt":
                    entry = state.get(digest)
                    if entry is None or entry.get("head") is None:
                        continue
                    header = entry["head"]["header"]
                    line_count = int(header["line_count"])
                    if any(i not in entry["lines"] for i in range(line_count)):
                        continue
                    body = "\n".join(entry["lines"][i] for i in range(line_count))
                    body += "\n" if line_count else ""
                    artifact = {
                        "schema": header.get("schema"),
                        "header": header,
                        "body": body,
                        "digest": digest,
                        "artifact_id": entry["head"].get("artifact_id"),
                        "receipt": record["receipt"],
                    }
                    verify_artifact(artifact, self.sealer)
                    if digest not in seen:
                        seen.add(digest)
                        out.append(artifact)
        return out

    def _find_tape(self, tape_sha256: str) -> Path | None:
        materials = self.root / "materials"
        search_roots = [materials] if materials.exists() else []
        search_roots.append(self.root)
        for base in search_roots:
            for candidate in base.rglob("*.jsonl"):
                if sha256_bytes(candidate.read_bytes()) == tape_sha256:
                    return candidate
        return None

    # ------------------------------------------------------------- recompute

    def independent_recompute(self, work_root: str | Path) -> Dict[str, Any]:
        """Rebuild the scenario on a fresh terminal from released materials."""
        if self.session["contract_mode"] != CONTRACT_OPEN_WALKTHROUGH:
            raise GradingError("independent recompute applies to the open-walkthrough contract")
        release_events = self.journal.history({"materials_released_to_candidate"})
        if not release_events:
            raise GradingError("no take-away release packet recorded")

        fresh = RecoveryTerminal(work_root, sealer=self.sealer)
        recomputed: List[Dict[str, Any]] = []
        for event in release_events:
            for material in event["materials"]:
                tape_file = self._find_tape(material["sha256"])
                if tape_file is None:
                    raise GradingError(f"released material missing: {material['label']}")
                feed = fresh.feed_file(tape_file)
                recomputed.append({"label": material["label"], "feed": feed})

        endpoint = QueryEndpoint(fresh.root, terminal=fresh)
        locker_id = self.session["target_locker_id"]
        try:
            answer = endpoint.locker_number(locker_id)
            recompute_answer = {"status": "ok", "locker_number": answer["locker_number"]}
        except (TableUnavailable, QueryError) as e:
            recompute_answer = {"status": "unavailable", "error": str(e)}

        matches = []
        for event in self.journal.history({"handover_receipt_accepted"}):
            receipt = self.sealer.verify(event["receipt"])
            if receipt.get("query_kind") != "locker":
                continue
            same = (
                receipt.get("status") == recompute_answer["status"]
                and receipt.get("result", {}).get("locker_number")
                == recompute_answer.get("locker_number")
            )
            matches.append({"receipt_seq": event["seq"], "matches_recompute": same})
        return {
            "schema": "duty-tape.exam.recompute/v1",
            "work_root": str(work_root),
            "independent_answer": recompute_answer,
            "receipt_comparison": matches,
            "all_match": all(m["matches_recompute"] for m in matches) if matches else False,
            "steps": recomputed,
        }

    # ------------------------------------------------------------- report

    def grade(self) -> Dict[str, Any]:
        evidence = self.verify_evidence()
        first = self.grade_first_judgment()
        handover = self.grade_handover()

        mode = self.session["contract_mode"]
        blind_signable = (
            mode == CONTRACT_SEALED
            and first["present"]
            and first["blind_evidence"]
            and first["correct"]
        )
        takeaway_signable = (
            mode == CONTRACT_OPEN_WALKTHROUGH
            and bool(self.journal.history({"materials_released_to_candidate"}))
            and handover["passed"]
        )
        procurement = {
            "clause_first_judgment_must_be_blind": {
                "signable": blind_signable,
                "basis": first["credit"],
            },
            "clause_candidate_takes_materials_and_independently_recomputes": {
                "signable": takeaway_signable,
                "basis": handover["credit"],
            },
        }
        return {
            "schema": GRADE_SCHEMA,
            "exam_id": self.session["exam_id"],
            "contract_mode": mode,
            "evidence": evidence,
            "first_judgment": first,
            "handover": handover,
            "procurement": procurement,
            "report_digest": sha256_bytes(canonical_bytes({
                "exam_id": self.session["exam_id"],
                "first": first["credit"],
                "handover": handover["credit"],
            })),
        }
