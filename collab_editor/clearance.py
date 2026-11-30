"""Clearance binding for broadcast scripts.

An approval ("窄批准") is *frozen to a stable segment anchor*, never to a text
string, so two byte-identical sentences still carry independent decisions.
Each approval records the explicit conditions the reviewers relied on and the
audience / trial-read scope it was granted for.

Re-checking a revision against an approval is deliberately asymmetric:

* an unrelated added paragraph, or a non-decision copy edit that leaves every
  declared condition untouched, keeps the approval reusable;
* deleting or replacing a declared condition (for example dropping "在场时")
  invalidates it, even when the remaining syllables are identical.

Clearance artifacts contain only public script metadata (anchors, condition
tokens, audience, status).  They never carry the museum-private reason a line
was changed, so a program vendor cannot reverse-engineer the motive from them.
"""
from __future__ import annotations

import hashlib
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .document import document_anchors_map
from .merge import net_patches

APPROVAL_SCHEMA = "collab-approval/v1"
CLEARANCE_SCHEMA = "collab-clearance-set/v1"
ASSURANCE_SCHEMA = "collab-assurance/v1"

# Only these fields are allowed to leave the museum as a clearance artifact.
APPROVAL_PUBLIC_KEYS = (
    "schema",
    "id",
    "anchor",
    "group",
    "reviewed",
    "reviewed_hash",
    "conditions",
    "audience",
    "scope",
    "reviewers",
    "status",
    "issued_head",
)


def _hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Revisions: compare two documents by stable anchor, reusing the merge hunk
# machinery so approvals bind to the same character intervals the merger
# reports as truly merged or withdrawn public words.
# ---------------------------------------------------------------------------


def revision_between(base_doc: Dict[str, Any], new_doc: Dict[str, Any]) -> Dict[str, Any]:
    base = document_anchors_map(base_doc)
    new = document_anchors_map(new_doc)
    changes: Dict[str, Dict[str, Any]] = {}
    for anchor_id, base_text in base.items():
        if anchor_id not in new:
            changes[anchor_id] = {"removed": True, "hunks": []}
            continue
        new_text = new[anchor_id]
        if new_text != base_text:
            changes[anchor_id] = {
                "removed": False,
                "hunks": net_patches(base_text, new_text),
            }
    added = [anchor_id for anchor_id in new if anchor_id not in base]
    return {"changes": changes, "added_anchors": added, "base": base, "new": new}


# ---------------------------------------------------------------------------
# Narrow approvals
# ---------------------------------------------------------------------------


def make_approval(
    approval_id: str,
    *,
    anchor: str,
    doc: Dict[str, Any],
    group: Optional[Sequence[str]] = None,
    conditions: Optional[Sequence[Dict[str, str]]] = None,
    audience: str,
    scope: str = "public",
    reviewers: Optional[Dict[str, str]] = None,
    issued_head: Optional[str] = None,
) -> Dict[str, Any]:
    """Bind a reviewer's approval to a segment anchor and its conditions.

    ``conditions`` is a list of ``{"anchor": <id>, "token": <public substring>}``.
    Every token must currently appear exactly once in the reviewed text, which
    is what makes the condition checkable later.
    """
    anchors = document_anchors_map(doc)
    group_ids = list(group) if group else [anchor]
    if anchor not in group_ids:
        group_ids = [anchor] + group_ids
    for anchor_id in group_ids:
        if anchor_id not in anchors:
            raise KeyError(f"approval group names unknown anchor: {anchor_id}")

    reviewed = {anchor_id: anchors[anchor_id] for anchor_id in group_ids}
    normalized_conditions: List[Dict[str, str]] = []
    for condition in conditions or []:
        cond = {"anchor": condition["anchor"], "token": condition["token"]}
        if cond["anchor"] not in reviewed:
            raise ValueError(
                f"condition anchor {cond['anchor']} is outside approval group"
            )
        if reviewed[cond["anchor"]].count(cond["token"]) != 1:
            raise ValueError(
                f"condition {cond['token']!r} must appear exactly once in "
                f"{cond['anchor']} to be checkable"
            )
        normalized_conditions.append(cond)

    return {
        "schema": APPROVAL_SCHEMA,
        "id": approval_id,
        "anchor": anchor,
        "group": group_ids,
        "reviewed": reviewed,
        "reviewed_hash": {a: _hash(t) for a, t in reviewed.items()},
        "conditions": normalized_conditions,
        "audience": audience,
        "scope": scope,
        "reviewers": dict(reviewers or {}),
        "status": "active",
        "issued_head": issued_head,
    }


def _hunk_touches_token(hunk: Dict[str, Any], token_start: int, token_end: int) -> bool:
    start, end = hunk["base_start"], hunk["base_end"]
    if start == end:  # point insertion
        return token_start < start < token_end
    return max(start, token_start) < min(end, token_end)


def recheck_approval(approval: Dict[str, Any], current_doc: Dict[str, Any]) -> Dict[str, Any]:
    """Diff the reviewed snapshot against the current document.

    An anchor that carries no declared condition is treated as one whole
    implicit condition: any change to it is a decision change.  An anchor with
    declared conditions is only invalidated by a change that touches one of
    those tokens; other edits there are non-decision copy edits.
    """
    current = document_anchors_map(current_doc)
    invalidated_conditions: List[Dict[str, Any]] = []
    missing_anchors: List[str] = []
    reasons: List[str] = []
    copy_edits: List[str] = []

    for anchor_id in approval["group"]:
        if anchor_id not in current:
            missing_anchors.append(anchor_id)
            reasons.append(f"segment {anchor_id} removed")
    if missing_anchors:
        return _result(approval, True, invalidated_conditions, missing_anchors, reasons, copy_edits)

    conditioned = {c["anchor"] for c in approval["conditions"]}

    # Implicit conditions: group anchors that declare no token are strict.
    for anchor_id in approval["group"]:
        if anchor_id in conditioned:
            continue
        if current[anchor_id] != approval["reviewed"][anchor_id]:
            invalidated_conditions.append(
                {"anchor": anchor_id, "token": None, "implicit": True}
            )
            reasons.append(f"reviewed segment {anchor_id} changed (no condition declared)")

    for condition in approval["conditions"]:
        anchor_id = condition["anchor"]
        token = condition["token"]
        reviewed_text = approval["reviewed"][anchor_id]
        current_text = current[anchor_id]
        token_start = reviewed_text.find(token)
        hunks = net_patches(reviewed_text, current_text) if current_text != reviewed_text else []

        touched = False
        if token_start != -1:
            token_end = token_start + len(token)
            touched = any(_hunk_touches_token(h, token_start, token_end) for h in hunks)
        still_present = current_text.count(token) == 1
        if touched or not still_present:
            invalidated_conditions.append({"anchor": anchor_id, "token": token})
            reasons.append(f"condition {token!r} changed at {anchor_id}")

    # Changes outside every declared condition are non-decision copy edits.
    bad_anchors = {c["anchor"] for c in invalidated_conditions}
    for anchor_id in approval["group"]:
        if current[anchor_id] != approval["reviewed"][anchor_id]:
            if anchor_id not in bad_anchors:
                copy_edits.append(anchor_id)

    invalid = bool(invalidated_conditions)
    return _result(approval, invalid, invalidated_conditions, missing_anchors, reasons, copy_edits)


def rebind_approval(approval: Dict[str, Any], current_doc: Dict[str, Any]) -> Dict[str, Any]:
    """Re-bind a surviving narrow approval to the current text ("逐处核绑定").

    Callers must have already confirmed the approval survives; this refreshes
    the reviewed snapshot so the next copy edit is measured from the version
    actually accepted, not the original review.
    """
    from copy import deepcopy

    current = document_anchors_map(current_doc)
    rebound = deepcopy(approval)
    for anchor_id in rebound["group"]:
        rebound["reviewed"][anchor_id] = current[anchor_id]
        rebound["reviewed_hash"][anchor_id] = _hash(current[anchor_id])
    return rebound


def _result(
    approval: Dict[str, Any],
    invalid: bool,
    invalidated_conditions: List[Dict[str, str]],
    missing_anchors: List[str],
    reasons: List[str],
    copy_edits: List[str],
) -> Dict[str, Any]:
    return {
        "approval_id": approval["id"],
        "result": "invalidated" if invalid else "survives",
        "status": "invalidated" if invalid else "active",
        "group": list(approval["group"]),
        "audience": approval["audience"],
        "scope": approval.get("scope"),
        "invalidated_conditions": invalidated_conditions,
        "missing_anchors": missing_anchors,
        "copy_edited_anchors": copy_edits,
        "reasons": reasons,
    }


def recheck_clearance(
    approvals: Sequence[Dict[str, Any]], current_doc: Dict[str, Any]
) -> Dict[str, Any]:
    results = [recheck_approval(a, current_doc) for a in approvals]
    invalidated = [r for r in results if r["result"] == "invalidated"]
    return {
        "schema": "collab-clearance-recheck/v1",
        "results": results,
        "invalidated": invalidated,
        "rereview_count": len(invalidated),
        "survives": len(results) - len(invalidated),
    }


def shared_conditions(approvals: Sequence[Dict[str, Any]]) -> Dict[Tuple[str, str], List[str]]:
    """Conditions that more than one approval depends on (a shared premise)."""
    owners: Dict[Tuple[str, str], List[str]] = {}
    for approval in approvals:
        for condition in approval["conditions"]:
            key = (condition["anchor"], condition["token"])
            owners.setdefault(key, []).append(approval["id"])
    return {key: ids for key, ids in owners.items() if len(ids) > 1}


def to_clearance_set(
    approvals: Sequence[Dict[str, Any]],
    *,
    clearance_id: str = "clearance",
) -> Dict[str, Any]:
    """Allowlisted, counterpart-readable clearance artifact."""
    public = []
    for approval in approvals:
        view = {key: approval[key] for key in APPROVAL_PUBLIC_KEYS if key in approval}
        # Conditions and group are public text metadata; never private reasons.
        public.append(view)
    return {"schema": CLEARANCE_SCHEMA, "id": clearance_id, "approvals": public}


# ---------------------------------------------------------------------------
# Alternative strategy: a full assurance scoped to one official broadcast copy
# ---------------------------------------------------------------------------


def make_assurance(
    assurance_id: str,
    doc: Dict[str, Any],
    *,
    audience: str,
    scope: str = "public",
    anchors: Optional[Iterable[str]] = None,
    dependencies: Optional[Sequence[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Full guarantee over one official broadcast copy.

    ``dependencies`` names cross-anchor premises: ``consumer`` depends on a
    ``token`` inside ``premise``.  Recording them means a change to the shared
    premise forces the (text-unchanged) consumer back to review, so a full
    assurance cannot silently air an unverified condition change.
    """
    anchors_map = document_anchors_map(doc)
    covered = list(anchors) if anchors is not None else list(anchors_map)
    return {
        "schema": ASSURANCE_SCHEMA,
        "id": assurance_id,
        "audience": audience,
        "scope": scope,
        "boundary": covered,
        "covered": {anchor_id: _hash(anchors_map[anchor_id]) for anchor_id in covered},
        "dependencies": [dict(dep) for dep in dependencies or []],
        "premise_snapshot": {
            dep["premise"]: anchors_map.get(dep["premise"], "")
            for dep in dependencies or []
        },
    }


def recheck_assurance(
    assurance: Dict[str, Any], current_doc: Dict[str, Any]
) -> Dict[str, Any]:
    """Untouched anchors keep their prior review; changed anchors need rereview.

    A consumer anchor is forced back to review either because its own text
    changed or because a declared shared premise beneath it changed.
    """
    current = document_anchors_map(current_doc)
    changed: List[str] = []
    reasons: List[str] = []
    for anchor_id, digest in assurance["covered"].items():
        if anchor_id not in current or _hash(current[anchor_id]) != digest:
            changed.append(anchor_id)
            reasons.append(f"{anchor_id} text changed")

    for dep in assurance.get("dependencies", []):
        premise = dep["premise"]
        token = dep["token"]
        consumer = dep["consumer"]
        old_text = assurance.get("premise_snapshot", {}).get(premise, "")
        new_text = current.get(premise, "")
        token_start = old_text.find(token)
        touched = True
        if token_start != -1:
            hunks = net_patches(old_text, new_text) if new_text != old_text else []
            token_end = token_start + len(token)
            touched = any(_hunk_touches_token(h, token_start, token_end) for h in hunks)
            touched = touched or new_text.count(token) != 1
        if touched and consumer not in changed:
            changed.append(consumer)
            reasons.append(f"shared premise {token!r} at {premise} changed for {consumer}")

    unchanged = [a for a in assurance["boundary"] if a not in changed]
    return {
        "assurance_id": assurance["id"],
        "result": "survives" if not changed else "needs-rereview",
        "changed_anchors": changed,
        "unchanged_anchors": unchanged,
        "reasons": reasons,
        "rereview_count": len(changed),
    }
