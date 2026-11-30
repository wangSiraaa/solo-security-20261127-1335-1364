"""核心推导：由合格事实重建路由、清洁窗与污染影响。

纯函数式、可回放：同样的事实集合永远推出同样的结论，结论附带可复核
证据（事实序号）。两套架构（集中核算席 / 段边界）都以本模块为单一
事实来源，保证二者裁决一致。

关键规则（对应题目要求）：

* 路由只看签名事实：``hopper_pass`` -> 料斗，``bypass_pass``（含物理
  凭单号）-> 旁路；两者都没有 -> ``UNKNOWN``（依据不足，fail-closed）。
  名义线路名与探头编号不参与。
* 清洁窗只被 **真实清洁回执** 切断；``clean_pending``（待清洁空时间）
  不切断。
* 告示的处理位置若不是该料斗，则对料斗侧袋子不产生停用范围；告示的
  轮次（``round_id``）若与事实轮次不符，范围同样为空——隔离范围随
  实际证明改变，而不是随名义标签。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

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


# ---------------------------------------------------------------------------
# 路由重建
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RouteEvidence:
    """某袋对关键资源的实际路由及支撑事实序号。"""

    bag_id: str
    route: Route
    at_seq: Optional[int]            # 过料斗 / 过旁路的事件序号
    evidence: Tuple[int, ...]        # 全部相关事实序号，供复核
    voucher: Optional[str] = None    # 旁路物理凭单号
    nominal_line: Optional[str] = None  # 名义线路（仅展示，不用作依据）


def route_of(ledger: Ledger, bag_id: str) -> RouteEvidence:
    """只依据签名转运事实重建某袋的实际路由。"""

    facts = ledger.bag_facts(bag_id)
    hopper_hits = [f for f in facts if f.kind == EVT_HOPPER_PASS]
    bypass_hits = [f for f in facts if f.kind == EVT_BYPASS_PASS]
    evidence = tuple(f.seq for f in facts if f.kind in (EVT_HOPPER_PASS, EVT_BYPASS_PASS))

    if hopper_hits:
        last = hopper_hits[-1]
        return RouteEvidence(
            bag_id=bag_id,
            route=Route.HOPPER,
            at_seq=last.seq,
            evidence=evidence,
            nominal_line=last.payload.get("nominal_line"),
        )
    if bypass_hits:
        last = bypass_hits[-1]
        voucher = last.payload.get("voucher")
        if not voucher:
            # 旁路事件缺物理凭单：凭单不完整，按依据不足处理（不放行）。
            return RouteEvidence(bag_id, Route.UNKNOWN, last.seq, evidence)
        return RouteEvidence(
            bag_id=bag_id,
            route=Route.BYPASS,
            at_seq=last.seq,
            evidence=evidence,
            voucher=voucher,
        )
    return RouteEvidence(bag_id, Route.UNKNOWN, None, evidence)


# ---------------------------------------------------------------------------
# 清洁窗
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CleaningWindows:
    """料斗清洁窗：真实回执切断，待清洁登记仅标注、不切断。"""

    receipt_seqs: Tuple[int, ...]
    pending_seqs: Tuple[int, ...]

    def is_cut_between(self, seq_a: int, seq_b: int) -> bool:
        """两个事件序号之间（不含端点）是否存在真实清洁回执。"""

        lo, hi = sorted((seq_a, seq_b))
        return any(lo < c < hi for c in self.receipt_seqs)

    def window_of(self, seq: int) -> int:
        """事件序号所属清洁窗编号：每一张真实回执开启一扇新窗。

        窗 k 覆盖 (第k-1张回执序号, 第k张回执序号]；待清洁登记不产生新窗。
        告示通常事后补登（seq 靠后），因此窗口归属只由清洁回执决定，
        与告示本身的登记时刻无关。
        """

        window = 0
        for cut in self.receipt_seqs:
            if seq > cut:
                window += 1
            else:
                break
        return window

    def last_receipt_before(self, seq: int) -> Optional[int]:
        prior = [c for c in self.receipt_seqs if c < seq]
        return prior[-1] if prior else None


def cleaning_windows(ledger: Ledger, location: str = HOPPER) -> CleaningWindows:
    receipts = tuple(sorted(
        f.seq for f in ledger.by_kind(EVT_CLEAN_RECEIPT) if f.payload.get("location") == location
    ))
    pending = tuple(sorted(
        f.seq for f in ledger.by_kind(EVT_CLEAN_PENDING) if f.payload.get("location") == location
    ))
    return CleaningWindows(receipt_seqs=receipts, pending_seqs=pending)


# ---------------------------------------------------------------------------
# 告示
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class NoticeView:
    """经账本验签收录的告示视图。"""

    notice_id: str
    round_id: str
    bag_id: str
    location: str
    seq: int
    batch_id: str

    @classmethod
    def from_fact(cls, fact) -> "NoticeView":
        p = fact.payload
        return cls(p["notice_id"], p["round_id"], p["bag_id"],
                   p["location"], p["seq"], p["batch_id"])


def notices(ledger: Ledger) -> List[NoticeView]:
    return [NoticeView.from_fact(f) for f in ledger.by_kind(EVT_NOTICE)]


def notice_window(ledger: Ledger, wins: CleaningWindows, n: NoticeView) -> Optional[int]:
    """告示的生效清洁窗。

    告示常于事后补登（登记 seq 落在更后的窗），但其污染指向的是触发袋
    **实际过料斗的那扇窗**：若触发袋有过斗事实，以该事实所在窗为准；
    若触发袋只走旁路/无过斗事实，则告示不指向料斗侧任何窗，返回 None。
    """

    trigger = route_of(ledger, n.bag_id)
    if trigger.route is not Route.HOPPER or trigger.at_seq is None:
        return None
    return wins.window_of(trigger.at_seq)


# ---------------------------------------------------------------------------
# 单袋裁决
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class BagVerdict:
    bag_id: str
    verdict: Verdict
    reasons: Tuple[str, ...]
    evidence: Tuple[int, ...]
    route: Route
    blocking_notice: Optional[str] = None
    clean_receipt_seq: Optional[int] = None
    voucher: Optional[str] = None


def _round_matches(ledger: Ledger, bag_id: str, round_id: str) -> bool:
    """袋子在告示轮次内是否有实际过料斗事实（无同轮事实即不匹配）。"""

    return any(
        f.kind == EVT_HOPPER_PASS and f.payload.get("round_id") == round_id
        for f in ledger.bag_facts(bag_id)
    )


def adjudicate(ledger: Ledger, bag_id: str,
               active_notices: Optional[List[NoticeView]] = None) -> BagVerdict:
    """对一只袋子给出最终裁决及全部依据。

    ``active_notices`` 为当前生效告示版本；缺省取账本内全部告示。
    """

    re = route_of(ledger, bag_id)
    wins = cleaning_windows(ledger)
    if active_notices is None:
        active_notices = notices(ledger)

    evidence = list(re.evidence)

    # 1) 物理旁路且凭单完整：确定没过料斗，告示对其无效。
    if re.route == Route.BYPASS:
        return BagVerdict(
            bag_id, Verdict.CLEAR,
            ("物理旁路凭单，确定未经过料斗",),
            tuple(evidence), re.route, voucher=re.voucher,
        )

    # 2) 路由依据不足：任何告示为真都不得放行，登记尚待发回。
    if re.route == Route.UNKNOWN:
        return BagVerdict(
            bag_id, Verdict.UNRESOLVED,
            ("未取得完整经过依据：无过料斗事实也无旁路凭单，fail-closed",),
            tuple(evidence), re.route,
        )

    # 3) 实际过料斗：逐张生效告示核对轮次、位置与清洁窗。
    assert re.route == Route.HOPPER and re.at_seq is not None
    bag_window = wins.window_of(re.at_seq)
    for n in active_notices:
        if n.location != HOPPER:
            continue  # 告示发生位置不在本料斗，不产生停用范围
        nwin = notice_window(ledger, wins, n)
        if nwin is None:
            continue  # 触发袋未实际过料斗，告示不指向料斗侧
        if not _round_matches(ledger, bag_id, n.round_id):
            continue  # 轮次不符（真正的另一轮），不波及本轮袋
        if nwin != bag_window:
            continue  # 真实清洁回执把前后批隔开：不同清洁窗
        evidence.append(n.seq)
        return BagVerdict(
            bag_id, Verdict.AFFECTED,
            (f"实际经过料斗且与告示 {n.notice_id} 同处未切断窗口",),
            tuple(sorted(evidence)), re.route,
            blocking_notice=n.notice_id,
            clean_receipt_seq=wins.last_receipt_before(re.at_seq),
        )

    # 过了料斗，但所有相关告示都被清洁回执切断或位置/轮次不符。
    cut = wins.last_receipt_before(re.at_seq)
    reasons = ["实际经过料斗，但生效告示均已被真实清洁回执切断"
               if cut else "实际经过料斗，当前无指向本料斗本轮次的生效告示"]
    if wins.pending_seqs:
        reasons.append(f"待清洁登记 {list(wins.pending_seqs)} 不具切断效力（仅真实回执有效）")
    return BagVerdict(
        bag_id, Verdict.CLEAR, tuple(reasons), tuple(evidence), re.route,
        clean_receipt_seq=cut,
    )


# ---------------------------------------------------------------------------
# 全量推导（带版本边界）
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Derivation:
    """一次不可变的全量推导结果。"""

    version: str
    basis_fact_seqs: Tuple[int, ...]
    notice_ids: Tuple[str, ...]
    verdicts: Dict[str, BagVerdict]

    def bags(self, verdict: Verdict) -> Tuple[str, ...]:
        return tuple(sorted(b for b, v in self.verdicts.items() if v.verdict == verdict))

    @property
    def affected(self) -> Tuple[str, ...]:
        return self.bags(Verdict.AFFECTED)

    @property
    def unresolved(self) -> Tuple[str, ...]:
        return self.bags(Verdict.UNRESOLVED)

    @property
    def clear(self) -> Tuple[str, ...]:
        return self.bags(Verdict.CLEAR)


def derive_all(ledger: Ledger, bag_ids: List[str], version: str,
               active_notices: Optional[List[NoticeView]] = None) -> Derivation:
    """把合格转运事实汇入后重新推导 **全部** 受影响对象。"""

    if active_notices is None:
        active_notices = notices(ledger)
    verdicts = {b: adjudicate(ledger, b, active_notices) for b in bag_ids}
    return Derivation(
        version=version,
        basis_fact_seqs=tuple(sorted(f.seq for f in ledger.facts)),
        notice_ids=tuple(n.notice_id for n in active_notices),
        verdicts=verdicts,
    )
