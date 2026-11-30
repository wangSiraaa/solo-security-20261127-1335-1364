"""Broadcast filing desk (播出备案台).

This desk is deliberately a *different* store from the museum workspace: it is
run by other people.  It knows, per program:

* the currently allowed public versions (content hashes),
* the delivered/live sessions it may broadcast on,
* the version actually used for broadcast so far.

It files intake from a **merge receipt plus the on-site real draft**.  A receipt
is portable proof about *content*; the desk re-checks that the live draft really
is the committed content, so a receipt for one order cannot be used to file a
near-identical third-party copy that merely reused the same packet number.

Four display states are derivable, per order:

* ``预演通过``        (trial)     — a rehearsal token; never broadcast;
* ``已归版等待播出``  (committed) — real commit, content matches, awaiting air;
* ``播出备案``        (broadcast) — filed for an approved live session;
* ``材料待查``        (hold)      — receipt/copy/session cannot be reconciled.

Idempotency is keyed on ``(program_id, receipt_id)`` — i.e. the order, not a
resubmission event.  Replaying the same receipt (lost reply, late arrival,
post-broadcast reminder) upgrades or returns the single existing record and
never creates a duplicate or a second broadcast fact.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from .document import document_hash, render_public
from .privacy import safe_json_dumps
from .receipts import (
    RECEIPT_SCHEMA,
    TRIAL_SCHEMA,
    is_receipt,
    is_trial,
    validate_receipt,
)
from .workspace import atomic_write_text, read_json, utc_now

REGISTRY_SCHEMA = "collab-broadcast-registry/v1"

STATE_TRIAL = "预演通过"
STATE_COMMITTED = "已归版等待播出"
STATE_BROADCAST = "播出备案"
STATE_HOLD = "材料待查"

_ORDER = {STATE_HOLD: 0, STATE_TRIAL: 1, STATE_COMMITTED: 2, STATE_BROADCAST: 3}


class BroadcastRegistry:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        if self.path.exists():
            self.state = read_json(self.path)
        else:
            self.state = {
                "schema": REGISTRY_SCHEMA,
                "record_seq": 0,
                "programs": {},
                "intake": {},
                "order_index": {},
            }
            self.save()

    # ---------- persistence ----------

    def save(self) -> None:
        atomic_write_text(self.path, safe_json_dumps(self.state))

    # ---------- program administration ----------

    def configure_program(
        self,
        program_id: str,
        *,
        allowed_versions: Optional[List[str]] = None,
        delivered_sessions: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        program = self.state["programs"].setdefault(
            program_id,
            {
                "allowed_versions": [],
                "delivered_sessions": [],
                "actual_broadcast_version": None,
                "actual_broadcast_text": None,
            },
        )
        if allowed_versions:
            for version in allowed_versions:
                if version not in program["allowed_versions"]:
                    program["allowed_versions"].append(version)
        if delivered_sessions:
            for session in delivered_sessions:
                if session not in program["delivered_sessions"]:
                    program["delivered_sessions"].append(session)
        self.save()
        return program

    def allow_live_document(self, program_id: str, live_doc: Dict[str, Any]) -> str:
        version = document_hash(live_doc)
        self.configure_program(program_id, allowed_versions=[version])
        return version

    def program(self, program_id: str) -> Dict[str, Any]:
        if program_id not in self.state["programs"]:
            raise KeyError(f"unknown program: {program_id}")
        return self.state["programs"][program_id]

    # ---------- receipt interpretation ----------

    @staticmethod
    def _normalize(receipt_or_obj: Any) -> Dict[str, Any]:
        if isinstance(receipt_or_obj, (str, Path)):
            obj = read_json(Path(receipt_or_obj))
        else:
            obj = receipt_or_obj
        if not isinstance(obj, dict):
            return {"kind": "invalid"}
        if obj.get("schema") == RECEIPT_SCHEMA:
            return obj
        if isinstance(obj.get("receipt"), dict) and obj["receipt"].get("schema") == RECEIPT_SCHEMA:
            return obj["receipt"]
        if obj.get("schema") == TRIAL_SCHEMA or obj.get("kind") == "trial":
            return {"kind": "trial", **obj}
        if isinstance(obj.get("trial"), dict):
            return {"kind": "trial", **obj["trial"]}
        # A merger report that lost its reply may only carry snippets.
        if obj.get("kind") == "commit":
            return obj
        return {"kind": "invalid", **obj}

    # ---------- intake ----------

    def file_intake(
        self,
        program_id: str,
        receipt_or_obj: Any,
        live_doc: Dict[str, Any],
        *,
        session_id: str,
        operator: str,
        broadcast: bool = False,
    ) -> Dict[str, Any]:
        """File (收录) an order from a receipt and the on-site real draft.

        ``broadcast=True`` is the station chief's air action; it only succeeds
        when the receipt is a genuine commit *and* the live copy matches it.
        """
        program = self.program(program_id)
        receipt = self._normalize(receipt_or_obj)
        live_version = document_hash(live_doc)
        now = utc_now()

        order_ref = receipt.get("receipt_id") or receipt.get("source_packet_fingerprint")
        if not order_ref:
            order_ref = "unidentifiable"
        key = f"{program_id}|{order_ref}"
        existing_id = self.state["order_index"].get(key)

        state, reason = self._decide(receipt, live_doc, live_version, program, session_id, broadcast)

        if existing_id is not None:
            record = self.state["intake"][existing_id]
            # An established broadcast fact is never downgraded or duplicated.
            if _ORDER[state] > _ORDER[record["state"]] and not record["broadcast_registered"]:
                record["state"] = state
                record["reason"] = reason
                record["live_doc_hash"] = live_version
                record["session_id"] = session_id
                record["updated_at"] = now
                if state == STATE_BROADCAST:
                    self._commit_broadcast(record, program, live_doc, live_version, now)
                self.save()
                return {
                    **record,
                    "idempotent": True,
                    "upgraded": True,
                    "submission_state": state,
                    "accepted": True,
                }
            # Return the established record, but report this submission's own
            # decision so a rejected (e.g. mismatched-copy) attempt is visible.
            return {
                **record,
                "idempotent": True,
                "upgraded": False,
                "submission_state": state,
                "accepted": state != STATE_HOLD and _ORDER[state] <= _ORDER[record["state"]],
            }

        # First time this order is filed for this program.
        self.state["record_seq"] += 1
        record_id = f"BR-{self.state['record_seq']:04d}"
        record = {
            "schema": "collab-broadcast-intake/v1",
            "record_id": record_id,
            "program_id": program_id,
            "receipt_id": receipt.get("receipt_id"),
            "order_fingerprint": receipt.get("source_packet_fingerprint"),
            "committed_doc_hash": receipt.get("committed_doc_hash"),
            "live_doc_hash": live_version,
            "session_id": session_id,
            "state": state,
            "reason": reason,
            "broadcast_registered": state == STATE_BROADCAST,
            "broadcast_version_hash": None,
            "broadcast_text": None,
            "operator": operator,
            "created_at": now,
            "updated_at": now,
        }
        self.state["intake"][record_id] = record
        self.state["order_index"][key] = record_id
        if state == STATE_BROADCAST:
            self._commit_broadcast(record, program, live_doc, live_version, now)
        self.save()
        return {
            **record,
            "idempotent": False,
            "upgraded": False,
            "submission_state": state,
            "accepted": state != STATE_HOLD,
        }

    def _decide(
        self,
        receipt: Dict[str, Any],
        live_doc: Dict[str, Any],
        live_version: str,
        program: Dict[str, Any],
        session_id: str,
        broadcast: bool,
    ) -> tuple[str, str]:
        # A rehearsal/trial token can at most show "trial passed"; it is never
        # formal output and can never become a broadcast filing.
        if is_trial(receipt) or receipt.get("kind") == "trial":
            return STATE_TRIAL, "trial token: rehearsal only, no issuance effect"
        if not is_receipt(receipt):
            return STATE_HOLD, "not a merge receipt"
        try:
            validate_receipt(receipt)
        except ValueError as exc:
            return STATE_HOLD, f"receipt invalid: {exc}"

        committed = receipt.get("committed_doc_hash")
        if live_version != committed:
            # Content binding fails: a same-number near-identical copy, or a
            # draft that drifted.  Never file as a broadcast on this evidence.
            return STATE_HOLD, "live draft does not match the receipt's committed content"

        if committed not in program["allowed_versions"]:
            return STATE_HOLD, "committed version is not an allowed public version for this program"

        if session_id not in program["delivered_sessions"]:
            return STATE_HOLD, "session is not an approved live session"

        if broadcast:
            return STATE_BROADCAST, "receipt + matching live draft on approved session"
        return STATE_COMMITTED, "committed and matching; awaiting broadcast"

    def _commit_broadcast(
        self,
        record: Dict[str, Any],
        program: Dict[str, Any],
        live_doc: Dict[str, Any],
        live_version: str,
        now: str,
    ) -> None:
        record["broadcast_registered"] = True
        record["broadcast_version_hash"] = live_version
        record["broadcast_text"] = render_public(live_doc)
        record["broadcast_at"] = now
        program["actual_broadcast_version"] = live_version
        program["actual_broadcast_text"] = render_public(live_doc)

    # ---------- verification helpers ----------

    def records_for(self, program_id: str) -> List[Dict[str, Any]]:
        return [
            r for r in self.state["intake"].values() if r["program_id"] == program_id
        ]

    def broadcast_records(self, program_id: str) -> List[Dict[str, Any]]:
        return [r for r in self.records_for(program_id) if r["broadcast_registered"]]

    def actual_broadcast_version(self, program_id: str) -> Optional[str]:
        return self.program(program_id).get("actual_broadcast_version")
