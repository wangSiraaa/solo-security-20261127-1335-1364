"""Dual-audience (public vs rehearsal) script theater.

The editor parent (编辑器父版本) owns a single *public master* (社外公本).  Two
consumer groups read it at different visibility:

* the **public version / public recitation group** (公众版) must never see
  rehearsal-only material, nor any trace that such material exists -- no
  numbering gaps, no "this role name was changed" edit sheet;
* the **in-house rehearsal group** (馆内排练组) sees the same public text *plus*
  extra role-identity hints.  Those hints are ordinary public-layer text, yet
  stay secret from the public version.

One sentence of design: a single ordered schedule of ``splice``/``withdraw``
events, each tagged with a ``target`` audience; a surface is produced by
replaying only the events visible to it from a shared base.  Leakage is
therefore allowlist-shaped by construction -- a public render never even
iterates a rehearsal event.

Visibility rules
----------------
* A ``splice`` with ``target=public`` (or ``all``) feeds both groups.
* A ``splice`` with ``target=rehearsal`` feeds only the rehearsal group.
* A ``withdraw`` is *local*: it is visible only to the exact group it names and
  never spreads to the other group (``组内的撤回不天然扩散``).  It is stored as a
  **forward reversal** -- a new append that undoes the target's effect on that
  group's copy -- so later operations keep their original order and an
  already-released broadcast stays independently verifiable.

Locality
--------
* ``<root>/editor``    -- trusted parent.  Private master semantics (scheme A)
  and the full schedule.  Mode 0700/0600.
* ``<root>/public``    -- public group's daily directory.  Public surface only.
* ``<root>/rehearsal`` -- rehearsal group's daily directory.  Public + rehearsal.
"""
from __future__ import annotations

import hashlib
import os
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .document import render_public
from .privacy import safe_json_dumps, scan_for_leaks
from .scopes import TARGET_ALL, TARGET_PUBLIC, TARGET_REHEARSAL, normalize_target
from .workspace import atomic_write_text, read_json, write_json

THEATER_SCHEMA = "collab-theater/v1"
TICKET_SCHEMA = "collab-edit-order-ticket/v1"
RELEASE_SCHEMA = "collab-release/v1"
SURFACES = (TARGET_PUBLIC, TARGET_REHEARSAL)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _text_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _visible_on(target: str, surface: str) -> bool:
    """May a *splice* tagged ``target`` be replayed on ``surface``?"""
    target = normalize_target(target)
    if target == TARGET_ALL or target == TARGET_PUBLIC:
        return True  # both groups read the public layer
    return surface == TARGET_REHEARSAL  # rehearsal-only


def _event_visible(ev: Dict[str, Any], surface: str) -> bool:
    if ev["kind"] == "withdraw":
        # Local: only the named group sees / applies it.  No spreading.
        return ev["target"] == surface
    return _visible_on(ev["target"], surface)


def _anchor_visible(anchor: Dict[str, Any], surface: str) -> bool:
    return surface == TARGET_REHEARSAL or anchor.get("scope", "public") == "public"


def _unique_replace(text: str, removed: str, inserted: str, after: Optional[str] = None) -> str:
    """Replace a uniquely-occurring token, or insert after a unique token.

    Offsets are deliberately avoided: the public and rehearsal surfaces may
    have diverged text, so a free-floating offset would mean different things on
    each.  A stable, unique ``removed``/``after`` token replays identically on
    any surface.  Ambiguity is refused rather than guessed.
    """
    needle = removed if removed else after
    if needle is not None and needle != "":
        positions: List[int] = []
        at = text.find(needle)
        while at != -1:
            positions.append(at)
            at = text.find(needle, at + max(1, len(needle)))
        if len(positions) != 1:
            raise ValueError(
                f"replay token {needle!r} occurs {len(positions)} times; need exactly one"
            )
        pos = positions[0]
        if removed:
            return text[:pos] + inserted + text[pos + len(removed) :]
        anchor_end = pos + len(after)
        return text[:anchor_end] + inserted + text[anchor_end:]
    # No token at all: append.
    return text + inserted


class Theater:
    """Ordered, dual-surface collaborative script with auditable tickets."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.config_path = self.root / "editor" / "theater.json"
        if not self.config_path.exists():
            raise FileNotFoundError(f"not a theater workspace: {self.root}")
        self.state = read_json(self.config_path)

    # ------------------------------------------------------------------ setup
    @classmethod
    def init(
        cls,
        root: str | Path,
        *,
        anchors: Sequence[Tuple[str, str, str]],
        author: str = "editor",
        force: bool = False,
    ) -> "Theater":
        """Create a theater.

        ``anchors`` is a sequence of ``(label, scope, text)``.  ``scope`` is
        ``public`` (both groups) or ``rehearsal`` (rehearsal group only).  The
        stored id is qualified as ``<scope>:<label>`` so two anchors that share
        the human label ``序言`` never cross-authorize.
        """
        root = Path(root)
        if (root / "editor" / "theater.json").exists() and not force:
            raise FileExistsError(f"theater already exists: {root}")
        editor = root / "editor"
        editor.mkdir(parents=True, exist_ok=True)
        _chmod_dir(editor, 0o700)

        base_anchors: List[Dict[str, Any]] = []
        seen: set[str] = set()
        for label, scope, text in anchors:
            scope = scope if scope in SURFACES else TARGET_PUBLIC
            qualified = f"{scope}:{label}"
            if qualified in seen:
                raise ValueError(f"duplicate qualified anchor {qualified}")
            seen.add(qualified)
            base_anchors.append(
                {"id": qualified, "label": label, "scope": scope, "text": text}
            )
        if not base_anchors:
            raise ValueError("at least one anchor is required")

        state = {
            "schema": THEATER_SCHEMA,
            "author": author,
            "created_at": utc_now(),
            "base_anchors": base_anchors,
            "events": [],
            "seq": 0,
            "release_seq": 0,
            "releases": {},
        }
        theater = cls.__new__(cls)
        theater.root = root
        theater.config_path = editor / "theater.json"
        theater.state = state
        theater.save()
        theater.hand_over()
        return theater

    def save(self) -> None:
        write_json(self.config_path, self.state, mode=0o600)
        _chmod_dir(self.config_path.parent, 0o700)

    # --------------------------------------------------------------- helpers
    @property
    def author(self) -> str:
        return self.state["author"]

    def _base(self) -> List[Dict[str, Any]]:
        return self.state["base_anchors"]

    def anchor_scope(self, qualified_id: str) -> str:
        for anchor in self._base():
            if anchor["id"] == qualified_id:
                return anchor.get("scope", "public")
        raise KeyError(qualified_id)

    def _next_event_id(self) -> str:
        self.state["seq"] += 1
        return f"EV-{self.state['seq']:04d}"

    def _visible_events(self, surface: str) -> List[Dict[str, Any]]:
        return [ev for ev in self.state["events"] if _event_visible(ev, surface)]

    # --------------------------------------------------------------- editing
    def change(
        self,
        anchor: str,
        *,
        removed: str = "",
        inserted: str = "",
        after: Optional[str] = None,
        target: str = TARGET_PUBLIC,
        by: Optional[str] = None,
        note: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Append a splice event to the shared schedule.

        ``target`` chooses the audience: ``public`` (both groups) or
        ``rehearsal`` (rehearsal group only, secret from the public version).
        The event is validated against every surface that will replay it, so an
        ambiguous token is rejected up front.
        """
        target = normalize_target(target)
        scope = self.anchor_scope(anchor)
        if target in (TARGET_PUBLIC, TARGET_ALL) and scope != "public":
            raise PermissionError(
                f"anchor {anchor} is rehearsal-scope; a shared/public change cannot name it"
            )
        event: Dict[str, Any] = {
            "id": self._next_event_id(),
            "kind": "splice",
            "target": target,
            "anchor": anchor,
            "removed": removed,
            "inserted": inserted,
            "after": after,
            "by": by or self.author,
            "at": utc_now(),
        }
        if note:
            event["note"] = note
        self.state["events"].append(event)
        for surface in SURFACES:
            if _event_visible(event, surface):
                self._render(surface)  # fail fast on ambiguity
        self.save()
        return event

    def assign_role(
        self,
        anchor: str,
        name: str,
        *,
        removed: str = "",
        after: Optional[str] = None,
        by: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Exclusive rehearsal-only role-identity hint.

        A rehearsal-target splice.  The public surface never replays it and the
        public *ticket* never lists it, so neither the name nor a "the name was
        changed" edit sheet can reach the public version.
        """
        if self.anchor_scope(anchor) != "rehearsal":
            raise PermissionError("role-identity hints must live on a rehearsal-scope anchor")
        return self.change(
            anchor,
            removed=removed,
            inserted=name,
            after=after,
            target=TARGET_REHEARSAL,
            by=by,
            note="role-identity-hint",
        )

    def withdraw(self, event_id: str, *, target: str = TARGET_PUBLIC, by: Optional[str] = None) -> Dict[str, Any]:
        """Withdraw an earlier splice on exactly one group's copy.

        Stored as a *forward reversal*: a new event that undoes the original
        splice's effect on this group's copy only.  It does not propagate into
        the other group; aligning the other group would be a separate, explicit
        act.  Because nothing earlier is deleted, later operations keep their
        order and past releases stay verifiable.
        """
        target = normalize_target(target)
        if target not in SURFACES:
            raise ValueError("a withdrawal must target exactly one group")
        original = next(
            (ev for ev in self.state["events"] if ev["id"] == event_id), None
        )
        if original is None or original["kind"] != "splice":
            raise KeyError(f"withdrawable splice not found: {event_id}")
        # The reversal swaps inserted/removed at the same anchor.  It is only
        # valid on a surface whose copy currently contains the inserted text;
        # otherwise the withdrawal would be reversing something it cannot see.
        if not _event_visible(original, target):
            raise PermissionError(
                f"event {event_id} is not visible on the {target} group; nothing to withdraw there"
            )
        event: Dict[str, Any] = {
            "id": self._next_event_id(),
            "kind": "withdraw",
            "target": target,
            "withdraws": event_id,
            "by": by or self.author,
            "at": utc_now(),
            "reversal": {
                "anchor": original["anchor"],
                "removed": original["inserted"],
                "inserted": original["removed"],
                "after": original.get("after"),
            },
        }
        self.state["events"].append(event)
        self._render(target)  # fail fast if the reversal token is not unique
        self.save()
        return event

    # ------------------------------------------------------------- rendering
    @staticmethod
    def _effective_splice(ev: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Return the splice payload an event applies, or ``None``."""
        if ev["kind"] == "splice":
            return ev
        if ev["kind"] == "withdraw":
            return ev.get("reversal")
        return None

    def _render(self, surface: str) -> Dict[str, Any]:
        surface = normalize_target(surface)
        if surface not in SURFACES:
            raise ValueError("render exactly one surface")
        anchors = [deepcopy(a) for a in self._base() if _anchor_visible(a, surface)]
        by_id = {a["id"]: a for a in anchors}
        for ev in self.state["events"]:
            if not _event_visible(ev, surface):
                continue
            payload = self._effective_splice(ev)
            if payload is None:
                continue
            target_anchor = by_id.get(payload["anchor"])
            if target_anchor is None:
                continue
            target_anchor["text"] = _unique_replace(
                target_anchor["text"],
                payload["removed"],
                payload["inserted"],
                payload.get("after"),
            )
        text = render_public({"anchors": anchors}) if anchors else ""
        return {"surface": surface, "anchors": anchors, "text": text}

    def surface_doc(self, surface: str) -> Dict[str, Any]:
        rendered = self._render(surface)
        return {
            "schema": "collab-anchored-document/v1",
            "head": self.state["events"][-1]["id"] if self.state["events"] else "genesis",
            "rev": len(self.state["events"]),
            "anchors": rendered["anchors"],
        }

    def surface_text(self, surface: str) -> str:
        return self._render(surface)["text"]

    # --------------------------------------------------------------- tickets
    def ticket(self, surface: str) -> Dict[str, Any]:
        """Independently-auditable edit-order ticket (修订单) for one target.

        The ticket carries everything needed to replay its own surface in
        isolation: its visible base anchors, its visible events renumbered
        contiguously from 1, and the result text plus a hash.  The public ticket
        contains no rehearsal event, no numbering gap, and no cross-scope
        reference -- so an auditor holding only the public ticket cannot infer
        the rehearsal group's history.
        """
        surface = normalize_target(surface)
        if surface not in SURFACES:
            raise ValueError("a ticket is bound to exactly one target scope")

        base = [deepcopy(a) for a in self._base() if _anchor_visible(a, surface)]
        visible = self._visible_events(surface)
        prefix = "T-PUB" if surface == TARGET_PUBLIC else "T-REH"
        remap = {ev["id"]: f"{prefix}-{i:04d}" for i, ev in enumerate(visible, start=1)}

        ticket_events: List[Dict[str, Any]] = []
        for ev in visible:
            item: Dict[str, Any] = {
                "id": remap[ev["id"]],
                "kind": ev["kind"],
                "target": ev["target"],
                "by": ev.get("by"),
                "at": ev.get("at"),
            }
            if ev["kind"] == "splice":
                item.update(
                    {
                        "anchor": ev["anchor"],
                        "removed": ev["removed"],
                        "inserted": ev["inserted"],
                        "after": ev.get("after"),
                    }
                )
                if ev.get("note"):
                    item["note"] = ev["note"]
            else:  # withdraw: emit the concrete reversal, never a cross-scope ref
                reversal = ev.get("reversal") or {}
                item.update(
                    {
                        "anchor": reversal.get("anchor"),
                        "removed": reversal.get("removed"),
                        "inserted": reversal.get("inserted"),
                        "after": reversal.get("after"),
                    }
                )
                if ev["withdraws"] in remap:
                    item["withdraws"] = remap[ev["withdraws"]]
            ticket_events.append(item)

        rendered = self._render(surface)
        return {
            "schema": TICKET_SCHEMA,
            "target": surface,
            "base_anchors": base,
            "events": ticket_events,
            "text": rendered["text"],
            "text_hash": _text_hash(rendered["text"]),
            "created_at": utc_now(),
            "consecutive_ids": [e["id"] for e in ticket_events],
        }

    @staticmethod
    def verify_ticket(ticket: Dict[str, Any]) -> Dict[str, Any]:
        """Recompute a ticket's text from its own contents and check the hash.

        This is the ``可独查`` property: verification uses *only* the ticket, so
        each target scope is audited without the other's data.
        """
        if ticket.get("schema") != TICKET_SCHEMA:
            raise ValueError("not an edit-order ticket")
        anchors = [deepcopy(a) for a in ticket.get("base_anchors", [])]
        by_id = {a["id"]: a for a in anchors}
        # Each ticket event already carries the concrete splice payload it
        # applies (a withdrawal carries its reversal), so replay is a simple
        # in-order fold with no need to resolve references.
        for ev in ticket.get("events", []):
            if ev.get("removed") is None and ev.get("inserted") is None and ev.get("after") is None:
                continue  # malformed / no-op entry
            anchor = by_id.get(ev["anchor"])
            if anchor is None:
                raise ValueError(f"ticket references unknown anchor {ev['anchor']}")
            anchor["text"] = _unique_replace(
                anchor["text"], ev["removed"], ev["inserted"], ev.get("after")
            )
        text = render_public({"anchors": anchors}) if anchors else ""
        ids = [e["id"] for e in ticket.get("events", [])]
        prefix = "T-PUB" if ticket.get("target") == TARGET_PUBLIC else "T-REH"
        expected = [f"{prefix}-{i:04d}" for i in range(1, len(ids) + 1)]
        ok = (
            ids == expected
            and _text_hash(text) == ticket.get("text_hash")
            and text == ticket.get("text")
        )
        return {"ok": ok, "text": text, "text_hash": _text_hash(text), "event_count": len(ids)}

    def add_anchor(
        self,
        label: str,
        scope: str,
        text: str,
        *,
        by: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Add a brand-new page/anchor to the shared base (试填一页新台词).

        Both groups inherit it through their own daily directories at the next
        ``hand_over``; the public group only ever sees it if ``scope`` is
        ``public``.
        """
        scope = scope if scope in SURFACES else TARGET_PUBLIC
        qualified = f"{scope}:{label}"
        if any(a["id"] == qualified for a in self._base()):
            raise ValueError(f"anchor already exists: {qualified}")
        anchor = {"id": qualified, "label": label, "scope": scope, "text": text, "by": by or self.author}
        self._base().append(anchor)
        self.save()
        return anchor

    def countersign(self, surface: str) -> Dict[str, Any]:
        """会签: authorize a target's ticket with a signature hash."""
        ticket = self.ticket(surface)
        return {
            "kind": "countersign",
            "target": surface,
            "ticket_text_hash": ticket["text_hash"],
            "signature": _text_hash(safe_json_dumps(ticket)),
            "authorized_ids": ticket["consecutive_ids"],
        }

    def authorize_anchor(self, surface: str, qualified_id: str) -> bool:
        """May ``qualified_id`` enter ``surface``?

        Guards the ``序言`` collision: an authorization naming ``public:序言``
        never authorizes ``rehearsal:序言``, and a rehearsal-only anchor never
        enters the public version.
        """
        surface = normalize_target(surface)
        try:
            scope = self.anchor_scope(qualified_id)
        except KeyError:
            return False
        if surface == TARGET_PUBLIC:
            return scope == "public"
        return True

    def checkout(self, surface: str) -> Dict[str, Any]:
        """领稿: hand a group its current draft plus a starting ticket."""
        surface = normalize_target(surface)
        return {
            "kind": "checkout",
            "target": surface,
            "draft_text": self.surface_text(surface),
            "ticket": self.ticket(surface),
            "at": utc_now(),
        }

    def rework(self, surface: str) -> Dict[str, Any]:
        """返修: report what changed since this group's last release."""
        surface = normalize_target(surface)
        releases = self._releases_for(surface)
        if not releases:
            base_text = render_public(
                {"anchors": [a for a in self._base() if _anchor_visible(a, surface)]}
            )
            baseline = "genesis"
        else:
            base_text = releases[-1]["text"]
            baseline = releases[-1]["release_id"]
        current = self.surface_text(surface)
        return {
            "kind": "rework",
            "target": surface,
            "since": baseline,
            "changed": current != base_text,
            "current_ticket": self.ticket(surface),
        }

    # -------------------------------------------------------------- releases
    def _releases_for(self, surface: str) -> List[Dict[str, Any]]:
        return [
            rel
            for rel in sorted(self.state["releases"].values(), key=lambda r: r["seq"])
            if rel["target"] == surface
        ]

    def release(self, surface: str, *, cut_label: Optional[str] = None) -> Dict[str, Any]:
        """Freeze an immutable release cut (发布切点) for one surface.

        The recitation booth records the release id; ``recite`` always returns
        this frozen text -- never a silent re-slice of a moved surface.
        """
        surface = normalize_target(surface)
        if surface not in SURFACES:
            raise ValueError("surface must be public or rehearsal")
        ticket = self.ticket(surface)
        prior = self._releases_for(surface)
        self.state["release_seq"] += 1
        release_id = f"{'PUBREL' if surface == TARGET_PUBLIC else 'REHREL'}-{self.state['release_seq']:04d}"
        record = {
            "schema": RELEASE_SCHEMA,
            "release_id": release_id,
            "seq": self.state["release_seq"],
            "target": surface,
            "cut_label": cut_label or release_id,
            "text": ticket["text"],
            "text_hash": ticket["text_hash"],
            "ticket": ticket,
            "prev_release": prior[-1]["release_id"] if prior else None,
            "frozen": True,
            "at": utc_now(),
        }
        self.state["releases"][release_id] = record
        self.save()
        return record

    def recite(self, release_id: str) -> Dict[str, Any]:
        """Return the frozen playable text for a release (朗诵上屏).

        Verifies the stored ticket still reproduces the stored text, then
        returns exactly that text.  It does not re-render the live surface, so
        no text can be silently cut between release and recitation.
        """
        record = self.state["releases"].get(release_id)
        if record is None:
            raise KeyError(release_id)
        check = self.verify_ticket(record["ticket"])
        if not check["ok"] or check["text_hash"] != record["text_hash"]:
            raise AssertionError(f"release {release_id} no longer verifies")
        return {
            "release_id": release_id,
            "target": record["target"],
            "playable_text": record["text"],
            "text_hash": record["text_hash"],
            "verified": True,
        }

    def check_previous(self, release_id: str) -> Dict[str, Any]:
        """查上一个实际发行件: verify chain and delta against the prior release."""
        record = self.state["releases"].get(release_id)
        if record is None:
            raise KeyError(release_id)
        prev_id = record.get("prev_release")
        if prev_id is None:
            return {"release_id": release_id, "prev_release": None, "changed": True, "chain_ok": True}
        prev = self.state["releases"].get(prev_id)
        if prev is None:
            return {"release_id": release_id, "prev_release": prev_id, "chain_ok": False}
        return {
            "release_id": release_id,
            "prev_release": prev_id,
            "chain_ok": prev["target"] == record["target"],
            "changed": prev["text"] != record["text"],
            "prev_hash": prev["text_hash"],
            "hash": record["text_hash"],
        }

    # ---------------------------------------------------------------- schemes
    def _splice_counts(self) -> Dict[str, int]:
        shared = [
            ev for ev in self.state["events"] if ev["kind"] == "splice" and ev["target"] != TARGET_REHEARSAL
        ]
        rehearsal = [
            ev for ev in self.state["events"] if ev["kind"] == "splice" and ev["target"] == TARGET_REHEARSAL
        ]
        withdraws = [ev for ev in self.state["events"] if ev["kind"] == "withdraw"]
        return {
            "shared_changes": len(shared),
            "rehearsal_only_changes": len(rehearsal),
            "withdrawals": len(withdraws),
        }

    def scheme_a(self) -> Dict[str, Any]:
        """Scheme A: one private master semantics; per-group tickets derived.

        The parent keeps the single full schedule and *derives* each group's
        text/ticket by filtering to that group's scope from the confirmed
        common base.  Nothing is copied between groups.
        """
        surfaces: Dict[str, Any] = {}
        for surface in SURFACES:
            ticket = self.ticket(surface)
            check = self.verify_ticket(ticket)
            if not check["ok"]:
                raise AssertionError(f"scheme A ticket failed verification for {surface}")
            surfaces[surface] = {"text": ticket["text"], "text_hash": ticket["text_hash"], "ticket": ticket}
        counts = self._splice_counts()
        return {
            "scheme": "A",
            "surfaces": surfaces,
            "cost": {
                **counts,
                "carry_forward_units": counts["shared_changes"],
                "independent_redo_units": counts["rehearsal_only_changes"],
                "handover_records": 0,
            },
        }

    def scheme_b(self) -> Dict[str, Any]:
        """Scheme B: independent per-group histories + handover clerk.

        Each group replays only its own events from the common base.  When a
        shared change appears, the handover clerk observes it, approves it, then
        aligns it into the other group's independent history.  A local
        withdrawal is acknowledged but **not** aligned (``组内的撤回不天然扩散``).
        Rehearsal-only changes are observed only by the rehearsal group.

        This reconstructs text independently and must equal scheme A: same
        audience scope, same wording order, same playable text.
        """
        handover: List[Dict[str, Any]] = []
        for ev in self.state["events"]:
            if ev["kind"] == "splice" and ev["target"] != TARGET_REHEARSAL:
                handover.append(
                    {
                        "event": ev["id"],
                        "observed_by": TARGET_PUBLIC,
                        "approved_by": "handover-clerk",
                        "aligned_to": TARGET_REHEARSAL,
                    }
                )
            elif ev["kind"] == "withdraw":
                handover.append(
                    {
                        "event": ev["id"],
                        "observed_by": ev["target"],
                        "approved_by": "handover-clerk",
                        "aligned_to": None,
                        "note": "local-withdrawal-not-spread",
                    }
                )

        # Independent replays using only each group's own visible history.
        public_text = self._replay(TARGET_PUBLIC)
        rehearsal_text = self._replay(TARGET_REHEARSAL)
        counts = self._splice_counts()
        return {
            "scheme": "B",
            "surfaces": {
                TARGET_PUBLIC: {"text": public_text, "event_count": len(self._visible_events(TARGET_PUBLIC))},
                TARGET_REHEARSAL: {"text": rehearsal_text, "event_count": len(self._visible_events(TARGET_REHEARSAL))},
            },
            "handover": handover,
            "cost": {
                **counts,
                "carry_forward_units": counts["shared_changes"] + len(handover),
                "independent_redo_units": counts["rehearsal_only_changes"],
                "handover_records": len(handover),
            },
        }

    def _replay(self, surface: str) -> str:
        """Replay one group's visible history from the common base, in order."""
        anchors = [deepcopy(a) for a in self._base() if _anchor_visible(a, surface)]
        by_id = {a["id"]: a for a in anchors}
        for ev in self._visible_events(surface):
            payload = self._effective_splice(ev)
            if payload is None:
                continue
            anchor = by_id.get(payload["anchor"])
            if anchor is None:
                continue
            anchor["text"] = _unique_replace(
                anchor["text"], payload["removed"], payload["inserted"], payload.get("after")
            )
        return render_public({"anchors": anchors}) if anchors else ""

    def scorecard(self) -> Dict[str, Any]:
        """返稿成绩: resumption-cost comparison of the two schemes.

        Both schemes yield the same playable text.  The *data cost* of the next
        shift carrying shared changes forward differs from independently redoing
        them, and scheme B -- with its handover clerk -- costs more to resume.
        """
        a = self.scheme_a()
        b = self.scheme_b()
        agree = {
            "public": a["surfaces"][TARGET_PUBLIC]["text"] == b["surfaces"][TARGET_PUBLIC]["text"],
            "rehearsal": a["surfaces"][TARGET_REHEARSAL]["text"] == b["surfaces"][TARGET_REHEARSAL]["text"],
        }
        return {
            "schemes_agree": agree,
            "playable_text": {
                TARGET_PUBLIC: a["surfaces"][TARGET_PUBLIC]["text"],
                TARGET_REHEARSAL: a["surfaces"][TARGET_REHEARSAL]["text"],
            },
            "cost": {
                "A": a["cost"],
                "B": b["cost"],
                "carry_forward_differs_from_redo": (
                    a["cost"]["carry_forward_units"] != a["cost"]["independent_redo_units"]
                ),
                "scheme_b_costs_more_to_resume": (
                    b["cost"]["handover_records"] > a["cost"]["handover_records"]
                ),
            },
        }

    # -------------------------------------------------------------- handover
    def hand_over(self) -> Dict[str, Any]:
        """Materialize both groups' daily-use directories (交接).

        The public directory receives only the public surface; the rehearsal
        directory receives the full surface.  A privacy audit over the public
        directory must stay clean.
        """
        written: Dict[str, Any] = {}
        for surface, dirname in ((TARGET_PUBLIC, "public"), (TARGET_REHEARSAL, "rehearsal")):
            group_dir = self.root / dirname
            group_dir.mkdir(parents=True, exist_ok=True)
            doc = self.surface_doc(surface)
            write_json(group_dir / "doc.json", doc)
            atomic_write_text(group_dir / "public.txt", self.surface_text(surface) + "\n")
            write_json(group_dir / "history.json", self._surface_history(surface))
            (group_dir / "tickets").mkdir(exist_ok=True)
            write_json(group_dir / "tickets" / f"{surface}-ticket.json", self.ticket(surface))
            (group_dir / "releases").mkdir(exist_ok=True)
            for rel in self._releases_for(surface):
                write_json(group_dir / "releases" / f"{rel['release_id']}.json", rel)
            written[dirname] = {
                "text": self.surface_text(surface),
                "anchor_ids": [a["id"] for a in doc["anchors"]],
            }
        return written

    def _surface_history(self, surface: str) -> Dict[str, Any]:
        """Per-surface history with contiguous public numbering (no gaps)."""
        prefix = "PUB" if surface == TARGET_PUBLIC else "REH"
        visible = self._visible_events(surface)
        remap = {ev["id"]: f"{prefix}-{i:04d}" for i, ev in enumerate(visible, start=1)}
        ops: List[Dict[str, Any]] = []
        for ev in visible:
            op: Dict[str, Any] = {
                "id": remap[ev["id"]],
                "kind": ev["kind"],
                "target": ev["target"],
                "by": ev.get("by"),
                "at": ev.get("at"),
            }
            if ev["kind"] == "splice":
                op.update(
                    {
                        "anchor": ev["anchor"],
                        "removed": ev["removed"],
                        "inserted": ev["inserted"],
                        "after": ev.get("after"),
                    }
                )
            else:  # withdraw: materialized reversal, local only
                reversal = ev.get("reversal") or {}
                op.update(
                    {
                        "anchor": reversal.get("anchor"),
                        "removed": reversal.get("removed"),
                        "inserted": reversal.get("inserted"),
                        "after": reversal.get("after"),
                        "withdraws": remap.get(ev["withdraws"]),
                    }
                )
            ops.append(op)
        return {
            "schema": "collab-public-history/v1",
            "surface": surface,
            "next_seq": len(ops) + 1,
            "ops": ops,
        }

    def audit(self, canaries: Sequence[str] = ()) -> List[Dict[str, str]]:
        """Scan the public group directory for rehearsal-token leakage."""
        return scan_for_leaks([self.root / "public"], list(canaries))


def _chmod_dir(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass
