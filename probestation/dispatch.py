"""检测间合并层：从签验读数 + 槽位归属 + 现用曲线，追出每件用到的基准架。

“量差成立的条件”只有三条，缺一不可：

1. **认得回**：该槽在认证重建里已被唯一命名（``reconstruction.fixed``），
   否则这件只能留原始读数，不能写成有保证；
2. **签验真**：把该件的基准架读数纳入校验——读数带本场 nonce 的签名，
   旧材料/伪造签名一律作废；
3. **确系共架**：两件必须追到 **同一个** 基准架 ``rack``。换了架就各有
   自己的零点，不能把偏差当成同一个。

本层不读取任何单件“名义值”；它只把可核的 ``(件号, 槽, 架, 原始读数,
曲线版本)`` 交出来，差值界由 :mod:`probestation.levels` 负责。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Mapping, Optional, Tuple

from .calibrate import CalibrationCurve
from .crypto import mac, verify_mac
from .reconstruct import Reconstruction


@dataclass(frozen=True)
class RackReading:
    """某槽在某基准架上的一次原始读数（带本场签名，不含件名）。"""

    slot: str
    rack: str
    raw: int
    nonce: str
    tag: str

    def body(self) -> dict:
        return {"slot": self.slot, "rack": self.rack, "raw": self.raw, "nonce": self.nonce}


class RackLog:
    """基准架读数交接单。签名键由检测间保管，旧场 nonce 一律拒收。"""

    def __init__(self, key: bytes):
        self._key = key
        self.records: List[RackReading] = []

    @property
    def key(self) -> bytes:
        return self._key

    def record(self, session, *, slot: str, rack: str, raw: int) -> RackReading:
        body = {"slot": slot, "rack": rack, "raw": int(raw), "nonce": session.nonce}
        rr = RackReading(slot, rack, int(raw), session.nonce, mac(self._key, body))
        self.records.append(rr)
        return rr

    def verify(self, session) -> Tuple[List[RackReading], List[Tuple[RackReading, str]]]:
        good: List[RackReading] = []
        bad: List[Tuple[RackReading, str]] = []
        for r in self.records:
            if r.nonce != session.nonce:
                bad.append((r, "stale nonce (not this session)"))
                continue
            if not verify_mac(self._key, r.body(), r.tag):
                bad.append((r, "rack tag does not verify"))
                continue
            good.append(r)
        return good, bad


@dataclass(frozen=True)
class TracedPiece:
    """一件试件的可核溯源：件号来自认证归属，架来自签验读数。"""

    piece_id: str
    slot: str
    rack: str
    raw: int
    curve_revision: str


def trace_racks(
    rack_log: RackLog,
    recon: Reconstruction,
    session,
    curves: Mapping[str, CalibrationCurve],
) -> Tuple[Dict[str, TracedPiece], Dict[str, str]]:
    """把已签验读数 + 槽位归属 + 现用曲线合成每件的基准架溯源。

    返回 ``(traced, untraceable)``：

    * ``traced``：件号 -> :class:`TracedPiece`（仅限 **已命名 + 签验通过 +
      有现用曲线** 的件）；
    * ``untraceable``：槽/件 -> 无法给出保证的原因（认不回、签验失败、曲线上
      无此身份、或同一件出现互相矛盾的架读数）。
    """
    good, _bad = rack_log.verify(session)
    traced: Dict[str, TracedPiece] = {}
    untraceable: Dict[str, str] = {}

    for r in good:
        if r.slot not in recon.fixed:
            untraceable.setdefault(r.slot, "slot not uniquely named by certified reconstruction")
            continue
        pid = recon.fixed[r.slot]
        curve = curves.get(pid)
        if curve is None:
            untraceable.setdefault(r.slot, f"no current curve for {pid}")
            continue
        prev = traced.get(pid)
        if prev is not None:
            if prev.rack != r.rack or prev.raw != r.raw:
                untraceable[r.slot] = f"conflicting rack readings for {pid}"
                traced.pop(pid, None)
            continue
        traced[pid] = TracedPiece(pid, r.slot, r.rack, r.raw, curve.revision)

    # 已命名但根本没有可核架读数（或读数签验失败）的件，同样不能写保证。
    for slot, pid in recon.fixed.items():
        if pid not in traced and slot not in untraceable:
            untraceable[slot] = "no verified rack reading"
    return traced, untraceable


@dataclass(frozen=True)
class PairVerdict:
    """一对件的“量差成立”核查结果。"""

    a: str
    b: str
    traceable: bool
    same_rack: bool
    gap: Optional[int]     # 仅当共架时才是可保证的实测差
    limit: int
    eligible: bool
    reason: str

    def as_dict(self) -> dict:
        return {
            "pair": [self.a, self.b],
            "traceable": self.traceable,
            "same_rack": self.same_rack,
            "gap": self.gap,
            "limit": self.limit,
            "eligible": self.eligible,
        }


def assess_pair(
    traced: Mapping[str, TracedPiece],
    a: str,
    b: str,
    *,
    limit: int,
) -> PairVerdict:
    """核定量差成立的三条件，并给出实测差（共架公共零点相消）。"""
    ta, tb = traced.get(a), traced.get(b)
    if ta is None or tb is None:
        missing = [p for p, t in ((a, ta), (b, tb)) if t is None]
        return PairVerdict(
            a, b, False, False, None, int(limit), False,
            f"piece(s) not traceable: {missing}",
        )
    if ta.rack != tb.rack:
        # 换了架：各有各的零点，不能把两个误差当成同一个，故不给可保证差。
        return PairVerdict(
            a, b, True, False, None, int(limit), False,
            f"different racks ({ta.rack} vs {tb.rack}); offsets not shared",
        )
    gap = tb.raw - ta.raw  # 共架：公共零点在差中相消，实测差可保证
    eligible = abs(gap) <= int(limit)
    reason = "shared rack; measured gap within limit" if eligible else (
        f"shared rack but |gap|={abs(gap)} exceeds limit {int(limit)}"
    )
    return PairVerdict(a, b, True, True, gap, int(limit), eligible, reason)


def register_measured_pair(
    book,
    traced: Mapping[str, TracedPiece],
    a: str,
    b: str,
    *,
    limit: int,
    order_cap: Optional[int] = None,
):
    """把一对经实测核查合格的共架件登记进配货台账。

    这是“选一路维护实际测量的组合边界”：只登记 resolution 实际测到共架且
    差在界内的组合；认不回/跨架/超界一律不登记。
    """
    from .levels import NotPermitted

    verdict = assess_pair(traced, a, b, limit=limit)
    if not verdict.eligible:
        raise NotPermitted(f"pair {(a, b)} not eligible: {verdict.reason}")
    return book.register_shared(
        (a, b),
        gap=int(verdict.gap),
        order_cap=int(order_cap if order_cap is not None else limit),
        limit=int(limit),
    )
