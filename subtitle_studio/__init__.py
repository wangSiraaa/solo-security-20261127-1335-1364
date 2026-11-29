"""Restricted declarative grid-font importer and safe subtitle compositor."""

from .errors import (
    AgreementError,
    BudgetExceeded,
    CanvasOverflow,
    CycleDetected,
    DeliveryError,
    FrameMismatch,
    OrderError,
    PackageFormatError,
    PackageQuotaError,
    StaleAdmissionError,
    StudioError,
    TouringError,
)
from .studio import FontStudio

# Descriptive aliases for integrators looking for an importer/compositor.
FontImporter = FontStudio
SubtitleCompositor = FontStudio
from .profiles import LayoutProfile, MachinePolicy
from .touring import TouringOffice, TouringReceiver

__all__ = [
    "FontStudio",
    "FontImporter",
    "SubtitleCompositor",
    "LayoutProfile",
    "MachinePolicy",
    "TouringOffice",
    "TouringReceiver",
    "StudioError",
    "PackageFormatError",
    "PackageQuotaError",
    "StaleAdmissionError",
    "BudgetExceeded",
    "CanvasOverflow",
    "CycleDetected",
    "TouringError",
    "AgreementError",
    "OrderError",
    "DeliveryError",
    "FrameMismatch",
]

__version__ = "1.0.0"
