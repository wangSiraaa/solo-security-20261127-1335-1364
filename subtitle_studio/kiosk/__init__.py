"""本地巡展征集亭（collection kiosk）。

本子系统在 :class:`~subtitle_studio.FontStudio` 之上构建一条可复核的同意证据链：

    申请（照片 + 公开用途 + 比对图）
      -> 真实呈现（FontStudio 锁定用途字样，记录可见取景范围）
      -> 受保护输入通路（物理同意键 / 受保护取景框，节目内勾选不算）
      -> 同意回执（固化锁版、可见范围、用途、实际交付版本）
      -> 公开名册（独立重算全部哈希，只凭馆方真实同意件收件，幂等）

设计原则与 FontStudio 一致：所有身份都是内容哈希，所有承诺都绑定一份
不可变快照；名册不信任申请方的口头声明，只重算证据。
"""

from .kiosk import Kiosk
from .devices import (
    ContractKind,
    DeviceProfile,
    InputEvent,
    Viewport,
    PANEL_KEY_PATH,
    TOUCH_VIEWFINDER_PATH,
    IN_PROGRAM_CHECK_PATH,
)
from .photos import (
    Photo,
    PhotoLibrary,
    Scope,
    Application,
    application_hash,
    scope_hash,
)
from .presentation import Presentation, PresentedSurface, Presenter
from .consent import ConsentReceipt, ConsentSigner
from .registry import PublicRegistry, RegistryEntry, RegistryRejected
from .errors import (
    KioskError,
    DeviceConfigurationError,
    ProtectedPathClosed,
    UntrustedInput,
    VisibilityNotMet,
    ScopeRejected,
)

__all__ = [
    "Kiosk",
    "ContractKind",
    "DeviceProfile",
    "InputEvent",
    "Viewport",
    "PANEL_KEY_PATH",
    "TOUCH_VIEWFINDER_PATH",
    "IN_PROGRAM_CHECK_PATH",
    "Photo",
    "PhotoLibrary",
    "Scope",
    "Application",
    "application_hash",
    "scope_hash",
    "Presentation",
    "PresentedSurface",
    "Presenter",
    "ConsentReceipt",
    "ConsentSigner",
    "PublicRegistry",
    "RegistryEntry",
    "RegistryRejected",
    "KioskError",
    "DeviceConfigurationError",
    "ProtectedPathClosed",
    "UntrustedInput",
    "VisibilityNotMet",
    "ScopeRejected",
]
