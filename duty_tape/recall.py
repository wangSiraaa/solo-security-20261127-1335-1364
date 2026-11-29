"""Central handoff registry for recalling loaned contact tables.

This module implements the first of the two approaches allowed by the brief:
before any sub-desk lends a copy onward, the transfer is registered at one
central registry.  While the registry is out of contact, new lending and
shipping are suspended; returns and local queries keep working.

The registry does not invent any copies.  Every loan starts from a real
``table_copied`` event produced by :meth:`RecoveryTerminal.export_active`, and
recall orders are sealed receipts (``duty-tape.recall/v1``) verified with the
same trusted sealer as revocations.  The seal digest identifies *which content*
is being chased; it never replaces the per-copy handoff number used to move or
return one specific copy.

All facts live in an append-only, hash-chained ``events.jsonl``.  Nothing is
overwritten: correcting a receipt appends a retraction, and restoring it
appends another event, so the as-of view at a closure cutoff stays auditable.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List

from .canonical import canonical_bytes, sha256_bytes
from .receiver import RecoveryTerminal, utc_now
from .sealer import TestSealer


class RecallError(RuntimeError):
    """A registry command violates the loan/handoff contract."""


class RecallSuspended(RecallError):
    """Closure was attempted while at least one copy is unaccounted for."""

    def __init__(self, report: Dict[str, Any]) -> None:
        super().__init__(f"recall {report['recall_no']} cannot close; outstanding copies remain")
        self.report = report


class RecallRegistry:
    """File-backed central registry; safe to recreate between CLI calls."""

    EVENT_SCHEMA = "duty-tape.recall-event/v1"

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        terminal: RecoveryTerminal | None = None,
        terminal_root: str | os.PathLike[str] | None = None,
        sealer: TestSealer | None = None,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self.root = Path(root)
        self.clock = clock
        self.sealer = sealer or TestSealer()
        if terminal is not None:
            self.terminal = terminal
        else:
            self.terminal = RecoveryTerminal(terminal_root or root, sealer=self.sealer, clock=clock)
        self.events_path = self.root / "events.jsonl"
        self.index_path = self.root / "command-index.json"
        self.flag_path = self.root / "registry.json"
        self.recall_dir = self.root / "recalls"
        self.snapshot_dir = self.root / "snapshots"
        for d in (self.root, self.recall_dir, self.snapshot_dir):
            d.mkdir(parents=True, exist_ok=True)
        if not self.events_path.exists():
            self.events_path.touch()
        if not self.flag_path.exists():
            self._write_flag({"online": True})
        self._rebuild()

    # ----------------------------------------------------------- persistence

    def _write_flag(self, obj: Dict[str, Any]) -> None:
        tmp = self.flag_path.with_name(self.flag_path.name + ".tmp")
        tmp.write_text(json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.flag_path)

    def _read_flag(self) -> Dict[str, Any]:
        if not self.flag_path.exists():
            return {"online": True}
        return json.loads(self.flag_path.read_text(encoding="utf-8"))

    def _load_index(self) -> Dict[str, int]:
        if not self.index_path.exists():
            return {}
        return json.loads(self.index_path.read_text(encoding="utf-8"))

    def _save_index(self, index: Dict[str, int]) -> None:
        tmp = self.index_path.with_name(self.index_path.name + ".tmp")
        tmp.write_text(json.dumps(index, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.index_path)

    def _append(self, event_type: str, command_id: str, **fields: Any) -> Dict[str, Any]:
        seq = self._seq + 1
        prev_hash = self._tip
        event: Dict[str, Any] = {
            "schema": self.EVENT_SCHEMA,
            "seq": seq,
            "time": self.clock(),
            "event": event_type,
            "command_id": command_id,
            "prev_hash": prev_hash,
        }
        event.update(fields)
        event["event_hash"] = sha256_bytes(canonical_bytes({k: v for k, v in event.items() if k != "event_hash"}))
        with self.events_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        self._index[command_id] = seq
        self._save_index(self._index)
        self._apply(event)
        return event

    def _replay(self, command_id: str) -> Dict[str, Any]:
        """Return the previously stored event for a retried command."""
        seq = self._index.get(command_id)
        if seq is None:
            raise RecallError(f"unknown command_id {command_id!r}")
        return dict(self._events_by_seq[seq]) | {"replayed": True}

    def verify_chain(self) -> Dict[str, Any]:
        prev_hash = "sha256:GENESIS"
        count = 0
        with self.events_path.open("r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, 1):
                if not line.strip():
                    continue
                event = json.loads(line)
                if event.get("prev_hash") != prev_hash:
                    raise RecallError(f"registry prev_hash mismatch at line {lineno}")
                claimed = event.get("event_hash")
                actual = sha256_bytes(
                    canonical_bytes({k: v for k, v in event.items() if k != "event_hash"})
                )
                if claimed != actual:
                    raise RecallError(f"registry event hash mismatch at line {lineno}")
                prev_hash = claimed
                count += 1
        return {"events": count, "tip": prev_hash, "valid": True}

    # ------------------------------------------------------------- projection

    def _rebuild(self) -> None:
        self.nodes: Dict[str, Dict[str, Any]] = {}
        self.recalls: Dict[str, Dict[str, Any]] = {}
        self.loans: List[Dict[str, Any]] = []
        self._seq = 0
        self._tip = "sha256:GENESIS"
        self._counters = {"loan": 0, "handoff": 0, "recall": 0}
        self._index = self._load_index()
        self._events_by_seq: Dict[int, Dict[str, Any]] = {}
        with self.events_path.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                event = json.loads(line)
                self._apply(event)

    def _next_no(self, kind: str) -> str:
        self._counters[kind] += 1
        prefix = {"loan": "LN", "handoff": "H", "recall": "RC"}[kind]
        return f"{prefix}-{self._counters[kind]:06d}"

    def _apply(self, event: Dict[str, Any]) -> None:
        self._seq = event["seq"]
        self._tip = event["event_hash"]
        self._events_by_seq[event["seq"]] = event
        etype = event["event"]

        if etype == "loan_registered":
            self._counters["loan"] = max(self._counters["loan"], int(event["loan_no"].split("-")[1]))
            self._counters["handoff"] = max(self._counters["handoff"], int(event["handoff_no"].split("-")[1]))
            self.loans.append(
                {
                    "loan_no": event["loan_no"],
                    "handoff_no": event["handoff_no"],
                    "digest": event["digest"],
                    "receiver": event["receiver"],
                }
            )
            self.nodes[event["handoff_no"]] = self._root_node(event)
            return

        if etype == "handoff_requested":
            self._counters["handoff"] = max(self._counters["handoff"], int(event["handoff_no"].split("-")[1]))
            self.nodes[event["handoff_no"]] = {
                "handoff_no": event["handoff_no"],
                "loan_no": event["loan_no"],
                "root_handoff_no": event["root_handoff_no"],
                "parent_handoff_no": event["parent_handoff_no"],
                "digest": event["digest"],
                "artifact_id": event["artifact_id"],
                "kind": event["kind"],
                "holder": event["holder"],
                "receiver": event["receiver"],
                "state": "requested",
                "in_transit_reason": None,
                "history": [event["seq"]],
                "shipped_event_seq": None,
                "signed_event_seq": None,
                "returned_event_seq": None,
            }
            self.nodes[event["parent_handoff_no"]]["history"].append(event["seq"])
            return

        no = event.get("handoff_no")
        if no and no in self.nodes:
            node = self.nodes[no]
            node["history"].append(event["seq"])
            if etype == "handoff_shipped":
                node["state"] = "in_transit"
                node["in_transit_reason"] = "shipped"
                node["shipped_event_seq"] = event["seq"]
            elif etype == "handoff_signed":
                node["state"] = "signed"
                node["in_transit_reason"] = None
                node["holder"] = node["receiver"]
                node["signed_event_seq"] = event["seq"]
            elif etype == "copy_returned":
                node["state"] = "returned"
                node["in_transit_reason"] = None
                node["returned_event_seq"] = event["seq"]
            elif etype == "receipt_retracted":
                node["state"] = "in_transit"
                node["in_transit_reason"] = "retracted"
            elif etype == "receipt_restored":
                node["state"] = "signed"
                node["in_transit_reason"] = None
            return

        if etype == "recall_opened":
            self._counters["recall"] = max(self._counters["recall"], int(event["recall_no"].split("-")[1]))
            self.recalls[event["recall_no"]] = {
                "recall_no": event["recall_no"],
                "digest": event["digest"],
                "reason": event["reason"],
                "issued_at": event["issued_at"],
                "revocation_ref": event.get("revocation_ref"),
                "status": "open",
                "opened_event_seq": event["seq"],
                "closed_event_seq": None,
                "cutoff": None,
            }
        elif etype == "recall_close_suspended":
            rec = self.recalls[event["recall_no"]]
            rec["last_suspended_event_seq"] = event["seq"]
        elif etype == "recall_closed":
            rec = self.recalls[event["recall_no"]]
            rec["status"] = "closed"
            rec["closed_event_seq"] = event["seq"]
            rec["cutoff"] = event["cutoff"]
            rec["snapshot_path"] = event["snapshot_path"]

    def _root_node(self, event: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "handoff_no": event["handoff_no"],
            "loan_no": event["loan_no"],
            "root_handoff_no": event["handoff_no"],
            "parent_handoff_no": None,
            "digest": event["digest"],
            "artifact_id": event["artifact_id"],
            "kind": event["kind"],
            "holder": event["receiver"],
            "receiver": event["receiver"],
            "state": "signed",
            "in_transit_reason": None,
            "history": [event["seq"]],
            "shipped_event_seq": event["export_event_seq"],
            "signed_event_seq": event["seq"],
            "returned_event_seq": None,
            "export_event_seq": event["export_event_seq"],
            "destination": event.get("destination"),
            "destination_digest": event.get("destination_digest"),
            "copied_by": event.get("copied_by"),
        }

    # -------------------------------------------------------------- helpers

    @property
    def online(self) -> bool:
        return bool(self._read_flag().get("online", True))

    def set_online(self, online: bool, *, note: str = "") -> Dict[str, Any]:
        self._write_flag({"online": bool(online)})
        return self._append(
            "registry_contact_" + ("restored" if online else "lost"),
            command_id=uuid.uuid4().hex,
            online=online,
            note=note,
        )

    def _require_online_for_lending(self) -> None:
        if not self.online:
            raise RecallError(
                "REGISTRY_OFFLINE: the central registry is out of contact; "
                "new loans and onward lending must be suspended until it is reachable"
            )

    def _require_not_closed(self, node: Dict[str, Any]) -> None:
        for rec in self.recalls.values():
            if rec["status"] == "closed" and rec["digest"] == node["digest"]:
                raise RecallError(
                    f"RECALL_CLOSED: recall {rec['recall_no']} for this content was closed "
                    f"at {rec['cutoff']}; handoff {node['handoff_no']} is frozen and cannot be changed"
                )

    def _get_node(self, handoff_no: str) -> Dict[str, Any]:
        node = self.nodes.get(handoff_no)
        if node is None:
            raise RecallError(f"unknown handoff number {handoff_no!r}")
        return node

    def _command(self, command_id: str | None, event_type: str, fn: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
        cid = command_id or uuid.uuid4().hex
        if cid in self._index:
            stored = self._replay(cid)
            if stored["event"] != event_type:
                raise RecallError(
                    f"command_id {cid!r} already used for {stored['event']!r}, not {event_type!r}"
                )
            return stored
        return fn(cid)

    # ----------------------------------------------------------- loans/loans

    def register_loan(
        self,
        *,
        export_event_seq: int,
        receiver: str,
        command_id: str | None = None,
        note: str = "",
    ) -> Dict[str, Any]:
        """Open a new loan against a real export (table_copied) artifact."""

        def do(cid: str) -> Dict[str, Any]:
            self._require_online_for_lending()
            export = self._find_export(export_event_seq)
            digest = export["digest"]
            artifact = self.terminal.get_artifact(digest)
            if artifact is None:
                raise RecallError(
                    f"export event {export_event_seq} references digest {digest}, "
                    "which is not present in the terminal's verified store"
                )
            closed = next(
                (r for r in self.recalls.values() if r["status"] == "closed" and r["digest"] == digest),
                None,
            )
            if closed is not None:
                raise RecallError(
                    f"RECALL_CLOSED: recall {closed['recall_no']} for this content was closed "
                    f"at {closed['cutoff']}; no new loans may be opened against it"
                )
            loan_no = self._next_no("loan")
            handoff_no = self._next_no("handoff")
            return self._append(
                "loan_registered",
                cid,
                loan_no=loan_no,
                handoff_no=handoff_no,
                export_event_seq=export_event_seq,
                digest=digest,
                artifact_id=export.get("artifact_id") or artifact["artifact_id"],
                kind=export["kind"],
                receiver=receiver,
                holder=receiver,
                destination=export.get("destination"),
                destination_digest=export.get("destination_digest"),
                copied_by=export.get("copied_by"),
                note=note,
            )

        return self._command(command_id, "loan_registered", do)

    def _find_export(self, seq: int) -> Dict[str, Any]:
        for event in self.terminal.history():
            if event.get("seq") == seq:
                if event.get("event") != "table_copied":
                    raise RecallError(
                        f"terminal event {seq} is {event.get('event')!r}, not a table_copied export"
                    )
                return event
        raise RecallError(f"no terminal ledger event with seq {seq}")

    # -------------------------------------------------------------- handoffs

    def request_handoff(
        self,
        *,
        handoff_no: str,
        to: str,
        command_id: str | None = None,
        note: str = "",
    ) -> Dict[str, Any]:
        """A holder registers an application to lend its signed copy onward."""

        def do(cid: str) -> Dict[str, Any]:
            self._require_online_for_lending()
            parent = self._get_node(handoff_no)
            self._require_not_closed(parent)
            if parent["state"] != "signed":
                raise RecallError(
                    f"handoff {handoff_no} is {parent['state']}; only a signed, held copy can be lent"
                )
            if to == parent["holder"]:
                raise RecallError("the receiver of an onward handoff must differ from the holder")
            new_no = self._next_no("handoff")
            return self._append(
                "handoff_requested",
                cid,
                handoff_no=new_no,
                parent_handoff_no=parent["handoff_no"],
                root_handoff_no=parent["root_handoff_no"],
                loan_no=parent["loan_no"],
                digest=parent["digest"],
                artifact_id=parent["artifact_id"],
                kind=parent["kind"],
                holder=parent["holder"],
                receiver=to,
                note=note,
            )

        return self._command(command_id, "handoff_requested", do)

    def ship_handoff(self, *, handoff_no: str, command_id: str | None = None, note: str = "") -> Dict[str, Any]:
        """The holder actually mails a previously requested copy."""

        def do(cid: str) -> Dict[str, Any]:
            self._require_online_for_lending()
            node = self._get_node(handoff_no)
            self._require_not_closed(node)
            if node["state"] != "requested":
                raise RecallError(
                    f"handoff {handoff_no} is {node['state']}; a copy can only be shipped after a request"
                )
            return self._append(
                "handoff_shipped",
                cid,
                handoff_no=handoff_no,
                holder=node["holder"],
                receiver=node["receiver"],
                note=note,
            )

        return self._command(command_id, "handoff_shipped", do)

    def sign_handoff(self, *, handoff_no: str, command_id: str | None = None, note: str = "") -> Dict[str, Any]:
        """The receiving desk signs for the copy; request/ship/sign stay distinct."""

        def do(cid: str) -> Dict[str, Any]:
            node = self._get_node(handoff_no)
            self._require_not_closed(node)
            if node["state"] != "in_transit" or node["in_transit_reason"] != "shipped":
                raise RecallError(
                    f"handoff {handoff_no} is {node['state']}; only a shipped copy can be signed for"
                )
            return self._append(
                "handoff_signed",
                cid,
                handoff_no=handoff_no,
                holder=node["holder"],
                receiver=node["receiver"],
                note=note,
            )

        return self._command(command_id, "handoff_signed", do)

    def register_in_transit(
        self,
        *,
        handoff_no: str,
        to: str,
        ship_command_id: str | None = None,
        request_command_id: str | None = None,
        note: str = "",
    ) -> List[Dict[str, Any]]:
        """One clerk action recording an application and its real dispatch.

        Used when a desk reports a handoff already in the mail (including the
        in-transit registration allowed after a recall arrives).  Two distinct
        events are still written: applying to lend and actually sending are not
        the same fact.
        """
        requested = self.request_handoff(
            handoff_no=handoff_no, to=to, command_id=request_command_id, note=note
        )
        shipped = self.ship_handoff(
            handoff_no=requested["handoff_no"], command_id=ship_command_id, note=note
        )
        return [requested, shipped]

    def return_copy(self, *, handoff_no: str, command_id: str | None = None, note: str = "") -> Dict[str, Any]:
        """A desk hands back its own signed copy against its handoff number."""

        def do(cid: str) -> Dict[str, Any]:
            node = self._get_node(handoff_no)
            self._require_not_closed(node)
            if node["state"] != "signed":
                raise RecallError(
                    f"handoff {handoff_no} is {node['state']}; only a signed held copy can be returned"
                )
            return self._append(
                "copy_returned",
                cid,
                handoff_no=handoff_no,
                holder=node["holder"],
                receiver=node["receiver"],
                note=note,
            )

        return self._command(command_id, "copy_returned", do)

    def retract_receipt(self, *, handoff_no: str, note: str, command_id: str | None = None) -> Dict[str, Any]:
        """Correct a record: the recipient never actually held this copy."""

        def do(cid: str) -> Dict[str, Any]:
            node = self._get_node(handoff_no)
            self._require_not_closed(node)
            if node["state"] != "signed":
                raise RecallError(
                    f"handoff {handoff_no} is {node['state']}; only a signed receipt can be retracted"
                )
            return self._append(
                "receipt_retracted",
                cid,
                handoff_no=handoff_no,
                holder=node["holder"],
                receiver=node["receiver"],
                note=note,
            )

        return self._command(command_id, "receipt_retracted", do)

    def restore_receipt(self, *, handoff_no: str, command_id: str | None = None, note: str = "") -> Dict[str, Any]:
        """Undo a retraction after the copy's receipt is re-established."""

        def do(cid: str) -> Dict[str, Any]:
            node = self._get_node(handoff_no)
            self._require_not_closed(node)
            if node["state"] != "in_transit" or node["in_transit_reason"] != "retracted":
                raise RecallError(
                    f"handoff {handoff_no} is {node['state']}/{node['in_transit_reason']}; "
                    "only a retracted receipt can be restored"
                )
            return self._append(
                "receipt_restored",
                cid,
                handoff_no=handoff_no,
                holder=node["holder"],
                receiver=node["receiver"],
                note=note,
            )

        return self._command(command_id, "receipt_restored", do)

    # ---------------------------------------------------------------- recalls

    def open_recall(self, recall_receipt: Dict[str, Any], *, command_id: str | None = None) -> Dict[str, Any]:
        payload = self.sealer.verify(recall_receipt)
        if payload.get("schema") != "duty-tape.recall/v1":
            raise RecallError("not a recall receipt")
        digest = payload["target"]["digest"]
        if not any(n["digest"] == digest for n in self.nodes.values()):
            raise RecallError(f"no registered copy of {digest}; nothing in this registry to recall")
        closed = next(
            (r for r in self.recalls.values() if r["status"] == "closed" and r["digest"] == digest),
            None,
        )
        if closed is not None:
            raise RecallError(
                f"RECALL_CLOSED: recall {closed['recall_no']} for this content was closed "
                f"at {closed['cutoff']}; the frozen account cannot be reopened"
            )
        ref = payload.get("revocation_ref")
        if ref is not None and not self._revocation_mac_known(ref):
            raise RecallError("revocation_ref does not match any revocation receipt on the original terminal")

        def do(cid: str) -> Dict[str, Any]:
            recall_no = self._next_no("recall")
            receipt_path = self.recall_dir / f"{recall_no}.json"
            receipt_path.write_text(
                json.dumps(recall_receipt, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                encoding="utf-8",
            )
            return self._append(
                "recall_opened",
                cid,
                recall_no=recall_no,
                digest=digest,
                reason=payload.get("reason"),
                issued_at=payload.get("issued_at"),
                revocation_ref=ref,
                receipt_path=str(receipt_path),
            )

        return self._command(command_id, "recall_opened", do)

    def _revocation_mac_known(self, mac: str) -> bool:
        for rev in self.terminal.revocation_targets():
            if rev.get("mac") == mac:
                return True
        return False

    def close_recall(self, *, recall_no: str, command_id: str | None = None) -> Dict[str, Any]:
        """Close at the current cutoff, or suspend while copies are unaccounted."""

        def do(cid: str) -> Dict[str, Any]:
            rec = self.recalls.get(recall_no)
            if rec is None:
                raise RecallError(f"unknown recall {recall_no!r}")
            report = self.recall_report(recall_no)
            if report["counts"]["outstanding"]:
                suspend_snapshot_path = self.snapshot_dir / f"{recall_no}-suspend-pending.json"
                prior = json.loads(suspend_snapshot_path.read_text(encoding="utf-8")) if suspend_snapshot_path.exists() else []
                event = self._append(
                    "recall_close_suspended",
                    cid,
                    recall_no=recall_no,
                    outstanding=[n["handoff_no"] for n in report["outstanding"]],
                )
                report["suspension_event_seq"] = event["seq"]
                prior.append(report)
                suspend_snapshot_path.write_text(
                    json.dumps(prior, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                    encoding="utf-8",
                )
                raise RecallSuspended(self.recall_report(recall_no, suspension_event=event))
            cutoff = self.clock()
            snapshot = self.recall_report(recall_no, cutoff=cutoff)
            snapshot_path = self.snapshot_dir / f"{recall_no}.json"
            snapshot_path.write_text(
                json.dumps(snapshot, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                encoding="utf-8",
            )
            return self._append(
                "recall_closed",
                cid,
                recall_no=recall_no,
                digest=rec["digest"],
                cutoff=cutoff,
                snapshot_path=str(snapshot_path),
                returned=[n["handoff_no"] for n in report["returned"]],
            )

        cid = command_id or uuid.uuid4().hex
        if cid in self._index:
            stored = self._replay(cid)
            if stored["event"] == "recall_closed":
                return stored
            # A retried close that previously suspended must suspend again with
            # the current facts; replaying the old suspension would hide changes.
            if stored["event"] == "recall_close_suspended":
                rec = self.recalls.get(recall_no)
                report = self.recall_report(recall_no)
                if report["counts"]["outstanding"]:
                    raise RecallSuspended(report)
                return do(uuid.uuid4().hex)
            raise RecallError(
                f"command_id {cid!r} already used for {stored['event']!r}, not recall closure"
            )
        return do(cid)

    # ----------------------------------------------------------------- query

    def _node_view(self, node: Dict[str, Any]) -> Dict[str, Any]:
        view = {k: v for k, v in node.items() if k != "history"}
        view["event_seqs"] = list(node["history"])
        return view

    def account_by_digest(self, digest: str) -> Dict[str, Any]:
        nodes = [self._node_view(n) for n in self.nodes.values() if n["digest"] == digest]
        returned = [n for n in nodes if n["state"] == "returned"]
        outstanding = [n for n in nodes if n["state"] != "returned"]
        return {
            "digest": digest,
            "counts": {
                "total": len(nodes),
                "returned": len(returned),
                "outstanding": len(outstanding),
                "in_transit": sum(1 for n in outstanding if n["state"] == "in_transit"),
                "held": sum(1 for n in outstanding if n["state"] == "signed"),
                "requested": sum(1 for n in outstanding if n["state"] == "requested"),
            },
            "nodes": sorted(nodes, key=lambda n: n["handoff_no"]),
        }

    def recall_report(
        self,
        recall_no: str,
        *,
        cutoff: str | None = None,
        suspension_event: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        rec = self.recalls.get(recall_no)
        if rec is None:
            raise RecallError(f"unknown recall {recall_no!r}")
        account = self.account_by_digest(rec["digest"])
        returned = [n for n in account["nodes"] if n["state"] == "returned"]
        outstanding = [n for n in account["nodes"] if n["state"] != "returned"]
        report: Dict[str, Any] = {
            "recall_no": recall_no,
            "status": rec["status"],
            "target_digest": rec["digest"],
            "reason": rec["reason"],
            "issued_at": rec["issued_at"],
            "revocation_ref": rec["revocation_ref"],
            "opened_at": self._events_by_seq[rec["opened_event_seq"]]["time"],
            "cutoff": cutoff or rec.get("cutoff"),
            "counts": account["counts"],
            "returned": returned,
            "outstanding": outstanding,
            "nodes": account["nodes"],
            "export_proof": [
                {
                    "handoff_no": n["handoff_no"],
                    "table_copied_event_seq": n["export_event_seq"],
                    "destination": n.get("destination"),
                    "destination_digest": n.get("destination_digest"),
                    "copied_by": n.get("copied_by"),
                }
                for n in account["nodes"]
                if n["parent_handoff_no"] is None
            ],
            "suspension_snapshots": [
                str(p) for p in sorted(self.snapshot_dir.glob(f"{recall_no}-suspend-pending.json"))
            ],
            "frozen_snapshot": rec.get("snapshot_path") if rec["status"] == "closed" else None,
        }
        if suspension_event is not None:
            report["suspension_event_seq"] = suspension_event["seq"]
        return report

    def list_loans(self, *, digest: str | None = None) -> List[Dict[str, Any]]:
        rows = [
            {
                "loan_no": loan["loan_no"],
                "root_handoff_no": loan["handoff_no"],
                "digest": loan["digest"],
                "receiver": loan["receiver"],
                "state": self.nodes[loan["handoff_no"]]["state"],
            }
            for loan in self.loans
        ]
        if digest is not None:
            rows = [r for r in rows if r["digest"] == digest]
        return rows

    def registry_status(self) -> Dict[str, Any]:
        return {
            "root": str(self.root),
            "online": self.online,
            "events": self._seq,
            "loans": len(self.loans),
            "handoff_nodes": len(self.nodes),
            "recalls": [
                {"recall_no": no, "digest": r["digest"], "status": r["status"], "cutoff": r.get("cutoff")}
                for no, r in sorted(self.recalls.items())
            ],
        }
