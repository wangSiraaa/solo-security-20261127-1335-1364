"""架构二：段拥有者各自维护边界的分布式传播。

与集中核算席不同，这里没有汇聚全部工坊日常流转的中心。每段输送的拥有者
在办理 **进、出、清洁** 时各自维护自己的边界，并向相邻下游段传递可验签
的停用范围（StopScope）。

传播与终止规则：

* 污染告示到达某段 -> 该段对停用范围内的袋置 STOP，并向下游传播；
* 终止传播只有两种凭证：
    1. 该段的 **真实清洁回执**（``clean_receipt``）——其后新过段的袋
       不再继承旧停用范围；``clean_pending`` 空时间不终止；
    2. **物理旁路凭单**（``bypass_pass`` 携带 voucher）——该袋确定没
       进入受影响资源，直接 CLEAR 且不向下游传停用；
* 信号过站未确认（停用范围信封验签失败 / 缺确认）时 fail-closed：
  相关袋一律按 UNRESOLVED 挂起，保证没有旧料被放行；
* 每只袋的最终裁决由它沿途各段边界状态合成，并保留完整证据链。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .crypto import mac, verify_mac
from .derive import cleaning_windows, notice_window, route_of
from .model import (
    EVT_BYPASS_PASS,
    EVT_CLEAN_PENDING,
    EVT_CLEAN_RECEIPT,
    EVT_HOPPER_PASS,
    EVT_NOTICE,
    HOPPER,
    Ledger,
    Route,
    Verdict,
)


@dataclass(frozen=True)
class StopScope:
    """段间传递的停用范围信封（段拥有者签名，邻段验签）。"""

    segment: str
    source_notice: str
    stopped_bags: Tuple[str, ...]
    terminator: Optional[str]          # "clean:<receipt>" / "bypass:<voucher>" / None
    tag: str

    def as_dict(self) -> Dict[str, Any]:
        return {
            "segment": self.segment,
            "source_notice": self.source_notice,
            "stopped_bags": list(self.stopped_bags),
            "terminator": self.terminator,
        }


def _sign_scope(key: bytes, segment: str, notice_id: str,
                bags: List[str], terminator: Optional[str]) -> StopScope:
    body = {"segment": segment, "source_notice": notice_id,
            "stopped_bags": sorted(bags), "terminator": terminator}
    return StopScope(segment, notice_id, tuple(sorted(bags)), terminator,
                     mac(key, body))


@dataclass
class SegmentState:
    """单段拥有者维护的边界状态。"""

    segment: str
    key: bytes
    inbound_bags: List[str] = field(default_factory=list)
    outbound_bags: List[str] = field(default_factory=list)
    stopped: Dict[str, str] = field(default_factory=dict)      # bag -> notice_id
    unresolved: Dict[str, str] = field(default_factory=dict)   # bag -> 原因
    clean_cuts: List[int] = field(default_factory=list)
    pending_only: List[int] = field(default_factory=list)
    bypassed: Dict[str, str] = field(default_factory=dict)     # bag -> voucher
    scopes_sent: List[StopScope] = field(default_factory=list)
    scopes_received: List[StopScope] = field(default_factory=list)

    def send_scope(self, notice_id: str, terminator: Optional[str] = None) -> StopScope:
        scope = _sign_scope(self.key, self.segment, notice_id,
                            list(self.stopped), terminator)
        self.scopes_sent.append(scope)
        return scope

    def receive_scope(self, scope: StopScope, upstream_key: bytes) -> bool:
        body = scope.as_dict()
        if not verify_mac(upstream_key, body, scope.tag):
            # 信号过站未确认：fail-closed，停用范围不采纳但留痕。
            self.scopes_received.append(scope)
            for b in scope.stopped_bags:
                self.unresolved.setdefault(b, "上游停用范围验签失败，fail-closed")
            return False
        self.scopes_received.append(scope)
        if scope.terminator is not None:
            return True  # 传播已被真实清洁/旁路凭单终止
        for b in scope.stopped_bags:
            self.stopped.setdefault(b, scope.source_notice)
        return True


class SegmentMesh:
    """按段拥有者边界重放同一本事实账本，合成每袋裁决。"""

    def __init__(self, key_book, segment_keys: Dict[str, bytes],
                 bag_ids: List[str]) -> None:
        self.book = key_book
        self.bag_ids = list(bag_ids)
        self.segments: Dict[str, SegmentState] = {
            name: SegmentState(name, key) for name, key in segment_keys.items()
        }
        self._unconfirmed: List[Tuple[str, str]] = []

    # ------------------------------------------------------------------
    def replay(self, ledger: Ledger, *, corrupt_scope: bool = False) -> Dict[str, Verdict]:
        """按 seq 顺序回放合格事实，维护各段边界并传播停用范围。"""

        wins = cleaning_windows(ledger)
        hopper = self.segments[HOPPER]
        hopper.clean_cuts = list(wins.receipt_seqs)
        hopper.pending_only = list(wins.pending_seqs)

        # 告示：料斗段据此建立初始停用范围。
        notice_facts = ledger.by_kind(EVT_NOTICE)

        for fact in ledger.facts:
            p = fact.payload
            kind = fact.kind
            bag = p.get("bag_id")
            if kind == EVT_HOPPER_PASS:
                hopper.inbound_bags.append(bag)
                hopper.outbound_bags.append(bag)
            elif kind == EVT_BYPASS_PASS:
                voucher = p.get("voucher")
                if voucher:
                    hopper.bypassed[bag] = voucher  # 物理旁路凭单：传播终止
                else:
                    hopper.unresolved[bag] = "旁路事件缺物理凭单，fail-closed"
            elif kind == EVT_CLEAN_RECEIPT:
                hopper.clean_cuts.append(fact.seq)
            elif kind == EVT_CLEAN_PENDING:
                hopper.pending_only.append(fact.seq)

        # 依据每张告示计算料斗段停用范围并向下游传播。
        downstream = [s for n, s in self.segments.items() if n != HOPPER]
        for nf in notice_facts:
            n = nf.payload
            if n["location"] != HOPPER:
                continue  # 告示位置在旁路：对料斗侧无停用范围
            from .derive import NoticeView

            nview = NoticeView.from_fact(nf)
            nwin = notice_window(ledger, wins, nview)
            if nwin is None:
                continue  # 触发袋未实际过料斗
            scope_bags = []
            for bag in self.bag_ids:
                re = route_of(ledger, bag)
                if re.route != Route.HOPPER or re.at_seq is None:
                    continue
                same_round_pass = any(
                    f.kind == EVT_HOPPER_PASS and f.payload.get("round_id") == n["round_id"]
                    for f in ledger.bag_facts(bag)
                )
                if not same_round_pass:
                    continue
                if nwin != wins.window_of(re.at_seq):
                    continue  # 真实清洁切断：不同清洁窗
                scope_bags.append(bag)
            terminator = None
            scope = _sign_scope(hopper.key, HOPPER, n["notice_id"], scope_bags, terminator)
            if corrupt_scope:
                # 演练：故意篡改过站信号，检验 fail-closed。
                scope = StopScope(scope.segment, scope.source_notice,
                                  scope.stopped_bags + ("GHOST",), scope.terminator, scope.tag)
            for seg in downstream:
                ok = seg.receive_scope(scope, hopper.key)
                if not ok:
                    self._unconfirmed.append((seg.segment, n["notice_id"]))
            hopper.scopes_sent.append(scope)
            for b in scope_bags:
                hopper.stopped.setdefault(b, n["notice_id"])

        return self._synthesize(ledger)

    # ------------------------------------------------------------------
    def _synthesize(self, ledger: Ledger) -> Dict[str, Verdict]:
        """由沿途各段边界 + 路由证据合成最终裁决。"""

        out: Dict[str, Verdict] = {}
        hopper = self.segments[HOPPER]
        downstream = [s for n, s in self.segments.items() if n != HOPPER]

        for bag in self.bag_ids:
            re = route_of(ledger, bag)
            if re.route == Route.BYPASS:
                out[bag] = Verdict.CLEAR
                continue
            if re.route == Route.UNKNOWN:
                out[bag] = Verdict.UNRESOLVED
                continue
            # 实际过料斗
            if bag in hopper.stopped or any(bag in s.stopped for s in downstream):
                out[bag] = Verdict.AFFECTED
                continue
            if bag in hopper.unresolved or any(bag in s.unresolved for s in downstream):
                out[bag] = Verdict.UNRESOLVED
                continue
            # 过了料斗但停用范围已被清洁回执切断（或无本料斗告示）。
            out[bag] = Verdict.CLEAR
        return out

    @property
    def unconfirmed_handoffs(self) -> Tuple[Tuple[str, str], ...]:
        return tuple(self._unconfirmed)

    def evidence_chain(self, bag_id: str) -> Dict[str, Any]:
        """导出某袋在各段的边界状态，供与集中推导交叉复核。"""

        chain = {}
        for name, seg in self.segments.items():
            chain[name] = {
                "stopped": bag_id in seg.stopped,
                "unresolved": seg.unresolved.get(bag_id),
                "bypass_voucher": seg.bypassed.get(bag_id),
                "clean_cuts": list(seg.clean_cuts),
                "pending_only": list(seg.pending_only),
            }
        return chain
