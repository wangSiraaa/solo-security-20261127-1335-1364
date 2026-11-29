"""Two-room orchestration on top of the slot-managed staging service.

``SharedReceiver`` models the physical tape receiver and its one small staging
disk.  Each duty room keeps its *own* catalog/query directory (its own old
directory) but they all account against the same ``StagingService``.

A body line is admitted through the staging service first.  Only when every
body line of an artifact is present does the receiver reassemble the body,
check it still matches the issuing head and the original sealer receipt, and
hand the artifact to that room's terminal for a real atomic mount.  Withdrawing
a receipt only drops the mounted copy: the occupied line slots stay in staging,
so the room's query surface falls back to its previous generation until the
receipt is restored.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .canonical import canonical_body
from .protocol import ProtocolError, read_jsonl_records, verify_artifact
from .receiver import RecoveryTerminal
from .sealer import TestSealer
from .staging import StagingService


class ReceiverError(RuntimeError):
    pass


def artifacts_from_tape(path: str | os.PathLike[str]) -> List[Dict[str, Any]]:
    """Rebuild sealed artifacts from a tape file (head/lines/receipt)."""
    grouped: Dict[str, Dict[str, Any]] = {}
    for record in read_jsonl_records(path):
        digest = record.get("digest")
        if not isinstance(digest, str):
            raise ProtocolError("tape record lacks digest")
        slot = grouped.setdefault(digest, {"head": None, "lines": {}, "receipt": None})
        kind = record.get("record")
        if kind == "head":
            slot["head"] = record
        elif kind == "line":
            slot["lines"][int(record["index"])] = record["text"]
        elif kind == "receipt":
            slot["receipt"] = record["receipt"]

    artifacts: List[Dict[str, Any]] = []
    for digest, slot in grouped.items():
        head = slot["head"]
        if head is None or slot["receipt"] is None:
            raise ProtocolError(f"tape fragment for {digest} lacks head or receipt")
        header = head["header"]
        line_count = int(header["line_count"])
        missing = [i for i in range(line_count) if i not in slot["lines"]]
        if missing:
            raise ProtocolError(f"tape fragment for {digest} is incomplete")
        body = canonical_body("\n".join(slot["lines"][i] for i in range(line_count)))
        artifacts.append(
            {
                "schema": header["schema"],
                "header": header,
                "body": body,
                "digest": digest,
                "artifact_id": head["artifact_id"],
                "receipt": slot["receipt"],
            }
        )
    return artifacts


def _control_blob(artifact: Dict[str, Any]) -> Dict[str, Any]:
    """Receipt + issuance head only: the body lives in occupied line slots."""
    return {
        "schema": artifact["schema"],
        "header": artifact["header"],
        "receipt": artifact["receipt"],
        "digest": artifact["digest"],
        "artifact_id": artifact["artifact_id"],
    }


def _artifact_from_control(blob: Dict[str, Any], lines: Sequence[str]) -> Dict[str, Any]:
    body = canonical_body("\n".join(lines))
    return {
        "schema": blob["schema"],
        "header": blob["header"],
        "body": body,
        "digest": blob["digest"],
        "artifact_id": blob["artifact_id"],
        "receipt": blob["receipt"],
    }


class Room:
    """One duty room: its own terminal, query entry and old directory."""

    def __init__(self, tenant: str, root: Path, *, sealer: TestSealer, clock) -> None:
        self.tenant = tenant
        self.root = root
        self.terminal = RecoveryTerminal(root, sealer=sealer, clock=clock)

    @property
    def query(self):
        from .query import QueryEndpoint

        return QueryEndpoint(self.root, terminal=RecoveryTerminal(
            self.root, sealer=self.terminal.sealer, clock=self.terminal.clock
        ))

    def seed_old(self, artifacts: Sequence[Dict[str, Any]]) -> None:
        """Install a room's pre-existing directory (its old catalog)."""
        for art in artifacts:
            verify_artifact(art, self.terminal.sealer)
            self.terminal.commit_artifact(art, reason="seed_old_directory")


class SharedReceiver:
    """One receiver, one staging disk, several rooms with separate catalogs."""

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        sealer: TestSealer | None = None,
        clock=None,
    ) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.sealer = sealer or TestSealer()
        self.clock = clock or (lambda: "2026-11-27T08:00:00+00:00")
        self.staging = StagingService(self.root / "staging", clock=self.clock)
        self.rooms_root = self.root / "rooms"
        self.rooms_root.mkdir(parents=True, exist_ok=True)

    # --------------------------------------------------------------- rooms

    def room(self, tenant: str) -> Room:
        if not tenant:
            raise ReceiverError("tenant name is required")
        return Room(tenant, self.rooms_root / tenant, sealer=self.sealer, clock=self.clock)

    # -------------------------------------------------------------- config

    def configure(self, *, slots: Optional[int] = None, hold_seconds: Optional[int] = None) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        if slots is not None:
            out.update(self.staging.set_slots(slots))
        if hold_seconds is not None:
            out.update(self.staging.set_default_hold(hold_seconds))
        return out

    def guarantee(self, tenant: str, slots: int, *, work_order: str, artifact: Dict[str, Any]) -> Dict[str, Any]:
        header = artifact["header"]
        return self.staging.guarantee(
            tenant=tenant,
            slots=slots,
            work_order=work_order,
            kind=header["kind"],
            digest=artifact["digest"],
            line_count=int(header["line_count"]),
            batch=header["batch"],
            artifact_id=artifact["artifact_id"],
        )

    # --------------------------------------------------------------- open

    def open(self, tenant: str, work_order: str, artifact: Dict[str, Any]) -> Dict[str, Any]:
        """Register a work order and stash head/receipt in the control area."""
        verify_artifact(artifact, self.sealer)
        header = artifact["header"]
        self.staging.register_order(
            tenant=tenant,
            work_order=work_order,
            kind=header["kind"],
            digest=artifact["digest"],
            line_count=int(header["line_count"]),
            batch=header["batch"],
            artifact_id=artifact["artifact_id"],
        )
        self.staging.store_control(
            "artifact",
            tenant=tenant,
            work_order=work_order,
            kind=header["kind"],
            digest=artifact["digest"],
            value=_control_blob(artifact),
        )
        return {
            "tenant": tenant,
            "work_order": work_order,
            "kind": header["kind"],
            "digest": artifact["digest"],
            "line_count": int(header["line_count"]),
        }

    # ------------------------------------------------------------- deliver

    def deliver(
        self,
        tenant: str,
        work_order: str,
        artifact: Dict[str, Any],
        *,
        indices: Optional[Sequence[int]] = None,
        count: Optional[int] = None,
        hold_kind: Optional[str] = None,
        hold_seconds: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Deliver complete body lines for one work order.

        ``indices`` picks exact lines (for resubmission); ``count`` delivers the
        next *count* not-yet-received lines through the normal resumption
        entry.  Default delivers every remaining line.
        """
        verify_artifact(artifact, self.sealer)
        header = artifact["header"]
        body = artifact["body"]
        lines = body.splitlines() if body else []
        line_count = int(header["line_count"])
        if len(lines) != line_count:
            raise ReceiverError("artifact body does not match its declared line count")

        self.staging.register_order(
            tenant=tenant,
            work_order=work_order,
            kind=header["kind"],
            digest=artifact["digest"],
            line_count=line_count,
            batch=header["batch"],
            artifact_id=artifact["artifact_id"],
        )
        self.staging.store_control(
            "artifact",
            tenant=tenant,
            work_order=work_order,
            kind=header["kind"],
            digest=artifact["digest"],
            value=_control_blob(artifact),
        )

        if indices is not None:
            chosen = [int(i) for i in indices]
        else:
            resume = self.staging.next_resume(
                tenant=tenant,
                work_order=work_order,
                kind=header["kind"],
                digest=artifact["digest"],
            )["next_resume_index"]
            if count is None:
                chosen = list(range(resume, line_count))
            else:
                chosen = list(range(resume, min(resume + count, line_count)))

        admitted: List[Dict[str, Any]] = []
        refused: List[Dict[str, Any]] = []
        for index in chosen:
            if index < 0 or index >= line_count:
                raise ReceiverError(f"line index {index} is outside 0..{line_count - 1}")
            result = self.staging.receive_line(
                tenant=tenant,
                work_order=work_order,
                kind=header["kind"],
                digest=artifact["digest"],
                index=index,
                text=lines[index],
                hold_kind=hold_kind,
                hold_seconds=hold_seconds,
                line_count=line_count,
                batch=header["batch"],
                artifact_id=artifact["artifact_id"],
            )
            (admitted if result.get("accepted") else refused).append(result)

        mounted = None
        if not refused:
            mounted = self._mount_if_complete(tenant, work_order, artifact)

        status = self.staging.next_resume(
            tenant=tenant, work_order=work_order, kind=header["kind"], digest=artifact["digest"]
        )
        return {
            "tenant": tenant,
            "work_order": work_order,
            "kind": header["kind"],
            "digest": artifact["digest"],
            "admitted": admitted,
            "refused": refused,
            "next_resume_index": status["next_resume_index"],
            "received_lines": status["received_lines"],
            "line_count": status["line_count"],
            "hold_kind": status["hold_kind"],
            "hold_until": status["hold_until"],
            "complete": status["complete"],
            "mounted": mounted,
        }

    def _mount_if_complete(
        self, tenant: str, work_order: str, artifact: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        header = artifact["header"]
        if not self.staging.receipt_active(
            tenant=tenant,
            work_order=work_order,
            kind=header["kind"],
            digest=artifact["digest"],
        ):
            return None
        gathered = self.staging.order_lines(
            tenant=tenant,
            work_order=work_order,
            kind=header["kind"],
            digest=artifact["digest"],
        )
        if not gathered["complete"] or gathered["received_lines"] != int(header["line_count"]):
            return None
        assembled = canonical_body("\n".join(gathered["lines"]))
        if assembled != canonical_body(artifact["body"]):
            raise ReceiverError(
                "staged lines do not reproduce the issuing body; refusing to mount"
            )
        verify_artifact(artifact, self.sealer)  # original seal still valid
        room = self.room(tenant)
        isolation = room.terminal.commit_artifact(artifact, reason="staging_complete")
        return {"tenant": tenant, "digest": artifact["digest"], "activation": isolation}

    def commit_from_staging(
        self, tenant: str, work_order: str, kind: str, digest: str
    ) -> Dict[str, Any]:
        """Mount a complete work order using only durable staging state.

        Nothing but the control-area receipt/head and the occupied slots is
        needed, so this works from a fresh process after a restart.
        """
        blob = self.staging.load_control(
            "artifact", tenant=tenant, work_order=work_order, kind=kind, digest=digest
        )
        if blob is None:
            raise ReceiverError("no control-area receipt/head for this work order")
        if not self.staging.receipt_active(
            tenant=tenant, work_order=work_order, kind=kind, digest=digest
        ):
            raise ReceiverError("this work order's receipt is currently withdrawn")
        gathered = self.staging.order_lines(
            tenant=tenant, work_order=work_order, kind=kind, digest=digest
        )
        if not gathered["complete"] or gathered["received_lines"] != int(blob["header"]["line_count"]):
            raise ReceiverError("work order is not yet complete in staging")
        artifact = _artifact_from_control(blob, gathered["lines"])
        verify_artifact(artifact, self.sealer)
        room = self.room(tenant)
        activation = room.terminal.commit_artifact(artifact, reason="staging_complete")
        return {"tenant": tenant, "digest": digest, "activation": activation}

    # ------------------------------------------------------- withdrawal

    def withdraw(self, tenant: str, artifact: Dict[str, Any], *, reason: str = "receipt_withdrawn") -> Dict[str, Any]:
        room = self.room(tenant)
        header = artifact["header"]
        self.staging.set_receipt_active(
            tenant=tenant,
            work_order=self._work_order_for(tenant, artifact["digest"]),
            kind=header["kind"],
            digest=artifact["digest"],
            active=False,
        )
        result = room.terminal.withdraw_artifact(artifact["digest"], reason=reason)
        return {"tenant": tenant, "digest": artifact["digest"], "activation": result}

    def _work_order_for(self, tenant: str, digest: str) -> str:
        state = self.staging.state()
        for order in state["tenants"].get(tenant, {}).get("orders", {}).values():
            if order.get("digest") == digest:
                return order["work_order"]
        raise ReceiverError(f"no staged work order for digest {digest}")

    def restore(
        self,
        tenant: str,
        work_order: str,
        artifact: Dict[str, Any] | None = None,
        *,
        reason: str = "receipt_restored",
    ) -> Dict[str, Any]:
        """Re-commit a staged, complete artifact after its receipt returns."""
        header = artifact["header"] if artifact is not None else None
        kind = header["kind"] if header else self.staging.get_order_any(
            tenant=tenant, work_order=work_order
        )["kind"]
        digest = artifact["digest"] if artifact is not None else self.staging.get_order_any(
            tenant=tenant, work_order=work_order
        )["digest"]
        if artifact is not None:
            verify_artifact(artifact, self.sealer)
        # Restoring the receipt re-enables mounting this fully-staged order.
        self.staging.set_receipt_active(
            tenant=tenant, work_order=work_order, kind=kind, digest=digest, active=True
        )
        mounted = self.commit_from_staging(tenant, work_order, kind, digest)
        mounted["reason"] = reason
        return mounted

    # ------------------------------------------------------------- reads

    def occupancy(self, *, tenant: Optional[str] = None) -> Dict[str, Any]:
        return self.staging.status(tenant=tenant)

    def resubmit_notes(
        self, *, tenant: Optional[str] = None, work_order: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        return self.staging.resubmit_notes(tenant=tenant, work_order=work_order)

    def resume(
        self, tenant: str, work_order: str, artifact: Dict[str, Any]
    ) -> Dict[str, Any]:
        header = artifact["header"]
        return self.staging.next_resume(
            tenant=tenant,
            work_order=work_order,
            kind=header["kind"],
            digest=artifact["digest"],
        )

    def commitments(self) -> Dict[str, Any]:
        return self.staging.commitments()
