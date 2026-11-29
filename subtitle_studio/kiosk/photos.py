"""照片与申请：全部以内容哈希自证身份。

照片是整数网格（与 FontStudio 的虚拟画布同构），没有外部文件、没有
系统依赖。比对图是另一张独立内容寻址的照片。申请指定三件事：照片、
公开用途、比对图；可附藏家在最后一列留下的修补痕说明（备注，不改变
证据结构）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..canonical import canonical_hash


@dataclass(frozen=True)
class Photo:
    """一张方格照片。矩阵按行存储，列宽对所有行一致。"""

    photo_id: str
    matrix: tuple[tuple[int, ...], ...]
    repair_note: str = ""

    @property
    def width(self) -> int:
        return len(self.matrix[0]) if self.matrix else 0

    @property
    def height(self) -> int:
        return len(self.matrix)

    @property
    def columns(self) -> int:
        return self.width

    def content_hash(self) -> str:
        return canonical_hash(
            {
                "photo_id": self.photo_id,
                "matrix": [list(row) for row in self.matrix],
            }
        )

    def crop(self, start: int, end: int, *, label: str) -> "Photo":
        """返回列区间 [start, end) 的不可变裁切版（原件不离开亭子）。"""

        if not (0 <= start < end <= self.width):
            raise ValueError(f"crop [{start},{end}) 越界，照片宽 {self.width}")
        cropped = tuple(row[start:end] for row in self.matrix)
        return Photo(photo_id=f"{self.photo_id}::{label}", matrix=cropped)

    def to_dict(self) -> dict[str, Any]:
        return {
            "photo_id": self.photo_id,
            "width": self.width,
            "height": self.height,
            "matrix": [list(row) for row in self.matrix],
            "content_hash": self.content_hash(),
            "repair_note": self.repair_note,
        }


class PhotoLibrary:
    """亭内照片库：按内容哈希存取，改一个格就是另一张照片。"""

    def __init__(self) -> None:
        self._by_hash: dict[str, Photo] = {}

    def add(self, photo: Photo) -> str:
        digest = photo.content_hash()
        self._by_hash[digest] = photo
        return digest

    def get(self, digest: str) -> Photo:
        if digest not in self._by_hash:
            raise KeyError(f"亭内没有内容哈希 {digest[:12]} 的照片")
        return self._by_hash[digest]

    def has(self, digest: str) -> bool:
        return digest in self._by_hash


@dataclass(frozen=True)
class Scope:
    """申请的公开范围：全幅，或一个明确同意的列区间 [start, end)。"""

    full_frame: bool
    start: int | None = None
    end: int | None = None

    @staticmethod
    def whole() -> "Scope":
        return Scope(full_frame=True)

    @staticmethod
    def segment(start: int, end: int) -> "Scope":
        if start < 0 or end <= start:
            raise ValueError("局部范围必须是 start>=0 且 end>start 的列区间")
        return Scope(full_frame=False, start=start, end=end)

    @property
    def width(self) -> int | None:
        if self.full_frame:
            return None
        return self.end - self.start  # type: ignore[operator]

    def to_dict(self) -> dict[str, Any]:
        if self.full_frame:
            return {"full_frame": True}
        return {"full_frame": False, "start": self.start, "end": self.end}


def scope_hash(scope: Scope) -> str:
    return canonical_hash(scope.to_dict())


@dataclass(frozen=True)
class Application:
    """藏家申请：照片、公开用途、比对图，以及申请的公开范围。

    比对图（comparison_hash）是独立内容寻址的另一张照片，主屏摆完整对照
    时使用；它与申请照片本身的哈希必须不同。
    """

    order_no: str
    photo_hash: str
    purpose: str
    comparison_hash: str
    scope: Scope
    note: str = ""

    def __post_init__(self) -> None:
        if not self.order_no or not isinstance(self.order_no, str):
            raise ValueError("order_no 必须是非空字符串（单号）")
        if not self.purpose or not isinstance(self.purpose, str):
            raise ValueError("公开用途必须是非空字符串")
        if self.photo_hash == self.comparison_hash:
            raise ValueError("比对图必须是另一张图，不能与申请照片同哈希")

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_no": self.order_no,
            "photo_hash": self.photo_hash,
            "purpose": self.purpose,
            "comparison_hash": self.comparison_hash,
            "scope": self.scope.to_dict(),
            "note": self.note,
        }


def application_hash(app: Application) -> str:
    """申请的身份哈希。照片一改（哪怕只动最后一列修补痕），单号下的
    申请即变成另一份申请，旧同意件立即无法再匹配。"""

    return canonical_hash(app.to_dict())
