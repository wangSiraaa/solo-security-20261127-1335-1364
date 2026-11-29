"""Restricted declarative grid-font importer and safe subtitle compositor."""

from .errors import (
    BudgetExceeded,
    CanvasOverflow,
    ClaimError,
    ContractConflictError,
    CycleDetected,
    EscrowSealError,
    OnSiteOnlyContractError,
    PackageFormatError,
    PackageQuotaError,
    PrintJobError,
    StaleAdmissionError,
    StudioError,
    SupplierAccessError,
    TicketDeskError,
)
from .studio import FontStudio

# Descriptive aliases for integrators looking for an importer/compositor.
FontImporter = FontStudio
SubtitleCompositor = FontStudio
from .profiles import LayoutProfile, MachinePolicy
from .ticketdesk import (
    ANONYMOUS,
    ATTRIBUTABLE,
    Adjudicator,
    TicketDesk,
    contract_capability_notice,
)

__all__ = [
    "FontStudio",
    "FontImporter",
    "SubtitleCompositor",
    "LayoutProfile",
    "MachinePolicy",
    "TicketDesk",
    "Adjudicator",
    "ATTRIBUTABLE",
    "ANONYMOUS",
    "contract_capability_notice",
    "StudioError",
    "PackageFormatError",
    "PackageQuotaError",
    "StaleAdmissionError",
    "BudgetExceeded",
    "CanvasOverflow",
    "CycleDetected",
    "TicketDeskError",
    "ContractConflictError",
    "OnSiteOnlyContractError",
    "EscrowSealError",
    "ClaimError",
    "PrintJobError",
    "SupplierAccessError",
]

__version__ = "1.0.0"
