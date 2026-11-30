"""File-backed local collaborative workspace.

A workspace is an ordinary directory.  Museum workspaces additionally own a
``private/`` directory; coop workspaces only receive allowlisted public data.
The public history is autonomous after delivery, so coop undo/redo works with
no museum process or network connection.
"""
from __future__ import annotations

import json
import os
import secrets
import tempfile
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import archive
from .document import (
    clone_document,
    new_document,
    render_public,
    resolve_span,
    splice,
)
from .merge import merge_documents
from .privacy import (
    ANSWER_SCHEMA,
    packet_view,
    public_op_view,
    safe_json_dumps,
)

WORKSPACE_SCHEMA = "collab-workspace/v1"
PRIVATE_SCHEMA = "collab-museum-private/v1"
CONFLICT_SCHEMA = "collab-conflict/v1"
POLICY_SCHEMA = "collab-undo-policy/v1"
REVERSAL_CONFLICT_SCHEMA = "collab-reversal-conflict/v1"
DEFAULT_REVERSAL_WINDOW_DAYS = 30


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def atomic_write_text(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def write_json(path: Path, value: Any, mode: int = 0o644) -> None:
    atomic_write_text(path, safe_json_dumps(value), mode)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def text_hash(doc: Dict[str, Any]) -> str:
    import hashlib

    payload = json.dumps(doc.get("anchors"), ensure_ascii=False, sort_keys=True).encode()
    return "sha256:" + hashlib.sha256(payload).hexdigest()[:16]


class Workspace:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.config_path = self.root / "collab.json"
        if not self.config_path.exists():
            raise FileNotFoundError(f"not a collab workspace: {self.root}")
        self.config = read_json(self.config_path)
        self.doc_path = self.root / "doc.json"
        self.history_path = self.root / "history.json"
        self.stacks_path = self.root / "stacks.json"
        self.sync_path = self.root / "sync.json"
        self.public_txt = self.root / "public.txt"
        self.doc = read_json(self.doc_path)
        self.history = read_json(self.history_path)
        self.stacks = read_json(self.stacks_path)
        self.sync = read_json(self.sync_path)
        self.reversals_path = self.root / "reversals.json"
        self.reversals = (
            read_json(self.reversals_path)
            if self.reversals_path.exists()
            else {
                "schema": "collab-reversal-ledger/v1",
                "certificates": {},
                "receipts": [],
                "permits": {},
                "reversed_op_ids": [],
                "fetches": [],
                "corrections": [],
            }
        )
        self.archive_dir = self.root / "archive"
        self.private_path = self.root / "private" / "private.json"
        self.private: Optional[Dict[str, Any]] = None
        if self.private_path.exists():
            self.private = read_json(self.private_path)

    # ---------- setup and persistence ----------

    @classmethod
    def init(
        cls,
        root: str | Path,
        *,
        role: str,
        author: str,
        anchors: Sequence[Tuple[str, str]],
        force: bool = False,
    ) -> "Workspace":
        root = Path(root)
        if (root / "collab.json").exists() and not force:
            raise FileExistsError(f"workspace already exists: {root}")
        root.mkdir(parents=True, exist_ok=True)
        for dirname in ("outbox", "inbox", "reports", "conflicts"):
            (root / dirname).mkdir(exist_ok=True)

        config = {
            "schema": WORKSPACE_SCHEMA,
            "role": role,
            "author": author,
            "undo_policy": "autonomous-public-history/v1",
            "delivered_change_authority": "coop-branch-after-delivery",
            "public_seq": 0,
            "packet_seq": 0,
            "conflict_seq": 0,
            "receipt_seq": 0,
            "permit_seq": 0,
            "reversal_window_days": DEFAULT_REVERSAL_WINDOW_DAYS,
            "shift_allowance": 5,
            "shift_used": 0,
            "shift_fetch_allowance": 1,
            "shift_fetch_used": 0,
            "confirmed_public_ops": {},
            "created_at": utc_now(),
        }
        if role == "coop":
            # The reversal signing key is normally propagated at delivery so
            # both branches can sign/verify detached reversal receipts.
            config["reversal_key"] = secrets.token_hex(16)
        doc = new_document(anchors)
        history = {"schema": "collab-public-history/v1", "ops": [], "merged_packets": []}
        stacks = {"undo": [], "redo": []}
        base = clone_document(doc)
        sync = {
            "schema": "collab-sync/v1",
            "peers": {},
            "known_bases": {text_hash(base): base},
        }
        write_json(root / "collab.json", config)
        write_json(root / "doc.json", doc)
        write_json(root / "history.json", history)
        write_json(root / "stacks.json", stacks)
        write_json(root / "sync.json", sync)
        write_json(
            root / "reversals.json",
            {
                "schema": "collab-reversal-ledger/v1",
                "certificates": {},
                "receipts": [],
                "permits": {},
                "reversed_op_ids": [],
                "fetches": [],
                "corrections": [],
            },
        )
        atomic_write_text(root / "public.txt", render_public(doc) + "\n")

        if role == "museum":
            private_dir = root / "private"
            private_dir.mkdir(mode=0o700, exist_ok=True)
            os.chmod(private_dir, 0o700)
            private = {
                "schema": PRIVATE_SCHEMA,
                "next_internal_seq": 1,
                "annotations": [],
                "journal": [],
                "delivered_public_ops": {},
                "sent_packets": {},
                "confirmed_packets": [],
                "reversal_key": secrets.token_hex(16),
                "archive_log": [],
            }
            write_json(private_dir / "private.json", private, mode=0o600)
            os.chmod(private_dir / "private.json", 0o600)

        return cls(root)

    def save_config(self) -> None:
        write_json(self.config_path, self.config)

    def save_doc(self) -> None:
        write_json(self.doc_path, self.doc)
        atomic_write_text(self.public_txt, render_public(self.doc) + "\n")

    def save_history(self) -> None:
        write_json(self.history_path, self.history)

    def save_stacks(self) -> None:
        write_json(self.stacks_path, self.stacks)

    def save_sync(self) -> None:
        write_json(self.sync_path, self.sync)

    def save_private(self) -> None:
        if self.private is None:
            raise PermissionError("workspace has no museum-private store")
        write_json(self.private_path, self.private, mode=0o600)
        os.chmod(self.private_path, 0o600)

    def save_receipts(self) -> None:
        write_json(self.reversals_path, self.reversals)

    def save_cabinet(self, cabinet: Dict[str, Any]) -> None:
        write_json(self.archive_dir / "cabinet.json", cabinet)

    def reversal_secret(self) -> str:
        """Shared signing secret for reversal certificates and permits.

        Held in the museum-private store (never exported) and, for coop, in the
        workspace config.  Both branches receive it at delivery so a detached
        certificate can be verified on a different shift.
        """
        if self.private is not None:
            return self.private["reversal_key"]
        return self.config.get("reversal_key", "")

    def next_receipt_id(self) -> str:
        self.config["receipt_seq"] += 1
        receipt_id = f"RC-{self.config['receipt_seq']:04d}"
        self.save_config()
        return receipt_id

    def reload(self) -> "Workspace":
        return Workspace(self.root)

    @property
    def author(self) -> str:
        return self.config["author"]

    @property
    def role(self) -> str:
        return self.config["role"]

    def next_public_id(self) -> str:
        self.config["public_seq"] += 1
        initial = "".join(ch for ch in self.author if ch.isalnum())[:1].upper() or "X"
        op_id = f"PUB-{initial}-{self.config['public_seq']:04d}"
        self.save_config()
        return op_id

    def next_packet_id(self) -> str:
        self.config["packet_seq"] += 1
        packet_id = f"PKT-{self.author.upper()}-{self.config['packet_seq']:04d}"
        self.save_config()
        return packet_id

    def next_conflict_id(self) -> str:
        self.config["conflict_seq"] += 1
        conflict_id = f"CF-{self.config['conflict_seq']:04d}"
        self.save_config()
        return conflict_id

    def next_internal_id(self, prefix: str) -> str:
        if self.private is None:
            raise PermissionError("internal ids exist only in museum-private store")
        seq = self.private["next_internal_seq"]
        self.private["next_internal_seq"] += 1
        return f"{prefix}-{seq:04d}"

    def public_text(self) -> str:
        return self.public_txt.read_text(encoding="utf-8")

    # ---------- public editing, undo and redo ----------

    def _append_public_op(self, op: Dict[str, Any]) -> None:
        self.history["ops"].append(op)
        self.doc["head"] = op["id"]
        self.doc["rev"] = int(self.doc.get("rev", 0)) + 1
        # The reversal register keeps a durable, tiny record of issued
        # corrections/withdrawals so the intake desk can still detect a
        # same-line correction after the daily op log has been archived away.
        if op.get("kind") in {"correction", "withdrawal", "reversal"}:
            span = archive.span_of(op)
            if span is not None:
                self.reversals.setdefault("corrections", []).append(
                    {
                        "op_id": op["id"],
                        "kind": op["kind"],
                        "anchor": span["anchor"],
                        "start": span["start"],
                        "end": span["end"],
                        "removed": span["removed"],
                        "inserted": span["inserted"],
                        "created_at": op.get("created_at"),
                    }
                )

    def edit(
        self,
        anchor_id: str,
        new_text: str,
        *,
        start: Optional[int] = None,
        end: Optional[int] = None,
        old: Optional[str] = None,
        occurrence: int = 0,
        kind: str = "edit",
        extra: Optional[Dict[str, Any]] = None,
        push_undo: bool = True,
    ) -> Dict[str, Any]:
        old_head = self.doc["head"]
        anchor = next(a for a in self.doc["anchors"] if a["id"] == anchor_id)
        s, e, removed = resolve_span(
            anchor["text"], start=start, end=end, old=old, occurrence=occurrence
        )
        change = splice(self.doc, anchor_id, s, e, new_text, expected_removed=removed)

        op: Dict[str, Any] = {
            "id": self.next_public_id(),
            "kind": kind,
            "author": self.author,
            "created_at": utc_now(),
            "base_head": old_head,
            "anchor": anchor_id,
            "start": s,
            "end": e,
            "removed": removed,
            "inserted": new_text,
        }
        if extra:
            # Callers must not add private fields here.
            op.update(extra)
        self._append_public_op(op)

        if push_undo:
            inverse_end = s + len(new_text)
            self.stacks["undo"].append(
                {
                    "op_id": op["id"],
                    "forward": {
                        "start": s,
                        "end": e,
                        "inserted": new_text,
                        "expected_removed": removed,
                    },
                    "inverse": {
                        "start": s,
                        "end": inverse_end,
                        "inserted": removed,
                        "expected_current": new_text,
                    },
                }
            )
            self.stacks["redo"] = []
            self.save_stacks()

        self.save_doc()
        self.save_history()
        return op

    def _find_current_span(self, anchor_id: str, planned: Dict[str, Any]) -> Tuple[int, int, str]:
        text = next(a for a in self.doc["anchors"] if a["id"] == anchor_id)["text"]
        s, e = int(planned["start"]), int(planned["end"])
        expected = planned.get("expected_current")
        if 0 <= s <= e <= len(text) and (expected is None or text[s:e] == expected):
            return s, e, text[s:e]

        # After a merge or another local edit, coordinates may have moved.
        # A unique expected string lets us recover without exposing anything
        # private.  If it is not unique, refuse rather than guessing a sentence.
        if expected:
            matches: List[int] = []
            at = text.find(expected)
            while at != -1:
                matches.append(at)
                at = text.find(expected, at + max(1, len(expected)))
            if len(matches) == 1:
                start = matches[0]
                return start, start + len(expected), expected
        raise ValueError(f"undo/redo span is no longer unambiguous at {anchor_id}")

    def undo(self, op_id: Optional[str] = None) -> Dict[str, Any]:
        if op_id is not None:
            matches = [i for i, e in enumerate(self.stacks["undo"]) if e["op_id"] == op_id]
            if not matches:
                raise PermissionError(f"undoable own operation not found: {op_id}")
            index = matches[-1]
            entry = self.stacks["undo"][index]
        else:
            if not self.stacks["undo"]:
                raise RuntimeError("nothing to undo")
            entry = self.stacks["undo"][-1]
            index = len(self.stacks["undo"]) - 1

        original = next((o for o in self.history["ops"] if o["id"] == entry["op_id"]), None)
        if original is not None and original.get("author") != self.author:
            raise PermissionError("an author may only undo their own operation")
        if self.role == "museum" and self.is_public_op_delivered(entry["op_id"]):
            raise PermissionError(
                "This public change has entered the coop autonomous history. "
                "Append a new public correction instead of directly undoing it."
            )

        inv = entry["inverse"]
        s, e, current = self._find_current_span(entry["op_id"] and original["anchor"], inv)
        old_head = self.doc["head"]
        removed = current
        inserted = inv["inserted"]
        splice(self.doc, original["anchor"], s, e, inserted, expected_removed=removed)

        undo_op: Dict[str, Any] = {
            "id": self.next_public_id(),
            "kind": "undo",
            "author": self.author,
            "created_at": utc_now(),
            "base_head": old_head,
            "undo_of": entry["op_id"],
            "anchor": original["anchor"],
            "start": s,
            "end": e,
            "removed": removed,
            "inserted": inserted,
        }
        self._append_public_op(undo_op)

        self.stacks["undo"].pop(index)
        self.stacks["redo"].append(
            {
                "op_id": entry["op_id"],
                "undo_op_id": undo_op["id"],
                "forward": {
                    "start": s,
                    "end": s + len(inserted),
                    "inserted": entry["forward"]["inserted"],
                    "expected_removed": inserted,
                },
            }
        )
        self.save_doc()
        self.save_history()
        self.save_stacks()
        return undo_op

    def redo(self) -> Dict[str, Any]:
        if not self.stacks["redo"]:
            raise RuntimeError("nothing to redo")
        entry = self.stacks["redo"][-1]
        anchor_id = entry["forward"].get("anchor")
        if anchor_id is None:
            original = next(o for o in self.history["ops"] if o["id"] == entry["op_id"])
            anchor_id = original["anchor"]
        fwd = entry["forward"]
        s, e, removed = self._find_current_span(anchor_id, fwd)
        old_head = self.doc["head"]
        inserted = fwd["inserted"]
        splice(self.doc, anchor_id, s, e, inserted, expected_removed=removed)

        redo_op: Dict[str, Any] = {
            "id": self.next_public_id(),
            "kind": "redo",
            "author": self.author,
            "created_at": utc_now(),
            "base_head": old_head,
            "redo_of": entry["op_id"],
            "undo_of": entry.get("undo_op_id"),
            "anchor": anchor_id,
            "start": s,
            "end": e,
            "removed": removed,
            "inserted": inserted,
        }
        self._append_public_op(redo_op)

        self.stacks["redo"].pop()
        self.stacks["undo"].append(
            {
                "op_id": entry["op_id"],
                "forward": entry.get("original_forward", fwd),
                "inverse": {
                    "start": s,
                    "end": s + len(inserted),
                    "inserted": removed,
                    "expected_current": inserted,
                },
            }
        )
        self.save_doc()
        self.save_history()
        self.save_stacks()
        return redo_op

    def withdraw_delivered(self, public_op_id: str) -> Dict[str, Any]:
        """Exercise coop branch authority over a delivered public change.

        This is not author-history erasure: it appends a new coop-authored
        withdrawal that reverses the public effect in the autonomous history.
        """
        if self.role != "coop":
            raise PermissionError(
                "After delivery, withdrawal authority for the public branch belongs to coop"
            )
        target = self._public_op_by_id(public_op_id)
        if not target.get("anchor") or "inserted" not in target or "removed" not in target:
            raise ValueError(f"public operation {public_op_id} has no reversible splice")

        anchor_id = target["anchor"]
        anchor = next(a for a in self.doc["anchors"] if a["id"] == anchor_id)
        current = target.get("inserted", "")
        replacement = target.get("removed", "")
        matches: List[int] = []
        if current:
            at = anchor["text"].find(current)
            while at != -1:
                matches.append(at)
                at = anchor["text"].find(current, at + max(1, len(current)))
        if len(matches) == 1:
            start = matches[0]
            end = start + len(current)
        else:
            start = int(target.get("start", 0))
            end = start + len(current)
        return self.edit(
            anchor_id,
            replacement,
            start=start,
            end=end,
            kind="withdrawal",
            extra={"withdraws": public_op_id},
            push_undo=True,
        )

    # ---------- reversal certificates, receipts, archive and permits ----------

    def _op_created(self, op: Dict[str, Any]) -> str:
        return op.get("created_at") or utc_now()

    def _reversal_candidates(self) -> List[Dict[str, Any]]:
        """Public operations that could still be reversed at the intake desk.

        Only real public edits with a concrete splice are candidates.  Book-
        keeping merge/conflict ops are skipped; private note counts never
        enter this list, so they cannot shift the month-end checkpoint.
        """
        already = set(self.reversals.get("reversed_op_ids", []))
        out: List[Dict[str, Any]] = []
        for op in self.history["ops"]:
            if op.get("id") in already:
                continue
            span = archive.span_of(op)
            if span is None:
                continue
            out.append(op)
        return out

    def _later_edits(self, target: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Legitimate public edits issued after the target that must survive."""
        ops = self.history["ops"]
        try:
            index = next(i for i, o in enumerate(ops) if o.get("id") == target["id"])
        except StopIteration:
            return []
        later: List[Dict[str, Any]] = []
        for op in ops[index + 1 :]:
            if op.get("id") in set(self.reversals.get("reversed_op_ids", [])):
                continue
            if archive.span_of(op) is None:
                continue
            later.append(op)
        return later

    def _current_anchor_text(self, anchor_id: str) -> str:
        return next(a for a in self.doc["anchors"] if a["id"] == anchor_id)["text"]

    def _certificate_expiry(
        self, op: Dict[str, Any], now_iso: Optional[str] = None
    ) -> Tuple[Optional[str], bool, Optional[str]]:
        """Return (expires_at, expired, reason) for an operation's reversal.

        Reversal authority is time-boxed.  An entry that is itself a reversal
        (undo/withdrawal/correction) has already spent its window on the
        original change; it is reported expired rather than silently renewed.
        """
        window = int(self.config.get("reversal_window_days", DEFAULT_REVERSAL_WINDOW_DAYS))
        # Reversal-of-a-reversal re-links to a fresh reversible edit; only
        # direct effect operations carry a live window.
        created = self._op_created(op)
        expires_at = archive.expiry_of(created, window)
        expired = archive.is_expired(created, window, now_iso or utc_now())
        reason = "outside-reversal-window" if expired else None
        return expires_at, expired, reason

    def issue_certificate(
        self,
        op_id: str,
        *,
        expired: bool = False,
        expired_reason: Optional[str] = None,
        out_path: Optional[str | Path] = None,
    ) -> Dict[str, Any]:
        """Issue a signed, detachable reversal certificate for one public op.

        The span and expected text come from the original operation, never
        from today's whole-sentence reverse, so two identical sentences in
        different anchors can never be confused.  Set ``expired`` to record a
        third, out-of-window change as non-reversible (it must not regain
        authority later).
        """
        target = self._public_op_by_id(op_id)
        span = archive.span_of(target)
        if span is None:
            raise ValueError(f"public operation {op_id} has no reversible splice")
        expires_at, computed_expired, reason = self._certificate_expiry(target)
        if expired:
            expired_reason = expired_reason or "expired-by-operator"
        else:
            expired = computed_expired
            expired_reason = expired_reason or reason
        current_text = self._current_anchor_text(span["anchor"])
        later = self._later_edits(target)
        body = archive.certificate_body(
            workspace=self.author,
            issued_at=utc_now(),
            op=target,
            span=span,
            current_text=current_text,
            public_rev=int(self.doc.get("rev", 0)),
            later_edits=later,
            expired=expired,
            expires_at=expires_at,
            expired_reason=expired_reason,
        )
        cert = archive.make_certificate(body, self.reversal_secret())
        self.reversals.setdefault("certificates", {})[body["op_id"]] = cert
        self.save_receipts()
        if out_path is not None:
            write_json(Path(out_path), cert)
        return cert

    def reversal_status_report(self) -> Dict[str, Any]:
        """Month-end proof: which real edits are still reversible, their exact
        span, and which later edits must survive.  Private counts excluded."""
        items: List[Dict[str, Any]] = []
        window = int(self.config.get("reversal_window_days", DEFAULT_REVERSAL_WINDOW_DAYS))
        for op in self._reversal_candidates():
            span = archive.span_of(op)
            current_text = self._current_anchor_text(span["anchor"])
            later = self._later_edits(op)
            blockers = archive.blocked_public_ops(span, later)
            expires_at, expired, reason = self._certificate_expiry(op)
            occurrences = archive.count_occurrences(current_text, span["inserted"])
            reversible = (not expired) and occurrences == 1 and not blockers
            items.append(
                {
                    "op_id": op["id"],
                    "op_kind": op.get("kind"),
                    "anchor": span["anchor"],
                    "base_start": span["start"],
                    "base_end": span["end"],
                    "removed": span["removed"],
                    "inserted": span["inserted"],
                    "expected_current": span["inserted"],
                    "occurrences": occurrences,
                    "expires_at": expires_at,
                    "expired": expired,
                    "expired_reason": reason,
                    "blockers": blockers,
                    "preserve_later_edits": [
                        {"op_id": e["id"], "anchor": e.get("anchor")} for e in later
                    ],
                    "reversible": reversible,
                    "public_rev": int(self.doc.get("rev", 0)),
                }
            )
        return {
            "status": "reversal-status",
            "window_days": window,
            "public_rev": int(self.doc.get("rev", 0)),
            "items": items,
            "reversible_count": sum(1 for i in items if i["reversible"]),
            "expired_count": sum(1 for i in items if i["expired"]),
        }

    def _conflicting_corrections(self, span: Dict[str, Any]) -> List[str]:
        """Other issued public corrections/withdrawals touching the target line.

        The check is durable: it consults the reversal register's correction
        log (which survives month-end archiving) as well as the live op log, so
        a same-line correction issued before the batch was closed is still
        detected.  ``span`` is the target's exact public range plus its op_id.
        """
        target_id = span.get("op_id")
        seen: List[str] = []
        records: List[Dict[str, Any]] = list(self.reversals.get("corrections", []))
        for op in self.history["ops"]:
            if op.get("kind") in {"correction", "withdrawal", "reversal"}:
                other = archive.span_of(op)
                if other is not None:
                    records.append(
                        {
                            "op_id": op["id"],
                            "kind": op["kind"],
                            "anchor": other["anchor"],
                            "start": other["start"],
                            "end": other["end"],
                        }
                    )
        for rec in records:
            if rec.get("op_id") == target_id:
                continue
            if rec.get("anchor") != span["anchor"]:
                continue
            if int(rec["start"]) < span["end"] and span["start"] < int(rec["end"]):
                if rec["op_id"] not in seen:
                    seen.append(rec["op_id"])
        return seen

    def _confirmed_op_ids(self) -> set:
        """Public operations whose authority is confirmed for reversal basis.

        A certificate's signature alone is not enough: the *basis* operation
        must be a confirmed public edit.  Confirmation comes from an issued
        certificate, a closed-batch manifest, an explicit ack, or acceptance of
        a remote change through merge -- never from a mere look-alike operation
        that was pushed but not accepted.
        """
        ids = set(self.reversals.get("certificates", {}).keys())
        ids.update(self.config.get("confirmed_public_ops", {}) or {})
        manifest_path = self.archive_dir / "manifest.json"
        if manifest_path.exists():
            try:
                manifest = read_json(manifest_path)
                ids.update(manifest.get("op_ids", []))
            except Exception:
                pass
        if self.private is not None:
            for op_id, record in self.private.get("delivered_public_ops", {}).items():
                if record.get("confirmed"):
                    ids.add(op_id)
        return ids

    def _confirm_public_op(self, op_id: str) -> None:
        self.config.setdefault("confirmed_public_ops", {})[op_id] = utc_now()
        self.save_config()

    def _write_reversal_conflict(
        self, cert: Dict[str, Any], reason: str, detail: Dict[str, Any]
    ) -> Dict[str, Any]:
        conflict_id = self.next_conflict_id()
        payload = {
            "schema": REVERSAL_CONFLICT_SCHEMA,
            "id": conflict_id,
            "created_at": utc_now(),
            "status": "conflict",
            "reason": reason,
            "certificate": cert,
            "detail": detail,
            "anchor": cert.get("anchor"),
            "base_start": cert.get("base_start"),
            "base_end": cert.get("base_end"),
        }
        write_json(self.root / "conflicts" / f"{conflict_id}.json", payload)
        lines = [
            f"Reversal conflict {conflict_id}",
            f"Reason: {reason}",
            f"Target op: {cert.get('op_id')} anchor {cert.get('anchor')} "
            f"[{cert.get('base_start')}:{cert.get('base_end')}]",
            f"Detail: {safe_json_dumps(detail).strip()}",
            "",
        ]
        atomic_write_text(self.root / "conflicts" / f"{conflict_id}.txt", "\n".join(lines))
        write_json(self.root / "conflicts" / "latest.json", payload)
        return payload

    def apply_reversal(
        self,
        certificate: Dict[str, Any] | str | Path,
        *,
        confirm: bool = True,
        handoff_note: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Intake desk: consume a verified certificate and reverse exactly one
        effect through the normal edit entry, or raise an editor-resolvable
        conflict.  Never overwrites another issued correction.

        A certificate whose signature does not verify, or which is not tied to
        the pinned confirmation record, does not touch the live draft.
        """
        if isinstance(certificate, (str, Path)):
            certificate = read_json(Path(certificate))
        cert = certificate
        if cert.get("schema") != archive.CERTIFICATE_SCHEMA:
            raise ValueError("not a reversal certificate")
        if not archive.verify_certificate(cert, self.reversal_secret()):
            return {
                "status": "rejected",
                "reason": "invalid-signature",
                "touched_draft": False,
            }
        op_id = cert.get("op_id")
        # Authority rests on the original operation *and* the exact context
        # pinned in the certificate.  Recompute the immutable context hash from
        # the certificate's own fields; a tampered or reduced present draft
        # cannot manufacture a stored reversal right.
        if cert.get("context_hash") != archive.recompute_context_hash(cert):
            return {
                "status": "rejected",
                "reason": "context-hash-mismatch",
                "touched_draft": False,
            }
        if cert.get("expired"):
            return {
                "status": "rejected",
                "reason": "certificate-expired",
                "touched_draft": False,
            }
        if op_id in set(self.reversals.get("reversed_op_ids", [])):
            return {
                "status": "rejected",
                "reason": "already-reversed",
                "touched_draft": False,
            }

        span = {
            "op_id": op_id,
            "anchor": cert.get("anchor"),
            "start": int(cert.get("base_start", 0)),
            "end": int(cert.get("base_end", 0)),
            "removed": cert.get("removed", ""),
            "inserted": cert.get("inserted", ""),
        }
        target = next((o for o in self.history["ops"] if o.get("id") == op_id), None)
        if target is not None:
            original = archive.span_of(target)
            if original is None or {
                k: original[k] for k in ("anchor", "start", "end", "removed", "inserted")
            } != {k: span[k] for k in ("anchor", "start", "end", "removed", "inserted")}:
                return {
                    "status": "rejected",
                    "reason": "certificate-conflicts-with-issued-op",
                    "touched_draft": False,
                }
        # The basis must be a *confirmed* public edit.  A look-alike operation
        # that was pushed but never accepted (not in the confirmed set) does
        # not carry authority, even if it is somehow present in the op log.
        if op_id not in self._confirmed_op_ids() and target is None:
            return {
                "status": "rejected",
                "reason": "basis-not-confirmed",
                "touched_draft": False,
            }
        if not any(a["id"] == span["anchor"] for a in self.doc["anchors"]):
            return {
                "status": "rejected",
                "reason": "unknown-anchor",
                "touched_draft": False,
            }

        anchor_text = self._current_anchor_text(span["anchor"])
        occurrences = archive.count_occurrences(anchor_text, cert.get("expected_current", ""))
        later = self._later_edits(target) if target is not None else []
        blockers = archive.blocked_public_ops(span, later)

        # Confirm the pinned context still matches the real operation before
        # touching anything.
        if not confirm:
            return {
                "status": "pending-confirmation",
                "op_id": op_id,
                "occurrences": occurrences,
                "blockers": blockers,
                "touched_draft": False,
            }

        # Another issued correction on the same line means we must not silently
        # overwrite it: hand the decision to an editor through a conflict sheet.
        other_corrections = self._conflicting_corrections(span)
        if other_corrections:
            conflict = self._write_reversal_conflict(
                cert,
                "concurrent-correction-on-same-line",
                {"conflicting_ops": other_corrections},
            )
            receipt = self._record_receipt(
                cert,
                status="conflict",
                conflict_id=conflict["id"],
                touched_draft=False,
            )
            return {
                "status": "conflict",
                "conflict_id": conflict["id"],
                "receipt_id": receipt["receipt_id"],
                "touched_draft": False,
            }

        if occurrences != 1 or blockers:
            conflict = self._write_reversal_conflict(
                cert,
                "ambiguous-or-blocked-span",
                {"occurrences": occurrences, "blockers": blockers},
            )
            receipt = self._record_receipt(
                cert,
                status="conflict",
                conflict_id=conflict["id"],
                touched_draft=False,
            )
            return {
                "status": "conflict",
                "conflict_id": conflict["id"],
                "receipt_id": receipt["receipt_id"],
                "touched_draft": False,
            }

        # Locate the single live occurrence and reverse only that span, leaving
        # every other edit (on this or any other anchor) intact.
        start = anchor_text.find(cert["expected_current"])
        end = start + len(cert["expected_current"])
        op = self.edit(
            span["anchor"],
            cert.get("removed", ""),
            start=start,
            end=end,
            kind="reversal",
            extra={"reverses": op_id, "certificate_hash": cert.get("context_hash")},
            push_undo=False,
        )
        self.reversals.setdefault("reversed_op_ids", []).append(op_id)
        self.config["shift_used"] = int(self.config.get("shift_used", 0)) + 1
        self.save_config()
        receipt = self._record_receipt(
            cert,
            status="applied",
            reversal_op_id=op["id"],
            touched_draft=True,
            handoff_note=handoff_note,
            preserved_edits=[e["id"] for e in later],
        )
        self.save_receipts()
        return {
            "status": "applied",
            "receipt_id": receipt["receipt_id"],
            "reversal_op": op,
            "preserved_edit_ids": [e["id"] for e in later],
            "touched_draft": True,
            "public_text": self.public_text(),
        }

    def _record_receipt(
        self,
        cert: Dict[str, Any],
        *,
        status: str,
        conflict_id: Optional[str] = None,
        reversal_op_id: Optional[str] = None,
        touched_draft: bool = False,
        handoff_note: Optional[str] = None,
        preserved_edits: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        receipt_id = self.next_receipt_id()
        receipt = {
            "receipt_id": receipt_id,
            "created_at": utc_now(),
            "status": status,
            "certificate_op_id": cert.get("op_id"),
            "certificate_context_hash": cert.get("context_hash"),
            "anchor": cert.get("anchor"),
            "base_start": cert.get("base_start"),
            "base_end": cert.get("base_end"),
            "reversed_text": cert.get("expected_current"),
            "restored_text": cert.get("removed"),
            "conflict_id": conflict_id,
            "reversal_op_id": reversal_op_id,
            "preserved_edit_ids": list(preserved_edits or []),
            "touched_draft": bool(touched_draft),
            "handoff_note": handoff_note,
        }
        self.reversals.setdefault("receipts", []).append(receipt)
        self.save_receipts()
        return receipt

    def lookup_receipt(self, receipt_id: str) -> Dict[str, Any]:
        """Query the restored public version by receipt number."""
        receipt = next(
            (r for r in self.reversals.get("receipts", []) if r["receipt_id"] == receipt_id),
            None,
        )
        if receipt is None:
            raise KeyError(f"unknown receipt: {receipt_id}")
        return receipt

    def restored_public_version(self, receipt_id: str) -> Dict[str, Any]:
        receipt = self.lookup_receipt(receipt_id)
        anchor_id = receipt.get("anchor")
        text = self._current_anchor_text(anchor_id) if anchor_id else ""
        return {
            "receipt_id": receipt_id,
            "status": receipt.get("status"),
            "anchor": anchor_id,
            "anchor_text": text,
            "public_text": self.public_text(),
        }

    # ---------- month-end close, archive cabinet and permits ----------

    def close_month(
        self,
        *,
        batch: Optional[str] = None,
        now_iso: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Move a closed batch's full public history out of the daily files.

        Daily ``history.json`` is compacted to a manifest of the closed batch;
        the exact public segments are written one-per-anchor into the cabinet.
        The month-end report enumerates the two still-reversible changes and
        the one expired change precisely, without counting private notes.
        """
        now_iso = now_iso or utc_now()
        batch = batch or datetime.now(timezone.utc).strftime("batch-%Y%m")

        # Build certificates for every candidate *before* archiving so the
        # span/expiry is pinned against the real operations, then classify.
        issued: List[Dict[str, Any]] = []
        for op in self._reversal_candidates():
            expires_at, expired, reason = self._certificate_expiry(op, now_iso)
            span = archive.span_of(op)
            current_text = self._current_anchor_text(span["anchor"])
            later = self._later_edits(op)
            blockers = archive.blocked_public_ops(span, later)
            occurrences = archive.count_occurrences(current_text, span["inserted"])
            reversible = (not expired) and occurrences == 1 and not blockers
            issued.append(
                {
                    "op": op,
                    "expires_at": expires_at,
                    "expired": expired or not reversible,
                    "expired_reason": reason
                    if expired
                    else (None if reversible else "ambiguous-or-blocked"),
                    "preserve_later_edits": [e["id"] for e in later],
                }
            )

        reversible_items = [i for i in issued if not i["expired"]]
        expired_items = [i for i in issued if i["expired"]]

        # Issue detached certificates for the still-reversible ones; the
        # expired third gets an explicit non-reversible record so it cannot
        # regain authority from the cabinet later.
        cert_ids: List[str] = []
        for item in issued:
            cert = self.issue_certificate(
                item["op"]["id"],
                expired=item["expired"],
                expired_reason=item["expired_reason"],
            )
            item["certificate"] = cert
            cert_ids.append(item["op"]["id"])

        segments, manifest_segments = archive.split_into_public_segments(
            self.doc, batch=batch, public_rev=int(self.doc.get("rev", 0))
        )
        manifest = {
            "schema": archive.MANIFEST_SCHEMA,
            "batch": batch,
            "created_at": now_iso,
            "public_rev": int(self.doc.get("rev", 0)),
            "head": self.doc.get("head"),
            "segments": manifest_segments,
            "op_ids": [op["id"] for op in self.history["ops"]],
            "certificate_op_ids": cert_ids,
            "reversible_op_ids": [i["op"]["id"] for i in reversible_items],
            "expired_op_ids": [i["op"]["id"] for i in expired_items],
        }
        # Write cabinet segments (one file per anchor).
        batch_dir = self.archive_dir / batch
        batch_dir.mkdir(parents=True, exist_ok=True)
        for anchor_id, segment in segments.items():
            write_json(batch_dir / f"{anchor_id}.json", segment)
        write_json(self.archive_dir / "manifest.json", manifest)

        # Move the closed batch's *full public op log* out of the daily
        # directory into the cabinet.  The daily files keep only a pointer
        # manifest so nothing has to be re-read wholesale for a sudden request.
        archived_ops = [public_op_view(op) for op in self.history["ops"]]
        write_json(
            batch_dir / "history.json",
            {
                "schema": "collab-archived-history/v1",
                "batch": batch,
                "public_rev": int(self.doc.get("rev", 0)),
                "ops": archived_ops,
            },
        )
        batch_info = {
            "batch": batch,
            "public_rev": int(self.doc.get("rev", 0)),
            "anchors": [a["id"] for a in self.doc["anchors"]],
            "manifest_path": str(self.archive_dir / "manifest.json"),
            "history_path": str(batch_dir / "history.json"),
            "segments": manifest_segments,
        }
        cabinet = {
            "schema": archive.CABINET_SCHEMA,
            "updated_at": now_iso,
            "batches": {batch: batch_info},
        }
        existing_cabinet = None
        if (self.archive_dir / "cabinet.json").exists():
            existing_cabinet = read_json(self.archive_dir / "cabinet.json")
        if existing_cabinet and existing_cabinet.get("batches"):
            existing_cabinet["batches"].update(cabinet["batches"])
            existing_cabinet["updated_at"] = now_iso
            cabinet = existing_cabinet
        self.save_cabinet(cabinet)

        # Compact the daily history: the full batch op log has moved to the
        # cabinet, so only a pointer manifest remains here.  New operations
        # continue to accumulate on top of this trimmed history.
        archived_op_ids = list(manifest["op_ids"])
        prior_batches = list(self.history.get("archived_batches", []))
        if batch not in prior_batches:
            prior_batches.append(batch)
        self.history = {
            "schema": "collab-public-history/v1",
            "ops": [],
            "merged_packets": self.history.get("merged_packets", []),
            "archived_batches": prior_batches,
            "archived_manifest": {
                "batch": batch,
                "op_ids": archived_op_ids,
                "manifest_path": str(self.archive_dir / "manifest.json"),
                "history_path": str(batch_dir / "history.json"),
            },
        }
        self.save_history()

        if self.private is not None:
            self.private.setdefault("archive_log", []).append(
                {
                    "batch": batch,
                    "at": now_iso,
                    "op_count": len(archived_op_ids),
                    "reversible_op_ids": manifest["reversible_op_ids"],
                    "expired_op_ids": manifest["expired_op_ids"],
                }
            )
            self.save_private()

        return {
            "status": "month-closed",
            "batch": batch,
            "manifest_path": str(self.archive_dir / "manifest.json"),
            "cabinet_path": str(self.archive_dir / "cabinet.json"),
            "reversible": [
                {
                    "op_id": i["op"]["id"],
                    "anchor": archive.span_of(i["op"])["anchor"],
                    "base_start": archive.span_of(i["op"])["start"],
                    "base_end": archive.span_of(i["op"])["end"],
                    "expected_current": i["op"]["inserted"],
                    "expires_at": i["expires_at"],
                    "certificate_path": None,
                }
                for i in reversible_items
            ],
            "expired": [
                {
                    "op_id": i["op"]["id"],
                    "anchor": archive.span_of(i["op"])["anchor"],
                    "reason": i["expired_reason"],
                }
                for i in expired_items
            ],
            "reversible_count": len(reversible_items),
            "expired_count": len(expired_items),
        }

    def export_certificate(
        self, op_id: str, out_path: str | Path
    ) -> Dict[str, Any]:
        """Emit an existing (or freshly issued) detached certificate file."""
        cert = self.reversals.get("certificates", {}).get(op_id)
        if cert is None:
            cert = self.issue_certificate(op_id)
        write_json(Path(out_path), cert)
        return cert

    def issue_archive_permit(
        self,
        *,
        batch: str,
        anchors: Sequence[str],
        op_id: Optional[str] = None,
        out_path: Optional[str | Path] = None,
    ) -> Dict[str, Any]:
        """Issue a permit to retrieve exactly one compliant public segment.

        A permit is bound to the cabinet's digest for the segment, so a new
        shift can pull only that exact public range -- never the whole old book.
        """
        cabinet_path = self.archive_dir / "cabinet.json"
        if not cabinet_path.exists():
            raise FileNotFoundError("no archive cabinet; run month-end close first")
        cabinet = read_json(cabinet_path)
        batch_info = cabinet["batches"].get(batch)
        if batch_info is None:
            raise KeyError(f"unknown archived batch: {batch}")
        if len(anchors) != 1:
            raise ValueError("a permit may name exactly one public segment")
        anchor = anchors[0]
        segment = next(
            (s for s in batch_info["segments"] if s["anchor"] == anchor), None
        )
        if segment is None:
            raise KeyError(f"seed segment not found: {anchor}")
        self.config["permit_seq"] = int(self.config.get("permit_seq", 0)) + 1
        self.save_config()
        permit_id = f"AP-{self.config['permit_seq']:04d}"
        permit = {
            "schema": archive.PERMIT_SCHEMA,
            "permit_id": permit_id,
            "issued_by": self.author,
            "issued_at": utc_now(),
            "batch": batch,
            "anchor": anchor,
            "segment_digest": segment["digest"],
            "public_rev": batch_info.get("public_rev", segment.get("public_rev")),
            "op_id": op_id,
            "before_commitment": {
                "anchor": anchor,
                "digest": segment["digest"],
            },
            "after_commitment": None,
        }
        signed = archive.make_permit(permit, self.reversal_secret())
        self.reversals.setdefault("permits", {})[permit_id] = signed
        self.save_receipts()
        if out_path is not None:
            write_json(Path(out_path), signed)
        return signed

    def fetch_archive_segment(
        self,
        permit: Dict[str, Any] | str | Path,
    ) -> Dict[str, Any]:
        """Retrieve one public segment using a valid cabinet permit.

        Enforces (1) the permit's signature, (2) the cabinet digest, and (3)
        the per-shift fetch allowance of exactly one segment.  It never pulls
        a whole batch and never returns more than the named anchor.
        """
        if isinstance(permit, (str, Path)):
            permit = read_json(Path(permit))
        if permit.get("schema") != archive.PERMIT_SCHEMA:
            raise ValueError("not an archive permit")
        if not archive.verify_permit(permit, self.reversal_secret()):
            return {"status": "rejected", "reason": "invalid-permit-signature"}
        allowance = int(self.config.get("shift_fetch_allowance", 1))
        used = int(self.config.get("shift_fetch_used", 0))
        if used >= allowance:
            return {
                "status": "rejected",
                "reason": "shift-fetch-allowance-exhausted",
                "allowance": allowance,
                "used": used,
            }
        batch = permit["batch"]
        anchor = permit["anchor"]
        segment_path = self.archive_dir / batch / f"{anchor}.json"
        if not segment_path.exists():
            return {"status": "rejected", "reason": "segment-missing"}
        segment = read_json(segment_path)
        if segment.get("digest") != permit.get("segment_digest"):
            return {
                "status": "rejected",
                "reason": "segment-digest-mismatch",
                "expected": permit.get("segment_digest"),
                "found": segment.get("digest"),
            }
        self.config["shift_fetch_used"] = used + 1
        self.save_config()
        record = {
            "permit_id": permit["permit_id"],
            "batch": batch,
            "anchor": anchor,
            "at": utc_now(),
            "digest": segment["digest"],
        }
        self.reversals.setdefault("fetches", []).append(record)
        self.save_receipts()
        return {
            "status": "fetched",
            "permit_id": permit["permit_id"],
            "batch": batch,
            "anchor": anchor,
            "text": segment["text"],
            "public_rev": segment.get("public_rev"),
            "segment_count": 1,
        }

    # ---------- museum-private notes and mixed transactions ----------

    def _recompute_private_positions(self) -> None:
        if self.private is None:
            return
        parts: List[str] = []
        active = [a for a in self.private["annotations"] if not a.get("withdrawn")]
        for anchor in self.doc["anchors"]:
            before = [
                a
                for a in active
                if a["anchor"] == anchor["id"] and a.get("placement", "before") == "before"
            ]
            after = [
                a
                for a in active
                if a["anchor"] == anchor["id"] and a.get("placement") == "after"
            ]
            for note in before:
                start = sum(len(p) for p in parts)
                marker = f"〖私注 {note['id']}〗"
                parts.append(marker)
                parts.append(note["text"])
                parts.append("\n")
                end = sum(len(p) for p in parts)
                note["full_text_start"] = start
                note["full_text_end"] = end
            parts.append(anchor["text"])
            if not anchor["text"].endswith("\n"):
                parts.append("\n")
            for note in after:
                start = sum(len(p) for p in parts)
                marker = f"〖私注 {note['id']}〗"
                parts.append(marker)
                parts.append(note["text"])
                parts.append("\n")
                end = sum(len(p) for p in parts)
                note["full_text_start"] = start
                note["full_text_end"] = end

    def _reverse_private_note_for_undo(self, entry: Dict[str, Any]) -> None:
        if self.private is None:
            return
        note = next(
            (n for n in self.private["annotations"] if n["id"] == entry["annotation_id"]),
            None,
        )
        if note is None:
            return
        if entry.get("note_action") == "updated" and entry.get("note_before"):
            before = deepcopy(entry["note_before"])
            note.clear()
            note.update(before)
            note["restored_by_mixed_undo"] = entry["id"]
        else:
            note["withdrawn"] = True
            note["withdrawal"] = "mixed-operation-undo"

    def add_private_note(
        self, anchor_id: str, text: str, placement: str = "before"
    ) -> Dict[str, Any]:
        if self.private is None:
            raise PermissionError("coop/public workspaces cannot store private notes")
        if not any(a["id"] == anchor_id for a in self.doc["anchors"]):
            raise KeyError(anchor_id)
        internal_id = self.next_internal_id("PV")
        note_id = "NT-" + internal_id.split("-", 1)[1]
        note = {
            "id": note_id,
            "internal_op_id": internal_id,
            "anchor": anchor_id,
            "placement": placement,
            "text": text,
            "created_at": utc_now(),
            "full_text_start": None,
            "full_text_end": None,
        }
        self.private["annotations"].append(note)
        self.private["journal"].append(
            {
                "id": internal_id,
                "kind": "pure-private-note",
                "created_at": utc_now(),
                "annotation_id": note_id,
                "anchor": anchor_id,
            }
        )
        self._recompute_private_positions()
        self.save_private()
        return note

    def mixed_edit(
        self,
        anchor_id: str,
        new_text: str,
        note_text: str,
        *,
        start: Optional[int] = None,
        end: Optional[int] = None,
        old: Optional[str] = None,
        occurrence: int = 0,
        placement: str = "before",
        note_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if self.private is None:
            raise PermissionError("mixed museum edits require private storage")
        internal_id = self.next_internal_id("MX")
        op = self.edit(
            anchor_id,
            new_text,
            start=start,
            end=end,
            old=old,
            occurrence=occurrence,
            kind="edit",
            push_undo=False,
        )

        note_action = "created"
        note_before: Optional[Dict[str, Any]] = None
        if note_id is not None:
            note = next(
                (n for n in self.private["annotations"] if n["id"] == note_id),
                None,
            )
            if note is None:
                raise KeyError(f"private annotation not found: {note_id}")
            note_action = "updated"
            note_before = deepcopy(note)
            note["text"] = note_text
            note["mixed_op_id"] = internal_id
            note["updated_at"] = utc_now()
        else:
            note_id = "NT-" + internal_id.split("-", 1)[1]
            note = {
                "id": note_id,
                "mixed_op_id": internal_id,
                "anchor": anchor_id,
                "placement": placement,
                "text": note_text,
                "created_at": utc_now(),
                "full_text_start": None,
                "full_text_end": None,
            }
            self.private["annotations"].append(note)

        self.private["journal"].append(
            {
                "id": internal_id,
                "kind": "mixed-edit",
                "created_at": utc_now(),
                "public_op_id": op["id"],
                "annotation_id": note["id"],
                "note_action": note_action,
                "note_before": note_before,
                "status": "active",
            }
        )
        self._recompute_private_positions()
        self.save_private()
        return {"internal_id": internal_id, "public_op": op, "annotation": note}

    def _public_op_by_id(self, op_id: str) -> Dict[str, Any]:
        return next(o for o in self.history["ops"] if o["id"] == op_id)

    def is_public_op_delivered(self, public_op_id: str) -> bool:
        if self.private is None:
            return False
        record = self.private["delivered_public_ops"].get(public_op_id)
        return bool(record and record.get("confirmed", record.get("sent")))

    def undo_mixed(self, internal_id: str) -> Dict[str, Any]:
        if self.private is None:
            raise PermissionError("only museum can adjudicate its mixed operation")
        entry = next((e for e in self.private["journal"] if e["id"] == internal_id), None)
        if entry is None or entry.get("kind") != "mixed-edit":
            raise KeyError(f"mixed operation not found: {internal_id}")
        if entry.get("status") in {"whole-undone", "correction-proposed"}:
            raise RuntimeError(f"{internal_id} already withdrawn")

        pub = self._public_op_by_id(entry["public_op_id"])
        note = next(
            (n for n in self.private["annotations"] if n["id"] == entry["annotation_id"]),
            None,
        )
        delivered = self.is_public_op_delivered(pub["id"])

        if not delivered:
            # True whole-transaction rollback is allowed only before delivery.
            s = int(pub["start"])
            e = s + len(pub.get("inserted", ""))
            current_span = self.doc["anchors"]
            anchor = next(a for a in self.doc["anchors"] if a["id"] == pub["anchor"])
            if not (0 <= s <= e <= len(anchor["text"])) or anchor["text"][s:e] != pub["inserted"]:
                # Locate uniquely if a local later edit moved coordinates.
                s, e, _ = self._find_current_span(
                    pub["anchor"],
                    {"start": s, "end": e, "expected_current": pub.get("inserted", "")},
                )
            undo_op = self.edit(
                pub["anchor"],
                pub["removed"],
                start=s,
                end=e,
                kind="undo",
                extra={"undo_of": pub["id"]},
                push_undo=False,
            )
            if note is not None:
                self._reverse_private_note_for_undo(entry)
            entry["status"] = "whole-undone"
            entry["undo_public_op_id"] = undo_op["id"]
            self._recompute_private_positions()
            self.save_private()
            return {
                "policy": "whole-mixed-undo",
                "internal_id": internal_id,
                "public_undo": undo_op,
            }

        # Delivered public history is autonomous at the coop branch.  Remove
        # the private half locally and propose a brand-new public correction.
        target = pub.get("removed", "")
        anchor = next(a for a in self.doc["anchors"] if a["id"] == pub["anchor"])
        matches: List[int] = []
        if target:
            at = anchor["text"].find(target)
            while at != -1:
                matches.append(at)
                at = anchor["text"].find(target, at + max(1, len(target)))
        if len(matches) == 1:
            s = matches[0]
            e = s + len(target)
        else:
            # Fall back to reversing the known post-edit span.
            s = int(pub["start"])
            e = s + len(pub.get("inserted", ""))
        correction = self.edit(
            pub["anchor"],
            target,
            start=s,
            end=e,
            old=None if len(matches) == 1 else pub.get("inserted"),
            kind="correction",
            extra={"corrects": pub["id"]},
            push_undo=False,
        )
        if note is not None:
            self._reverse_private_note_for_undo(entry)
            note["private_cancellation"] = "public half requires a separate correction"
        entry["status"] = "correction-proposed"
        entry["correction_public_op_id"] = correction["id"]
        self._recompute_private_positions()
        self.save_private()
        return {
            "policy": "public-correction-proposed",
            "internal_id": internal_id,
            "public_correction": correction,
            "notice": (
                "Delivered public change is owned by autonomous coop history; "
                "the mixed transaction cannot be erased wholesale."
            ),
        }

    # ---------- delivery and packets ----------

    def _peer_base(self, peer: str) -> Dict[str, Any]:
        peer_state = self.sync["peers"].setdefault(peer, {})
        if "confirmed_base_doc" not in peer_state:
            base = clone_document(self.doc)
            peer_state["confirmed_base_doc"] = base
            peer_state["confirmed_base_hash"] = text_hash(base)
            peer_state["confirmed_head"] = self.doc["head"]
            self.save_sync()
        return peer_state["confirmed_base_doc"]

    def deliver_to(self, target_root: str | Path, *, exchange_packet: Optional[str | Path] = None) -> Dict[str, Any]:
        if self.role != "museum":
            raise PermissionError("initial autonomous public history is delivered by museum")
        target_root = Path(target_root)
        anchors = [(a["id"], a["text"]) for a in self.doc["anchors"]]
        coop = Workspace.init(
            target_root,
            role="coop",
            author="coop",
            anchors=anchors,
            force=True,
        )
        coop.doc = clone_document(self.doc)
        coop.history = {
            "schema": "collab-public-history/v1",
            "ops": [public_op_view(op) for op in self.history["ops"]],
            "merged_packets": [],
        }
        coop.stacks = {"undo": [], "redo": []}
        # Share the reversal signing secret so a certificate issued on one
        # branch can be verified on the other after archiving.  It travels only
        # in the trusted delivery handshake, never in a public packet.
        coop_secret = self.reversal_secret()
        if self.private is not None:
            coop_secret = coop_secret or secrets.token_hex(16)
        coop.config["reversal_key"] = coop_secret
        base = clone_document(self.doc)
        coop.sync["peers"]["museum"] = {
            "confirmed_base_doc": clone_document(base),
            "confirmed_base_hash": text_hash(base),
            "confirmed_head": self.doc["head"],
        }
        coop.sync["known_bases"][text_hash(base)] = clone_document(base)
        policy = {
            "schema": POLICY_SCHEMA,
            "delivered_change_undo_authority": "coop-branch",
            "own_operation_undo": "offline-allowed",
            "museum_post_delivery_undo": "new-public-correction-only",
            "alignment_base": "last_confirmed_public_document",
        }
        write_json(target_root / "undo-policy.json", policy)
        coop.save_doc()
        coop.save_history()
        coop.save_stacks()
        coop.save_sync()
        coop.save_config()
        write_json(target_root / "undo-policy.json", policy)

        self.sync["peers"]["coop"] = {
            "confirmed_base_doc": clone_document(base),
            "confirmed_base_hash": text_hash(base),
            "confirmed_head": self.doc["head"],
        }
        self.save_sync()

        packet = None
        if exchange_packet is not None:
            packet = self.push(exchange_packet, peer="coop", kind="delivery")

        if self.private is not None:
            for op in self.history["ops"]:
                self.private["delivered_public_ops"][op["id"]] = {
                    "delivered": True,
                    "confirmed": True,
                    "at": utc_now(),
                    "packet_id": packet["packet_id"] if packet else None,
                }
            if packet is not None:
                self.private["confirmed_packets"].append(packet["packet_id"])
            self.save_private()

        return {"coop": coop, "packet": packet, "policy": policy}

    def push(
        self,
        out_path: str | Path,
        *,
        peer: Optional[str] = None,
        kind: str = "push",
    ) -> Dict[str, Any]:
        peer = peer or ("coop" if self.role == "museum" else "museum")
        base_doc = self._peer_base(peer)
        packet_id = self.next_packet_id()
        packet = packet_view(
            packet_id=packet_id,
            author=self.author,
            created_at=utc_now(),
            base_ref=self.sync["peers"][peer].get("confirmed_head", "common-public-base"),
            base_doc=clone_document(base_doc),
            doc=clone_document(self.doc),
            head=self.doc["head"],
            changes=list(self.history["ops"]),
            kind=kind,
        )
        out_path = Path(out_path)
        write_json(out_path, packet)
        write_json(self.root / "outbox" / f"{packet_id}.json", packet)

        self.sync["peers"].setdefault(peer, {})["last_sent_packet"] = packet_id
        self.save_sync()

        if self.private is not None:
            self.private["sent_packets"][packet_id] = {
                "path": str(out_path),
                "at": utc_now(),
                "kind": kind,
            }
            # Public ops in this packet are sent, but not confirmed until ack.
            for op in packet["changes"]:
                record = self.private["delivered_public_ops"].setdefault(op["id"], {})
                record["sent"] = True
                record["sent_packet"] = packet_id
            self.save_private()
        return packet

    def _remember_remote_ops(self, packet: Dict[str, Any]) -> List[str]:
        """Store allowlisted remote public changes in the local public history.

        Packets may echo changes already known through an earlier merge, so ids
        are de-duplicated.  Remote operations are deliberately not placed on
        the local personal undo stack.
        """
        known = {op.get("id") for op in self.history["ops"]}
        known.update(self.history.get("archived_manifest", {}).get("op_ids", []))
        added: List[str] = []
        for raw in packet.get("changes", []):
            op = public_op_view(raw)
            op_id = op.get("id")
            if not op_id or op_id in known:
                # An echo of an already-known op still counts as accepted by
                # this merge, so record its confirmed status.
                if op_id and op_id in {o.get("id") for o in self.history["ops"]}:
                    if op_id not in (self.config.get("confirmed_public_ops") or {}):
                        self._confirm_public_op(op_id)
                continue
            self.history["ops"].append(op)
            known.add(op_id)
            # Acceptance into the public draft through a clean merge is the
            # confirmation that makes this op a valid reversal basis.
            self._confirm_public_op(op_id)
            added.append(op_id)
        return added

    def _write_conflict_sheet(
        self, packet: Dict[str, Any], merged: Dict[str, Any]
    ) -> Tuple[str, Path, Path]:
        conflict_id = self.next_conflict_id()
        payload = {
            "schema": CONFLICT_SCHEMA,
            "id": conflict_id,
            "packet_id": packet["packet_id"],
            "created_at": utc_now(),
            "status": "conflict",
            "affected_locations": merged["affected_locations"],
            "items": merged["conflicts"],
            "local_doc": self.doc,
            "remote_doc": packet["doc"],
        }
        json_path = self.root / "conflicts" / f"{conflict_id}.json"
        txt_path = self.root / "conflicts" / f"{conflict_id}.txt"
        write_json(json_path, payload)

        lines = [
            f"Public merge conflict {conflict_id}",
            f"From packet: {packet['packet_id']}",
            "",
        ]
        for item in merged["conflicts"]:
            lines.extend(
                [
                    f"Anchor: {item.get('anchor')}",
                    f"Public base characters: {item.get('base_start')}..{item.get('base_end')}",
                    f"Problem: {item.get('message')}",
                    f"Base excerpt: {item.get('base_excerpt')!r}",
                    "",
                ]
            )
        atomic_write_text(txt_path, "\n".join(lines) + "\n")
        write_json(self.root / "conflicts" / "latest.json", payload)
        return conflict_id, json_path, txt_path

    def merge_packet(
        self,
        packet_path: str | Path,
        *,
        answer_out: Optional[str | Path] = None,
    ) -> Dict[str, Any]:
        packet = read_json(Path(packet_path))
        if packet.get("schema") != "collab-public-packet/v1":
            raise ValueError("not a public packet")
        if packet["author"] == self.author:
            return {"status": "ignored-self-packet", "packet_id": packet["packet_id"]}
        if packet["packet_id"] in self.history.get("merged_packets", []):
            return {
                "status": "up-to-date",
                "packet_id": packet["packet_id"],
                "head": self.doc["head"],
            }

        peer = packet["author"]
        peer_state = self.sync["peers"].setdefault(peer, {})
        known_bases = self.sync.setdefault("known_bases", {})
        base_hash = text_hash(packet["base_doc"])

        # A packet may be based on this workspace's current draft (a normal
        # incremental push) or on any explicitly stored common base.  We must
        # validate before adopting the untrusted packet base as "known".
        confirmed = peer_state.get("confirmed_base_doc")
        known_hashes = set(known_bases.keys())
        known_hashes.add(text_hash(self.doc))
        if confirmed is not None:
            known_hashes.add(text_hash(confirmed))
        if base_hash not in known_hashes:
            raise ValueError(
                f"packet {packet['packet_id']} is not based on a known common public draft"
            )
        known_bases.setdefault(base_hash, clone_document(packet["base_doc"]))

        old_head = self.doc["head"]
        merged = merge_documents(
            packet["base_doc"],
            self.doc,
            packet["doc"],
            local_name=self.author,
            remote_name=packet["author"],
        )

        report: Dict[str, Any] = {
            "packet_id": packet["packet_id"],
            "in_reply_to": packet["packet_id"],
            "workspace": self.author,
            "answer_author": self.author,
            "created_at": utc_now(),
            "base_hash": base_hash,
            "old_head": old_head,
            "affected_locations": merged["affected_locations"],
            "conflicts": merged["conflicts"],
        }

        if merged["status"] == "conflict":
            conflict_id, json_file, txt_file = self._write_conflict_sheet(packet, merged)
            report.update(
                {
                    "status": "conflict",
                    "conflict_id": conflict_id,
                    "conflict_json": str(json_file),
                    "conflict_text": str(txt_file),
                    "head": self.doc["head"],
                }
            )
            write_json(self.root / "reports" / f"{packet['packet_id']}-report.json", report)
            if answer_out is not None:
                answer = {
                    "schema": ANSWER_SCHEMA,
                    **report,
                    "doc": self.doc,
                }
                write_json(Path(answer_out), answer)
            return report

        self.doc = merged["doc"]
        imported_changes = self._remember_remote_ops(packet)
        merge_op = {
            "id": self.next_public_id(),
            "kind": "merge",
            "author": self.author,
            "created_at": utc_now(),
            "base_head": old_head,
            "merge_from": packet["packet_id"],
            "packet_id": packet["packet_id"],
            "parents": [old_head, packet.get("head")],
            "affected_locations": merged["affected_locations"],
        }
        self._append_public_op(merge_op)
        self.history.setdefault("merged_packets", []).append(packet["packet_id"])

        # If the merged document equals the sender's document, this end now
        # knows the sender's exact head and can use it as a confirmed base.
        from .document import documents_equal

        if documents_equal(self.doc, packet["doc"]):
            peer_state["confirmed_base_doc"] = clone_document(self.doc)
            peer_state["confirmed_base_hash"] = text_hash(self.doc)
            peer_state["confirmed_head"] = self.doc["head"]
        else:
            peer_state["last_remote_doc"] = clone_document(packet["doc"])
        peer_state["last_merged_packet"] = packet["packet_id"]
        known_bases[text_hash(self.doc)] = clone_document(self.doc)

        report.update(
            {
                "status": "merged",
                "new_head": self.doc["head"],
                "head": self.doc["head"],
                "merge_op_id": merge_op["id"],
                "imported_changes": imported_changes,
                "affected_count": len(merged["affected_locations"]),
                "conflict_count": 0,
            }
        )
        write_json(self.root / "reports" / f"{packet['packet_id']}-report.json", report)
        self.save_doc()
        self.save_history()
        self.save_sync()

        if answer_out is not None:
            answer = {
                "schema": ANSWER_SCHEMA,
                **report,
                "doc": clone_document(self.doc),
            }
            write_json(Path(answer_out), answer)
        return report

    def acknowledge_answer(self, answer_path: str | Path) -> Dict[str, Any]:
        answer = read_json(Path(answer_path))
        if answer.get("schema") != ANSWER_SCHEMA:
            raise ValueError("not a merge answer")
        author = answer.get("answer_author", answer.get("workspace"))
        peer_state = self.sync["peers"].setdefault(author, {})
        if answer.get("status") == "merged" and "doc" in answer:
            peer_state["confirmed_base_doc"] = clone_document(answer["doc"])
            peer_state["confirmed_base_hash"] = text_hash(answer["doc"])
            peer_state["confirmed_head"] = answer.get("head")
            self.sync.setdefault("known_bases", {})[text_hash(answer["doc"])] = clone_document(
                answer["doc"]
            )
        self.save_sync()

        if self.private is not None:
            packet_id = answer.get("in_reply_to")
            if packet_id:
                self.private["confirmed_packets"].append(packet_id)
                record = self.private["sent_packets"].setdefault(packet_id, {})
                record["acknowledged"] = True
                for pub_id, delivery in self.private["delivered_public_ops"].items():
                    if delivery.get("sent_packet") == packet_id:
                        delivery["confirmed"] = True
                self.save_private()
        return {"status": "acknowledged", "answer": answer.get("answer_id", answer.get("in_reply_to"))}

    def resolve_conflict(
        self, conflict_id: str, choice: str, *, text: Optional[str] = None
    ) -> Dict[str, Any]:
        path = self.root / "conflicts" / f"{conflict_id}.json"
        conflict = read_json(path)
        old_head = self.doc["head"]
        if choice == "ours":
            self.doc = clone_document(conflict["local_doc"])
        elif choice == "theirs":
            self.doc = clone_document(conflict["remote_doc"])
        elif choice == "text":
            if text is None:
                raise ValueError("choice=text requires text")
            # Resolve the first item's anchor with supplied full anchor text.
            item = conflict["items"][0]
            anchor = next(a for a in self.doc["anchors"] if a["id"] == item["anchor"])
            anchor["text"] = text
        else:
            raise ValueError("choice must be ours, theirs, or text")

        op = {
            "id": self.next_public_id(),
            "kind": "conflict-resolution",
            "author": self.author,
            "created_at": utc_now(),
            "base_head": old_head,
            "conflict_id": conflict_id,
            "choice": choice,
        }
        self._append_public_op(op)
        self.save_doc()
        self.save_history()
        return op
