"""黑白格与分片的数据结构。

分片本身只含随机格，不携带任何对齐标记或版次信息：标齐信息封在信封上，
拆开且两席位对版成功后才交给收件室使用，避免保管人单独见到多余材料。
"""

from __future__ import annotations

from dataclasses import dataclass
import enum
from typing import Iterable


class ShareKind(str, enum.Enum):
    VISUAL = "visual"   # 普通灯箱片：每个原格 -> 两枚横向小格
    DIGITAL = "digital"  # 原尺寸编码格：仅供校准双路读头


@dataclass(frozen=True)
class Grid:
    """一张 0/1 黑白格画布，1 表示有墨。"""

    matrix: tuple[tuple[int, int], ...]

    def __post_init__(self) -> None:
        if not self.matrix:
            raise ValueError("grid must have at least one row")
        width = len(self.matrix[0])
        if width == 0 or any(len(row) != width for row in self.matrix):
            raise ValueError("all rows must share a non-zero width")
        for row in self.matrix:
            if any(v not in (0, 1) for v in row):
                raise ValueError("grid cells must be 0 or 1")

    # ---- 基础属性 ----
    @property
    def width(self) -> int:
        return len(self.matrix[0])

    @property
    def height(self) -> int:
        return len(self.matrix)

    @property
    def cells(self) -> int:
        return self.width * self.height

    def cell(self, x: int, y: int) -> int:
        return self.matrix[y][x]

    # ---- 构造与序列化 ----
    @classmethod
    def from_rows(cls, rows: Iterable[Iterable[int]]) -> "Grid":
        return cls(tuple(tuple(int(v) for v in row) for row in rows))

    @classmethod
    def from_fontstudio_canvas(cls, canvas) -> "Grid":
        """把 FontStudio 锁定后的 CanvasReadback 直接转成密图格。"""

        return cls.from_rows(canvas.matrix)

    def to_dict(self) -> dict:
        return {"width": self.width, "height": self.height, "matrix": self.matrix}

    @classmethod
    def from_dict(cls, data: dict) -> "Grid":
        return cls(tuple(tuple(row) for row in data["matrix"]))

    # ---- 展示 ----
    def render(self, filled: str = "#", empty: str = ".") -> str:
        return "\n".join("".join(filled if v else empty for v in row) for row in self.matrix)

    def __str__(self) -> str:
        return self.render()


@dataclass(frozen=True)
class Share:
    """寄给某一席保管人的一片。

    - kind=visual 时 grid 物理宽 = 2 * 原密图宽（横向像素对）；
    - kind=digital 时 grid 与原密图同尺寸。
    mail_id 是寄片号，catalog 里只能看到它与版式/尺寸，看不到内容。
    """

    kind: ShareKind
    seat: int
    mail_id: str
    grid: Grid

    def __post_init__(self) -> None:
        if self.seat not in (1, 2):
            raise ValueError("seat must be 1 or 2")
        if not self.mail_id:
            raise ValueError("mail_id is required")
