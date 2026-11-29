"""Simulated cloakroom attached to the mounted duty-tape locker catalog."""

from .desks import (
    ADDRESS_STABLE,
    CONTRACTS,
    DOOR_PINNED,
    ClaimEndpoint,
    IntakeWindow,
    MovingDesk,
    RelabelDesk,
)
from .room import (
    AT_DOOR,
    QUARANTINE,
    WITH_MOVER,
    Bag,
    Cloakroom,
    CloakroomError,
    ContractError,
    CustodyError,
    DeliveryError,
    RelabelError,
    TicketError,
    bag_content_digest,
)

__all__ = [
    "Cloakroom",
    "IntakeWindow",
    "RelabelDesk",
    "MovingDesk",
    "ClaimEndpoint",
    "Bag",
    "CloakroomError",
    "ContractError",
    "CustodyError",
    "DeliveryError",
    "RelabelError",
    "TicketError",
    "bag_content_digest",
    "DOOR_PINNED",
    "ADDRESS_STABLE",
    "CONTRACTS",
    "AT_DOOR",
    "WITH_MOVER",
    "QUARANTINE",
]
