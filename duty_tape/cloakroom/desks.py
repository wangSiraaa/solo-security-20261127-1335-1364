"""Cloakroom workstations: thin role boundaries over the durable room.

* :class:`IntakeWindow`   -- accepts new storage and serves old promised tickets;
* :class:`RelabelDesk`    -- owns physical doors, printed stickers, on-site
                             acceptance, and the position of physical bags;
* :class:`MovingDesk`     -- takes sealed bags into transit custody and returns
                             the same seal at the destination door;
* :class:`ClaimEndpoint`  -- the pickup counter; it only ever hands out the
                             original sealed bag and writes one-time records.

The room itself enforces every invariant; these classes express which role is
allowed to call which operation.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from ..receiver import RecoveryTerminal
from ..query import QueryEndpoint
from .room import (
    ADDRESS_STABLE,
    CONTRACTS,
    DOOR_PINNED,
    Bag,
    Cloakroom,
    CloakroomError,
    ContractError,
    CustodyError,
    DeliveryError,
    RelabelError,
    TicketError,
)

class IntakeWindow:
    """交班窗口：接新寄存，凭带承诺的旧单安排兑付（兑付本身在领件端）。"""

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        terminal: RecoveryTerminal | None = None,
        endpoint: QueryEndpoint | None = None,
        clock=None,
    ) -> None:
        self.room = Cloakroom(root, terminal=terminal, endpoint=endpoint, clock=clock) if clock else Cloakroom(
            root, terminal=terminal, endpoint=endpoint
        )

    def accept_storage(
        self,
        *,
        seal_id: str,
        owner: str,
        description: str,
        content: str,
        door_id: str,
        contract: str,
    ) -> Dict[str, Any]:
        return self.room.deposit(
            seal_id=seal_id,
            owner=owner,
            description=description,
            content=content,
            door_id=door_id,
            contract=contract,
        )

    def reprint(self, order_id: str, *, reason: str = "reprint") -> Dict[str, Any]:
        return self.room.reprint_ticket(order_id, reason=reason)

    def locate_ticket(self, paper_serial: str) -> Dict[str, Any]:
        return self.room.resolve_ticket(paper_serial)

    def status(self) -> Dict[str, Any]:
        return self.room.status()


class RelabelDesk:
    """换牌席：实际门体、印件、贴签验收、袋内实物位置都归这里处理。"""

    def __init__(self, room: Cloakroom) -> None:
        self.room = room

    def prepare(self, door_id: str, *, candidate_digest: Optional[str] = None) -> Dict[str, Any]:
        return self.room.prepare_relabel(door_id, candidate_digest=candidate_digest)

    def accept_sticker(self, plan_id: str) -> Dict[str, Any]:
        return self.room.accept_relabel(plan_id)

    def relabel_door(self, door_id: str, *, candidate_digest: Optional[str] = None) -> Dict[str, Any]:
        plan = self.prepare(door_id, candidate_digest=candidate_digest)
        try:
            accepted = self.accept_sticker(plan["plan_id"])
        except RelabelError:
            # The prepared plan stays open; acceptance may succeed after the
            # recovery terminal switches to the new generation.
            return {"plan": plan, "accepted": False}
        return {"plan": accepted, "accepted": True}

    def swap_substitution(
        self,
        door_id: str,
        *,
        decoy_seal_id: str,
        content: str,
        owner: Optional[str] = None,
        description: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Physical attack drill: replace the destination bag with look-alike T."""
        return self.room.substitute_bag_at_door(
            door_id,
            decoy_seal_id=decoy_seal_id,
            content=content,
            owner=owner,
            description=description,
        )

    def restore_original(self, door_id: str) -> Dict[str, Any]:
        return self.room.restore_original_bag(door_id)

    def duplicate_plates(self) -> List[Dict[str, Any]]:
        return self.room.duplicate_plates()


class MovingDesk:
    """搬运席：地址稳定合同换号时，负责途中保管与到袋证据。"""

    def __init__(self, room: Cloakroom, mover_id: str = "mover-1") -> None:
        self.room = room
        self.mover_id = mover_id

    def entrust(self, order_id: str, *, owner_consent: bool = False) -> Dict[str, Any]:
        return self.room.entrust_to_mover(
            order_id, mover_id=self.mover_id, owner_consent=owner_consent
        )

    def deliver_to_destination(self, custody_id: str, *, door_id: Optional[str] = None) -> Dict[str, Any]:
        return self.room.receive_at_destination(custody_id, door_id=door_id)


class ClaimEndpoint:
    """领件端：真正交出原袋，单号改写换不掉封袋号。"""

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        terminal: RecoveryTerminal | None = None,
        endpoint: QueryEndpoint | None = None,
        clock=None,
    ) -> None:
        self.room = (
            Cloakroom(root, terminal=terminal, endpoint=endpoint, clock=clock)
            if clock
            else Cloakroom(root, terminal=terminal, endpoint=endpoint)
        )

    def where_is(self, paper_serial: str) -> Dict[str, Any]:
        """Read-only: resolve an old paper ticket to a physical door and seal."""
        return self.room.resolve_ticket(paper_serial)

    def handover(self, paper_serial: str) -> Dict[str, Any]:
        return self.room.claim(paper_serial)

    def handover_records(self) -> List[Dict[str, Any]]:
        return self.room.handover_records()


__all__ = [
    "IntakeWindow",
    "RelabelDesk",
    "MovingDesk",
    "ClaimEndpoint",
    "Cloakroom",
    "Bag",
    "CloakroomError",
    "ContractError",
    "CustodyError",
    "DeliveryError",
    "RelabelError",
    "TicketError",
    "DOOR_PINNED",
    "ADDRESS_STABLE",
    "CONTRACTS",
]
