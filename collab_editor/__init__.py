"""Local privacy-preserving collaborative subtitle editor."""

from .workspace import Workspace
from .merge import merge_documents
from .privacy import assert_clean, scan_for_leaks
from .delegation import DelegateSide, DelegationDesk, DelegationError

__all__ = [
    "Workspace",
    "merge_documents",
    "scan_for_leaks",
    "assert_clean",
    "DelegateSide",
    "DelegationDesk",
    "DelegationError",
]
__version__ = "1.1.0"
