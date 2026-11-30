#!/usr/bin/env python3
"""Constants and small helpers shared by both delivery routes.

Standard-library only; copied verbatim into bundles alongside the engine.
"""
from __future__ import annotations

from typing import Any

SCHEMA = "archive-coop-rights/1"

# Volume A = DENGYING volume in library H1; Volume B = same pieces in library H2.
VOLUME_A = "VOLUME-DENGYING-A"
VOLUME_B = "VOLUME-DENGYING-B"
H1 = "LIB-H1"
H2 = "LIB-H2"

# Independent use kinds.  body/appendix/endnote are whole-item uses for the
# "cannot revoke an unrelated full text in another volume" rule; a title-head
# quote is a short, separately revocable use.
USES = {"body", "title-head-quote", "appendix-fulltext", "endnote"}
WHOLE_ITEM_USES = {"appendix-fulltext", "endnote"}


def uses_whole_item(use_kind: str) -> bool:
    return use_kind in WHOLE_ITEM_USES


def blank_expect() -> dict[str, list[str]]:
    return {"readable": [], "closed": [], "pending": [], "denied": []}


def expect(**kw: list[str]) -> dict[str, list[str]]:
    base = blank_expect()
    for k in ("readable", "closed", "pending", "denied"):
        if k in kw:
            base[k] = list(kw[k])
    return base


def scenario(sid: str, *, volume_id: str, contract_id: str, library_id: str,
             copy_id: str, at: str, expected: dict[str, list[str]],
             note: str = "", substitutions: dict[str, str] | None = None,
             new_piece: str | None = None) -> dict[str, Any]:
    return {
        "scenario_id": sid,
        "note": note,
        "volume_id": volume_id,
        "contract_id": contract_id,
        "library_id": library_id,
        "copy_id": copy_id,
        "at": at,
        "substitutions": substitutions or {},
        "new_piece": new_piece,
        "expect": expected,
    }
