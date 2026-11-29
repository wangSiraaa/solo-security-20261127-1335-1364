"""Independent reading room with its own case numbers and access ledger.

The reading room is deliberately *not* the issuing desk.  Its case numbers
(``C4``/``C5``/``C9``), the post each belongs to, the item class each case
permits, and its local entry log are its own facts.  A warrant presented at the
reading-room intake is only honoured after it has been checked against those
facts and after the issuing desk has confirmed the original duty holder really
held that post on that shift.

Each physical room owns its own :class:`CaseDesk` (its own pages) and its own
:class:`AccessLedger` (hash-chained, append-only).  Every room entry, accept,
reject, pending ("待补") and reassignment is an event in that ledger, so after
the machine is restarted both the supervisor and the substitute can recover the
outcome for the *same* warrant and the *same* page version, and see why an item
was left pending.

Version/attribution rules (chosen to make a promised historical page actually
redeemable in the room that kept it, while limiting later content):

* every page version records the post it was created under
  (``post_at_creation``);
* reassignment moves the case's *current* post but leaves existing page bytes
  untouched ("外室的旧页未被换走");
* a disclosure without a prior grant requires the page to be the current
  version *and* still belong to the case's current post *and* that post to be
  the warrant post;
* a prior *accepted* grant for that exact page version at this room survives a
  later reassignment: the promised historical page is still redeemable there,
  but only that page — new content at the new post is never disclosed under the
  old warrant.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Sequence

from .canonical import canonical_bytes, sha256_bytes
from .sealer import TestSealer
from .warrant import verify_warrant


class AccessError(RuntimeError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _atomic_write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def page_digest(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


class AccessLedger:
    """Append-only, hash-chained judgement log for one reading room."""

    def __init__(self, path: str | os.PathLike[str], *, clock: Callable[[], str] = utc_now):
        self.path = Path(path)
        self.clock = clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.touch()

    def append(self, event_type: str, **fields: Any) -> Dict[str, Any]:
        prev = "sha256:GENESIS"
        seq = 1
        if self.path.exists():
            with self.path.open("r", encoding="utf-8") as f:
                lines = [line for line in f if line.strip()]
            seq = len(lines) + 1
            if lines:
                prev = json.loads(lines[-1]).get("event_hash", prev)
        event = {"seq": seq, "time": self.clock(), "event": event_type, "prev_hash": prev}
        event.update(fields)
        event["event_hash"] = sha256_bytes(canonical_bytes(event))
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return event

    def events(self, event_types: Sequence[str] | None = None) -> List[Dict[str, Any]]:
        wanted = set(event_types) if event_types is not None else None
        out: List[Dict[str, Any]] = []
        if not self.path.exists():
            return out
        with self.path.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                ev = json.loads(line)
                if wanted is None or ev.get("event") in wanted:
                    out.append(ev)
        return out

    def verify(self) -> Dict[str, Any]:
        prev = "sha256:GENESIS"
        count = 0
        if not self.path.exists():
            return {"events": 0, "tip": prev, "valid": True}
        with self.path.open("r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, 1):
                if not line.strip():
                    continue
                ev = json.loads(line)
                if ev.get("prev_hash") != prev:
                    raise AccessError(f"access ledger prev_hash mismatch at line {lineno}")
                claimed = ev.pop("event_hash", None)
                actual = sha256_bytes(canonical_bytes(ev))
                ev["event_hash"] = claimed
                if claimed != actual:
                    raise AccessError(f"access ledger event hash mismatch at line {lineno}")
                prev = claimed
                count += 1
        return {"events": count, "tip": prev, "valid": True}


class CaseDesk:
    """One reading room's own case numbers and page versions.

    Each page carries ``post_at_creation`` so a later reassignment cannot
    rewrite where an old page came from.
    """

    SCHEMA = "duty-tape.case-desk/v1"

    def __init__(self, path: str | os.PathLike[str], *, clock: Callable[[], str] = utc_now):
        self.path = Path(path)
        self.clock = clock
        if not self.path.exists():
            _atomic_write_json(self.path, {"schema": self.SCHEMA, "cases": {}})

    def _state(self) -> Dict[str, Any]:
        return _load_json(self.path, {"schema": self.SCHEMA, "cases": {}})

    def register_case(
        self,
        case_id: str,
        *,
        post: str,
        item_class: str,
        registered_by: str,
        note: str = "",
    ) -> Dict[str, Any]:
        state = self._state()
        if case_id in state["cases"]:
            raise AccessError(f"case {case_id!r} already registered")
        state["cases"][case_id] = {
            "case_id": case_id,
            "post": post,
            "initial_post": post,
            "item_class": item_class,
            "registered_by": registered_by,
            "registered_at": self.clock(),
            "note": note,
            "versions": [],
            "current_version": None,
            "reassignments": [],
        }
        _atomic_write_json(self.path, state)
        return state["cases"][case_id]

    def add_page(self, case_id: str, *, text: str, added_by: str) -> Dict[str, Any]:
        state = self._state()
        case = state["cases"].get(case_id)
        if case is None:
            raise AccessError(f"unknown case {case_id!r}")
        version = len(case["versions"]) + 1
        page = {
            "version": version,
            "digest": page_digest(text),
            "text": text,
            "post_at_creation": case["post"],
            "added_at": self.clock(),
            "added_by": added_by,
        }
        case["versions"].append(page)
        case["current_version"] = version
        _atomic_write_json(self.path, state)
        return page

    def reassign(self, case_id: str, *, to_post: str, by: str, note: str = "") -> Dict[str, Any]:
        """Move the case's current post.  Existing page bytes are untouched."""
        state = self._state()
        case = state["cases"].get(case_id)
        if case is None:
            raise AccessError(f"unknown case {case_id!r}")
        old = case["post"]
        case["post"] = to_post
        case["reassignments"].append(
            {
                "from": old,
                "to": to_post,
                "at": self.clock(),
                "by": by,
                "note": note,
                "current_version_at_move": case.get("current_version"),
            }
        )
        _atomic_write_json(self.path, state)
        return case

    def case(self, case_id: str) -> Dict[str, Any] | None:
        return self._state()["cases"].get(case_id)

    def version(self, case_id: str, version: int) -> Dict[str, Any] | None:
        case = self.case(case_id)
        if case is None:
            return None
        for page in case["versions"]:
            if page["version"] == version:
                return page
        return None

    def current_version(self, case_id: str) -> Dict[str, Any] | None:
        case = self.case(case_id)
        if case is None or case.get("current_version") is None:
            return None
        return self.version(case_id, case["current_version"])

    def current_post(self, case_id: str) -> str | None:
        case = self.case(case_id)
        return None if case is None else case["post"]


class ReadingRoom:
    """Intake endpoint and access ledger for one physical reading room."""

    def __init__(
        self,
        *,
        room_id: str,
        desk: CaseDesk,
        access_log_path: str | os.PathLike[str],
        sealer: TestSealer | None = None,
        clock: Callable[[], str] = utc_now,
    ):
        self.room_id = room_id
        self.desk = desk
        self.sealer = sealer or TestSealer()
        self.clock = clock
        self.ledger = AccessLedger(access_log_path, clock=clock)

    # ----------------------------------------------------------- entry log
    def log_entry(self, *, person_id: str, at: str | None = None, note: str = "") -> Dict[str, Any]:
        return self.ledger.append(
            "room_entry", room_id=self.room_id, person_id=person_id,
            entered_at=at or self.clock(), note=note,
        )

    def has_entered(self, person_id: str) -> bool:
        return any(
            ev.get("person_id") == person_id
            for ev in self.ledger.events({"room_entry"})
        )

    # ---------------------------------------------------------- reassign
    def reassign_case(self, case_id: str, *, to_post: str, by: str, note: str = "") -> Dict[str, Any]:
        case = self.desk.reassign(case_id, to_post=to_post, by=by, note=note)
        version_at_move = case["reassignments"][-1]["current_version_at_move"]
        self.ledger.append(
            "case_reassigned",
            room_id=self.room_id,
            case_id=case_id,
            to_post=to_post,
            version_at_move=version_at_move,
            by=by,
            note=note,
        )
        return case

    # ----------------------------------------------------------- lookups
    def latest_judgement(
        self, *, warrant_digest: str, case_id: str, version: int | None
    ) -> Dict[str, Any] | None:
        """The newest accept/reject/pending for this exact warrant+case+version."""
        latest = None
        for ev in self.ledger.events({"access_accepted", "access_rejected", "access_pending"}):
            if (
                ev.get("warrant_digest") == warrant_digest
                and ev.get("case_id") == case_id
                and ev.get("version") == version
            ):
                if latest is None or ev["seq"] > latest["seq"]:
                    latest = ev
        return latest

    def _previous_grant(self, warrant_digest: str, case_id: str, version: int) -> Dict[str, Any] | None:
        found = None
        for ev in self.ledger.events({"access_accepted"}):
            if (
                ev.get("warrant_digest") == warrant_digest
                and ev.get("case_id") == case_id
                and ev.get("version") == version
            ):
                found = ev
        return found

    def _accepted_for_warrant(self, warrant_digest: str) -> List[Dict[str, Any]]:
        return [
            ev
            for ev in self.ledger.events({"access_accepted"})
            if ev.get("warrant_digest") == warrant_digest
        ]

    # ------------------------------------------------------------ intake
    def intake(
        self,
        *,
        warrant: Dict[str, Any],
        desk_verdict: Dict[str, Any],
        person_id: str,
        case_id: str,
        version: int | None = None,
        want_current: bool = False,
        recorded_at: str | None = None,
        note: str = "",
    ) -> Dict[str, Any]:
        """Present a real case number at this room's usual intake.

        ``desk_verdict`` is the issuing desk's cross-check that the original
        duty holder truly held the post on that shift.  Nothing here trusts a
        bare case number, a same-named post, or the word "issued".
        """
        payload = verify_warrant(self.sealer, warrant)
        wd = payload["warrant_digest"]
        recorded_at = recorded_at or self.clock()
        case = self.desk.case(case_id)

        # Best-effort resolve the page version up front so every judgement --
        # including a case-level pending -- carries the same version label the
        # parties will look the item up by after a restart.  Hard validation
        # (missing page, unpinned version, etc.) still happens further down.
        if version is None:
            pins0 = payload.get("page_pins") or []
            pinned0 = [p for p in pins0 if p.get("case_id") == case_id]
            if len(pinned0) == 1:
                version = int(pinned0[0]["version"])
            elif want_current:
                cur0 = self.desk.current_version(case_id) if case else None
                if cur0 is not None:
                    version = cur0["version"]

        def _record(kind: str, code: str, detail: str, **extra: Any) -> Dict[str, Any]:
            ev = self.ledger.append(
                kind,
                room_id=self.room_id,
                warrant_digest=wd,
                warrant_id=payload["warrant_id"],
                person_id=person_id,
                case_id=case_id,
                version=version,
                code=code,
                detail=detail,
                recorded_at=recorded_at,
                note=note,
                **extra,
            )
            out = {"decision": kind.split("_", 1)[1], "code": code, "detail": detail, "event": ev}
            out.update(extra)
            return out

        # 1. Validity window ("当班"/撤销时点).
        if payload.get("valid_from") and recorded_at < payload["valid_from"]:
            return _record("access_rejected", "warrant_not_yet_valid", "warrant not valid yet")
        if payload.get("valid_until") and recorded_at > payload["valid_until"]:
            return _record("access_rejected", "warrant_expired", "warrant validity window has passed")

        # 2. The case must exist at this room.
        if case is None:
            return _record("access_rejected", "unknown_case", f"case {case_id!r} is not registered at {self.room_id}")

        # 3. The delegated person must be the warrant delegate and have entered
        #    this very room.  A late entry receipt is a *pending* state, not a
        #    permanent rejection: the party can return after it is recorded.
        if person_id != payload["delegate_person_id"]:
            return _record("access_rejected", "wrong_delegate",
                           f"warrant delegates {payload['delegate_person_id']}, not {person_id}")
        if not self.has_entered(person_id):
            return _record(
                "access_pending", "awaiting_entry",
                f"{person_id} has no local entry record at {self.room_id} yet",
                evidence={"entry_required": True, "room_id": self.room_id},
            )

        # 4. The issuing desk must confirm the original duty holder really held
        #    this post on this shift.  A copied shift table is not confirmation.
        if not desk_verdict.get("verified"):
            return _record("access_rejected", "duty_not_verified",
                           "issuing desk could not confirm the original duty holder at this post")
        if desk_verdict.get("original_post") != payload["post"]:
            return _record("access_rejected", "post_mismatch",
                           f"desk confirmed {desk_verdict.get('original_post')!r}, "
                           f"warrant is for {payload['post']!r}")

        # 5. Item class must be within the warrant.
        if case["item_class"] not in payload["item_classes"]:
            return _record("access_rejected", "item_class_out_of_scope",
                           f"case class {case['item_class']!r} not in warrant classes "
                           f"{payload['item_classes']}")

        # 6. Case whitelist / per-case custodian approval (C9).
        if payload["mode"] == "case_specific" and case_id not in payload["case_whitelist"]:
            # The class is in scope but this case was not named up front.  The
            # supervisor could amend the warrant, so this is a pending item, not
            # a hard rejection ("只能登记待办").
            return _record(
                "access_pending", "needs_warrant_amendment",
                f"{case_id} is not named in this case-specific warrant; "
                "supervisor amendment required",
                evidence={"case_whitelist": payload["case_whitelist"], "mode": payload["mode"]},
            )
        if case["item_class"] == "approval_required":
            if payload["mode"] != "case_specific":
                return _record(
                    "access_pending", "needs_custodian_approval",
                    f"{case_id} needs per-case supervisor approval; an open warrant cannot grant it",
                    evidence={"item_class": "approval_required", "mode": payload["mode"]},
                )
            if desk_verdict.get("approved_case") != case_id:
                return _record(
                    "access_pending", "needs_custodian_approval",
                    f"supervisor has not filed approval for {case_id}",
                    evidence={"item_class": "approval_required", "approved_case": None},
                )

        # 7. Resolve the exact page version.  An explicit page pin in the
        #    warrant ("一个明确页版") forbids substituting another version.
        pins = payload.get("page_pins") or []
        if pins:
            pinned = [p for p in pins if p.get("case_id") == case_id]
            if not pinned:
                return _record("access_rejected", "page_not_pinned",
                               f"{case_id} is not pinned in this warrant")
            if version is None:
                if want_current and len(pinned) == 1:
                    version = int(pinned[0]["version"])
                elif len(pinned) == 1:
                    version = int(pinned[0]["version"])
                else:
                    return _record("access_rejected", "version_unspecified",
                                   "this warrant pins several versions; name one explicitly")
        if version is None:
            if not want_current:
                return _record("access_rejected", "version_unspecified",
                               "a concrete page version (or an explicit current request) is required")
            cur = self.desk.current_version(case_id)
            if cur is None:
                return _record("access_rejected", "no_page", f"{case_id} has no page yet")
            version = cur["version"]

        page = self.desk.version(case_id, version)
        if page is None:
            return _record("access_rejected", "unknown_version",
                           f"{case_id} has no page version {version}")
        if pins:
            pin = next((p for p in pins if p.get("case_id") == case_id and int(p["version"]) == version), None)
            if pin is None:
                return _record("access_rejected", "version_not_pinned",
                               f"{case_id} v{version} is not the pinned page version")
            if pin.get("digest") != page["digest"]:
                return _record("access_rejected", "page_digest_changed",
                               f"{case_id} v{version} bytes no longer match the signed page")

        # 8. Decide whether this exact page may be disclosed.
        page_post = page["post_at_creation"]
        case_post_now = case["post"]
        prior = self._previous_grant(wd, case_id, version)

        if prior is not None:
            # The promised historical page stays redeemable in the room that
            # granted it, even after the case was reassigned — but only that
            # page.  The warrant must still cover the post the page came from.
            if page_post != payload["post"]:
                return _record("access_rejected", "former_post_page_wrong_warrant",
                               f"page {case_id} v{version} was a {page_post!r} page, "
                               f"warrant covers {payload['post']!r}")
            disposition = "redeemed_prior_grant"
        else:
            # No prior grant here: only the current page of the warrant post,
            # at its current attribution, is disclosable.  A reassignment that
            # moved the case elsewhere closes disclosure of the new content
            # under the old warrant; an old page without a specific grant is
            # not obtained by case number, same-named post, or "was issued".
            if page_post != case_post_now:
                return _record(
                    "access_rejected", "former_post_page_no_grant",
                    f"page {case_id} v{version} belongs to former post {page_post!r}; "
                    f"current post is {case_post_now!r} and there is no prior grant",
                )
            if case_post_now != payload["post"]:
                return _record(
                    "access_rejected", "current_post_mismatch",
                    f"case current post is {case_post_now!r}, warrant is for {payload['post']!r}",
                )
            if version != case.get("current_version"):
                return _record("access_rejected", "not_current_version",
                               f"version {version} is not the current page of {case_id}")
            disposition = "current_page"

        # 9. One-deliverable cap ("只能取到一案").
        accepted_here = self._accepted_for_warrant(wd)
        already = [e for e in accepted_here if e.get("case_id") == case_id and e.get("version") == version]
        if not already and len(accepted_here) >= int(payload["max_items"]):
            return _record("access_rejected", "item_cap_reached",
                           f"warrant allows at most {payload['max_items']} deliverable item(s)")

        # 10. Accept: return only the allowed page.
        ev = self.ledger.append(
            "access_accepted",
            room_id=self.room_id,
            warrant_digest=wd,
            warrant_id=payload["warrant_id"],
            person_id=person_id,
            case_id=case_id,
            version=version,
            page_digest=page["digest"],
            page_post_at_grant=page_post,
            item_class=case["item_class"],
            disposition=disposition,
            recorded_at=recorded_at,
            note=note,
        )
        return {
            "decision": "accepted",
            "code": disposition,
            "case_id": case_id,
            "version": version,
            "page_digest": page["digest"],
            "page_text": page["text"],
            "page_post": page_post,
            "event": ev,
        }

    # ------------------------------------------------------------ pending
    def pending_items(self) -> List[Dict[str, Any]]:
        """Open pending items a party can look up after a restart.

        A pending item is cleared once *any* later judgement (accept/reject/
        pending) exists for the same warrant + case, regardless of version,
        because the item as a whole has then been handled.
        """
        out = []
        all_judgements = self.ledger.events(
            {"access_accepted", "access_rejected", "access_pending"}
        )
        for ev in self.ledger.events({"access_pending"}):
            later = [
                j
                for j in all_judgements
                if j["seq"] > ev["seq"]
                and j.get("warrant_digest") == ev["warrant_digest"]
                and j.get("case_id") == ev["case_id"]
            ]
            if later:
                continue
            out.append(ev)
        return out
