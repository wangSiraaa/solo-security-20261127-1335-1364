"""Restricted declarative grid-font importer and safe subtitle compositor."""

from .errors import (
    BudgetExceeded,
    CanvasOverflow,
    CycleDetected,
    DeliveryBlockedError,
    GranularityError,
    IndivisibleProductError,
    InvalidIssuanceState,
    IssuanceError,
    OneSealPerWindowError,
    PackageFormatError,
    PackageQuotaError,
    RevokedStrokeError,
    StaleAdmissionError,
    StudioError,
    UnknownItemError,
    UnsignedIssuanceError,
    WitnessMismatchError,
)
from .studio import FontStudio

# Descriptive aliases for integrators looking for an importer/compositor.
FontImporter = FontStudio
SubtitleCompositor = FontStudio
from .profiles import LayoutProfile, MachinePolicy

from .issuance import (
    Cabinet,
    Credential,
    Fabrication,
    Hall,
    IssuanceOffice,
    Provider,
    ProviderRegistry,
    RevocationRegistry,
    Segment,
    Seal,
    SealWindowRegistry,
    Witness,
    WHOLE_PAGE,
    WHOLE_SET_SIGNED,
    SEGMENT,
    SEGMENTABLE,
    fabricate,
    verify_fabrication,
)
from .fulfilment import BackOrder, FulfilmentOffice, Order, OrderSegment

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
    # issuance / licensing / fulfilment
    "IssuanceError",
    "IndivisibleProductError",
    "UnsignedIssuanceError",
    "GranularityError",
    "OneSealPerWindowError",
    "RevokedStrokeError",
    "DeliveryBlockedError",
    "WitnessMismatchError",
    "UnknownItemError",
    "InvalidIssuanceState",
    "IssuanceOffice",
    "FulfilmentOffice",
    "ProviderRegistry",
    "Provider",
    "RevocationRegistry",
    "Cabinet",
    "Hall",
    "Fabrication",
    "Credential",
    "Segment",
    "Seal",
    "SealWindowRegistry",
    "Witness",
    "Order",
    "OrderSegment",
    "BackOrder",
    "fabricate",
    "verify_fabrication",
    "WHOLE_SET_SIGNED",
    "SEGMENTABLE",
    "WHOLE_PAGE",
    "SEGMENT",
]

__version__ = "1.0.0"
