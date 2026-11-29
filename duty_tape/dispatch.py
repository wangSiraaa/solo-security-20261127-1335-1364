"""Issuance of signed, one-shot, asset-bound locker dispatch credentials.

A dispatch credential is the "temporary opening work order" a librarian may
issue for a few inspected cabinets *without* swapping the whole old locker
catalog.  It carries the physical ``asset_id`` (never only the re-usable paper
number), the expected part/location, the accepted interface mode, and a unique
``nonce`` so the same capability cannot be handed to a second person.

Issuance itself cross-checks both sealed generations by physical asset id using
:mod:`duty_tape.reconcile`; it refuses to mint a credential for an entity whose
paper identity was re-used for a different cabinet.
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, Iterable, List, Optional, Sequence

from .reconcile import reconcile_lockers
from .sealer import TestSealer

DISPATCH_SCHEMA = "duty-tape.dispatch/v1"
VALID_MODES = ("offline_paper", "online_handoff")


class DispatchError(ValueError):
    pass


def _normalize_modes(modes: Sequence[str]) -> List[str]:
    out: List[str] = []
    for mode in modes:
        if mode not in VALID_MODES:
            raise DispatchError(f"unknown interface mode: {mode!r}")
        if mode not in out:
            out.append(mode)
    return out


def issue_dispatch(
    sealer: TestSealer,
    *,
    duty_body: str,
    old_lockers_body: str,
    new_lockers_body: str,
    date: str,
    shift: str,
    asset_ids: Optional[Iterable[str]] = None,
    inspected: Optional[Iterable[str]] = None,
    modes: Sequence[str] = ("offline_paper",),
    nonce: str,
    issued_at: str,
    issuer: str = "dispatch-desk",
    controller_id: str = "",
) -> Dict[str, Any]:
    """Mint a sealed dispatch credential for the safely-approved entities.

    :param duty_body: the *real* shift roster (the authority this shift holds).
    :param old_lockers_body: sealed old-generation locker table (still pinned).
    :param new_lockers_body: sealed new-generation locker table.
    :param asset_ids: restrict issuance to these physical assets (``U7`` ...).
    :param inspected: restrict to cabinets physically checked by the librarian.
    :param modes: accepted interface modes recorded on the credential.
    :param controller_id: optional cabinet-controller identity binding.
    """
    if not nonce:
        raise DispatchError("a dispatch credential requires a unique nonce")
    if not date or not shift:
        raise DispatchError("dispatch requires both date and shift")

    authorized = _duty_lockers(duty_body, date=date, shift=shift)
    if not authorized:
        raise DispatchError(f"no duty rows authorize shift {date}/{shift}")

    reconciliation = reconcile_lockers(
        old_lockers_body,
        new_lockers_body,
        authorized=authorized,
        inspected=inspected,
    )
    approved = reconciliation["approved"]
    rejected = reconciliation["rejected"]

    wanted_assets = {str(a) for a in asset_ids} if asset_ids is not None else None
    selected: List[Dict[str, str]] = []
    skipped: List[Dict[str, str]] = []
    for entity in approved:
        if wanted_assets is not None and entity["asset_id"] not in wanted_assets:
            skipped.append(
                {
                    "asset_id": entity["asset_id"],
                    "locker_id": entity["locker_id"],
                    "reason": "not_requested",
                }
            )
            continue
        selected.append(entity)

    # Any requested asset that the reconciliation did not approve (for example
    # a cabinet whose paper number now points at a different body) is reported
    # as a hard rejection instead of silently disappearing.
    if wanted_assets is not None:
        accounted = {e["asset_id"] for e in approved} | {
            e.get("new_asset_id") for e in rejected
        } | {e.get("old_asset_id") for e in rejected} | {
            e.get("locker_id") for e in rejected
        }
        for asset in sorted(wanted_assets - accounted):
            rejected.append({"asset_id": asset, "reason": "not_in_approved_set"})

    if not selected:
        raise DispatchError(
            "no physical entity passed cross-generation reconciliation"
            + (f"; rejected: {rejected}" if rejected else "")
        )

    modes = _normalize_modes(modes)
    payload: Dict[str, Any] = {
        "schema": DISPATCH_SCHEMA,
        "nonce": nonce,
        "issuer": issuer,
        "issued_at": issued_at,
        "batch_id": nonce,
        "date": date,
        "shift": shift,
        "authorized_lockers": sorted(authorized),
        "entities": [
            {
                "locker_id": e["locker_id"],
                "locker_number": e["locker_number"],
                "asset_id": e["asset_id"],
                "expected_location": e["expected_location"],
            }
            for e in selected
        ],
        "modes": modes,
        "rejected": rejected,
        "skipped": skipped,
    }
    if controller_id:
        payload["controller_id"] = controller_id
    return sealer.seal(payload)


def _duty_lockers(duty_body: str, *, date: str, shift: str) -> List[str]:
    from .reconcile import parse_rows

    out: List[str] = []
    for row in parse_rows(duty_body):
        if row.get("date") != date or row.get("shift") != shift:
            continue
        locker_id = row.get("locker_id") or ""
        if locker_id and locker_id not in out:
            out.append(locker_id)
    return out


def new_nonce() -> str:
    return uuid.uuid4().hex


def verify_dispatch(sealer: TestSealer, credential: Dict[str, Any]) -> Dict[str, Any]:
    """Verify a dispatch credential's seal and required fields."""
    payload = sealer.verify(credential)
    if payload.get("schema") != DISPATCH_SCHEMA:
        raise DispatchError("not a dispatch credential")
    for field in ("nonce", "date", "shift", "entities"):
        if field not in payload:
            raise DispatchError(f"dispatch credential missing {field!r}")
    if not payload["entities"]:
        raise DispatchError("dispatch credential lists no entities")
    return payload
