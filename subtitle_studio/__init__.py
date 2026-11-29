"""Restricted declarative grid-font importer and safe subtitle compositor."""

from .errors import (
    AmbiguousCommandError,
    AuthorityError,
    BudgetExceeded,
    CanvasOverflow,
    CardError,
    CycleDetected,
    PackageFormatError,
    PackageQuotaError,
    StaleAdmissionError,
    StaleCardScheduleError,
    StudioError,
)
from .studio import FontStudio

# Descriptive aliases for integrators looking for an importer/compositor.
FontImporter = FontStudio
SubtitleCompositor = FontStudio
from .profiles import LayoutProfile, MachinePolicy
from .signing import Signer
from .cards import CardDesk
from .gate import ChannelController

__all__ = [
    "FontStudio",
    "FontImporter",
    "SubtitleCompositor",
    "LayoutProfile",
    "MachinePolicy",
    "Signer",
    "CardDesk",
    "ChannelController",
    "StudioError",
    "PackageFormatError",
    "PackageQuotaError",
    "StaleAdmissionError",
    "BudgetExceeded",
    "CanvasOverflow",
    "CycleDetected",
    "CardError",
    "StaleCardScheduleError",
    "AuthorityError",
    "AmbiguousCommandError",
]

__version__ = "1.1.0"
