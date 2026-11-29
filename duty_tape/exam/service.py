"""Operation-examination service around an unmodified recovery terminal.

The service never changes how ``feed``, ``status``, person queries or
reopen-after-resupply work; those keep using :class:`RecoveryTerminal`.  It adds
an independently gradable examination layer that records, in an append-only
hash-chained journal:

* which tape segments and clues the machine actually dispensed and when;
* the candidate's prediction of which queries are serviceable, accepted
  *before* the sealed paper is opened, together with a machine-side snapshot of
  what was really serviceable at that instant;
* the invigilator's unseal event (ordering proves the prediction was blind);
* the sealed terminal receipt handed over after the candidate works the
  terminal;
* any misdispatch or pre-judgment answer exposure — these cannot be deleted and
  permanently forfeit blind first-answer credit.

Two mutually exclusive contracts are supported and enforced:

``sealed``
    Requires a third independent invigilator desk holding the conditions.
    Nothing that can reconstruct the paper may leave the exam room, and blind
    first-answer credit is signable.

``open_walkthrough``
    The real fault materials are handed to the admitted candidate under a
    sealed release packet for take-away redo; blind first-answer credit can
    never be signed, only independently recomputed operation credit.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List

from ..canonical import sha256_bytes
from ..query import QueryError, QueryEndpoint, TableUnavailable
from ..receiver import RecoveryTerminal, utc_now
from ..sealer import ReceiptError, TestSealer
from .eventlog import ChainedEventLog
from .paper import (
    CONTRACT_OPEN_WALKTHROUGH,
    CONTRACT_SEALED,
    ENVELOPE_SCHEMA,
    PROBES,
    VALID_CONTRACTS,
    open_envelope,
)

SESSION_SCHEMA = "duty-tape.exam.session/v1"


class ExamError(RuntimeError):
    pass


class ExamService:
    def __init__(
        self,
        exam_root: str | Path,
        *,
        sealer: TestSealer | None = None,
        clock=None,
    ) -> None:
        self.root = Path(exam_root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "invigilator").mkdir(exist_ok=True)
        (self.root / "materials").mkdir(exist_ok=True)
        self.sealer = sealer or TestSealer()
        self.clock = clock or utc_now
        self.journal_path = self.root / "exam-journal.jsonl"
        self.journal = ChainedEventLog(self.journal_path)
        self.session_path = self.root / "session.json"

    # ------------------------------------------------------------- lifecycle

    def start_session(
        self,
        *,
        exam_id: str,
        contract_mode: str,
        season: str,
        paper_id: str,
        probe_identifier: str,
        probe_date: str | None,
        target_locker_id: str,
        third_custody: bool,
    ) -> Dict[str, Any]:
        if self.session_path.exists():
            raise ExamError(f"exam session already exists at {self.root}")
        if contract_mode not in VALID_CONTRACTS:
            raise ExamError(f"unknown contract mode: {contract_mode}")
        if contract_mode == CONTRACT_SEALED and not third_custody:
            # A customer unable to provide a third custody desk cannot run the
            # sealed contract; they must order a different arrangement.
            raise ExamError(
                "sealed contract requires an independent third invigilator desk "
                "holding the fault conditions; order the open-walkthrough contract instead"
            )
        session = {
            "schema": SESSION_SCHEMA,
            "exam_id": exam_id,
            "contract_mode": contract_mode,
            "season": season,
            "paper_id": paper_id,
            "probe_identifier": probe_identifier,
            "probe_date": probe_date,
            "target_locker_id": target_locker_id,
            "third_custody": third_custody,
            "started_at": self.clock(),
        }
        tmp = self.session_path.with_name("session.json.tmp")
        tmp.write_text(json.dumps(session, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                       encoding="utf-8")
        tmp.replace(self.session_path)
        self.journal.append("session_started", **session)
        return session

    @property
    def session(self) -> Dict[str, Any]:
        if not self.session_path.exists():
            raise ExamError("exam session has not been started")
        return json.loads(self.session_path.read_text(encoding="utf-8"))

    def hold_sealed_paper(self, paper: Dict[str, Any], envelope: Dict[str, Any]) -> None:
        """Place paper and envelope in invigilator custody (not candidate-facing)."""
        payload = self.sealer.verify(envelope)
        if payload.get("schema") != ENVELOPE_SCHEMA:
            raise ReceiptError("not a sealed exam envelope")
        if payload.get("paper_digest") != paper.get("paper_digest"):
            raise ReceiptError("envelope does not seal this paper")
        inv = self.root / "invigilator"
        (inv / "paper.held.json").write_text(
            json.dumps(paper, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        (inv / "envelope.sealed.json").write_text(
            json.dumps(envelope, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        self.journal.append(
            "sealed_paper_held",
            paper_id=paper["paper_id"],
            paper_digest=paper["paper_digest"],
            sealed_at=payload.get("sealed_at"),
        )

    # ------------------------------------------------------------- dispensing

    def dispense_material(
        self,
        *,
        label: str,
        tape_path: str | Path,
        artifact_digests: List[str],
        take_away: bool = False,
    ) -> Dict[str, Any]:
        """Record that the machine gave the candidate a tape segment."""
        session = self.session
        if take_away and session["contract_mode"] == CONTRACT_SEALED:
            # The reusable season paper must never be reconstructable outside.
            raise ExamError(
                "sealed contract forbids taking fault materials out of the exam room"
            )
        path = Path(tape_path)
        data = path.read_bytes()
        tape_hash = sha256_bytes(data)
        # Archive an immutable copy inside the exam room so the grading desk can
        # later locate every dispensed segment by the hash in the journal.  This
        # copy never leaves the room under the sealed contract.
        safe_label = re.sub(r"[^A-Za-z0-9_.-]+", "_", label)
        archived = self.root / "materials" / f"{safe_label}.{tape_hash.split(':', 1)[1][:16]}.jsonl"
        if not archived.exists():
            archived.write_bytes(data)
        event = self.journal.append(
            "material_dispensed",
            exam_id=session["exam_id"],
            label=label,
            tape_sha256=tape_hash,
            archived_as=str(archived.relative_to(self.root)),
            artifact_digests=list(artifact_digests),
            take_away=take_away,
        )
        return event

    def dispense_clue(self, *, label: str, content: str | bytes, take_away: bool = False) -> Dict[str, Any]:
        """Record a non-tape clue (status printout, verbal note, ...)."""
        session = self.session
        if take_away and session["contract_mode"] == CONTRACT_SEALED:
            raise ExamError(
                "sealed contract forbids taking exam clues out of the exam room"
            )
        if isinstance(content, str):
            content = content.encode("utf-8")
        return self.journal.append(
            "clue_dispensed",
            exam_id=session["exam_id"],
            label=label,
            content_sha256=sha256_bytes(content),
            take_away=take_away,
        )

    def record_misdispatch(self, *, label: str, detail: str) -> Dict[str, Any]:
        """A wrong fault segment was handed out.  It cannot be un-happened."""
        session = self.session
        return self.journal.append(
            "fault_material_misdispatched",
            exam_id=session["exam_id"],
            label=label,
            detail=detail,
            blind_credit_forfeited=True,
        )

    def record_answer_exposed(self, *, detail: str) -> Dict[str, Any]:
        """The answer was revealed before the candidate committed a judgment."""
        session = self.session
        return self.journal.append(
            "answer_exposed_before_judgment",
            exam_id=session["exam_id"],
            detail=detail,
            blind_credit_forfeited=True,
        )

    def record_explanation(self, *, detail: str) -> Dict[str, Any]:
        """An open walkthrough explanation; later attempts are redos, not first answers."""
        session = self.session
        return self.journal.append(
            "explanation_recorded",
            exam_id=session["exam_id"],
            detail=detail,
        )

    def release_takeaway_packet(self, packet: Dict[str, Any]) -> Dict[str, Any]:
        """Open-walkthrough contract: hand real fault materials to the candidate."""
        session = self.session
        if session["contract_mode"] != CONTRACT_OPEN_WALKTHROUGH:
            raise ExamError(
                "take-away release packets exist only under the open-walkthrough contract"
            )
        payload = self.sealer.verify(packet)
        if payload.get("exam_id") != session["exam_id"]:
            raise ExamError("release packet is for a different exam")
        self.journal.append(
            "materials_released_to_candidate",
            exam_id=session["exam_id"],
            packet_digest=payload.get("packet_digest"),
            materials=payload.get("materials"),
            blind_credit_forfeited=True,
        )
        return payload

    # ------------------------------------------------------------- machine view

    def machine_view(self, terminal: RecoveryTerminal) -> Dict[str, Any]:
        """Snapshot what the real terminal could serve at this instant."""
        session = self.session
        endpoint = QueryEndpoint(terminal.root, terminal=terminal)
        identifier = session["probe_identifier"]
        date = session["probe_date"]
        locker_id = session["target_locker_id"]

        def probe(fn) -> Dict[str, Any]:
            try:
                fn()
                return {"serviceable": True, "error": None}
            except (TableUnavailable, QueryError) as e:
                return {"serviceable": False, "error": str(e)}

        probes = {
            "abbreviation": probe(lambda: endpoint.abbreviation(identifier)),
            "person": probe(lambda: endpoint.person(identifier, date)),
            "locker": probe(lambda: endpoint.locker_number(locker_id)),
        }
        chain = terminal.verify_history()
        status = terminal.status()
        return {
            "time": self.clock(),
            "ledger_tip": chain["tip"],
            "ledger_events": chain["events"],
            "active_digests": {
                kind: entry["digest"] for kind, entry in status["active"].items()
            },
            "verified": [
                {"kind": v["kind"], "digest": v["digest"], "batch": v["batch"]}
                for v in status["verified"]
            ],
            "staged": status["staged"],
            "probes": probes,
        }

    # ------------------------------------------------------------- judgment

    def accept_judgment(
        self,
        *,
        candidate: str,
        candidate_available: Dict[str, bool],
        terminal: RecoveryTerminal,
    ) -> Dict[str, Any]:
        """Accept a signed prediction; the machine snapshots its own truth."""
        session = self.session
        for probe in PROBES:
            if probe not in candidate_available:
                raise ExamError(f"judgment must state availability of {probe}")
        prior = self.journal.history({"judgment_accepted"})
        unsealed = bool(self.journal.history({"paper_unsealed"}))
        explained = bool(self.journal.history({"explanation_recorded"}))
        snapshot = self.machine_view(terminal)
        event = self.journal.append(
            "judgment_accepted",
            exam_id=session["exam_id"],
            candidate=candidate,
            claimed_available={k: bool(v) for k, v in sorted(candidate_available.items())},
            machine_view=snapshot,
            first=not prior,
            after_unseal=unsealed,
            after_explanation=explained,
        )
        return event

    def unseal_paper(self, paper: Dict[str, Any], envelope: Dict[str, Any]) -> Dict[str, Any]:
        """Open the invigilator envelope; under seal, a judgment must exist first."""
        session = self.session
        payload = open_envelope(self.sealer, paper, envelope)
        if session["contract_mode"] == CONTRACT_SEALED:
            if not self.journal.history({"judgment_accepted"}):
                raise ExamError(
                    "cannot unseal before the candidate's signed judgment is accepted; "
                    "blind ordering would be unprovable"
                )
        self.journal.append(
            "paper_unsealed",
            exam_id=session["exam_id"],
            paper_digest=payload["paper_digest"],
            fault=payload["fault"],
            sealed_at=payload["sealed_at"],
            opened_at=self.clock(),
        )
        return payload

    # ------------------------------------------------------------- handover

    def accept_handover_receipt(self, *, candidate: str, receipt: Dict[str, Any]) -> Dict[str, Any]:
        """Accept the sealed terminal receipt the candidate hands over."""
        session = self.session
        # Verify the seal now, but keep the *original* sealed receipt in the
        # journal so the independent grading desk can re-verify it itself.
        payload = self.sealer.verify(receipt)
        if payload.get("exam_id") != session["exam_id"]:
            raise ExamError("receipt belongs to a different exam")
        event = self.journal.append(
            "handover_receipt_accepted",
            exam_id=session["exam_id"],
            candidate=candidate,
            receipt=receipt,
        )
        return event

    # ------------------------------------------------------------- reads

    def history(self, event_types=None) -> List[Dict[str, Any]]:
        return self.journal.history(event_types)

    def verify_journal(self) -> Dict[str, Any]:
        return self.journal.verify()
