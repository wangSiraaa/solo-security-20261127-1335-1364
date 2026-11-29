"""征集亭可预期错误。

每一类失败都对应一条被明确拒绝的同意路径：程序不允许在证据不足时
"将就" 出一件同意件。
"""

from __future__ import annotations


class KioskError(Exception):
    """征集亭域错误基类。"""


class DeviceConfigurationError(KioskError):
    """设备合同参数本身不可兑现（布展前就必须拒绝）。"""


class ProtectedPathClosed(KioskError):
    """唯一的受保护输入通路已断开，签单没有可信输入可用。"""


class UntrustedInput(KioskError):
    """信号来自节目内部勾选等非馆方控件，不能充当同意证据。"""


class VisibilityNotMet(KioskError):
    """拟同意的范围没有被观众在受保护取景框内完整看见。"""


class ScopeRejected(KioskError):
    """申请范围与所选合同不兼容（独立小窗不接受局部、或范围越界）。"""


class RegistryRejected(KioskError):
    """公开名册接收席独立复核后拒绝该回执。"""
