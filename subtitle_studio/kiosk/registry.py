"""公开名册接收席：只凭馆方真实同意件收照片。

名册不信任亭方或申请方的任何口头声明，收到回执后独立重算：

* 申请哈希是否仍匹配当前申请（照片被换则旧同意件立即失效）；
* 证据哈希是否与回执本体一致（回执被改即拒）；
* FontStudio 锁版是否可在同一 store 上读回，且画布哈希与固化值一致；
* 交付版本哈希是否等于「按同意范围从原件重算」的全幅/裁切哈希——
  触屏局部单只收裁切版，原件哈希绝不出现在名册条目里；
* 可见列是否真实覆盖同意范围，输入是否发自受保护通路。

同一回执（evidence_hash）送两次只产生一件条目；不同回执冒充同一单号
则拒绝。所有尝试都进审计日志，包括被拒原因。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..canonical import canonical_hash
from ..studio import FontStudio
from .consent import _delivered_version
from .devices import IN_PROGRAM_CHECK_PATH
from .errors import RegistryRejected
from .photos import Application, PhotoLibrary, Scope, application_hash


@dataclass
class RegistryEntry:
    entry_id: str
    order_no: str
    receipt_id: str
    evidence_hash: str
    contract: str
    purpose: str
    consented_scope: dict[str, Any]
    delivered_hash: str
    delivered_kind: str
    font_lock_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "order_no": self.order_no,
            "receipt_id": self.receipt_id,
            "evidence_hash": self.evidence_hash,
            "contract": self.contract,
            "purpose": self.purpose,
            "consented_scope": self.consented_scope,
            "delivered_hash": self.delivered_hash,
            "delivered_kind": self.delivered_kind,
            "font_lock_id": self.font_lock_id,
        }


@dataclass
class AuditRecord:
    outcome: str
    order_no: str
    receipt_id: str | None
    reason: str
    evidence_hash: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "order_no": self.order_no,
            "receipt_id": self.receipt_id,
            "evidence_hash": self.evidence_hash,
            "reason": self.reason,
        }


# 回执中除 evidence_hash 外、参与证据哈希的字段（与 consent._body 对齐）。
_EVIDENCE_FIELDS = (
    "order_no",
    "application_hash",
    "contract",
    "purpose",
    "requested_scope",
    "consented_scope",
    "delivered",
    "visible_columns",
    "input_event",
    "font_lock",
    "presentation_id",
    "comparison_hash",
)


class PublicRegistry:
    """公开名册的本地接收席。"""

    def __init__(self, studio: FontStudio, library: PhotoLibrary) -> None:
        self.studio = studio
        self.library = library
        self._entries: dict[str, RegistryEntry] = {}
        self._by_order: dict[str, str] = {}
        self._audit: list[AuditRecord] = []

    # ---------- 独立复核 ----------

    def _reject(self, app: Application | None, receipt: dict[str, Any] | None, reason: str) -> None:
        self._audit.append(
            AuditRecord(
                outcome="rejected",
                order_no=app.order_no if app else (receipt or {}).get("order_no", "?"),
                receipt_id=(receipt or {}).get("receipt_id"),
                evidence_hash=(receipt or {}).get("evidence_hash"),
                reason=reason,
            )
        )
        raise RegistryRejected(reason)

    def verify_receipt(self, receipt: dict[str, Any], app: Application) -> None:
        """全部检查通过才返回；否则记审计并抛 RegistryRejected。"""

        # 1. 回执本体未被篡改：重算证据哈希。
        body = {key: receipt[key] for key in _EVIDENCE_FIELDS if key in receipt}
        # consent 签名时 body 还含 scope_hash；它由 consented_scope 决定，
        # 这里重算后并入，保持与签名侧同一哈希输入。
        body["scope_hash"] = canonical_hash(receipt["consented_scope"])
        if canonical_hash(body) != receipt.get("evidence_hash"):
            self._reject(app, receipt, "证据哈希不匹配：回执在签单后被改动")

        # 2. 申请仍是同一份：照片/用途/比对图/范围任一变化都会改哈希。
        if application_hash(app) != receipt["application_hash"]:
            self._reject(
                app,
                receipt,
                "申请哈希不匹配：照片或用途已变更，旧同意件不能用于新申请",
            )

        # 3. 输入确实来自受保护通路，节目内勾选无效。
        event = receipt["input_event"]
        if event["path"] == IN_PROGRAM_CHECK_PATH:
            self._reject(app, receipt, "输入是节目内勾选，不是馆方控件信号")
        if not event["path"].startswith("trusted://"):
            self._reject(app, receipt, f"输入通路 {event['path']!r} 不受保护")

        # 4. 可见列真实覆盖同意范围。
        scope = receipt["consented_scope"]
        visible = receipt["visible_columns"]
        if scope["full_frame"]:
            photo = self.library.get(app.photo_hash)
            wanted = (0, photo.width)
        else:
            wanted = (scope["start"], scope["end"])
        if not (visible["start"] <= wanted[0] and visible["end"] >= wanted[1]):
            self._reject(
                app,
                receipt,
                f"可见列 [{visible['start']},{visible['end']}) 未覆盖同意范围 "
                f"[{wanted[0]},{wanted[1]})",
            )

        # 5. 独立重算交付版本哈希：全幅或裁切，都从亭内原件重算。
        photo = self.library.get(app.photo_hash)
        if scope["full_frame"]:
            parsed_scope = Scope.whole()
        else:
            parsed_scope = Scope.segment(scope["start"], scope["end"])
        expected = _delivered_version(photo, parsed_scope)
        delivered = receipt["delivered"]
        if delivered["photo_hash"] != expected["photo_hash"]:
            self._reject(
                app,
                receipt,
                "交付版本哈希与按同意范围重算的结果不一致",
            )
        if delivered["kind"] != expected["kind"]:
            self._reject(app, receipt, "交付版本类型（全幅/裁切）与同意范围不符")
        # 局部单的原件哈希绝不允许出现在交付件里。
        if not scope["full_frame"] and delivered.get("photo_hash") == app.photo_hash:
            self._reject(app, receipt, "局部同意单不得交付原件全幅")

        # 6. FontStudio 锁版可独立读回，画布快照与固化哈希一致。
        lock_ref = receipt["font_lock"]
        try:
            lock = self.studio.get_lock(lock_ref["lock_id"])
        except Exception as exc:  # noqa: BLE001 - 名册把一切读回失败都视为拒件
            self._reject(app, receipt, f"FontStudio 锁版无法读回：{exc}")
        if canonical_hash(lock["canvas"]["matrix"]) != lock_ref["canvas_hash"]:
            self._reject(app, receipt, "锁版画布哈希与回执固化值不一致")
        if lock["package_id"] != lock_ref["package_id"]:
            self._reject(app, receipt, "锁版包标识与回执固化值不一致")

    # ---------- 收件（幂等） ----------

    def deliver(self, receipt: ConsentReceipt | dict[str, Any], app: Application) -> RegistryEntry:
        receipt_dict = receipt.to_dict() if hasattr(receipt, "to_dict") else dict(receipt)
        evidence = receipt_dict["evidence_hash"]

        # 先独立复核，再谈幂等：即使单号是新的，证据与当前申请不符也必须拒。
        # （换照片后重投旧确认、被篡改的回执都在这一步被挡下。）
        self.verify_receipt(receipt_dict, app)

        # 幂等：同一回执送两次，正常名册只有一件。
        if evidence in self._entries:
            existing = self._entries[evidence]
            self._audit.append(
                AuditRecord(
                    outcome="duplicate",
                    order_no=existing.order_no,
                    receipt_id=existing.receipt_id,
                    evidence_hash=evidence,
                    reason="同一回执重复投递，返回既有条目，不新收",
                )
            )
            return existing

        # 同一单号已有另一件不同回执：拒绝，防止用新同意件覆盖旧入册。
        if app.order_no in self._by_order:
            self._reject(
                app,
                receipt_dict,
                f"单号 {app.order_no} 已有入册条目，不同回执不能重复入册",
            )

        entry = RegistryEntry(
            entry_id="entry_" + canonical_hash(
                {"order": app.order_no, "evidence": evidence}
            )[:20],
            order_no=app.order_no,
            receipt_id=receipt_dict["receipt_id"],
            evidence_hash=evidence,
            contract=receipt_dict["contract"],
            purpose=receipt_dict["purpose"],
            consented_scope=receipt_dict["consented_scope"],
            delivered_hash=receipt_dict["delivered"]["photo_hash"],
            delivered_kind=receipt_dict["delivered"]["kind"],
            font_lock_id=receipt_dict["font_lock"]["lock_id"],
        )
        self._entries[evidence] = entry
        self._by_order[app.order_no] = evidence
        self._audit.append(
            AuditRecord(
                outcome="accepted",
                order_no=app.order_no,
                receipt_id=entry.receipt_id,
                evidence_hash=evidence,
                reason="全部独立复核通过，名册收下交付版本",
            )
        )
        return entry

    # ---------- 复核与审计 ----------

    def entries(self) -> list[RegistryEntry]:
        return [self._entries[k] for k in sorted(self._entries)]

    def entry_for_order(self, order_no: str) -> RegistryEntry | None:
        evidence = self._by_order.get(order_no)
        return self._entries[evidence] if evidence else None

    def audit_log(self) -> list[AuditRecord]:
        return list(self._audit)

    def accepted_count(self) -> int:
        return len(self._entries)

    def verify_entry_from_receipt_number(self, entry: RegistryEntry) -> dict[str, Any]:
        """从单号/回执号复核名册实际收到的版本。"""

        return {
            "order_no": entry.order_no,
            "receipt_id": entry.receipt_id,
            "delivered_hash": entry.delivered_hash,
            "delivered_kind": entry.delivered_kind,
            "consented_scope": entry.consented_scope,
            "font_lock_id": entry.font_lock_id,
            "evidence_hash": entry.evidence_hash,
        }
