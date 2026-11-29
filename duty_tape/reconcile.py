"""Cross-generation locker reconciliation by physical cabinet identity.

The paper/business number of a locker (``locker_id`` / ``locker_number``) may
be re-used for a *different* physical cabinet in a later generation.  A safety
decision -- "may this shift open this cabinet?" -- therefore may not be made on
the paper number alone.  It must be made on the ``asset_id`` (the physical
cabinet-body identifier, e.g. ``U7``) that both sealed generations agree on.

This module is deliberately pure: it takes the two sealed locker-table bodies
as text plus the set of lockers the shift actually assigns, and returns which
physical entities can be safely dispatched, together with the reasons the
others cannot.
"""

from __future__ import annotations

import csv
import io
from typing import Dict, Iterable, List, Optional, Set


class ReconcileError(ValueError):
    pass


def parse_rows(body: str) -> List[Dict[str, str]]:
    """Parse a small CSV table body into stripped string rows."""
    rows: List[Dict[str, str]] = []
    for raw in csv.DictReader(io.StringIO(body)):
        rows.append({(k or "").strip(): (v or "").strip() for k, v in raw.items()})
    return rows


def locker_view(body: str) -> List[Dict[str, str]]:
    """Normalize a locker table to the fields reconciliation cares about.

    * ``locker_id``     stable paper key used by duty rows
    * ``locker_number`` printed/business number (may be re-used)
    * ``asset_id``      physical cabinet body; falls back to ``locker_id``
    * ``location``      expected location/part; falls back to the paper number
    """
    view: List[Dict[str, str]] = []
    for row in parse_rows(body):
        locker_id = row.get("locker_id") or ""
        number = row.get("locker_number") or row.get("number") or ""
        asset = row.get("asset_id") or row.get("asset") or ""
        location = row.get("location") or row.get("zone") or ""
        if not locker_id and not number:
            continue
        if not asset:
            asset = locker_id or number
        view.append(
            {
                "locker_id": locker_id,
                "locker_number": number,
                "asset_id": asset,
                "location": location or number or locker_id,
            }
        )
    return view


def _index(rows: List[Dict[str, str]], field: str) -> Dict[str, Dict[str, str]]:
    idx: Dict[str, Dict[str, str]] = {}
    for row in rows:
        key = row.get(field)
        if key and key not in idx:
            idx[key] = row
    return idx


def _find(
    by_id: Dict[str, Dict[str, str]],
    by_number: Dict[str, Dict[str, str]],
    key: str,
) -> Optional[Dict[str, str]]:
    return by_id.get(key) or by_number.get(key)


def authorized_lockers(
    duty_body: str,
    *,
    date: Optional[str] = None,
    shift: Optional[str] = None,
) -> Set[str]:
    """Locker ids actually assigned by the duty roster for a date/shift."""
    out: Set[str] = set()
    for row in parse_rows(duty_body):
        if date is not None and row.get("date") != date:
            continue
        if shift is not None and row.get("shift") != shift:
            continue
        locker_id = row.get("locker_id") or ""
        if locker_id:
            out.add(locker_id)
    return out


def reconcile_lockers(
    old_body: str,
    new_body: str,
    *,
    authorized: Optional[Iterable[str]] = None,
    inspected: Optional[Iterable[str]] = None,
) -> Dict[str, List[Dict[str, str]]]:
    """Return approved physical entities and rejected paper keys with reasons.

    ``authorized`` is the set of locker ids the shift actually assigns (the
    real roster authorization).  ``inspected`` optionally narrows the result to
    the few cabinets a librarian has physically checked; it may name a
    ``locker_id``, a ``locker_number`` or an ``asset_id``.
    """
    old_rows = locker_view(old_body)
    new_rows = locker_view(new_body)
    old_by_id = _index(old_rows, "locker_id")
    old_by_num = _index(old_rows, "locker_number")
    new_by_id = _index(new_rows, "locker_id")
    new_by_num = _index(new_rows, "locker_number")

    auth = set(authorized) if authorized is not None else None
    wanted = {str(x) for x in inspected} if inspected is not None else None

    # Every paper identity known to either generation.
    keys: List[str] = []
    seen: Set[str] = set()
    for row in old_rows + new_rows:
        key = row.get("locker_id") or row.get("locker_number")
        if key and key not in seen:
            seen.add(key)
            keys.append(key)

    approved: List[Dict[str, str]] = []
    rejected: List[Dict[str, str]] = []

    for key in keys:
        old_row = _find(old_by_id, old_by_num, key)
        new_row = _find(new_by_id, new_by_num, key)

        if auth is not None and key not in auth:
            # Not assigned this shift: simply out of scope, not an error.
            continue

        if wanted is not None:
            tags = set()
            for row in (old_row, new_row):
                if row:
                    tags.update(
                        {row["locker_id"], row["locker_number"], row["asset_id"]}
                    )
            if not (tags & wanted):
                continue

        if old_row is None or new_row is None:
            rejected.append(
                {
                    "locker_id": (old_row or new_row or {}).get("locker_id", key),
                    "locker_number": (old_row or new_row or {}).get("locker_number", ""),
                    "reason": "not_in_both_sealed_generations",
                }
            )
            continue

        if old_row["asset_id"] != new_row["asset_id"]:
            # Same paper identity, different physical cabinet body.  This is
            # the "re-used paper number, swapped real cabinet" case and must
            # never be treated as the same cabinet.
            rejected.append(
                {
                    "locker_id": old_row["locker_id"] or new_row["locker_id"] or key,
                    "locker_number": old_row["locker_number"]
                    or new_row["locker_number"],
                    "old_asset_id": old_row["asset_id"],
                    "new_asset_id": new_row["asset_id"],
                    "reason": "asset_reassigned_between_generations",
                }
            )
            continue

        approved.append(
            {
                "locker_id": old_row["locker_id"] or new_row["locker_id"],
                "locker_number": old_row["locker_number"] or new_row["locker_number"],
                "asset_id": old_row["asset_id"],
                "expected_location": old_row["location"] or new_row["location"],
            }
        )

    approved.sort(key=lambda a: (a["locker_id"], a["asset_id"]))
    rejected.sort(key=lambda r: (r.get("locker_id", ""), r.get("reason", "")))
    return {"approved": approved, "rejected": rejected}
