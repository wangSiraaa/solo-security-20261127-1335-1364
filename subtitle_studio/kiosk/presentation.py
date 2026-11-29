"""真实呈现：把 FontStudio 锁版固化进同意证据。

呈现阶段做两件事：

1. 调用 :class:`~subtitle_studio.FontStudio` 把公开用途字样按展商选定的
   合规字模包锁定为一个不可变版面，回执固化实际用到的 lock_id、包内容
   哈希、准入令牌与画布快照哈希；
2. 按设备合同计算观众**实际看见**的取景范围。独立面板主屏原比例全幅对照、
   小窗固定用途栏；触屏取景框扣除馆方操作带后，只记录视野内的列。

呈现是一份只读快照，签单只引用快照，不引用可变的现场状态。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..canonical import canonical_hash
from ..studio import FontStudio
from .devices import DeviceProfile, Viewport
from .photos import Application, Photo


@dataclass(frozen=True)
class PresentedSurface:
    """一块屏幕上的一次真实呈现及其可见列（半开区间 [start, end)）。

    ``proves_photo_visibility`` 为 False 的面（独立小窗用途栏、触屏用途条）
    只证明观众看见了用途字样，不证明照片的任何列被看见，因此不参与照片
    可见区间的聚合。
    """

    surface: str
    photo_hash: str
    visible_start: int
    visible_end: int
    photo_width: int
    proves_photo_visibility: bool = True

    @property
    def visible_columns(self) -> tuple[int, int]:
        return self.visible_start, self.visible_end

    @property
    def visible_count(self) -> int:
        return self.visible_end - self.visible_start

    def covers(self, start: int, end: int) -> bool:
        return self.visible_start <= start and self.visible_end >= end

    def to_dict(self) -> dict[str, Any]:
        return {
            "surface": self.surface,
            "photo_hash": self.photo_hash,
            "photo_width": self.photo_width,
            "visible_start": self.visible_start,
            "visible_end": self.visible_end,
            "visible_count": self.visible_count,
            "proves_photo_visibility": self.proves_photo_visibility,
        }


@dataclass(frozen=True)
class Presentation:
    """一次完整呈现的只读快照（含 FontStudio 锁版与所有屏幕可见范围）。"""

    presentation_id: str
    device: dict[str, Any]
    application_order: str
    surfaces: tuple[PresentedSurface, ...]
    viewport: dict[str, Any]
    font_lock: dict[str, Any]
    purpose: str
    scope: dict[str, Any]

    def visible_photo_columns(self, photo_hash: str) -> tuple[int, int] | None:
        """该照片在本次呈现中被观众实际看见的最大连续列区间。

        只统计真正证明照片可见性的面；用途栏/用途条不计入。
        """

        match = [
            s for s in self.surfaces
            if s.photo_hash == photo_hash and s.proves_photo_visibility
        ]
        if not match:
            return None
        return min(s.visible_start for s in match), max(s.visible_end for s in match)

    def to_dict(self) -> dict[str, Any]:
        return {
            "presentation_id": self.presentation_id,
            "device": self.device,
            "application_order": self.application_order,
            "purpose": self.purpose,
            "scope": self.scope,
            "viewport": self.viewport,
            "surfaces": [s.to_dict() for s in self.surfaces],
            "font_lock": self.font_lock,
        }


class Presenter:
    """用 FontStudio 锁用途字样，并按设备合同生成呈现快照。"""

    def __init__(self, studio: FontStudio, *, package_id: str = "fangyuan") -> None:
        self.studio = studio
        self.package_id = package_id

    def _lock_purpose(self, purpose: str) -> dict[str, Any]:
        # 用途栏用一块独立的小画布锁定；line_width 与画布同宽，保证字样
        # 完整提交。lock 是内容寻址快照，之后改包不会改写旧 lock。
        # 画布按用途长度给足行数，避免长用途栏触发版面越界。
        line_height = 6
        canvas_width = 16
        max_lines = max(1, (len(purpose) + 3) // 4)
        canvas_height = max(12, line_height * (max_lines + 1))
        lock = self.studio.lock_layout(
            purpose,
            package_id=self.package_id,
            line_width=canvas_width,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
        )
        package, admission = self.studio.get_package(lock["package_id"])
        return {
            "lock_id": lock["lock_id"],
            "package_id": lock["package_id"],
            "package_content_hash": package.content_hash,
            "admission_id": admission.admission_id,
            "promise": lock["promise"],
            "profile": lock["profile"],
            "canvas_hash": canonical_hash(lock["canvas"]["matrix"]),
            "canvas_filled_cells": lock["canvas"]["filled_cells"],
            "canvas": lock["canvas"],
            "condition_decisions": lock["condition_decisions"],
        }

    def present(
        self,
        app: Application,
        photo: Photo,
        comparison: Photo,
        device: DeviceProfile,
        viewport: Viewport | None = None,
        *,
        main_panel_visible_width: int | None = None,
    ) -> Presentation:
        if photo.content_hash() != app.photo_hash:
            raise ValueError("呈现的照片与申请指定的照片哈希不一致")
        if comparison.content_hash() != app.comparison_hash:
            raise ValueError("呈现的比对图与申请指定的比对图哈希不一致")

        viewport = viewport or Viewport()
        font_lock = self._lock_purpose(app.purpose)
        surfaces: list[PresentedSurface] = []

        if device.contract.value == "independent_panel":
            # 主屏：原比例完整对照（不准缩放/翻页）。能否同时看清由列宽与
            # 面板宽度决定——这里如实记录实际可容纳的列，签单阶段再判定。
            # main_panel_visible_width 仅用于模拟遮挡/故障导致的漏看场景。
            fit = min(photo.width, main_panel_visible_width or device.panel_width)
            if main_panel_visible_width is not None and not (
                1 <= main_panel_visible_width <= device.panel_width
            ):
                raise ValueError("主屏可见宽度必须落在面板宽度内")
            surfaces.append(
                PresentedSurface(
                    surface="main_panel_full_comparison",
                    photo_hash=photo.content_hash(),
                    visible_start=0,
                    visible_end=fit,
                    photo_width=photo.width,
                )
            )
            surfaces.append(
                PresentedSurface(
                    surface="main_panel_full_comparison",
                    photo_hash=comparison.content_hash(),
                    visible_start=0,
                    visible_end=min(comparison.width, device.panel_width),
                    photo_width=comparison.width,
                )
            )
            # 馆方独立小窗：固定用途栏，不含局部选择控件；它只证明用途，
            # 不证明照片列可见，故 proves_photo_visibility=False。
            surfaces.append(
                PresentedSurface(
                    surface="independent_window_purpose_bar",
                    photo_hash=photo.content_hash(),
                    visible_start=0,
                    visible_end=min(photo.width, device.panel_width),
                    photo_width=photo.width,
                    proves_photo_visibility=False,
                )
            )
        else:
            # 触屏：馆方操作带占去两列，受保护取景框只剩 viewfinder_width 列。
            start, end = viewport.visible_columns(photo.width, device.viewfinder_width)
            surfaces.append(
                PresentedSurface(
                    surface="protected_viewfinder",
                    photo_hash=photo.content_hash(),
                    visible_start=start,
                    visible_end=end,
                    photo_width=photo.width,
                )
            )
            # 用途栏仍在屏上，但局部范围只能在受保护取景框内确认；用途条
            # 本身不证明照片可见性。
            surfaces.append(
                PresentedSurface(
                    surface="touchscreen_purpose_strip",
                    photo_hash=photo.content_hash(),
                    visible_start=start,
                    visible_end=end,
                    photo_width=photo.width,
                    proves_photo_visibility=False,
                )
            )

        body = {
            "device": device.to_dict(),
            "application_order": app.order_no,
            "surfaces": [s.to_dict() for s in surfaces],
            "viewport": viewport.to_dict(),
            "font_lock_id": font_lock["lock_id"],
            "purpose": app.purpose,
            "scope": app.scope.to_dict(),
        }
        return Presentation(
            presentation_id="pres_" + canonical_hash(body)[:20],
            device=device.to_dict(),
            application_order=app.order_no,
            surfaces=tuple(surfaces),
            viewport=viewport.to_dict(),
            font_lock=font_lock,
            purpose=app.purpose,
            scope=app.scope.to_dict(),
        )
