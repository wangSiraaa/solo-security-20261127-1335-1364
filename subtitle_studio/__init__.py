"""Restricted declarative grid-font importer and safe subtitle compositor."""

from .errors import (
    BudgetExceeded,
    CanvasOverflow,
    CycleDetected,
    PackageFormatError,
    PackageQuotaError,
    StaleAdmissionError,
    StudioError,
)
from .studio import FontStudio
from .program import Commission, ProgramProof, build_program_proof
from .screening import (
    CONTRACTS,
    OFFLINE_HANDOFF,
    ONLINE_RESERVE,
    ScreeningDesk,
)
from .errors import (
    EntitlementConflict,
    ProgramNotPlayable,
    ScreeningError,
    SlotUnavailable,
    TicketStateError,
    VenueOffline,
)

# Descriptive aliases for integrators looking for an importer/compositor.
FontImporter = FontStudio
SubtitleCompositor = FontStudio
from .profiles import LayoutProfile, MachinePolicy

__all__ = [
    "FontStudio",
    "FontImporter",
    "SubtitleCompositor",
    "ScreeningDesk",
    "Commission",
    "ProgramProof",
    "build_program_proof",
    "OFFLINE_HANDOFF",
    "ONLINE_RESERVE",
    "CONTRACTS",
    "LayoutProfile",
    "MachinePolicy",
    "StudioError",
    "ScreeningError",
    "ProgramNotPlayable",
    "SlotUnavailable",
    "TicketStateError",
    "VenueOffline",
    "EntitlementConflict",
    "PackageFormatError",
    "PackageQuotaError",
    "StaleAdmissionError",
    "BudgetExceeded",
    "CanvasOverflow",
    "CycleDetected",
]

__version__ = "1.0.0"
