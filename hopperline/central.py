"""架构一：污染影响核算席（集中式，带版本边界的协调签收）。

核算席本身不产生任何物理事实；它只：

1. 验签收录各段与料斗送来的合格事实（坏签 / 越权 / 重号一律拒收留痕）；
2. 在每次事实集或告示版本变化时，从不可变账本 **从头重新推导** 全部
   受影响对象，生成带内容哈希的新版本；
3. 工坊与保管人的签收必须绑定某个具体版本；版本推进后，旧版本上未
   完成的签收不会被静默改写，需在新版本重新确认（协调签收）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .crypto import canon, mac, verify_mac
from .derive import Derivation, NoticeView, derive_all, notices
from .model import Ledger, SignedEnvelope, Verdict


@dataclass(frozen=True)
class VersionedDerivation:
    derivation: Derivation
    content_hash: str


@dataclass(frozen=True)
class SignOff:
    """一次协调签收：绑定版本哈希、角色与动作，事后可复核。"""

    version_hash: str
    role: str
    bag_id: str
    action: str            # "hold" / "release"
    accepted: bool
    reason: str


class ImpactDesk:
    """集中污染影响核算席。"""

    def __init__(self, key_book, desk_key: bytes, bag_ids: List[str]) -> None:
        self.book = key_book
        self._key = desk_key
        self._bag_ids = list(bag_ids)
        self.ledger = Ledger(key_book)
        self._versions: List[VersionedDerivation] = []
        self._signoffs: List[SignOff] = []
        self._notice_override: Optional[List[NoticeView]] = None

    # ---- 事实摄入 ---------------------------------------------------------
    def ingest(self, env: SignedEnvelope) -> bool:
        ok = self.ledger.ingest(env)
        if ok:
            self._bump()
        return ok

    @property
    def rejected(self) -> list:
        return self.ledger.rejected

    # ---- 告示版本管理 -----------------------------------------------------
    def set_notice_version(self, active_notice_envs: List[SignedEnvelope]) -> str:
        """显式设定当前生效告示版本（告示修订/换轮时使用）。

        传入的信封仍须合格；账本保留全部告示事实，生效集合由版本决定。
        """

        from .derive import NoticeView as _NV
        from .crypto import canon

        views: List[_NV] = []
        enrolled_keys = {canon(f.env.as_dict()) for f in self.ledger.facts}
        for env in active_notice_envs:
            if canon(env.as_dict()) not in enrolled_keys and not self.ledger.ingest(env):
                raise ValueError("生效告示版本包含不合格信封")
            p = env.payload
            views.append(_NV(p["notice_id"], p["round_id"], p["bag_id"],
                             p["location"], p["seq"], p["batch_id"]))
        self._notice_override = views
        return self._bump()

    def _bump(self) -> str:
        active = self._notice_override if self._notice_override is not None else notices(self.ledger)
        version = f"V{len(self._versions) + 1}"
        d = derive_all(self.ledger, self._bag_ids, version, active)
        chash = mac(self._key, {
            "basis": d.basis_fact_seqs,
            "notices": d.notice_ids,
            "verdicts": {b: v.verdict.value for b, v in sorted(d.verdicts.items())},
        })
        self._versions.append(VersionedDerivation(d, chash))
        return chash

    @property
    def versions(self) -> Tuple[VersionedDerivation, ...]:
        return tuple(self._versions)

    @property
    def current(self) -> VersionedDerivation:
        if not self._versions:
            raise RuntimeError("尚无事实，未生成任何推导版本")
        return self._versions[-1]

    def version_hash(self, version: str) -> str:
        for vd in self._versions:
            if vd.derivation.version == version:
                return vd.content_hash
        raise KeyError(version)

    # ---- 协调签收 ---------------------------------------------------------
    def sign_off(self, role: str, bag_id: str, action: str,
                 at_version: Optional[str] = None) -> SignOff:
        vd = self.current if at_version is None else next(
            (v for v in self._versions if v.derivation.version == at_version), None
        )
        if vd is None:
            raise KeyError("未知版本")
        verdict = vd.derivation.verdicts[bag_id].verdict
        if action == "release":
            accepted = verdict == Verdict.CLEAR
            reason = "版本内裁决 CLEAR，准予领取" if accepted else \
                f"版本内裁决 {verdict.value}，拒绝放行（fail-closed）"
        elif action == "hold":
            accepted = verdict != Verdict.CLEAR
            reason = f"版本内裁决 {verdict.value}，登记挂起" if accepted else \
                "版本内裁决 CLEAR，无需挂起"
        else:
            raise ValueError(action)
        so = SignOff(vd.content_hash, role, bag_id, action, accepted, reason)
        self._signoffs.append(so)
        return so

    @property
    def signoffs(self) -> Tuple[SignOff, ...]:
        return tuple(self._signoffs)

    def verify_signoff(self, so: SignOff) -> bool:
        """复核签收确系本席某版本哈希所签发绑定。"""

        return any(vd.content_hash == so.version_hash for vd in self._versions)

    # ---- 供段边界架构交叉核对的停用范围 -----------------------------------
    def stop_scope(self) -> Dict[str, Any]:
        d = self.current.derivation
        return {
            "version": d.version,
            "hash": self.current.content_hash,
            "affected": d.affected,
            "unresolved": d.unresolved,
            "clear": d.clear,
        }
