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
from .ratecard import INK_CELL_CARD, WORK_POINT_CARD, RateCard, rate_card_fingerprint
from .sponsorship import (
    CONTRACT_BEARER,
    CONTRACT_METERED,
    SCOPE_ANONYMOUS_SPONSOR,
    SCOPE_PER_JOB_DISCLOSURE,
    SponsorshipService,
)

# Descriptive aliases for integrators looking for an importer/compositor.
FontImporter = FontStudio
SubtitleCompositor = FontStudio
from .profiles import LayoutProfile, MachinePolicy

__all__ = [
    "FontStudio",
    "FontImporter",
    "SubtitleCompositor",
    "LayoutProfile",
    "MachinePolicy",
    "SponsorshipService",
    "RateCard",
    "WORK_POINT_CARD",
    "INK_CELL_CARD",
    "rate_card_fingerprint",
    "CONTRACT_BEARER",
    "CONTRACT_METERED",
    "SCOPE_ANONYMOUS_SPONSOR",
    "SCOPE_PER_JOB_DISCLOSURE",
    "StudioError",
    "PackageFormatError",
    "PackageQuotaError",
    "StaleAdmissionError",
    "BudgetExceeded",
    "CanvasOverflow",
    "CycleDetected",
]

__version__ = "1.0.0"
