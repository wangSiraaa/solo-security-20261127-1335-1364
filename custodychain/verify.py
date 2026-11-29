"""保全依据的独立验证：封签路线与台账路线。

同一个交接台、同一班站员，可以走两条互不相同的证据路线，任一走通即可证
明“到这一站的仍是原来那只内瓶”：

* **封签路线** :func:`verify_seal_route` —— 从第一次取样起随瓶封签，每站
  检查封签、交接状态与实际对象；换外套要证明没有更换内瓶。它依赖瓶上的
  证物持续可验，现场比对容易做；**封签一旦损伤就要挂起**。
* **台账路线** :func:`verify_ledger_route` —— 保管点用自己的定位和原样
  出入动作逐段签收，一个站把下一站的“实收”同前一站的真实“出库”关联，交
  割端凭受控链查移架。它不依赖外套标签持续；**单个站的出入证或观察断了
  就要等待（挂起）**。

公共底线（两条路线都要求）见 :func:`verify_base`：起点凭证真实、全程
nonce 一致、哈希链完整、每条事件签名可验、内瓶身份（bottle_id + 内容指
纹）全程不变、测量记录确实属于本瓶本次会话。外套标签无论怎么变都不影响
结论。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

from .entities import ProbeKit
from .events import (
    GENESIS,
    INTAKE,
    RELABEL,
    SUBDIVIDE,
    TRANSFER,
    CustodyLedger,
)

SEAL_ROUTE = "seal"
LEDGER_ROUTE = "ledger"


@dataclass
class RouteVerdict:
    """一条证据路线的结论。``holds`` 为可补证的挂起，``rejected`` 为硬拒收。"""

    route: str
    accepted: bool
    holds: List[str] = field(default_factory=list)
    rejected: List[str] = field(default_factory=list)
    stations: List[str] = field(default_factory=list)
    evidence: List[dict] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.accepted and not self.holds and not self.rejected


@dataclass
class ChainVerdict:
    """整链结论：公共底线 + 两条路线各自的结论。"""

    base_ok: bool
    base_errors: List[str]
    seal: RouteVerdict
    ledger: RouteVerdict

    @property
    def accepted(self) -> bool:
        """两条路线任一干净走通，且公共底线无硬伤，即构成可接收依据。"""
        return self.base_ok and (self.seal.ok or self.ledger.ok)

    def reasons(self) -> List[str]:
        return list(self.base_errors) + self.seal.rejected + self.seal.holds \
            + self.ledger.rejected + self.ledger.holds


# --------------------------------------------------------------------------
# 公共底线
# --------------------------------------------------------------------------
def verify_base(ledger: CustodyLedger, keys, nonce: str,
                probe_kit: Optional[ProbeKit] = None) -> List[str]:
    """两条路线共同的硬性前提；返回错误原因列表（空列表表示通过）。"""
    errs: List[str] = []
    if not ledger.events:
        return ["空链：没有起点凭证"]
    if ledger.verify_hash_chain() is not None:
        errs.append(ledger.verify_hash_chain())

    first = ledger.events[0]
    if first.kind != GENESIS:
        errs.append("链首不是采样岗起点凭证")
        return errs  # 后续检查都依赖 genesis

    g = first.payload
    bottle_id, content_fp = g["bottle_id"], g["content_fp"]

    # 起点测量必须真实可验，且确实是对“本内瓶”在本会话出具。
    meas = g.get("measurement", {})
    if probe_kit is not None:
        if not probe_kit.verify_measurement(meas, nonce, expected_fp=content_fp):
            errs.append("起点测量记录不可验或不属于本内瓶/本会话（张瓶李戴）")
    elif meas.get("content_fp") != content_fp or meas.get("nonce") != nonce:
        errs.append("起点测量与本内瓶或本会话不绑定")

    for i, ev in enumerate(ledger.events):
        p = ev.payload
        if p.get("nonce") != nonce:
            errs.append(f"事件 {i} nonce 不符（疑似上一班旧记录重放）")
        # 签名（主责方 + 移架接收方副签），覆盖 body 与链元数据整体。
        if not keys.verify(ev.signer, ev.signed_obj(), ev.tag):
            errs.append(f"事件 {i} 主责方 {ev.signer} 签名不可验")
        if ev.counter_signer is not None:
            if not keys.verify(ev.counter_signer, ev.signed_obj(), ev.counter_tag or ""):
                errs.append(f"事件 {i} 副签方 {ev.counter_signer} 签名不可验")
        # 内瓶身份全程不变（分装事件单独按父子关系检查）
        if p["kind"] in (GENESIS, TRANSFER, RELABEL, INTAKE):
            if p.get("bottle_id") != bottle_id or p.get("content_fp") != content_fp:
                errs.append(f"事件 {i} 内瓶身份/内容指纹发生变化（可能被换瓶）")
        if p["kind"] == SUBDIVIDE:
            # 已声明分装：子单必须如实引用当前父实体，禁止静默改指另一样件。
            if p.get("parent_bottle_id") != bottle_id or p.get("parent_fp") != content_fp:
                errs.append(f"事件 {i} 分装单静默指向另一样件（父实体对不上）")

    # 外套标签允许变化，仅记录、不作为依据；这里不做任何标签一致性断言。
    return errs


# --------------------------------------------------------------------------
# 路线一：随瓶封签
# --------------------------------------------------------------------------
def verify_seal_route(ledger: CustodyLedger, seal_lookup, nonce: str) -> RouteVerdict:
    """封签路线：证物持续可验；封签损伤/缺观察即挂起。

    ``seal_lookup`` 是 ``seal_id -> Seal`` 的映射（或可调用对象），由现场
    提供当前封签状态。验证器只凭封签与链上记录判断，不读物理接线式的
    “真相”。
    """
    v = RouteVerdict(route=SEAL_ROUTE, accepted=True)
    lookup = seal_lookup if callable(seal_lookup) else (lambda sid: seal_lookup.get(sid))
    seal_ids: List[str] = []
    stations: List[str] = []

    for ev in ledger.events:
        p = ev.payload
        kind = p["kind"]
        if kind == GENESIS:
            stations.append(p["physical_home"])
            sid = p.get("measurement", {}).get("seal_id")
            if sid:
                seal_ids.append(sid)
            continue
        if kind == INTAKE:
            stations.append(p["room"])
            continue
        if kind == SUBDIVIDE:
            # 分装另起子链，不在本路线内继续。
            continue

        sid = p.get("seal_id")
        if kind == RELABEL:
            # 换外套必须证明没有更换内瓶：指纹不变（公共底线已查）且封签仍在。
            if sid is None:
                v.holds.append("换外套缺少随瓶封签佐证，挂起待验内瓶")
                v.accepted = False
                continue
        if sid is None:
            v.holds.append(f"事件 {ev.seq}（{kind}）缺少封签观察，挂起")
            v.accepted = False
            continue
        seal_ids.append(sid)
        seal = lookup(sid)
        if seal is None:
            v.holds.append(f"封签 {sid} 无法核验，挂起")
            v.accepted = False
            continue
        if not seal.intact:
            v.holds.append(f"封签 {sid} 已破损，证物连续性中断，挂起")
            v.accepted = False
            continue
        # 封签绑定的必须就是本内瓶的内容指纹。
        if seal.content_fp != p.get("content_fp"):
            v.rejected.append(f"封签 {sid} 绑定的内瓶与链上指纹不符")
            v.accepted = False
            continue
        seal.inspect(p.get("receiver") or p.get("custodian") or f"seq{ev.seq}")
        if kind == TRANSFER:
            stations.append(p["to_location"])
        v.evidence.append({"seq": ev.seq, "kind": kind, "seal_id": sid, "seal_intact": True})

    # 全程应是同一枚随瓶封签（换外套不换封签；重新封签须另留子链）。
    if len(set(seal_ids)) > 1:
        v.rejected.append("封签路线出现多枚不同封签，证物连续性无法证明")
        v.accepted = False
    v.stations = stations
    return v


# --------------------------------------------------------------------------
# 路线二：保管点逐段签收（受控台账链）
# --------------------------------------------------------------------------
def verify_ledger_route(ledger: CustodyLedger, nonce: str) -> RouteVerdict:
    """台账路线：不依赖外套标签；任一保管段出入证缺失即挂起。"""
    v = RouteVerdict(route=LEDGER_ROUTE, accepted=True)
    expected_from: Optional[str] = None
    stations: List[str] = []

    for ev in ledger.events:
        p = ev.payload
        kind = p["kind"]

        if kind == GENESIS:
            expected_from = p["physical_home"]
            stations.append(expected_from)
            continue
        if kind == INTAKE:
            # 复核室“实收”的来源必须同前一站真实出库的位置关联。
            if expected_from is not None and p.get("from_location") != expected_from:
                v.holds.append(
                    f"事件 {ev.seq} 入库来源 {p.get('from_location')} ≠ 上一站出库 "
                    f"{expected_from}，实收与出库对不上，挂起"
                )
                v.accepted = False
            stations.append(p["room"])
            v.evidence.append({"seq": ev.seq, "kind": INTAKE, "cabinet": p["cabinet"]})
            continue
        if kind == SUBDIVIDE:
            continue
        if kind == RELABEL:
            # 换外套由保管点签收：内容指纹不变即证明未换内瓶（公共底线已查）。
            if not p.get("custodian"):
                v.holds.append(f"事件 {ev.seq} 换外套缺少保管点签收，挂起")
                v.accepted = False
            else:
                v.evidence.append({"seq": ev.seq, "kind": RELABEL, "custodian": p["custodian"]})
            continue

        if kind == TRANSFER:
            # 一段移架必须出库、实收双方都在同一受控事件上签名（副签已在底线验过）。
            if not p.get("sender") or not p.get("receiver"):
                v.holds.append(f"事件 {ev.seq} 移架缺出库/实收一方，链段缺失，挂起")
                v.accepted = False
                continue
            if ev.counter_tag is None:
                v.holds.append(f"事件 {ev.seq} 缺少接收站实收副签，挂起")
                v.accepted = False
                continue
            # 下一站实收必须同前一站真实出库的位置连续关联。
            if expected_from is not None and p["from_location"] != expected_from:
                v.holds.append(
                    f"事件 {ev.seq} 位置断链：实收来源 {p['from_location']} "
                    f"≠ 上一站出库 {expected_from}，挂起"
                )
                v.accepted = False
                continue
            expected_from = p["to_location"]
            stations.append(p["to_location"])
            v.evidence.append({
                "seq": ev.seq,
                "kind": TRANSFER,
                "sender": p["sender"],
                "receiver": p["receiver"],
                "from": p["from_location"],
                "to": p["to_location"],
            })

    # 至少要有一段完整的受控移架，才谈得上“逐段签收”。
    has_gap = any("挂起" in h for h in v.holds)
    if not any(e["kind"] == TRANSFER for e in v.evidence) and not has_gap:
        v.holds.append("没有任何完整移架段，台账路线无链可查，挂起")
        v.accepted = False
    v.stations = stations
    return v


# --------------------------------------------------------------------------
# 总入口
# --------------------------------------------------------------------------
def verify_chain(ledger: CustodyLedger, keys, nonce: str,
                 probe_kit: Optional[ProbeKit] = None,
                 seal_lookup=None) -> ChainVerdict:
    """按公共底线 + 两条证据路线独立验证一只内瓶的保全链。"""
    base_errors = verify_base(ledger, keys, nonce, probe_kit)
    base_ok = not base_errors

    if seal_lookup is None:
        seal = RouteVerdict(SEAL_ROUTE, False, holds=["未提供封签状态，封签路线不可用"])
    else:
        seal = verify_seal_route(ledger, seal_lookup, nonce)
    ledger_route = verify_ledger_route(ledger, nonce)

    # 公共底线有硬伤时，任何路线都不得放行，也不是“可补证的挂起”而是拒收。
    if not base_ok:
        seal.accepted = False
        ledger_route.accepted = False
        for v in (seal, ledger_route):
            for hold in v.holds:
                v.rejected.append("公共底线硬伤，不予挂起等待: " + hold)
            v.holds = []
    return ChainVerdict(base_ok, base_errors, seal, ledger_route)
