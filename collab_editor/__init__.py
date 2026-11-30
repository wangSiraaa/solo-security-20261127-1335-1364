"""Local privacy-preserving collaborative subtitle editor."""

from .workspace import Workspace
from .merge import merge_documents
from .privacy import assert_clean, scan_for_leaks
from .broadcast import BroadcastRegistry
from .receipts import (
    is_receipt,
    is_trial,
    packet_fingerprint,
    reservation_id,
    validate_receipt,
)

__all__ = [
    "Workspace",
    "merge_documents",
    "scan_for_leaks",
    "assert_clean",
    "BroadcastRegistry",
    "is_receipt",
    "is_trial",
    "packet_fingerprint",
    "reservation_id",
    "validate_receipt",
]
__version__ = "1.1.0"
