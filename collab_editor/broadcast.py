"""Simulated broadcast window.

The station knows the day's real program settings: which program carries which
segment, whether a child voice is scheduled, and which substitute copy exists.
The window will only air a segment when:

* the segment belongs to one of the day's scheduled programs;
* it has an approval that is still valid for the *day's audience* and the
  trial-read scope;
* every condition the approval relied on still holds in the current script.

Anything else is replaced by an approved substitute or left silent (留白).
Every aired or blanked slot records both the program number and the stable
segment anchor, so an announcer can look up exactly which piece was used.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from .clearance import recheck_approval

BROADCAST_SCHEMA = "collab-broadcast-run/v1"


def _program_for_segment(programs: Sequence[Dict[str, Any]], anchor: str) -> Optional[Dict[str, Any]]:
    for program in programs:
        if anchor in program.get("segments", []):
            return program
    return None


def _find_approval(
    approvals: Sequence[Dict[str, Any]], anchor: str, audience: str, scope: str
) -> Optional[Dict[str, Any]]:
    for approval in approvals:
        if (
            anchor in approval["group"]
            and approval["audience"] == audience
            and approval.get("scope", "public") == scope
            and approval.get("status", "active") == "active"
        ):
            return approval
    return None


def _substitute_for(
    substitutions: Dict[str, Any], anchor: str, audience: str
) -> Optional[Dict[str, Any]]:
    entry = substitutions.get(anchor)
    if not entry:
        return None
    approved = set(entry.get("audiences", []))
    if audience in approved or "*" in approved:
        return entry
    return None


def build_run(
    *,
    day: Dict[str, Any],
    air_order: Sequence[str],
    doc: Dict[str, Any],
    approvals: Sequence[Dict[str, Any]],
    substitutions: Optional[Dict[str, Any]] = None,
    run_id: str = "run",
) -> Dict[str, Any]:
    """Produce a broadcast run record.

    ``day`` carries ``audience``, ``trial_scope``, ``child_voice`` and
    ``programs`` (each with an id and its segment anchors).
    """
    audience = day["audience"]
    scope = day.get("trial_scope", "public")
    programs = day.get("programs", [])
    substitutions = substitutions or {}
    anchors_map = {a["id"]: a["text"] for a in doc["anchors"]}

    slots: List[Dict[str, Any]] = []
    for index, anchor in enumerate(air_order):
        program = _program_for_segment(programs, anchor)
        slot: Dict[str, Any] = {
            "order": index,
            "anchor": anchor,
            "program": program["id"] if program else None,
            "requested_text": anchors_map.get(anchor),
        }
        if program is None:
            slot.update({"action": "blank", "reason": "segment not in today's programs"})
            slots.append(slot)
            continue

        approval = _find_approval(approvals, anchor, audience, scope)
        if approval is not None:
            recheck = recheck_approval(approval, doc)
            if recheck["result"] == "survives":
                slot.update(
                    {
                        "action": "air",
                        "approval_id": approval["id"],
                        "text": anchors_map.get(anchor),
                    }
                )
                slots.append(slot)
                continue

        substitute = _substitute_for(substitutions, anchor, audience)
        if substitute is not None:
            slot.update(
                {
                    "action": "substitute",
                    "approval_id": substitute.get("approval_id"),
                    "text": substitute.get("text"),
                }
            )
        else:
            slot.update(
                {
                    "action": "blank",
                    "reason": "no valid approval for today's audience/scope",
                }
            )
        slots.append(slot)

    lookup = {
        slot["anchor"]: {
            "program": slot["program"],
            "action": slot["action"],
            "approval_id": slot.get("approval_id"),
        }
        for slot in slots
    }
    return {
        "schema": BROADCAST_SCHEMA,
        "id": run_id,
        "audience": audience,
        "trial_scope": scope,
        "child_voice": day.get("child_voice", False),
        "slots": slots,
        "lookup": lookup,
    }
