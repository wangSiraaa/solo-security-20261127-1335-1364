"""Shared builders for tests and the demo."""

from __future__ import annotations

from typing import Iterable, List, Optional

from isolation import (
    Commitment,
    Item,
    Key,
    KeyRing,
    Ledger,
    Requirement,
    Slot,
    parse_commitment,
    sign_record,
)


def make_ledger(key: Optional[Key] = None) -> tuple[Ledger, Key]:
    key = key or Key.generate("inst-1")
    ring = KeyRing({key.key_id: key})
    return Ledger(ring), key


def add_item(ledger: Ledger, item_id: str, vault: str, name: str = "") -> Item:
    return ledger.add_item(Item(item_id=item_id, name=name or item_id, vault=vault))


def add_req(
    ledger: Ledger,
    key: Key,
    req_id: str,
    item_id: str,
    vault: str,
    day: int,
    batch_no: str = "B1",
    duration: int = 1,
) -> Requirement:
    req = Requirement(
        req_id=req_id,
        item_id=item_id,
        vault=vault,
        day=day,
        batch_no=batch_no,
        duration=duration,
    )
    ledger.add_requirement(sign_record(req, key))
    return req


def slot(
    slot_id: str,
    workstation_id: str,
    cabinet_id: str,
    day: int,
    start: int,
    end: int,
    vaults: Iterable[str],
) -> Slot:
    return Slot(
        slot_id=slot_id,
        workstation_id=workstation_id,
        cabinet_id=cabinet_id,
        day=day,
        start=start,
        end=end,
        allowed_vaults=frozenset(vaults),
    )


def add_commit(
    ledger: Ledger,
    key: Key,
    commit_id: str,
    workstation_id: str,
    day: int,
    changeover: int,
    slots: List[Slot],
) -> Commitment:
    commit = Commitment(
        commit_id=commit_id,
        workstation_id=workstation_id,
        day=day,
        changeover=changeover,
        slots=tuple(slots),
    )
    ledger.add_commitment(sign_record(commit, key))
    return commit
