"""Restricted declarative grid-font importer and safe subtitle compositor."""

from .errors import (
    ArchiveError,
    AttestationError,
    BudgetExceeded,
    CanvasOverflow,
    CycleDetected,
    DeliveryMismatchError,
    DisclosureError,
    ExpiredCredentialError,
    PackageFormatError,
    PackageQuotaError,
    ReopenNotAvailableError,
    StaleAdmissionError,
    StudioError,
    UnqualifiedPressError,
    WrongPlateError,
)
from .studio import FontStudio
from .archive import Archive
from .plate import PlateLedger, validate_plate
from .verify import (
    APPROVED,
    PRIVATE,
    Region,
    Verifier,
    find_crossings,
    partition_page,
)

# Descriptive aliases for integrators looking for an importer/compositor.
FontImporter = FontStudio
SubtitleCompositor = FontStudio
from .profiles import LayoutProfile, MachinePolicy

__all__ = [
    "FontStudio",
    "FontImporter",
    "SubtitleCompositor",
    "Archive",
    "PlateLedger",
    "Verifier",
    "Region",
    "APPROVED",
    "PRIVATE",
    "partition_page",
    "find_crossings",
    "validate_plate",
    "LayoutProfile",
    "MachinePolicy",
    "StudioError",
    "ArchiveError",
    "PackageFormatError",
    "PackageQuotaError",
    "StaleAdmissionError",
    "WrongPlateError",
    "UnqualifiedPressError",
    "ExpiredCredentialError",
    "DeliveryMismatchError",
    "ReopenNotAvailableError",
    "DisclosureError",
    "AttestationError",
    "BudgetExceeded",
    "CanvasOverflow",
    "CycleDetected",
]

__version__ = "1.0.0"
