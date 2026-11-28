"""Domain model: items, requirements, workstations/commitments, slots, ledger.

Everything the institution relies on lives in a :class:`Ledger`.  The ledger
verifies a signature on every record it stores.  Supplier suggestions are *not*
records and never enter the ledger.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Tuple

from .signing import Key, KeyRing, SignatureError, verify_record

VAULTS = ("public", "private", "holding")
KINDS = ("item", "requirement", "commitment")


# --------------------------------------------------------------------------- #
# Records
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Item:
    item_id: str
    name: str
    vault: str

    def to_payload(self) -> Dict[str, Any]:
        return {"kind": "item", "item_id": self.item_id, "name": self.name, "vault": self.vault}


@dataclass(frozen=True)
class Requirement:
    """A signed isolation demand for one item on one business day."""

    req_id: str
    item_id: str
    vault: str
    day: int
    batch_no: str
    duration: int = 1

    def to_payload(self) -> Dict[str, Any]:
        return {
            "kind": "requirement",
            "req_id": self.req_id,
            "item_id": self.item_id,
            "vault": self.vault,
            "day": self.day,
            "batch_no": self.batch_no,
            "duration": self.duration,
        }


@dataclass(frozen=True)
class Slot:
    """A concrete service window: one cabinet, one workstation, a time span."""

    slot_id: str
    workstation_id: str
    cabinet_id: str
    day: int
    start: int
    end: int
    allowed_vaults: frozenset

    def to_payload(self) -> Dict[str, Any]:
        return {
            "slot_id": self.slot_id,
            "workstation_id": self.workstation_id,
            "cabinet_id": self.cabinet_id,
            "day": self.day,
            "start": self.start,
            "end": self.end,
            "allowed_vaults": sorted(self.allowed_vaults),
        }


@dataclass(frozen=True)
class Commitment:
    """A signed workstation promise: concrete slots + its clearing turnaround."""

    commit_id: str
    workstation_id: str
    day: int
    changeover: int
    slots: Tuple[Slot, ...]

    def to_payload(self) -> Dict[str, Any]:
        return {
            "kind": "commitment",
            "commit_id": self.commit_id,
            "workstation_id": self.workstation_id,
            "day": self.day,
            "changeover": self.changeover,
            "slots": [s.to_payload() for s in self.slots],
        }


# --------------------------------------------------------------------------- #
# Parsing signed envelopes into records
# --------------------------------------------------------------------------- #
def _require(kind: str, payload: Mapping[str, Any]) -> None:
    if payload.get("kind") != kind:
        raise SignatureError(f"expected a {kind!r} record, got {payload.get('kind')!r}")


def parse_requirement(payload: Mapping[str, Any]) -> Requirement:
    _require("requirement", payload)
    try:
        req = Requirement(
            req_id=str(payload["req_id"]),
            item_id=str(payload["item_id"]),
            vault=str(payload["vault"]),
            day=int(payload["day"]),
            batch_no=str(payload["batch_no"]),
            duration=int(payload.get("duration", 1)),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SignatureError(f"malformed requirement: {exc}") from exc
    if req.vault not in VAULTS:
        raise SignatureError(f"unknown vault class {req.vault!r}")
    if req.duration < 1:
        raise SignatureError("duration must be positive")
    return req


def parse_slot(payload: Mapping[str, Any]) -> Slot:
    try:
        slot = Slot(
            slot_id=str(payload["slot_id"]),
            workstation_id=str(payload["workstation_id"]),
            cabinet_id=str(payload["cabinet_id"]),
            day=int(payload["day"]),
            start=int(payload["start"]),
            end=int(payload["end"]),
            allowed_vaults=frozenset(payload["allowed_vaults"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SignatureError(f"malformed slot: {exc}") from exc
    if slot.end <= slot.start:
        raise SignatureError(f"slot {slot.slot_id!r} has non-positive length")
    if not slot.allowed_vaults:
        raise SignatureError(f"slot {slot.slot_id!r} allows no vault class")
    return slot


def parse_commitment(payload: Mapping[str, Any]) -> Commitment:
    _require("commitment", payload)
    try:
        slots = tuple(parse_slot(s) for s in payload["slots"])
        commit = Commitment(
            commit_id=str(payload["commit_id"]),
            workstation_id=str(payload["workstation_id"]),
            day=int(payload["day"]),
            changeover=int(payload["changeover"]),
            slots=slots,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SignatureError(f"malformed commitment: {exc}") from exc
    if commit.changeover < 0:
        raise SignatureError("changeover must be non-negative")
    for s in commit.slots:
        if s.workstation_id != commit.workstation_id:
            raise SignatureError(
                f"slot {s.slot_id!r} is on {s.workstation_id!r}, not {commit.workstation_id!r}"
            )
    return commit


# --------------------------------------------------------------------------- #
# Ledger
# --------------------------------------------------------------------------- #
@dataclass
class _Entry:
    record: Any
    envelope: Mapping[str, Any]


class Ledger:
    """The institution's signed record store.

    Only records that verify against an institution key are accepted.  The
    verifier station can hold a :class:`KeyRing` so records signed before a
    shift change still verify after a key rotation.
    """

    def __init__(self, ring: KeyRing) -> None:
        self.ring = ring
        self.items: Dict[str, Item] = {}
        self._reqs: Dict[str, _Entry] = {}
        self._archived: Dict[str, _Entry] = {}
        self._commits: Dict[str, _Entry] = {}
        self._slots: Dict[str, Slot] = {}
        self._slot_commit: Dict[str, str] = {}

    # -- ingestion -------------------------------------------------------- #
    def add_item(self, item: Item) -> Item:
        if item.vault not in VAULTS:
            raise ValueError(f"unknown vault class {item.vault!r}")
        self.items[item.item_id] = item
        return item

    def add_requirement(self, envelope: Mapping[str, Any]) -> Requirement:
        payload = verify_record(envelope, self.ring)
        req = parse_requirement(payload)
        if req.req_id in self._reqs or req.req_id in self._archived:
            raise ValueError(f"duplicate requirement id {req.req_id!r}")
        if req.item_id in self.items and self.items[req.item_id].vault != req.vault:
            raise SignatureError(
                f"demand {req.req_id!r} claims vault {req.vault!r} for item "
                f"{req.item_id!r} whose vault is {self.items[req.item_id].vault!r}"
            )
        self._reqs[req.req_id] = _Entry(req, dict(envelope))
        return req

    def add_commitment(self, envelope: Mapping[str, Any]) -> Commitment:
        payload = verify_record(envelope, self.ring)
        commit = parse_commitment(payload)
        if commit.commit_id in self._commits:
            raise ValueError(f"duplicate commitment id {commit.commit_id!r}")
        for slot in commit.slots:
            if slot.slot_id in self._slots:
                raise ValueError(f"duplicate slot id {slot.slot_id!r}")
        self._commits[commit.commit_id] = _Entry(commit, dict(envelope))
        for slot in commit.slots:
            self._slots[slot.slot_id] = slot
            self._slot_commit[slot.slot_id] = commit.commit_id
        return commit

    def rotate_key(self, key: Key) -> None:
        """Add a fresh institution key; old records still verify via key_id."""
        self.ring.add(key)

    # -- archival / restore ("还原需求") ---------------------------------- #
    def archive_requirement(self, req_id: str) -> None:
        if req_id not in self._reqs:
            raise KeyError(req_id)
        self._archived[req_id] = self._reqs.pop(req_id)

    def restore_requirement(self, req_id: str) -> None:
        if req_id not in self._archived:
            raise KeyError(req_id)
        self._reqs[req_id] = self._archived.pop(req_id)

    # -- accessors -------------------------------------------------------- #
    def requirements(self) -> List[Requirement]:
        return [e.record for e in self._reqs.values()]

    def requirement(self, req_id: str) -> Requirement:
        return self._reqs[req_id].record

    def has_requirement(self, req_id: str) -> bool:
        return req_id in self._reqs

    def commitments(self) -> List[Commitment]:
        return [e.record for e in self._commits.values()]

    def slots(self) -> List[Slot]:
        return list(self._slots.values())

    def slot(self, slot_id: str) -> Slot:
        return self._slots[slot_id]

    def changeover_map(self) -> Dict[str, int]:
        """Per-workstation clearing turnaround (max across commitments)."""
        co: Dict[str, int] = {}
        for entry in self._commits.values():
            commit: Commitment = entry.record
            co[commit.workstation_id] = max(co.get(commit.workstation_id, 0), commit.changeover)
        return co

    # -- re-verification after a shift change ----------------------------- #
    def reverify(self) -> int:
        """Re-verify every stored envelope; raise on any tamper.  Returns count."""
        checked = 0
        for entry in list(self._reqs.values()) + list(self._archived.values()):
            verify_record(entry.envelope, self.ring)
            parse_requirement(verify_record(entry.envelope, self.ring))
            checked += 1
        for entry in self._commits.values():
            payload = verify_record(entry.envelope, self.ring)
            parse_commitment(payload)
            checked += 1
        return checked
