"""同意件：签单规则与不可变回执。

签单把四件事一次性固化：

1. 实际用到的 FontStudio 锁版（lock_id / 包哈希 / 准入 / 画布哈希）；
2. 观众真实看见的取景范围（来自呈现快照，而非申请方自述）；
3. 公开用途（独立小窗的固定用途栏 / 触屏用途栏）；
4. 名册实际将收到的版本（全幅原件哈希，或经授权裁切版哈希）。

合同规则：

* 独立面板合同只接受全幅申请，且主屏必须原比例同时看清每一列；漏看一列
  即拒。实体同意键是唯一可信输入。
* 触屏合同接受全幅或局部，但拟公开的每一列都必须落进受保护取景框实际
  可见区间；操作带占去的两列不属于取景框，没看过的列不能算同意。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..canonical import canonical_hash
from .devices import ContractKind, DeviceProfile, InputEvent
from .errors import (
    ProtectedPathClosed,
    ScopeRejected,
    UntrustedInput,
    VisibilityNotMet,
)
from .photos import Application, Photo, Scope, application_hash, scope_hash
from .presentation import Presentation


@dataclass(frozen=True)
class ConsentReceipt:
    """馆方真实同意件。内容哈希即回执单号凭据，可独立复核。"""

    receipt_id: str
    order_no: str
    application_hash: str
    contract: str
    purpose: str
    requested_scope: dict[str, Any]
    consented_scope: dict[str, Any]
    delivered: dict[str, Any]
    visible_columns: dict[str, Any]
    input_event: dict[str, Any]
    font_lock: dict[str, Any]
    presentation_id: str
    comparison_hash: str
    evidence_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "order_no": self.order_no,
            "application_hash": self.application_hash,
            "contract": self.contract,
            "purpose": self.purpose,
            "requested_scope": self.requested_scope,
            "consented_scope": self.consented_scope,
            "delivered": self.delivered,
            "visible_columns": self.visible_columns,
            "input_event": self.input_event,
            "font_lock": self.font_lock,
            "presentation_id": self.presentation_id,
            "comparison_hash": self.comparison_hash,
            "evidence_hash": self.evidence_hash,
        }


def _delivered_version(photo: Photo, scope: Scope) -> dict[str, Any]:
    """计算名册实际将收到的版本：全幅原件或经授权裁切版。"""

    if scope.full_frame:
        return {
            "kind": "full_frame",
            "photo_hash": photo.content_hash(),
            "start": 0,
            "end": photo.width,
            "width": photo.width,
        }
    start, end = scope.start, scope.end  # type: ignore[assignment]
    crop = photo.crop(start, end, label=f"consent-{start}-{end}")
    return {
        "kind": "authorized_crop",
        "photo_hash": crop.content_hash(),
        "source_photo_hash": photo.content_hash(),
        "start": start,
        "end": end,
        "width": end - start,
    }


class ConsentSigner:
    """按所选设备合同把一次呈现 + 一次可信输入固化成同意件。"""

    def sign(
        self,
        app: Application,
        photo: Photo,
        presentation: Presentation,
        device: DeviceProfile,
        event: InputEvent,
    ) -> ConsentReceipt:
        # 1. 可信输入是第一道闸：通路断开或节目内勾选一律失败。
        event.verify(device)

        if photo.content_hash() != app.photo_hash:
            raise ValueError("签单照片与申请照片不一致")
        if presentation.application_order != app.order_no:
            raise ValueError("呈现快照不属于该单号的申请")

        scope = app.scope
        visible = presentation.visible_photo_columns(photo.content_hash())
        if visible is None:
            raise VisibilityNotMet("呈现快照中找不到该照片的任何可见区域")
        vis_start, vis_end = visible

        if device.contract == ContractKind.INDEPENDENT_PANEL:
            consented = self._sign_panel(app, scope, photo, vis_start, vis_end)
        else:
            consented = self._sign_touch(app, scope, photo, vis_start, vis_end, device)

        delivered = _delivered_version(photo, consented)
        font_lock = dict(presentation.font_lock)
        lock_ref = {
            "lock_id": font_lock["lock_id"],
            "package_id": font_lock["package_id"],
            "package_content_hash": font_lock["package_content_hash"],
            "admission_id": font_lock["admission_id"],
            "canvas_hash": font_lock["canvas_hash"],
            "promise": font_lock["promise"],
        }
        app_hash = application_hash(app)
        body = {
            "order_no": app.order_no,
            "application_hash": app_hash,
            "contract": device.contract.value,
            "purpose": app.purpose,
            "requested_scope": scope.to_dict(),
            "consented_scope": consented.to_dict(),
            "delivered": delivered,
            "visible_columns": {"start": vis_start, "end": vis_end},
            "input_event": event.to_dict(),
            "font_lock": lock_ref,
            "presentation_id": presentation.presentation_id,
            "comparison_hash": app.comparison_hash,
            "scope_hash": scope_hash(consented),
        }
        evidence = canonical_hash(body)
        return ConsentReceipt(
            receipt_id="rcpt_" + evidence[:20],
            order_no=app.order_no,
            application_hash=app_hash,
            contract=device.contract.value,
            purpose=app.purpose,
            requested_scope=scope.to_dict(),
            consented_scope=consented.to_dict(),
            delivered=delivered,
            visible_columns={"start": vis_start, "end": vis_end},
            input_event=event.to_dict(),
            font_lock=lock_ref,
            presentation_id=presentation.presentation_id,
            comparison_hash=app.comparison_hash,
            evidence_hash=evidence,
        )

    def _sign_panel(
        self,
        app: Application,
        scope: Scope,
        photo: Photo,
        vis_start: int,
        vis_end: int,
    ) -> Scope:
        # 独立小窗只有固定用途栏，不能选择部分区域。
        if not scope.full_frame:
            raise ScopeRejected(
                "独立小窗合同不提供局部选择：小窗只有固定用途栏，"
                f"申请的局部 [{scope.start},{scope.end}) 不能在本合同签单"
            )
        # 主屏必须原比例同时看清全幅九列；漏看一列都不构成全幅同意。
        if not (vis_start == 0 and vis_end == photo.width):
            raise VisibilityNotMet(
                f"全幅 {photo.width} 列未同时看清，实际可见仅 "
                f"[{vis_start},{vis_end})；独立面板合同不能替漏看的列作证"
            )
        return Scope.whole()

    def _sign_touch(
        self,
        app: Application,
        scope: Scope,
        photo: Photo,
        vis_start: int,
        vis_end: int,
        device: DeviceProfile,
    ) -> Scope:
        if scope.full_frame:
            wanted = (0, photo.width)
        else:
            wanted = (scope.start, scope.end)  # type: ignore[assignment]
        # 拟公开的每一列都必须在受保护取景框实际可见区间内。
        if not (vis_start <= wanted[0] and vis_end >= wanted[1]):
            raise VisibilityNotMet(
                f"拟同意列区间 [{wanted[0]},{wanted[1]}) 超出受保护取景框"
                f"实际可见区间 [{vis_start},{vis_end})；操作带占去 "
                f"{device.operator_band_columns} 列，观众尚未看过的部分"
                "不能作为已同意公开的证据"
            )
        if wanted[1] > photo.width or wanted[0] < 0:
            raise ScopeRejected("同意范围越出照片边界")
        return Scope.whole() if scope.full_frame else Scope.segment(wanted[0], wanted[1])
