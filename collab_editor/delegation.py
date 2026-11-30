"""Delegated half-sentence editing with permits, leases and a verification desk.

The recording room hands a page to an outside editor (the *delegate*) with a
temporary permit.  The permit names the person, the shift-end clock and the one
approved public anchor plus half-sentence range.  Anything the delegate returns
must land inside that range on that occurrence, and only after the verification
desk accepts it does the returned draft and permit fall into the live text
(``在用文本``).

Division of duty
----------------
* **Handover clerk** (``open_shift`` / ``issue_permit``): records this shift's
  opened-edit page, the staff shift schedule and the shift-end clock, then
  issues a permit *against the base sample that was actually sent out*.
* **Delegate** (``accept_permit`` / ``delegated_edit``): may only change words
  inside the approved half-sentence; may edit offline and undo their own writes.
* **Verification desk** (``verify_return`` / ``adjudicate``): re-checks the
  returned draft against the permit, the locked announcements and any pending
  in-museum proposal.  A returned draft is *not* live text until it passes.

The desk never rewrites a blocked proposal into another location, never skips a
pending in-museum proposal, and refuses to write silently over a half-sentence
that a locked broadcast announcement already claims.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .document import clone_document, get_anchor, resolve_span
from .merge import _strict_overlap, merge_documents, net_patches
from .privacy import PERMIT_SCHEMA, claim_view, permit_view, safe_json_dumps
from .workspace import Workspace, read_json, text_hash, utc_now, write_json

DESK_SCHEMA = "collab-delegation-desk/v1"
ACCEPTED_SCHEMA = "collab-accepted-permits/v1"

# Verdicts that leave the live text untouched and are auditable by the author.
_PARKED = {"blocked", "queued", "renegotiate", "clarify"}


def _parse(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts)
    except ValueError:
        return None


def _at_or_before(now: Optional[str], deadline: Optional[str]) -> bool:
    n, d = _parse(now or utc_now()), _parse(deadline)
    if d is None:
        return True
    if n is None:
        return False
    return n <= d


def _earlier(a: str, b: str) -> str:
    da, db = _parse(a), _parse(b)
    if da is None:
        return b
    if db is None:
        return a
    return a if da <= db else b


class DelegationError(Exception):
    """Raised when a delegation action is not permitted."""


# ---------------------------------------------------------------------------
# delegate side (any workspace that accepted a permit)
# ---------------------------------------------------------------------------


class DelegateSide:
    """A workspace that edits a page under an accepted permit."""

    def __init__(self, workspace: Workspace):
        self.ws = workspace
        self.path = workspace.root / "accepted-permits.json"
        if self.path.exists():
            self.state = read_json(self.path)
        else:
            self.state = {"schema": ACCEPTED_SCHEMA, "permits": {}, "claims": []}

    def _save(self) -> None:
        write_json(self.path, self.state)

    def rename_delegate(self, name: str) -> None:
        """Make this workspace write as the delegated person's identity.

        A received delivery is authored as ``coop``; when the same page is
        handed to an outside editor the workspace speaks under that person's
        name so the verification desk can bind the permit to the author.
        """
        self.ws.config["author"] = name
        self.ws.save_config()

    def accept_permit(self, permit: Dict[str, Any]) -> Dict[str, Any]:
        view = permit_view(permit)
        if view.get("schema") != PERMIT_SCHEMA:
            raise DelegationError("not a delegation permit")
        anchor = view.get("anchor")
        if not any(a["id"] == anchor for a in self.ws.doc["anchors"]):
            raise DelegationError(f"permit names unknown public anchor {anchor!r}")
        self.state["permits"][view["permit_id"]] = view
        self._save()
        return view

    def accepted_permit(self, permit_id: str) -> Dict[str, Any]:
        permit = self.state["permits"].get(permit_id)
        if permit is None:
            raise DelegationError(f"permit {permit_id} was never accepted here")
        return permit

    def delegated_edit(
        self,
        permit_id: str,
        new_text: str,
        *,
        start: Optional[int] = None,
        end: Optional[int] = None,
        old: Optional[str] = None,
        occurrence: int = 0,
    ) -> Dict[str, Any]:
        """Change words only inside the permit's approved half-sentence.

        The permit pins one public anchor and one half-sentence inside it.  A
        delegate may not drift into the other half-sentence (which the museum
        is editing privately) and may not hit a second identical phrase by
        mistake: the occurrence and the range are both enforced here.
        """
        permit = self.accepted_permit(permit_id)
        anchor_id = permit["anchor"]
        scope = permit["scope"]
        anchor = get_anchor(self.ws.doc, anchor_id)
        s, e, removed = resolve_span(
            anchor["text"], start=start, end=end, old=old, occurrence=occurrence
        )
        lo, hi = int(scope["start"]), int(scope["end"])
        if not (lo <= s and e <= hi):
            raise DelegationError(
                f"span [{s}:{e}) is outside the permitted half-sentence [{lo}:{hi}) "
                f"at {anchor_id}; the delegate may only change the approved words"
            )
        return self.ws.edit(anchor_id, new_text, start=s, end=e, old=removed)

    def build_claim(self, permit_id: str) -> Dict[str, Any]:
        permit = self.accepted_permit(permit_id)
        # The claim records the base this delegate actually built on (the base
        # the push will ship), not merely the value the permit asserted.
        peer_state = self.ws.sync.get("peers", {}).get("museum", {})
        base_doc = peer_state.get("confirmed_base_doc") or self.ws.doc
        claim = {
            "schema": "collab-delegation-claim/v1",
            "claim_id": f"CLM-{permit_id}-{len(self.state['claims']) + 1:04d}",
            "permit_id": permit_id,
            "delegate": self.ws.author,
            "claimed_at": utc_now(),
            "base_sample_hash": text_hash(base_doc),
            "working_doc_hash": text_hash(self.ws.doc),
        }
        _ = permit
        self.state["claims"].append(claim)
        self._save()
        return claim

    def push_with_permit(
        self,
        permit_id: str,
        out_path: str | Path,
        *,
        peer: Optional[str] = None,
    ) -> Dict[str, Any]:
        permit = self.accepted_permit(permit_id)
        claim = self.build_claim(permit_id)
        return self.ws.push(out_path, peer=peer, permit=permit, claim=claim)


# ---------------------------------------------------------------------------
# verification desk (museum side)
# ---------------------------------------------------------------------------


class DelegationDesk:
    """The verification desk and its handover clerk, attached to a museum."""

    def __init__(self, workspace: Workspace):
        self.ws = workspace
        self.path = workspace.root / "delegation.json"
        if self.path.exists():
            self.state = read_json(self.path)
        else:
            self.state = {
                "schema": DESK_SCHEMA,
                "shift": None,
                "permit_seq": 0,
                "lease_seq": 0,
                "proposal_seq": 0,
                "permits": {},
                "leases": {},
                "locked_announcements": [],
                "pending_proposals": [],
                "decisions": [],
            }

    # ----- persistence -----

    def _save(self) -> None:
        write_json(self.path, self.state)

    def _next(self, key: str, prefix: str) -> str:
        self.state[key] = int(self.state.get(key, 0)) + 1
        return f"{prefix}-{self.state[key]:04d}"

    # ----- handover clerk -----

    def open_shift(
        self,
        *,
        opened_page: str,
        schedule: Sequence[Dict[str, Any]],
        shift_end: str,
    ) -> Dict[str, Any]:
        """Record this shift's opened-edit page, staff schedule and clock."""
        shift = {
            "opened_page": opened_page,
            "schedule": [dict(entry) for entry in schedule],
            "shift_end": shift_end,
            "opened_at": utc_now(),
        }
        self.state["shift"] = shift
        self._save()
        return shift

    def _require_shift(self) -> Dict[str, Any]:
        shift = self.state.get("shift")
        if not shift:
            raise DelegationError("no shift is open; the clerk must open one first")
        return shift

    def _scheduled_until(self, delegate: str) -> Optional[str]:
        shift = self._require_shift()
        for entry in shift["schedule"]:
            if entry.get("author") == delegate or entry.get("name") == delegate:
                return entry.get("until")
        return None

    def issue_permit(
        self,
        *,
        delegate: str,
        anchor: str,
        start: int,
        end: int,
        base_sample_packet: Optional[Dict[str, Any]] = None,
        base_sample_path: Optional[str | Path] = None,
        now: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Issue a permit against the base sample that was actually sent out.

        The clerk reviews the delegated-edit commission against the sample the
        museum sent this time, then binds person + shift-end clock + public
        anchor + the approved half-sentence range into a permit that travels
        with the revised draft.
        """
        shift = self._require_shift()
        now = now or utc_now()
        until = self._scheduled_until(delegate)
        if until is None:
            raise DelegationError(f"{delegate!r} is not on this shift's schedule")
        if not _at_or_before(now, until):
            raise DelegationError(f"{delegate!r} is already past their shift end {until}")
        if not _at_or_before(now, shift["shift_end"]):
            raise DelegationError("the shift-end clock has already struck")

        if base_sample_packet is None and base_sample_path is not None:
            base_sample_packet = read_json(Path(base_sample_path))

        if base_sample_packet is not None:
            sample_doc = base_sample_packet["doc"]
            sample_ref = base_sample_packet.get("packet_id")
        else:
            # Fall back to the most recently sent packet, or the current page.
            sent = (self.ws.private or {}).get("sent_packets", {})
            sample_doc = self.ws.doc
            sample_ref = max(sent) if sent else None

        try:
            source_anchor = get_anchor(sample_doc, anchor)
        except KeyError:
            raise DelegationError(f"base sample has no anchor {anchor!r}")
        if not (0 <= start < end <= len(source_anchor["text"])):
            raise DelegationError("permit half-sentence range is outside the base sample")

        permit = {
            "schema": PERMIT_SCHEMA,
            "permit_id": self._next("permit_seq", "PMT"),
            "issued_by": self.ws.author,
            "delegate": delegate,
            "issued_at": now,
            # The permit clock expires at the earlier of the delegate's own
            # scheduled end and the overall shift-end clock.
            "shift_end": _earlier(until, shift["shift_end"]),
            "base_sample_hash": text_hash(sample_doc),
            "base_sample_ref": sample_ref,
            "anchor": anchor,
            "scope": {"start": start, "end": end},
            "scope_text": source_anchor["text"][start:end],
        }
        self.state["permits"][permit["permit_id"]] = permit
        self._save()
        return dict(permit)

    # ----- time-limited edit lease -----

    def open_lease(
        self,
        *,
        anchor: str,
        start: int,
        end: int,
        shift_end: Optional[str] = None,
        holder: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Establish a time-limited editing lease on a fragment when it is sent.

        While the lease is active, other writers' overlapping changes are held
        as inspectable queued proposals instead of being applied.
        """
        shift = self._require_shift()
        lease = {
            "lease_id": self._next("lease_seq", "LSE"),
            "anchor": anchor,
            "scope": {"start": start, "end": end},
            "holder": holder,
            "shift_end": shift_end or shift["shift_end"],
            "active": True,
            "opened_at": utc_now(),
        }
        self.state["leases"][lease["lease_id"]] = lease
        self._save()
        return dict(lease)

    def _active_leases(self, anchor: str) -> List[Dict[str, Any]]:
        return [
            lease
            for lease in self.state["leases"].values()
            if lease.get("active") and lease.get("anchor") == anchor
        ]

    def close_lease(self, lease_id: str) -> Dict[str, Any]:
        lease = self.state["leases"].get(lease_id)
        if lease is None:
            raise DelegationError(f"unknown lease {lease_id}")
        lease["active"] = False
        lease["closed_at"] = utc_now()
        self._save()
        return dict(lease)

    # ----- locked broadcast announcements -----

    def lock_announcement(self, *, anchor: str, start: int, end: int) -> Dict[str, Any]:
        """Mark a fragment as already listed in a locked broadcast announcement."""
        entry = {
            "anchor": anchor,
            "scope": {"start": start, "end": end},
            "at": utc_now(),
        }
        self.state["locked_announcements"].append(entry)
        self._save()
        return entry

    def _scope_locked(self, anchor: str, start: int, end: int) -> bool:
        for entry in self.state["locked_announcements"]:
            if entry["anchor"] != anchor:
                continue
            lo, hi = entry["scope"]["start"], entry["scope"]["end"]
            if max(lo, start) < min(hi, end) or (lo <= start and end <= hi):
                return True
        return False

    # ----- queries for inspection -----

    def pending_proposals(self) -> List[Dict[str, Any]]:
        return [p for p in self.state["pending_proposals"] if p.get("status") == "pending"]

    def proposal(self, proposal_id: str) -> Dict[str, Any]:
        for p in self.state["pending_proposals"]:
            if p["proposal_id"] == proposal_id:
                return dict(p)
        raise DelegationError(f"unknown proposal {proposal_id}")

    # ----- evaluation of a returned draft -----

    def _changes(self, base_doc: Dict[str, Any], returned_doc: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
        by_anchor: Dict[str, List[Dict[str, Any]]] = {}
        base_map = {a["id"]: a["text"] for a in base_doc["anchors"]}
        ret_map = {a["id"]: a["text"] for a in returned_doc["anchors"]}
        for anchor_id, base_text in base_map.items():
            ret_text = ret_map.get(anchor_id, base_text)
            patches = net_patches(base_text, ret_text)
            if patches:
                by_anchor[anchor_id] = patches
        return by_anchor

    def _overlaps_pending(
        self, anchor: str, patches: List[Dict[str, Any]], ignore: Optional[str]
    ) -> Optional[Dict[str, Any]]:
        for proposal in self.pending_proposals():
            if proposal["proposal_id"] == ignore or proposal["anchor"] != anchor:
                continue
            for a in patches:
                for b in proposal.get("patches", []):
                    if _strict_overlap(a, b):
                        return proposal
        return None

    def _overlaps_lease(self, anchor: str, patches: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        for lease in self._active_leases(anchor):
            lo, hi = lease["scope"]["start"], lease["scope"]["end"]
            for a in patches:
                if max(lo, a["base_start"]) < min(hi, a["base_end"]) or (
                    a["base_start"] == a["base_end"] and lo <= a["base_start"] <= hi
                ):
                    return lease
        return None

    def _evaluate(
        self,
        packet: Dict[str, Any],
        *,
        now: Optional[str],
        ignore_proposal: Optional[str] = None,
        ignore_pending_block: bool = False,
    ) -> Dict[str, Any]:
        """Decide a returned draft without mutating state or recording anything."""
        now = now or utc_now()
        permit_in = packet.get("permit") or {}
        permit = self.state["permits"].get(permit_in.get("permit_id"))
        if permit is None:
            return {"status": "blocked", "reason": "unknown-permit"}
        if packet.get("author") != permit["delegate"]:
            return {"status": "blocked", "reason": "delegate-mismatch"}
        claim = packet.get("claim") or {}
        if claim.get("permit_id") != permit["permit_id"]:
            return {"status": "blocked", "reason": "claim-permit-mismatch"}
        if claim.get("base_sample_hash") != text_hash(packet["base_doc"]):
            return {"status": "blocked", "reason": "claim-base-mismatch"}
        if not _at_or_before(now, permit["shift_end"]):
            return {"status": "blocked", "reason": "shift-ended",
                    "detail": f"draft arrived after the permit clock {permit['shift_end']}"}
        if permit.get("base_sample_hash") != text_hash(packet["base_doc"]):
            return {"status": "renegotiate", "reason": "stale-base-sample",
                    "detail": "delegate worked from a different sample than the clerk approved"}

        changes = self._changes(packet["base_doc"], packet["doc"])
        if not changes:
            return {"status": "blocked", "reason": "no-change"}

        anchor = permit["anchor"]
        lo, hi = int(permit["scope"]["start"]), int(permit["scope"]["end"])
        for anchor_id, patches in changes.items():
            if anchor_id != anchor:
                return {"status": "blocked", "reason": "changed-outside-anchor",
                        "anchor": anchor_id, "patches": patches}
            for patch in patches:
                ps, pe = patch["base_start"], patch["base_end"]
                # A point insert exactly on a boundary is allowed; a replacement
                # wholly outside the half is a hard block.
                if pe <= lo or ps >= hi:
                    return {"status": "blocked", "reason": "outside-delegated-half",
                            "anchor": anchor_id, "patches": patches,
                            "detail": f"change [{ps}:{pe}) is outside the approved half [{lo}:{hi})"}
                # A change that straddles the half boundary is genuinely
                # ambiguous: ask the delegate only about the delegated half,
                # never about the museum's other half.
                if ps < lo or pe > hi:
                    return {"status": "clarify", "reason": "boundary-ambiguity",
                            "anchor": anchor, "scope": permit["scope"],
                            "patch": patch,
                            "question": (
                                "ask the delegate only about the approved half-sentence: "
                                f"did the change [{ps}:{pe}) intend to touch "
                                f"{permit.get('scope_text')!r} at {anchor} [{lo}:{hi})?"
                            )}

        base_anchor = get_anchor(packet["base_doc"], anchor)["text"]
        if base_anchor[lo:hi] != permit.get("scope_text"):
            return {"status": "clarify", "reason": "scope-drift",
                    "anchor": anchor, "scope": permit["scope"],
                    "question": "ask the delegate only about the approved half-sentence"}

        if self._scope_locked(anchor, lo, hi):
            return {"status": "blocked", "reason": "locked-announcement",
                    "anchor": anchor, "patches": changes[anchor]}

        if not ignore_pending_block:
            pending = self._overlaps_pending(anchor, changes[anchor], ignore_proposal)
            if pending is not None:
                return {"status": "blocked", "reason": "pending-museum-proposal",
                        "anchor": anchor, "patches": changes[anchor],
                        "blocking": pending["proposal_id"]}

        lease = self._overlaps_lease(anchor, changes[anchor])
        if lease is not None and lease.get("holder") not in (None, permit["delegate"]):
            return {"status": "queued", "reason": "active-lease",
                    "anchor": anchor, "patches": changes[anchor],
                    "lease_id": lease["lease_id"]}

        merged = merge_documents(
            packet["base_doc"], self.ws.doc, packet["doc"],
            local_name=self.ws.author, remote_name=packet.get("author", "delegate"),
        )
        if merged["status"] == "conflict":
            return {"status": "renegotiate", "reason": "overlap-with-live-text",
                    "anchor": anchor, "patches": changes[anchor],
                    "conflicts": [
                        {"anchor": c["anchor"], "base_start": c["base_start"], "base_end": c["base_end"]}
                        for c in merged["conflicts"]
                    ]}
        return {"status": "applied", "merged": merged, "anchor": anchor,
                "patches": changes[anchor], "permit": permit}

    def _record_proposal(self, packet: Dict[str, Any], verdict: Dict[str, Any]) -> Dict[str, Any]:
        proposal = {
            "proposal_id": self._next("proposal_seq", "PRP"),
            "kind": "delegate-return",
            "packet": {
                "packet_id": packet.get("packet_id"),
                "author": packet.get("author"),
                "permit": permit_view(packet.get("permit")),
                "claim": claim_view(packet.get("claim")),
                "base_doc": clone_document(packet["base_doc"]),
                "doc": clone_document(packet["doc"]),
            },
            "delegate": packet.get("author"),
            "permit_id": (packet.get("permit") or {}).get("permit_id"),
            "anchor": verdict.get("anchor"),
            "patches": verdict.get("patches", []),
            "status": "pending",
            "reason": verdict.get("reason"),
            "detail": verdict.get("detail"),
            "recorded_at": utc_now(),
        }
        self.state["pending_proposals"].append(proposal)
        self._save()
        return proposal

    def verify_return(self, packet: Dict[str, Any], *, now: Optional[str] = None) -> Dict[str, Any]:
        """Re-check a returned draft against the permit and desk state.

        Only ``applied`` means the returned draft plus the permit have fallen
        into the live text.  Everything else is parked as an inspectable
        proposal and leaves the live text untouched.
        """
        verdict = self._evaluate(packet, now=now)
        if verdict["status"] == "applied":
            permit = verdict["permit"]
            applied = self._apply(packet, verdict["merged"], permit)
            return {"status": "applied", "permit_id": permit["permit_id"],
                    "affected_locations": verdict["merged"]["affected_locations"],
                    **applied}
        proposal = self._record_proposal(packet, verdict)
        result = {
            "status": verdict["status"],
            "reason": verdict["reason"],
            "detail": verdict.get("detail"),
            "proposal_id": proposal["proposal_id"],
            "anchor": verdict.get("anchor"),
        }
        # Carry any audience-specific ask (e.g. a clarify question scoped to the
        # delegated half) so it is visible without reading private material.
        if verdict.get("question"):
            result["question"] = verdict["question"]
        return result

    def _apply(self, packet: Dict[str, Any], merged: Dict[str, Any], permit: Dict[str, Any]) -> Dict[str, Any]:
        old_head = self.ws.doc["head"]
        self.ws.doc = clone_document(merged["doc"])
        imported = self.ws._remember_remote_ops(packet)
        op = {
            "id": self.ws.next_public_id(),
            "kind": "verified-delegated-merge",
            "author": self.ws.author,
            "created_at": utc_now(),
            "base_head": old_head,
            "merge_from": packet.get("packet_id"),
            "packet_id": packet.get("packet_id"),
            "permit_id": permit["permit_id"],
            "affected_locations": merged["affected_locations"],
        }
        self.ws._append_public_op(op)
        self.ws.history.setdefault("merged_packets", []).append(packet.get("packet_id"))
        from .document import documents_equal

        peer_state = self.ws.sync.setdefault("peers", {}).setdefault(packet.get("author", "delegate"), {})
        if documents_equal(self.ws.doc, packet["doc"]):
            peer_state["confirmed_base_doc"] = clone_document(self.ws.doc)
            peer_state["confirmed_base_hash"] = text_hash(self.ws.doc)
            peer_state["confirmed_head"] = self.ws.doc["head"]
        peer_state["last_merged_packet"] = packet.get("packet_id")
        self.ws.sync.setdefault("known_bases", {})[text_hash(self.ws.doc)] = clone_document(self.ws.doc)
        self.ws.save_doc()
        self.ws.save_history()
        self.ws.save_sync()
        return {"op_id": op["id"], "imported_changes": imported}

    # ----- local proposals and adjudication -----

    def propose_local_edit(
        self,
        anchor: str,
        new_text: str,
        *,
        start: Optional[int] = None,
        end: Optional[int] = None,
        old: Optional[str] = None,
        occurrence: int = 0,
    ) -> Dict[str, Any]:
        """Make an in-museum change, honouring an active lease on the fragment.

        If the fragment is leased to someone else, the change is parked as an
        inspectable queued proposal instead of being applied.
        """
        anchor_obj = get_anchor(self.ws.doc, anchor)
        s, e, removed = resolve_span(
            anchor_obj["text"], start=start, end=end, old=old, occurrence=occurrence
        )
        patch = {"base_start": s, "base_end": e, "text": new_text}
        lease = self._overlaps_lease(anchor, [patch])
        if lease is not None:
            proposal = {
                "proposal_id": self._next("proposal_seq", "PRP"),
                "kind": "local",
                "anchor": anchor,
                "patches": [patch],
                "new_text": new_text,
                "status": "pending",
                "reason": "active-lease",
                "lease_id": lease["lease_id"],
                "recorded_at": utc_now(),
            }
            self.state["pending_proposals"].append(proposal)
            self._save()
            return {"status": "queued", "proposal_id": proposal["proposal_id"],
                    "lease_id": lease["lease_id"]}
        return self.ws.edit(anchor, new_text, start=s, end=e, old=removed)

    def _resolve_proposal(self, proposal_id: str, status: str) -> None:
        for proposal in self.state["pending_proposals"]:
            if proposal["proposal_id"] == proposal_id:
                proposal["status"] = status
                proposal["resolved_at"] = utc_now()
                self._save()
                return
        raise DelegationError(f"unknown proposal {proposal_id}")

    def _mark_superseded_local(
        self, anchor: Optional[str], patches: List[Dict[str, Any]]
    ) -> List[str]:
        """Record which pending in-museum proposals were ordered after the delegate.

        These are *kept* (status ``superseded`` — inspectable) rather than
        silently dropped, satisfying "cannot skip the pending in-museum
        proposal".
        """
        kept: List[str] = []
        for proposal in self.state["pending_proposals"]:
            if proposal["status"] != "pending" or proposal.get("kind") != "local":
                continue
            if anchor is not None and proposal["anchor"] != anchor:
                continue
            if any(_strict_overlap(a, b) for a in patches for b in proposal.get("patches", [])):
                proposal["status"] = "superseded"
                proposal["superseded_by_decision"] = True
                proposal["resolved_at"] = utc_now()
                kept.append(proposal["proposal_id"])
        self._save()
        return kept

    def adjudicate(self, proposal_id: str, choice: str) -> Dict[str, Any]:
        """Order authority decides precedence; it may not drop the museum side.

        ``choice`` is ``accept-delegate`` or ``reject-delegate``.  Accepting a
        returned draft still keeps the in-museum proposal's record intact; the
        blocked proposal may not be silently converted into a different place.
        """
        proposal = self.proposal(proposal_id)
        if choice not in {"accept-delegate", "reject-delegate"}:
            raise DelegationError("choice must be accept-delegate or reject-delegate")
        decision = {"proposal_id": proposal_id, "choice": choice, "decided_at": utc_now()}

        if choice == "accept-delegate":
            if proposal.get("kind") == "local":
                # A queued local proposal is simply applied now.
                if proposal["status"] != "pending":
                    raise DelegationError("proposal is already resolved")
                patch = proposal["patches"][0]
                op = self.ws.edit(
                    proposal["anchor"], proposal["new_text"],
                    start=patch["base_start"], end=patch["base_end"],
                )
                self._resolve_proposal(proposal_id, "applied")
                self.state["decisions"].append(decision)
                self._save()
                return {"decision": decision, "verdict": {"status": "applied", "op_id": op["id"]}}
            # A parked delegate return: ignore this proposal when re-evaluating
            # so it does not block itself, and let authority's precedence waive
            # the pending in-museum block.  The museum proposal record is kept
            # (never dropped), merely marked superseded by order.
            self._resolve_proposal(proposal_id, "accepted")
            kept = self._mark_superseded_local(proposal["anchor"], proposal.get("patches", []))
            packet = proposal["packet"]
            verdict = self._evaluate(
                packet, now=None, ignore_proposal=proposal_id, ignore_pending_block=True
            )
            if verdict["status"] == "applied":
                applied = self._apply(packet, verdict["merged"], verdict["permit"])
                decision["applied_op_id"] = applied["op_id"]
                decision["museum_proposals_kept"] = kept
                self.state["decisions"].append(decision)
                self._save()
                return {"decision": decision,
                        "verdict": {"status": "applied",
                                    "affected_locations": verdict["merged"]["affected_locations"]}}
            self.state["decisions"].append(decision)
            self._save()
            return {"decision": decision,
                    "verdict": {"status": verdict["status"], "reason": verdict.get("reason")}}

        self._resolve_proposal(proposal_id, "rejected")
        self.state["decisions"].append(decision)
        self._save()
        return {"decision": decision, "verdict": {"status": "rejected"}}


def render_permit(permit: Dict[str, Any]) -> str:
    """Human-readable permit slip written to a blank page."""
    return safe_json_dumps(permit_view(permit))
