"""布展前固定的设备合同与唯一受保护输入通路。

两种合同在布展前二选一，参数不可在签单中途变更：

* ``independent_panel``：馆方独立小窗 + 实体同意键。小窗只有固定的用途栏，
  不能选择局部区域；主屏按原比例摆完整对照，适合必须验足全幅的藏家。
* ``touchscreen``：通路接到触屏，馆方专用操作带占去两列，观众只能在受保护
  取景框内确认一个经授权的裁切版；没实际看过的列不能成为同意证据。

输入事件必须携带通路标识。节目内部画的勾（``in_program_check``）永远不被
接受为馆方控件输入——画在节目内的勾不代表观众点了馆方控件。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

from .errors import DeviceConfigurationError, UntrustedInput


class ContractKind(str, Enum):
    INDEPENDENT_PANEL = "independent_panel"
    TOUCHSCREEN = "touchscreen"


# 受保护通路的固定标识。设备出厂即固化，节目内容无法伪造这些路径。
PANEL_KEY_PATH = "trusted://independent-window/physical-consent-key"
TOUCH_VIEWFINDER_PATH = "trusted://touchscreen/protected-viewfinder"
# 节目内部勾选：出现在应用绘制的画面里，不属于馆方控件。
IN_PROGRAM_CHECK_PATH = "in_program_check"


@dataclass(frozen=True)
class DeviceProfile:
    """一份可兑现的设备合同。

    ``protected_path`` 是该设备唯一的受保护输入通路。``path_connected``
    模拟通路是否在线：布撤展、硬件故障时可断开；断开期间任何签单都因
    缺少可信输入而失败。
    """

    contract: ContractKind
    panel_width: int
    panel_height: int
    protected_path: str
    # 触屏合同中馆方专用操作带占去的列数（独立面板为 0）。
    operator_band_columns: int = 0
    contract_name: str = ""
    path_connected: bool = True
    # 小窗固定用途栏：独立面板合同下用途在独立小窗核对，不提供局部选择。
    window_purpose_only: bool = False

    @staticmethod
    def independent_panel(
        *,
        panel_width: int = 10,
        panel_height: int = 6,
        path_connected: bool = True,
    ) -> "DeviceProfile":
        if panel_width < 1 or panel_height < 1:
            raise DeviceConfigurationError("面板宽高必须为正")
        return DeviceProfile(
            contract=ContractKind.INDEPENDENT_PANEL,
            panel_width=panel_width,
            panel_height=panel_height,
            protected_path=PANEL_KEY_PATH,
            operator_band_columns=0,
            contract_name="独立小窗+实体同意键合同",
            path_connected=path_connected,
            window_purpose_only=True,
        )

    @staticmethod
    def touchscreen(
        *,
        panel_width: int = 10,
        panel_height: int = 6,
        operator_band_columns: int = 2,
        path_connected: bool = True,
    ) -> "DeviceProfile":
        if panel_width < 1 or panel_height < 1:
            raise DeviceConfigurationError("面板宽高必须为正")
        if operator_band_columns < 0 or operator_band_columns >= panel_width:
            raise DeviceConfigurationError(
                f"操作带 {operator_band_columns} 列占满或超出 {panel_width} 列面板，"
                "受保护取景框将无地可容"
            )
        return DeviceProfile(
            contract=ContractKind.TOUCHSCREEN,
            panel_width=panel_width,
            panel_height=panel_height,
            protected_path=TOUCH_VIEWFINDER_PATH,
            operator_band_columns=operator_band_columns,
            contract_name="触屏受保护取景框合同",
            path_connected=path_connected,
            window_purpose_only=False,
        )

    @property
    def viewfinder_width(self) -> int:
        """受保护取景框实际可用列数（触屏扣除馆方操作带）。"""

        return self.panel_width - self.operator_band_columns

    def require_path_connected(self) -> None:
        if not self.path_connected:
            from .errors import ProtectedPathClosed

            raise ProtectedPathClosed(
                f"唯一受保护输入通路 {self.protected_path} 已断开，"
                "节目中的勾不能替代馆方控件"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract": self.contract.value,
            "contract_name": self.contract_name,
            "panel_width": self.panel_width,
            "panel_height": self.panel_height,
            "protected_path": self.protected_path,
            "operator_band_columns": self.operator_band_columns,
            "viewfinder_width": self.viewfinder_width,
            "window_purpose_only": self.window_purpose_only,
            "path_connected": self.path_connected,
        }


@dataclass(frozen=True)
class Viewport:
    """一次真实呈现中受保护取景框对准照片的取景状态。

    ``offset`` 是取景框左缘落在照片上的列偏移；可见列即
    ``[offset, offset + viewfinder_width)`` 与照片宽度的交集。
    """

    offset: int = 0

    def visible_columns(self, photo_width: int, viewfinder_width: int) -> tuple[int, int]:
        if self.offset < 0 or self.offset >= max(photo_width, 1):
            raise ValueError(f"取景偏移 {self.offset} 越出照片宽 {photo_width}")
        start = self.offset
        end = min(photo_width, self.offset + viewfinder_width)
        return start, end

    def to_dict(self) -> dict[str, Any]:
        return {"offset": self.offset}


@dataclass(frozen=True)
class InputEvent:
    """一次签单输入。只有来自设备受保护通路的事件才可能有效。

    ``session_nonce`` 标识一次馆方签署会话：同一件回执重放时 nonce 不变
    （幂等）；重新办理是一次新的可信会话，携带新 nonce，因而产生新回执。
    """

    path: str
    kind: str = "consent"
    detail: str = ""
    session_nonce: str = "session-0001"

    def verify(self, device: DeviceProfile) -> None:
        """核对事件确实发自该设备唯一的受保护输入通路。"""

        if self.path == IN_PROGRAM_CHECK_PATH:
            raise UntrustedInput(
                "节目内部绘制的勾选不是馆方控件：画在节目内的勾不能代表观众"
                "按下实体同意键或在受保护取景框确认"
            )
        if self.path != device.protected_path:
            raise UntrustedInput(
                f"输入来自 {self.path!r}，本设备唯一受保护通路是 "
                f"{device.protected_path!r}"
            )
        device.require_path_connected()

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "kind": self.kind,
            "detail": self.detail,
            "session_nonce": self.session_nonce,
        }
