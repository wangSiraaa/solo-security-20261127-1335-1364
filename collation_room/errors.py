"""编目室可预期的错误类型。"""


class CollationError(Exception):
    """所有业务错误的基类。"""


class FormatError(CollationError):
    """版单、手册或实带的声明格式不合法。"""


class ConflictDetected(CollationError):
    """开柜前发现同一实带可签出不同动作。"""

    def __init__(self, message: str, witness: dict):
        super().__init__(message)
        self.witness = witness


class UnknownRecordError(CollationError):
    """离线柜档中找不到指定内容或柜号。"""
