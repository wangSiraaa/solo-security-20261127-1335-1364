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

# Descriptive aliases for integrators looking for an importer/compositor.
FontImporter = FontStudio
SubtitleCompositor = FontStudio
from .profiles import LayoutProfile, MachinePolicy
from .tactile import (
    Bracket,
    ClampLedger,
    DailyOpen,
    DeliveryDecision,
    FontRework,
    GoLiveBlocked,
    GoLiveTicket,
    InstallOrder,
    Inspector,
    Plate,
    SignBook,
    SignCredential,
    SignDesk,
    SLOTLESS,
    allocate_plan,
    normalize_pattern,
    pattern_from_matrix,
    pattern_to_matrix,
    render_pattern,
    rotate_cells,
    tactile_rect,
)

__all__ = [
    "FontStudio",
    "FontImporter",
    "SubtitleCompositor",
    "LayoutProfile",
    "MachinePolicy",
    "StudioError",
    "PackageFormatError",
    "PackageQuotaError",
    "StaleAdmissionError",
    "BudgetExceeded",
    "CanvasOverflow",
    "CycleDetected",
    # tactile directional plates
    "Bracket",
    "SLOTLESS",
    "Plate",
    "SignBook",
    "SignDesk",
    "SignCredential",
    "Inspector",
    "InstallOrder",
    "DailyOpen",
    "ClampLedger",
    "FontRework",
    "GoLiveTicket",
    "GoLiveBlocked",
    "DeliveryDecision",
    "allocate_plan",
    "normalize_pattern",
    "pattern_from_matrix",
    "pattern_to_matrix",
    "render_pattern",
    "rotate_cells",
    "tactile_rect",
]

__version__ = "1.0.0"
