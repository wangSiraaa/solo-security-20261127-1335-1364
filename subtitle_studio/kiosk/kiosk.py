"""征集亭门面：一条受保护输入通路串起申请、呈现、签单、入册。

工作流与题目叙述一一对应：

1. 布展前选一份可兑现合同（独立面板 / 触屏），设备先固定；
2. 展商导入任意合规节目字形（走 FontStudio 声明式包准入）；
3. 藏家递交申请：照片 + 公开用途 + 比对图 + 全幅/局部范围；
4. 真实呈现（锁用途字样、记录可见取景范围）；
5. 馆方控件经唯一受保护通路签单，固化锁版/可见范围/用途/交付版本；
6. 名册接收席独立复核后收件，回执号可反查实际入册版本。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..studio import FontStudio
from .consent import ConsentReceipt, ConsentSigner
from .devices import DeviceProfile, InputEvent, Viewport
from .photos import Application, Photo, PhotoLibrary, Scope
from .presentation import Presentation, Presenter
from .registry import PublicRegistry, RegistryEntry


@dataclass
class Kiosk:
    device: DeviceProfile
    studio: FontStudio
    library: PhotoLibrary
    presenter: Presenter
    signer: ConsentSigner
    registry: PublicRegistry

    @classmethod
    def bootstrap(
        cls,
        device: DeviceProfile,
        *,
        store_dir: str | Path | None = None,
        package_id: str = "fangyuan",
        shared_registry: PublicRegistry | None = None,
    ) -> "Kiosk":
        """布展：固定设备合同，准备 FontStudio、照片库与名册接收席。

        两个合同共用同一柜台时，传入同一个 ``shared_registry``（其内部
        FontStudio 与照片库也随之共享），保证两单的入册复核在同一接收席完成。
        """

        if shared_registry is not None:
            studio = shared_registry.studio
            library = shared_registry.library
            registry = shared_registry
        else:
            studio = FontStudio(store_dir=store_dir)
            library = PhotoLibrary()
            registry = PublicRegistry(studio, library)
        presenter = Presenter(studio, package_id=package_id)
        return cls(
            device=device,
            studio=studio,
            library=library,
            presenter=presenter,
            signer=ConsentSigner(),
            registry=registry,
        )

    # ---------- 布展 / 节目字形 ----------

    def import_program_font(self, source: "str | Path | dict[str, Any]") -> dict[str, Any]:
        """展商可导入任意合规声明式节目字形；不合规由 FontStudio 拒绝。"""

        return self.studio.import_package(source)

    def use_program_font(self, package_id: str) -> None:
        # 触发一次解析，确保包确实已准入，再切换呈现用字模。
        self.studio.get_package(package_id)
        self.presenter.package_id = package_id

    # ---------- 照片与申请 ----------

    def intake_photo(self, photo: Photo) -> str:
        return self.library.add(photo)

    def apply(
        self,
        order_no: str,
        photo: Photo,
        purpose: str,
        comparison: Photo,
        scope: Scope,
        note: str = "",
    ) -> Application:
        self.library.add(photo)
        self.library.add(comparison)
        return Application(
            order_no=order_no,
            photo_hash=photo.content_hash(),
            purpose=purpose,
            comparison_hash=comparison.content_hash(),
            scope=scope,
            note=note,
        )

    # ---------- 呈现与签单 ----------

    def present(
        self,
        app: Application,
        *,
        viewport: Viewport | None = None,
        main_panel_visible_width: int | None = None,
    ) -> Presentation:
        photo = self.library.get(app.photo_hash)
        comparison = self.library.get(app.comparison_hash)
        return self.presenter.present(
            app,
            photo,
            comparison,
            self.device,
            viewport,
            main_panel_visible_width=main_panel_visible_width,
        )

    def sign(
        self,
        app: Application,
        presentation: Presentation,
        event: InputEvent,
    ) -> ConsentReceipt:
        photo = self.library.get(app.photo_hash)
        return self.signer.sign(app, photo, presentation, self.device, event)

    def present_and_sign(
        self,
        app: Application,
        event: InputEvent,
        *,
        viewport: Viewport | None = None,
        main_panel_visible_width: int | None = None,
    ) -> ConsentReceipt:
        presentation = self.present(
            app,
            viewport=viewport,
            main_panel_visible_width=main_panel_visible_width,
        )
        return self.sign(app, presentation, event)

    # ---------- 入册 ----------

    def submit_to_registry(self, receipt: ConsentReceipt, app: Application) -> RegistryEntry:
        return self.registry.deliver(receipt, app)

    def audit_trail(self) -> list[dict[str, Any]]:
        return [r.to_dict() for r in self.registry.audit_log()]

    def registry_entries(self) -> list[dict[str, Any]]:
        return [e.to_dict() for e in self.registry.entries()]
