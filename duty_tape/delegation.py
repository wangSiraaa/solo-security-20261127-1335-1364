"""Issuing-desk side: prove the original person really held the post, then
assemble a sealed delegation warrant ("代班凭单").

The key point this module enforces is that a warrant is only ever issued from
*sealed* duty data that still shows the original person at that post on that
shift.  If the issuance source is edited so that someone else is on duty (e.g.
the on-duty person is changed to 陶), the delegation reason is unfounded and no
verdict can confirm it — the reading room must then refuse.
"""

from __future__ import annotations

import csv
import io
from typing import Any, Dict, List, Optional

from .protocol import verify_artifact
from .receiver import RecoveryTerminal
from .sealer import TestSealer
from .warrant import build_warrant


class DelegationError(RuntimeError):
    pass


def _rows(body: str) -> List[Dict[str, str]]:
    return list(csv.DictReader(io.StringIO(body)))


def find_assignment(
    artifact: Dict[str, Any],
    *,
    shift: str,
    post: str,
    date: str | None = None,
) -> Optional[Dict[str, str]]:
    """Return the duty row for (date?, shift, post) from a duty artifact.

    ``post`` is the locker/post id (e.g. ``L1`` = 甲库).  Two rows both saying
    "night" at different posts are different rows; we match the post exactly.
    """
    if artifact["header"]["kind"] != "duty":
        raise DelegationError("artifact is not a duty table")
    for row in _rows(artifact["body"]):
        if row.get("shift") != shift:
            continue
        if (row.get("locker_id") or row.get("post")) != post:
            continue
        if date is not None and row.get("date") != date:
            continue
        return row
    return None


def verify_delegation_against_duty(
    terminal: RecoveryTerminal,
    duty_artifact: Dict[str, Any],
    *,
    original_person_id: str,
    post: str,
    shift: str,
    date: str | None = None,
) -> Dict[str, Any]:
    """Check the *sealed* duty table: is ``original_person_id`` really the one
    scheduled at ``post``/``shift``?

    The verdict is deliberately about the present, authoritative table.  A
    copied roster, a same-named post, or "a warrant was issued once" are not
    substitutes.
    """
    verify_artifact(duty_artifact, terminal.sealer)
    stored = terminal.get_artifact(duty_artifact["digest"])
    if stored is None:
        raise DelegationError("duty table is not present in the terminal store")
    revoked = terminal.is_revoked(stored)

    row = find_assignment(stored, shift=shift, post=post, date=date)
    on_duty = row.get("person_id") if row else None
    verified = bool(row) and on_duty == original_person_id and not revoked
    reason = "ok"
    if revoked:
        reason = "duty table is revoked"
    elif row is None:
        reason = f"no duty row for post {post!r} shift {shift!r}"
    elif on_duty != original_person_id:
        reason = (
            f"post {post!r} shift {shift!r} is held by {on_duty!r}, "
            f"not the claimed original {original_person_id!r}"
        )
    return {
        "verified": verified,
        "reason": reason,
        "original_post": post if verified else (row.get("locker_id") if row else None),
        "on_duty_person_id": on_duty,
        "shift": shift,
        "date": (row or {}).get("date"),
        "row": row,
        "duty_artifact_id": stored["artifact_id"],
        "duty_digest": stored["digest"],
        "revoked": revoked,
    }


def issue_delegation(
    terminal: RecoveryTerminal,
    sealer: TestSealer,
    duty_artifact: Dict[str, Any],
    *,
    post: str,
    shift: str,
    original_person_id: str,
    delegate_person_id: str,
    mode: str,
    item_classes: List[str],
    case_whitelist: List[str] | None = None,
    allow_custodian_approval: bool = False,
    approval_signers: List[str] | None = None,
    page_pins: List[Dict[str, Any]] | None = None,
    max_items: int = 1,
    valid_from: str | None = None,
    valid_until: str | None = None,
    issued_at: str,
    warrant_id: str | None = None,
    issued_by: str = "shift-supervisor",
) -> Dict[str, Any]:
    """Verify the delegation basis, then return a sealed warrant.

    Raises :class:`DelegationError` if the sealed duty table does not show the
    original person at this post/shift (e.g. it was edited to 陶).
    """
    verdict = verify_delegation_against_duty(
        terminal,
        duty_artifact,
        original_person_id=original_person_id,
        post=post,
        shift=shift,
    )
    if not verdict["verified"]:
        raise DelegationError(f"cannot issue warrant: {verdict['reason']}")

    wid = warrant_id or f"W-{post}-{shift}-{original_person_id}-to-{delegate_person_id}-{mode}"
    warrant = build_warrant(
        sealer,
        warrant_id=wid,
        mode=mode,
        post=post,
        shift=shift,
        original_person_id=original_person_id,
        delegate_person_id=delegate_person_id,
        shift_artifact_id=duty_artifact["artifact_id"],
        shift_digest=duty_artifact["digest"],
        item_classes=item_classes,
        case_whitelist=case_whitelist,
        allow_custodian_approval=allow_custodian_approval,
        approval_signers=approval_signers,
        page_pins=page_pins,
        max_items=max_items,
        valid_from=valid_from,
        valid_until=valid_until,
        issued_at=issued_at,
        issued_by=issued_by,
    )
    return {"warrant": warrant, "verdict": verdict}


def desk_verdict_for_warrant(
    terminal: RecoveryTerminal,
    warrant: Dict[str, Any] | None,
    *,
    warrant_payload_obj: Dict[str, Any] | None = None,
    duty_artifact: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Recompute the desk verdict at intake time for a stored warrant.

    ``duty_artifact`` defaults to the artifact named inside the warrant (looked
    up by digest in the terminal store).
    """
    if warrant_payload_obj is None:
        if warrant is None:
            raise DelegationError("need a warrant or a payload")
        warrant_payload_obj = warrant["payload"]
    if duty_artifact is None:
        duty_artifact = terminal.get_artifact(warrant_payload_obj["shift_digest"])
        if duty_artifact is None:
            return {
                "verified": False,
                "reason": "the sealed duty table named by the warrant is not present",
                "original_post": None,
                "on_duty_person_id": None,
                "revoked": False,
                "issuance_basis_matches": False,
            }
    verdict = verify_delegation_against_duty(
        terminal,
        duty_artifact,
        original_person_id=warrant_payload_obj["original_person_id"],
        post=warrant_payload_obj["post"],
        shift=warrant_payload_obj["shift"],
    )
    verdict["issuance_basis_matches"] = (
        duty_artifact["digest"] == warrant_payload_obj.get("shift_digest")
        and duty_artifact["artifact_id"] == warrant_payload_obj.get("shift_artifact_id")
    )
    return verdict
