class CtlError(Exception):
    """Recoverable controller error shown to the operator."""


class VerificationError(CtlError):
    """Package bytes do not match the approved set."""


class StateError(CtlError):
    """Persistent state or machine transition is invalid."""


class PowerCut(Exception):
    """Raised in-process to simulate an abrupt power loss after durable I/O."""

    def __init__(self, phase: str, exit_code: int = 42):
        super().__init__(f"simulated power loss after {phase}")
        self.phase = phase
        self.exit_code = exit_code


class CatalogError(CtlError):
    """现场目录编码、代次或访问状态不合法（含失败关闭的降级请求）。"""


class BusinessError(CtlError):
    """现场业务（合同、权威介质、订单、交接）不允许的操作。"""
