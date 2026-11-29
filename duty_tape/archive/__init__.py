"""Archive-room retention, provenance, and item-level disposition.

This subpackage answers a different question from the recovery terminal:

* the *issuing desk* decides, while producing a normal tape, which original
  pages still have a retention commitment and which excerpts were derived from
  which originals (a sealed :class:`DispositionStatement`);
* the *archive* independently controls what physically entered the building,
  which long-term mandates are still in force, and what actually happens to
  each local item when a disposal order is carried out.

The two sides never share a write path.  The archive can refuse, postpone, or
quarantine an item the statement thought was disposable because its own
custody/mandate facts are authoritative for physical handling.
"""

from .issuer import DispositionAuthority, StatementError
from .vault import (
    AccessDenied,
    ArchiveError,
    ArchiveVault,
    ItemUnavailable,
    ProvenanceService,
    UnknownItem,
)

__all__ = [
    "AccessDenied",
    "ArchiveError",
    "ArchiveVault",
    "DispositionAuthority",
    "ItemUnavailable",
    "ProvenanceService",
    "StatementError",
    "UnknownItem",
]
