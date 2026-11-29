"""Duty-terminal signed tape release and recovery exercise."""

from .attestation import AttestationAuthority, AttestationError
from .custody import CustodyPost, PhysicalEvidence
from .protocol import (
    Dependency,
    artifact_records,
    build_artifact,
    dependency_pin,
    write_tape,
)
from .query import QueryEndpoint
from .receiver import RecoveryTerminal
from .returns import ReturnDesk, ReturnDeskError
from .sealer import TestSealer
from .witness import (
    Delegation,
    Post,
    Signature,
    analyze_return,
)

__all__ = [
    "AttestationAuthority",
    "AttestationError",
    "CustodyPost",
    "Delegation",
    "Dependency",
    "PhysicalEvidence",
    "Post",
    "QueryEndpoint",
    "RecoveryTerminal",
    "ReturnDesk",
    "ReturnDeskError",
    "Signature",
    "TestSealer",
    "analyze_return",
    "artifact_records",
    "build_artifact",
    "dependency_pin",
    "write_tape",
]
