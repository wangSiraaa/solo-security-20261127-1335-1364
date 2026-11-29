"""Simulated cloakroom built on the mounted duty-tape locker catalog.

Identity layers (kept deliberately separate):

* ``door_id``   -- the fixed physical door body, e.g. ``L1`` / 甲 / 乙.
* plate number  -- the public number printed on the door plate, e.g. ``01``.
                   It comes from the *currently mounted* lockers artifact and
                   changes when a new roll is mounted; the cloakroom never
                   keeps its own mutable copy of what a plate "should" be.
* ``seal_id``   -- the tamper-evident seal number of the physical bag.  Two
                   packages with identical wrapping and the same owner name
                   are still different bags because their seals differ.

A paper storage ticket carries exactly one of two contracts:

* ``door_pinned`` ("原门不动"): the bag may never move to another door without
  the owner's consent; after a re-plate, the old ticket still resolves to the
  same physical door even though that door now shows a different number.
* ``address_stable`` ("旧号永久有效"): the public number on the old ticket must
  keep yielding the original bag forever; a swap therefore entrusts the bag to
  the moving desk, which carries it to whichever physical door now bears that
  number and accepts the *same seal* there.

When doors 甲/乙 exchange numbers, both contracts cannot be honored for one
bag.  They are therefore alternatives chosen per order; only the selected
contract is ever payable.  Handing over a bag always reads the physical seal
inside the destination door -- rewriting ticket numbers can never turn bag S
into bag T.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

from ..canonical import canonical_bytes, sha256_bytes
from ..query import QueryEndpoint, QueryError
from ..receiver import RecoveryTerminal, utc_now

ROOM_SCHEMA = "duty-tape.cloakroom/v1"

DOOR_PINNED = "door_pinned"
ADDRESS_STABLE = "address_stable"
CONTRACTS = (DOOR_PINNED, ADDRESS_STABLE)

# Bag custody locations.
AT_DOOR = "at_door"
WITH_MOVER = "with_mover"
QUARANTINE = "quarantine"

# Ticket paper states.
PAPER_LIVE = "live"
PAPER_VOID = "void"
PAPER_CONSUMED = "consumed"

GENESIS_HASH = "sha256:GENESIS"


class CloakroomError(RuntimeError):
    pass


class TicketError(CloakroomError):
    pass


class ContractError(CloakroomError):
    pass


class RelabelError(CloakroomError):
    pass


class DeliveryError(CloakroomError):
    pass


class CustodyError(CloakroomError):
    pass


def bag_content_digest(content: str, owner: str, description: str) -> str:
    """Digest of what is physically inside the sealed bag."""
    return sha256_bytes(
        canonical_bytes(
            {"content": content, "owner": owner, "description": description}
        )
    )


@dataclass
class Bag:
    """A physical sealed bag.  ``seal_id`` is its identity; content is evidence."""

    seal_id: str
    owner: str
    description: str
    content: str
    content_digest: str
    location: str = AT_DOOR
    door_id: Optional[str] = None
    mover_id: Optional[str] = None

    def to_json(self) -> Dict[str, Any]:
        return {
            "seal_id": self.seal_id,
            "owner": self.owner,
            "description": self.description,
            "content": self.content,
            "content_digest": self.content_digest,
            "location": self.location,
            "door_id": self.door_id,
            "mover_id": self.mover_id,
        }

    @classmethod
    def from_json(cls, obj: Dict[str, Any]) -> "Bag":
        return cls(**obj)

    def read_seal(self) -> str:
        """Stand in for physically reading the seal on the bag in hand."""
        return self.seal_id


@dataclass
class PaperTicket:
    """One printed paper.  Reprints void earlier papers of the same order."""

    serial: str
    order_id: str
    printed_at: str
    voided_at: Optional[str] = None
    note: Optional[str] = None

    def to_json(self) -> Dict[str, Any]:
        return {
            "serial": self.serial,
            "order_id": self.order_id,
            "printed_at": self.printed_at,
            "voided_at": self.voided_at,
            "note": self.note,
        }

    @classmethod
    def from_json(cls, obj: Dict[str, Any]) -> "PaperTicket":
        return cls(**obj)


@dataclass
class Order:
    """A storage order: one bag, one ticket family, exactly one contract."""

    order_id: str
    seal_id: str
    owner: str
    description: str
    contract: str
    original_door_id: str
    original_plate: str
    locker_generation: int
    locker_digest: str
    created_at: str
    papers: List[PaperTicket] = field(default_factory=list)
    delivered: bool = False
    delivered_at: Optional[str] = None
    delivered_seal_id: Optional[str] = None
    delivered_door_id: Optional[str] = None
    handover_record_id: Optional[str] = None
    paper_serial: Optional[str] = None

    def to_json(self) -> Dict[str, Any]:
        return {
            "order_id": self.order_id,
            "seal_id": self.seal_id,
            "owner": self.owner,
            "description": self.description,
            "contract": self.contract,
            "original_door_id": self.original_door_id,
            "original_plate": self.original_plate,
            "locker_generation": self.locker_generation,
            "locker_digest": self.locker_digest,
            "created_at": self.created_at,
            "papers": [p.to_json() for p in self.papers],
            "delivered": self.delivered,
            "delivered_at": self.delivered_at,
            "delivered_seal_id": self.delivered_seal_id,
            "delivered_door_id": self.delivered_door_id,
            "handover_record_id": self.handover_record_id,
            "paper_serial": self.paper_serial,
        }

    @classmethod
    def from_json(cls, obj: Dict[str, Any]) -> "Order":
        data = dict(obj)
        data["papers"] = [PaperTicket.from_json(p) for p in data.get("papers", [])]
        return cls(**data)

    def live_papers(self) -> List[PaperTicket]:
        return [p for p in self.papers if p.voided_at is None and not self.delivered]


@dataclass
class RelabelPlan:
    """A door's re-plate campaign against one new locker artifact."""

    plan_id: str
    locker_digest: str
    generation: int
    door_id: str
    old_plate: str
    new_plate: str
    prepared_at: str
    accepted_at: Optional[str] = None
    accepted_artifact_digest: Optional[str] = None

    def to_json(self) -> Dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "locker_digest": self.locker_digest,
            "generation": self.generation,
            "door_id": self.door_id,
            "old_plate": self.old_plate,
            "new_plate": self.new_plate,
            "prepared_at": self.prepared_at,
            "accepted_at": self.accepted_at,
            "accepted_artifact_digest": self.accepted_artifact_digest,
        }

    @classmethod
    def from_json(cls, obj: Dict[str, Any]) -> "RelabelPlan":
        return cls(**obj)


@dataclass
class CustodyEvent:
    """In-transit custody evidence for an address_stable bag."""

    custody_id: str
    seal_id: str
    order_id: str
    mover_id: str
    from_door_id: str
    to_door_id: str
    plate_number: str
    entrust_digest: str
    entrust_at: str
    received_at: Optional[str] = None
    receive_digest: Optional[str] = None
    closed: bool = False

    def to_json(self) -> Dict[str, Any]:
        return {
            "custody_id": self.custody_id,
            "seal_id": self.seal_id,
            "order_id": self.order_id,
            "mover_id": self.mover_id,
            "from_door_id": self.from_door_id,
            "to_door_id": self.to_door_id,
            "plate_number": self.plate_number,
            "entrust_digest": self.entrust_digest,
            "entrust_at": self.entrust_at,
            "received_at": self.received_at,
            "receive_digest": self.receive_digest,
            "closed": self.closed,
        }

    @classmethod
    def from_json(cls, obj: Dict[str, Any]) -> "CustodyEvent":
        return cls(**obj)


@dataclass
class HandoverRecord:
    """One-time proof that an original bag physically left the room."""

    handover_id: str
    order_id: str
    paper_serial: str
    seal_id: str
    content_digest: str
    door_id: str
    plate_number: str
    contract: str
    at: str

    def to_json(self) -> Dict[str, Any]:
        return {
            "handover_id": self.handover_id,
            "order_id": self.order_id,
            "paper_serial": self.paper_serial,
            "seal_id": self.seal_id,
            "content_digest": self.content_digest,
            "door_id": self.door_id,
            "plate_number": self.plate_number,
            "contract": self.contract,
            "at": self.at,
        }

    @classmethod
    def from_json(cls, obj: Dict[str, Any]) -> "HandoverRecord":
        return cls(**obj)


def _atomic_write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


class Cloakroom:
    """Durable cloakroom state, workstations, and claim resolution.

    State lives entirely under ``<terminal-root>/cloakroom/``:

    * ``state.json``   -- bags, orders, paper tickets, plans, custody, handovers;
    * ``ledger.jsonl`` -- append-only hash-chained audit events, same chaining
      convention as the duty terminal ledger.

    Plate numbers are *never* stored as the source of truth: every plate read
    goes through :class:`~duty_tape.query.QueryEndpoint` against the mounted
    catalog, so an old-generation pin and a newly mounted generation are both
    reflected faithfully without any local number rewriting.
    """

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        terminal: RecoveryTerminal | None = None,
        endpoint: QueryEndpoint | None = None,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self.terminal = terminal or RecoveryTerminal(root)
        self.endpoint = endpoint or QueryEndpoint(root, terminal=self.terminal)
        self.clock = clock
        self.dir = self.terminal.root / "cloakroom"
        self.state_path = self.dir / "state.json"
        self.ledger_path = self.dir / "ledger.jsonl"
        self.dir.mkdir(parents=True, exist_ok=True)
        if not self.ledger_path.exists():
            self.ledger_path.touch()
        if self.state_path.exists():
            self.state = self._load_state()
        else:
            self.state = {
                "schema": ROOM_SCHEMA,
                "doors": [],
                "physical_plates": {},
                "bags": {},
                "orders": {},
                "plans": {},
                "custody": [],
                "handovers": [],
                "counters": {"order": 0, "paper": 0, "plan": 0, "custody": 0, "handover": 0},
            }
            self._save_state()
            self._event("cloakroom_initialized", doors=self.mounted_door_ids())

    # ------------------------------------------------------------- persistence

    def _load_state(self) -> Dict[str, Any]:
        state = _load_json(self.state_path, None)
        if not isinstance(state, dict) or state.get("schema") != ROOM_SCHEMA:
            raise CloakroomError("cloakroom state is missing or corrupt")
        return state

    def _save_state(self) -> None:
        _atomic_write_json(self.state_path, self.state)

    def _next(self, counter: str, prefix: str) -> str:
        n = int(self.state["counters"].get(counter, 0)) + 1
        self.state["counters"][counter] = n
        return f"{prefix}-{n:04d}"

    def _event(self, event_type: str, **fields: Any) -> Dict[str, Any]:
        seq = 1
        prev_hash = GENESIS_HASH
        if self.ledger_path.exists():
            with self.ledger_path.open("r", encoding="utf-8") as f:
                lines = [line for line in f if line.strip()]
            seq = len(lines) + 1
            if lines:
                prev_hash = json.loads(lines[-1]).get("event_hash", prev_hash)
        event = {
            "seq": seq,
            "time": self.clock(),
            "event": event_type,
            "prev_hash": prev_hash,
        }
        event.update(fields)
        event["event_hash"] = sha256_bytes(canonical_bytes(event))
        with self.ledger_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return event

    def history(self, event_types: Iterable[str] | None = None) -> List[Dict[str, Any]]:
        wanted = set(event_types) if event_types is not None else None
        out: List[Dict[str, Any]] = []
        if not self.ledger_path.exists():
            return out
        with self.ledger_path.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                event = json.loads(line)
                if wanted is None or event.get("event") in wanted:
                    out.append(event)
        return out

    def verify_history(self) -> Dict[str, Any]:
        prev_hash = GENESIS_HASH
        count = 0
        if not self.ledger_path.exists():
            return {"events": 0, "tip": prev_hash, "valid": True}
        with self.ledger_path.open("r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, 1):
                if not line.strip():
                    continue
                event = json.loads(line)
                if event.get("prev_hash") != prev_hash:
                    raise CloakroomError(f"cloakroom ledger prev_hash mismatch at line {lineno}")
                claimed = event.pop("event_hash", None)
                actual = sha256_bytes(canonical_bytes(event))
                event["event_hash"] = claimed
                if claimed != actual:
                    raise CloakroomError(f"cloakroom ledger event hash mismatch at line {lineno}")
                prev_hash = claimed
                count += 1
        return {"events": count, "tip": prev_hash, "valid": True}

    # ------------------------------------------------------------ mounted view

    def _locker_rows(self) -> List[Dict[str, str]]:
        table = self.endpoint._table("lockers")
        if table is None:  # pragma: no cover - required=True raises instead
            raise QueryError("lockers table is not mounted")
        return table["rows"]

    def mounted_door_ids(self) -> List[str]:
        return [row["locker_id"] for row in self._locker_rows()]

    def mounted_generation(self) -> Dict[str, Any]:
        entry = self.terminal.current_manifest()["artifacts"]["lockers"]
        return {
            "generation": entry["generation"],
            "digest": entry["digest"],
            "artifact_id": entry["artifact_id"],
        }

    def mounted_plate(self, door_id: str) -> str:
        """Public number the mounted catalog currently gives this door body."""
        for row in self._locker_rows():
            if row.get("locker_id") == door_id:
                number = row.get("locker_number") or row.get("number")
                if not number:
                    raise QueryError(f"locker row for {door_id} has no number")
                return number
        raise QueryError(f"door body {door_id!r} is absent from the mounted catalog")

    def doors_for_plate(self, plate: str) -> List[str]:
        return [
            row["locker_id"]
            for row in self._locker_rows()
            if (row.get("locker_number") or row.get("number")) == plate
        ]

    def physical_plate(self, door_id: str) -> str:
        """The number physically on the door after on-site sticker work."""
        return self.state["physical_plates"][door_id]

    def _sync_door_registry(self) -> None:
        known = set(self.state["doors"])
        for door_id in self.mounted_door_ids():
            if door_id not in known:
                self.state["doors"].append(door_id)
                # First time we see this door, its physical sticker matches
                # whatever generation is mounted now.
                self.state["physical_plates"].setdefault(door_id, self.mounted_plate(door_id))

    # --------------------------------------------------------------- getters

    def get_bag(self, seal_id: str) -> Bag:
        obj = self.state["bags"].get(seal_id)
        if obj is None:
            raise CloakroomError(f"unknown bag seal {seal_id!r}")
        return Bag.from_json(obj)

    def get_order(self, order_id: str) -> Order:
        obj = self.state["orders"].get(order_id)
        if obj is None:
            raise TicketError(f"unknown order {order_id!r}")
        return Order.from_json(obj)

    def find_order_by_paper(self, serial: str) -> Order:
        for obj in self.state["orders"].values():
            if any(p["serial"] == serial for p in obj["papers"]):
                return Order.from_json(obj)
        raise TicketError(f"no storage ticket with serial {serial!r}")

    def _store_bag(self, bag: Bag) -> None:
        self.state["bags"][bag.seal_id] = bag.to_json()

    def _store_order(self, order: Order) -> None:
        self.state["orders"][order.order_id] = order.to_json()

    # ---------------------------------------------------------- intake window

    def deposit(
        self,
        *,
        seal_id: str,
        owner: str,
        description: str,
        content: str,
        door_id: str,
        contract: str,
    ) -> Dict[str, Any]:
        """Intake window: accept a new bag and print a promised paper ticket."""
        if contract not in CONTRACTS:
            raise ContractError(f"contract must be one of {CONTRACTS}")
        if seal_id in self.state["bags"]:
            raise CloakroomError(f"seal {seal_id!r} is already registered")
        self._sync_door_registry()
        if door_id not in self.state["doors"]:
            raise CloakroomError(f"unknown door body {door_id!r}")
        physical = self.get_bag_at_door(door_id)
        if physical is not None:
            raise CloakroomError(f"door {door_id} already holds bag {physical.seal_id}")

        plate = self.mounted_plate(door_id)
        gen = self.mounted_generation()
        bag = Bag(
            seal_id=seal_id,
            owner=owner,
            description=description,
            content=content,
            content_digest=bag_content_digest(content, owner, description),
            location=AT_DOOR,
            door_id=door_id,
        )
        order_id = self._next("order", "CK")
        now = self.clock()
        order = Order(
            order_id=order_id,
            seal_id=seal_id,
            owner=owner,
            description=description,
            contract=contract,
            original_door_id=door_id,
            original_plate=plate,
            locker_generation=gen["generation"],
            locker_digest=gen["digest"],
            created_at=now,
        )
        paper = self._print_paper(order, note="original ticket")
        self._store_bag(bag)
        self._store_order(order)
        self._save_state()
        self._event(
            "bag_deposited",
            order_id=order_id,
            seal_id=seal_id,
            owner=owner,
            door_id=door_id,
            plate_number=plate,
            contract=contract,
            paper_serial=paper.serial,
            locker_generation=gen["generation"],
            locker_digest=gen["digest"],
        )
        return {
            "order_id": order_id,
            "paper_serial": paper.serial,
            "seal_id": seal_id,
            "door_id": door_id,
            "plate_number": plate,
            "contract": contract,
        }

    def get_bag_at_door(self, door_id: str) -> Optional[Bag]:
        for obj in self.state["bags"].values():
            if obj["location"] == AT_DOOR and obj["door_id"] == door_id:
                return Bag.from_json(obj)
        return None

    def _print_paper(self, order: Order, *, note: str) -> PaperTicket:
        serial = self._next("paper", "T")
        paper = PaperTicket(serial=serial, order_id=order.order_id, printed_at=self.clock(), note=note)
        order.papers.append(paper)
        return paper

    def reprint_ticket(self, order_id: str, *, reason: str = "reprint") -> Dict[str, Any]:
        """Void every earlier live paper of this order and print a new one.

        Reprints are always核销 (written off) against the same physical seal:
        the order's ``seal_id`` never changes, and a handover still reads the
        bag in the door rather than trusting paper numbers.
        """
        order = self.get_order(order_id)
        if order.delivered:
            raise TicketError(f"order {order_id} has already been handed over")
        now = self.clock()
        voided: List[str] = []
        for paper in order.papers:
            if paper.voided_at is None:
                paper.voided_at = now
                paper.note = (paper.note + "; " if paper.note else "") + f"voided by reprint: {reason}"
                voided.append(paper.serial)
        new_paper = self._print_paper(order, note=f"reprint: {reason}")
        self._store_order(order)
        self._save_state()
        self._event(
            "ticket_reprinted",
            order_id=order_id,
            seal_id=order.seal_id,
            voided_serials=voided,
            new_serial=new_paper.serial,
            reason=reason,
        )
        return {
            "order_id": order_id,
            "seal_id": order.seal_id,
            "voided_serials": voided,
            "paper_serial": new_paper.serial,
        }

    # ----------------------------------------------------------- relabel desk

    def prepare_relabel(
        self,
        door_id: str,
        *,
        candidate_digest: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Relabel desk step 1: prepare the door against a new locker roll.

        The candidate must be a verified, unrevoked locker artifact present in
        the local store.  Acceptance still requires it to be the *mounted*
        catalog later -- a terminal pinned to the old generation cannot accept
        a sticker just because the new artifact is verified-but-blocked.
        """
        self._sync_door_registry()
        if door_id not in self.state["doors"]:
            raise RelabelError(f"unknown door body {door_id!r}")
        candidate = self._select_candidate_lockers(candidate_digest)
        new_plate = self._plate_in_artifact(candidate, door_id)
        old_plate = self.state["physical_plates"][door_id]
        plan_id = self._next("plan", "PL")
        plan = RelabelPlan(
            plan_id=plan_id,
            locker_digest=candidate["digest"],
            generation=int(candidate["header"]["generation"]),
            door_id=door_id,
            old_plate=old_plate,
            new_plate=new_plate,
            prepared_at=self.clock(),
        )
        self.state["plans"][plan_id] = plan.to_json()
        self._save_state()
        self._event(
            "relabel_prepared",
            plan_id=plan_id,
            door_id=door_id,
            old_plate=old_plate,
            new_plate=new_plate,
            candidate_digest=candidate["digest"],
            candidate_generation=plan.generation,
        )
        return plan.to_json()

    def _select_candidate_lockers(self, candidate_digest: Optional[str]) -> Dict[str, Any]:
        candidates = [
            a
            for a in self.terminal.verified_artifacts()
            if a["header"]["kind"] == "lockers" and not self.terminal.is_revoked(a)
        ]
        if candidate_digest is not None:
            for art in candidates:
                if art["digest"] == candidate_digest:
                    return art
            raise RelabelError(f"verified locker artifact {candidate_digest} not found locally")
        mounted = self.mounted_generation()
        # A re-plate targets a roll whose plate for some door differs from the
        # physical stickers.  That includes the currently mounted-but-not-yet-
        # applied generation (mounting is not on-site acceptance), plus any
        # strictly newer verified roll.  Older generations are never candidates.
        def differs_physically(art: Dict[str, Any]) -> bool:
            for door_id, physical in self.state["physical_plates"].items():
                try:
                    if self._plate_in_artifact(art, door_id) != physical:
                        return True
                except RelabelError:
                    continue
            return False

        usable = [
            a
            for a in candidates
            if int(a["header"]["generation"]) >= mounted["generation"]
            and differs_physically(a)
        ]
        if not usable:
            raise RelabelError(
                "no verified locker roll requires a sticker change for this room; "
                "pass candidate_digest explicitly to target a specific verified roll"
            )
        distinct = {a["digest"] for a in usable}
        if len(distinct) > 1:
            raise RelabelError(
                "several locker rolls require re-plating; choose one explicitly with "
                f"candidate_digest: {sorted(distinct)}"
            )
        return usable[0]

    @staticmethod
    def _plate_in_artifact(artifact: Dict[str, Any], door_id: str) -> str:
        import csv
        import io

        for row in csv.DictReader(io.StringIO(artifact["body"])):
            if row.get("locker_id") == door_id:
                number = row.get("locker_number") or row.get("number")
                if not number:
                    raise RelabelError(f"candidate roll has no number for {door_id}")
                return number
        raise RelabelError(f"candidate roll does not cover door {door_id}")

    def accept_relabel(self, plan_id: str) -> Dict[str, Any]:
        """Relabel desk step 2: on-site print/sticker acceptance.

        The physical sticker may only change to the plate carried by the
        currently mounted catalog.  If the recovery terminal is still pinned
        to the old generation, acceptance is refused and recorded as blocked:
        a new-generation artifact alone cannot self-declare this re-plate done.
        """
        plan_obj = self.state["plans"].get(plan_id)
        if plan_obj is None:
            raise RelabelError(f"unknown relabel plan {plan_id!r}")
        plan = RelabelPlan.from_json(plan_obj)
        if plan.accepted_at is not None:
            raise RelabelError(f"plan {plan_id} already accepted")
        mounted = self.mounted_generation()
        if mounted["digest"] != plan.locker_digest:
            self._event(
                "relabel_acceptance_blocked",
                plan_id=plan_id,
                door_id=plan.door_id,
                wanted_digest=plan.locker_digest,
                mounted_digest=mounted["digest"],
                mounted_generation=mounted["generation"],
            )
            self._save_state()
            raise RelabelError(
                f"door {plan.door_id} cannot accept the new sticker: the mounted "
                f"locker generation is {mounted['generation']} but the plan targets "
                f"digest {plan.locker_digest}; unpin/switch the recovery terminal first"
            )
        actual_plate = self.mounted_plate(plan.door_id)
        if actual_plate != plan.new_plate:
            raise RelabelError(
                f"mounted plate for {plan.door_id} is {actual_plate!r}, plan expected {plan.new_plate!r}"
            )
        plan.accepted_at = self.clock()
        plan.accepted_artifact_digest = mounted["digest"]
        self.state["physical_plates"][plan.door_id] = actual_plate
        self.state["plans"][plan_id] = plan.to_json()
        self._save_state()
        self._event(
            "relabel_accepted",
            plan_id=plan_id,
            door_id=plan.door_id,
            old_plate=plan.old_plate,
            new_plate=actual_plate,
            mounted_digest=mounted["digest"],
            generation=mounted["generation"],
        )
        return plan.to_json()

    def duplicate_plates(self) -> List[Dict[str, Any]]:
        """Physical stickers that currently collide while a swap is half done."""
        seen: Dict[str, List[str]] = {}
        for door_id, plate in self.state["physical_plates"].items():
            seen.setdefault(plate, []).append(door_id)
        return [{"plate_number": plate, "doors": doors} for plate, doors in sorted(seen.items()) if len(doors) > 1]

    # ------------------------------------------------------------- moving desk

    def entrust_to_mover(
        self,
        order_id: str,
        *,
        mover_id: str = "mover-1",
        owner_consent: bool = False,
    ) -> Dict[str, Any]:
        """Moving desk step 1: take physical custody of a bag at the source door."""
        order = self.get_order(order_id)
        if order.delivered:
            raise DeliveryError(f"order {order_id} already delivered")
        bag = self.get_bag(order.seal_id)

        if order.contract == DOOR_PINNED and not owner_consent:
            self._event(
                "move_refused_contract",
                order_id=order_id,
                seal_id=bag.seal_id,
                door_id=bag.door_id,
                contract=order.contract,
            )
            raise ContractError(
                f"order {order_id} is door_pinned: the sealed bag cannot leave door "
                f"{order.original_door_id} without the owner's consent"
            )
        if bag.location != AT_DOOR or bag.door_id is None:
            raise CustodyError(f"bag {bag.seal_id} is not resting at a door")

        # The moving desk physically reads the seal and the content evidence.
        entrust_digest = self._custody_digest(bag, stage="entrust")
        custody_id = self._next("custody", "CST")
        target_door = self._door_target_for_stable_plate(order)
        custody = CustodyEvent(
            custody_id=custody_id,
            seal_id=bag.seal_id,
            order_id=order.order_id,
            mover_id=mover_id,
            from_door_id=bag.door_id,
            to_door_id=target_door,
            plate_number=order.original_plate,
            entrust_digest=entrust_digest,
            entrust_at=self.clock(),
        )
        bag.location = WITH_MOVER
        bag.door_id = None
        bag.mover_id = mover_id
        self.state["custody"].append(custody.to_json())
        self._store_bag(bag)
        self._save_state()
        self._event(
            "bag_entrusted_to_mover",
            custody_id=custody_id,
            order_id=order.order_id,
            seal_id=bag.seal_id,
            mover_id=mover_id,
            from_door_id=custody.from_door_id,
            to_door_id=target_door,
            plate_number=order.original_plate,
            content_digest=bag.content_digest,
            owner_consent=owner_consent,
        )
        return custody.to_json()

    def _door_target_for_stable_plate(self, order: Order) -> str:
        doors = self.doors_for_plate(order.original_plate)
        if len(doors) == 1:
            return doors[0]
        # During an unresolved swap the plate is ambiguous; the plan still
        # names the intended door, and the moving desk waits for arrival
        # evidence rather than guessing.  Callers resolve this via relabel plans.
        for plan_obj in self.state["plans"].values():
            plan = RelabelPlan.from_json(plan_obj)
            if plan.new_plate == order.original_plate and plan.accepted_at is not None:
                return plan.door_id
        raise RelabelError(
            f"plate {order.original_plate!r} is currently borne by doors {doors}; "
            "target door cannot be resolved until the re-plate is accepted there"
        )

    @staticmethod
    def _custody_digest(bag: Bag, *, stage: str) -> str:
        return sha256_bytes(
            canonical_bytes(
                {
                    "stage": stage,
                    "seal_id": bag.seal_id,
                    "content_digest": bag.content_digest,
                }
            )
        )

    def receive_at_destination(self, custody_id: str, *, door_id: Optional[str] = None) -> Dict[str, Any]:
        """Moving desk step 2: destination door accepts the *same sealed bag*."""
        custody = self._get_custody(custody_id)
        if custody.closed:
            raise CustodyError(f"custody {custody_id} is already closed")
        bag = self.get_bag(custody.seal_id)
        if bag.location != WITH_MOVER or bag.mover_id != custody.mover_id:
            raise CustodyError(f"bag {bag.seal_id} is not in mover {custody.mover_id}'s custody")
        target = door_id or custody.to_door_id
        if target not in self.state["doors"]:
            raise CustodyError(f"unknown destination door {target!r}")
        occupant = self.get_bag_at_door(target)
        if occupant is not None:
            raise CustodyError(f"door {target} already holds bag {occupant.seal_id}")

        # Arrival evidence: re-read seal and content digest at the new door.
        receive_digest = self._custody_digest(bag, stage="receive")
        mounted_plate = self.mounted_plate(target)
        if mounted_plate != custody.plate_number:
            raise CustodyError(
                f"door {target} shows {mounted_plate!r}, but the stable address promised "
                f"is {custody.plate_number!r}; refusing to shelve the bag"
            )
        custody.received_at = self.clock()
        custody.receive_digest = receive_digest
        custody.closed = True
        custody.to_door_id = target
        bag.location = AT_DOOR
        bag.door_id = target
        bag.mover_id = None
        self._replace_custody(custody)
        self._store_bag(bag)
        self._save_state()
        self._event(
            "bag_received_at_destination",
            custody_id=custody_id,
            order_id=custody.order_id,
            seal_id=bag.seal_id,
            mover_id=custody.mover_id,
            door_id=target,
            plate_number=mounted_plate,
            entrust_digest=custody.entrust_digest,
            receive_digest=receive_digest,
            content_digest=bag.content_digest,
        )
        return custody.to_json()

    def _get_custody(self, custody_id: str) -> CustodyEvent:
        for obj in self.state["custody"]:
            if obj["custody_id"] == custody_id:
                return CustodyEvent.from_json(obj)
        raise CustodyError(f"unknown custody event {custody_id!r}")

    def _replace_custody(self, custody: CustodyEvent) -> None:
        for i, obj in enumerate(self.state["custody"]):
            if obj["custody_id"] == custody.custody_id:
                self.state["custody"][i] = custody.to_json()
                return
        self.state["custody"].append(custody.to_json())

    def open_custody_for(self, seal_id: str) -> Optional[CustodyEvent]:
        for obj in self.state["custody"]:
            if obj["seal_id"] == seal_id and not obj["closed"]:
                return CustodyEvent.from_json(obj)
        return None

    # ----------------------------------------------------- physical tampering

    def substitute_bag_at_door(
        self,
        door_id: str,
        *,
        decoy_seal_id: str,
        content: str,
        owner: Optional[str] = None,
        description: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Test-only physical attack: swap the bag in a door for a look-alike.

        The original sealed bag goes to quarantine; the decoy gets a *different*
        seal id even though wrapping and owner name can look identical.  This is
        recorded as a physical substitution event and the claim endpoint will
        refuse to hand over either bag until the original seal is restored.
        """
        original = self.get_bag_at_door(door_id)
        if original is None:
            raise CloakroomError(f"no bag resting at door {door_id} to substitute")
        if decoy_seal_id in self.state["bags"]:
            raise CloakroomError(f"seal {decoy_seal_id!r} already exists")
        decoy_owner = owner if owner is not None else original.owner
        decoy_desc = description if description is not None else original.description
        decoy = Bag(
            seal_id=decoy_seal_id,
            owner=decoy_owner,
            description=decoy_desc,
            content=content,
            content_digest=bag_content_digest(content, decoy_owner, decoy_desc),
            location=AT_DOOR,
            door_id=door_id,
        )
        original.location = QUARANTINE
        original.door_id = None
        self._store_bag(original)
        self._store_bag(decoy)
        self._save_state()
        self._event(
            "bag_physically_substituted",
            door_id=door_id,
            original_seal_id=original.seal_id,
            decoy_seal_id=decoy_seal_id,
            original_content_digest=original.content_digest,
            decoy_content_digest=decoy.content_digest,
        )
        return {
            "door_id": door_id,
            "original_seal_id": original.seal_id,
            "decoy_seal_id": decoy.seal_id,
        }

    def restore_original_bag(self, door_id: str) -> Dict[str, Any]:
        """Undo the test substitution by bringing the quarantined original back."""
        decoy = self.get_bag_at_door(door_id)
        if decoy is None:
            raise CloakroomError(f"no bag at door {door_id}")
        originals = [
            Bag.from_json(obj)
            for obj in self.state["bags"].values()
            if obj["location"] == QUARANTINE
        ]
        if not originals:
            raise CloakroomError("no quarantined original bag to restore")
        original = originals[0]
        decoy.location = QUARANTINE
        decoy.door_id = None
        original.location = AT_DOOR
        original.door_id = door_id
        self._store_bag(decoy)
        self._store_bag(original)
        self._save_state()
        self._event(
            "original_bag_restored",
            door_id=door_id,
            seal_id=original.seal_id,
            removed_decoy_seal_id=decoy.seal_id,
        )
        return {"door_id": door_id, "seal_id": original.seal_id}

    # --------------------------------------------------------------- claiming

    def resolve_ticket(self, paper_serial: str) -> Dict[str, Any]:
        """Where the holder of this paper ticket must go, without handing over."""
        order = self.find_order_by_paper(paper_serial)
        paper = next(p for p in order.papers if p.serial == paper_serial)
        result: Dict[str, Any] = {
            "order_id": order.order_id,
            "paper_serial": paper_serial,
            "seal_id_promised": order.seal_id,
            "contract": order.contract,
            "paper_state": self._paper_state(order, paper),
            "delivered": order.delivered,
        }
        if order.contract == DOOR_PINNED:
            door_id = order.original_door_id
            result["resolution"] = "fixed_door"
            result["door_id"] = door_id
            result["plate_number"] = self.state["physical_plates"][door_id]
        else:
            result["resolution"] = "stable_plate"
            result["plate_number"] = order.original_plate
            doors = [d for d, plate in self.state["physical_plates"].items() if plate == order.original_plate]
            result["candidate_doors"] = doors
            result["door_id"] = doors[0] if len(doors) == 1 else None
        bag = self.get_bag(order.seal_id)
        result["bag_location"] = bag.location
        result["bag_door_id"] = bag.door_id
        result["mover_id"] = bag.mover_id
        return result

    @staticmethod
    def _paper_state(order: Order, paper: PaperTicket) -> str:
        if order.delivered:
            return PAPER_CONSUMED
        return PAPER_VOID if paper.voided_at is not None else PAPER_LIVE

    def claim(self, paper_serial: str) -> Dict[str, Any]:
        """Claim endpoint: physically hand over the *original* bag, once.

        The paper never gets to name a different bag: at the resolved door the
        physical seal is read and must equal the order's sealed ``seal_id``.
        A look-alike decoy (same wrapping/owner, different seal) is refused.
        """
        order = self.find_order_by_paper(paper_serial)
        paper = next(p for p in order.papers if p.serial == paper_serial)
        paper_state = self._paper_state(order, paper)
        if paper_state == PAPER_VOID:
            self._event("claim_refused_void_paper", order_id=order.order_id, paper_serial=paper_serial)
            raise TicketError(f"paper {paper_serial} was written off by a later reprint")
        if paper_state == PAPER_CONSUMED:
            self._event("claim_refused_already_delivered", order_id=order.order_id, paper_serial=paper_serial)
            raise DeliveryError(f"order {order.order_id} was already handed over; tickets are single-use")

        bag = self.get_bag(order.seal_id)
        door_id, plate = self._resolve_claim_destination(order, bag, pre_check_location=False)

        physical = self.get_bag_at_door(door_id)
        if physical is None:
            raise DeliveryError(
                f"no bag is resting at door {door_id}; promised bag {bag.seal_id} is {bag.location}"
            )
        # The decisive check: read the seal physically inside the door.  This
        # runs before any order-side bookkeeping so a substituted look-alike
        # (the original seal moved to quarantine) cannot be explained away.
        observed_seal = physical.read_seal()
        if observed_seal != order.seal_id:
            self._event(
                "claim_refused_seal_mismatch",
                order_id=order.order_id,
                paper_serial=paper_serial,
                door_id=door_id,
                expected_seal=order.seal_id,
                observed_seal=observed_seal,
            )
            raise DeliveryError(
                f"door {door_id} holds seal {observed_seal!r}, but the ticket promises "
                f"seal {order.seal_id!r}; look-alike bags cannot be handed over"
            )
        if physical.content_digest != bag.content_digest:
            raise DeliveryError("seal matches but bag content evidence differs; refusing handover")
        if physical.location != AT_DOOR or physical.door_id != door_id:
            raise DeliveryError(
                f"promised bag {bag.seal_id} is not resting at the resolved door {door_id}"
            )

        handover_id = self._next("handover", "HO")
        record = HandoverRecord(
            handover_id=handover_id,
            order_id=order.order_id,
            paper_serial=paper_serial,
            seal_id=physical.seal_id,
            content_digest=physical.content_digest,
            door_id=door_id,
            plate_number=plate,
            contract=order.contract,
            at=self.clock(),
        )
        self.state["handovers"].append(record.to_json())
        # The bag physically leaves the room.
        physical.location = "handed_over"
        physical.door_id = None
        order.delivered = True
        order.delivered_at = record.at
        order.delivered_seal_id = physical.seal_id
        order.delivered_door_id = door_id
        order.handover_record_id = handover_id
        order.paper_serial = paper_serial
        self._store_bag(physical)
        self._store_order(order)
        self._save_state()
        self._event(
            "bag_handed_over",
            handover_id=handover_id,
            order_id=order.order_id,
            paper_serial=paper_serial,
            seal_id=physical.seal_id,
            content_digest=physical.content_digest,
            door_id=door_id,
            plate_number=plate,
            contract=order.contract,
        )
        return record.to_json()

    def _resolve_claim_destination(
        self, order: Order, bag: Bag, *, pre_check_location: bool = True
    ) -> tuple[str, str]:
        if order.contract == DOOR_PINNED:
            door_id = order.original_door_id
            if pre_check_location and (bag.location != AT_DOOR or bag.door_id != door_id):
                raise DeliveryError(
                    f"door_pinned bag must be at original door {door_id}; "
                    f"it is currently {bag.location}"
                )
            return door_id, self.state["physical_plates"][door_id]

        # address_stable: follow the public plate, refusing ambiguity/in-transit.
        if bag.location == WITH_MOVER:
            custody = self.open_custody_for(bag.seal_id)
            raise DeliveryError(
                f"stable-address bag {bag.seal_id} is in mover custody"
                + (f" ({custody.custody_id})" if custody else "")
                + " with arrival evidence still pending; it cannot be handed over yet"
            )
        doors = [d for d, plate in self.state["physical_plates"].items() if plate == order.original_plate]
        if len(doors) != 1:
            raise DeliveryError(
                f"plate {order.original_plate!r} is currently on doors {doors or 'UNKNOWN'}; "
                "the duplicate-number window is unresolved, so no order on this address can pay yet"
            )
        door_id = doors[0]
        if pre_check_location and (bag.location != AT_DOOR or bag.door_id != door_id):
            raise DeliveryError(
                f"stable-address bag should be behind plate {order.original_plate} at door "
                f"{door_id}, but it is {bag.location}"
            )
        return door_id, order.original_plate

    def handover_records(self) -> List[Dict[str, Any]]:
        return list(self.state["handovers"])

    # ------------------------------------------------------------------ status

    def status(self) -> Dict[str, Any]:
        self._sync_door_registry()
        return {
            "schema": self.state["schema"],
            "mounted_locker_generation": self.mounted_generation(),
            "doors": [
                {
                    "door_id": door_id,
                    "physical_plate": self.state["physical_plates"][door_id],
                    "mounted_plate": self.mounted_plate(door_id),
                    "bag_seal_id": (bag.seal_id if (bag := self.get_bag_at_door(door_id)) else None),
                }
                for door_id in self.state["doors"]
            ],
            "bags": list(self.state["bags"].values()),
            "orders": list(self.state["orders"].values()),
            "relabel_plans": list(self.state["plans"].values()),
            "open_custody": [c for c in self.state["custody"] if not c["closed"]],
            "closed_custody": [c for c in self.state["custody"] if c["closed"]],
            "handovers": self.state["handovers"],
            "duplicate_plates": self.duplicate_plates(),
        }
