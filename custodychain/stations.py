"""保管点（冷却架、定号位置）与独立复核室。

物理模型
--------
* 两处冷却架各有**定号位置**（如一号架靠左、二号架右侧）。普通班次容许
  在无标签情况下移架，但每次移架都要由出库站与接收站在台账上留下可复核
  的保全依据（见 :mod:`custodychain.events`）。
* :class:`Rack` 只按“当前在架的内瓶身份”记账，记录的是 ``bottle_id`` 而
  非外套标签；因此标签被换过也不影响物理归属。
* :class:`ReviewRoom` 是与保管点**独立**的一方：自管实到位置、保留期限、
  受理人委托与空柜。它只在保全链验证通过、且目标柜确为空柜时，才办理限
  制访问的见证入库；柜被以前一单占用时不得写成当前已交柜。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .entities import KeyDirectory
from .events import CustodyLedger
from .verify import ChainVerdict, verify_chain


# --------------------------------------------------------------------------
# 冷却架与定号位置
# --------------------------------------------------------------------------
@dataclass
class Rack:
    """一处冷却架：定号位置 -> 当前在架内瓶身份（不是外套标签）。"""

    name: str
    slots: Dict[str, Optional[str]] = field(default_factory=dict)

    @classmethod
    def with_positions(cls, name: str, positions: List[str]) -> "Rack":
        return cls(name, {pos: None for pos in positions})

    def place(self, position: str, bottle_id: str) -> None:
        if position not in self.slots:
            raise KeyError(f"{self.name} 无定号位置 {position}")
        self.slots[position] = bottle_id

    def take(self, position: str) -> Optional[str]:
        bottle_id = self.slots.get(position)
        if position in self.slots:
            self.slots[position] = None
        return bottle_id

    def position_of(self, bottle_id: str) -> Optional[str]:
        for pos, occupant in self.slots.items():
            if occupant == bottle_id:
                return pos
        return None


class CustodyFacility:
    """两处冷却架的集合，提供按架/按位置的物理归属查询。"""

    def __init__(self, racks: List[Rack]):
        self.racks: Dict[str, Rack] = {r.name: r for r in racks}

    def move(self, bottle_id: str, src: tuple, dst: tuple) -> None:
        """物理移架：``(rack, position)`` -> ``(rack, position)``。"""
        s_rack, s_pos = src
        d_rack, d_pos = dst
        occupant = self.racks[s_rack].take(s_pos)
        if occupant is not None and occupant != bottle_id:
            raise ValueError(f"{s_rack}/{s_pos} 上是另一只瓶 {occupant}，不能移 {bottle_id}")
        self.racks[d_rack].place(d_pos, bottle_id)

    def locate(self, bottle_id: str) -> Optional[tuple]:
        for name, rack in self.racks.items():
            pos = rack.position_of(bottle_id)
            if pos is not None:
                return (name, pos)
        return None


# --------------------------------------------------------------------------
# 独立复核室
# --------------------------------------------------------------------------
@dataclass
class IntakeResult:
    """一次受理的结论。"""

    accepted: bool
    cabinet: Optional[str]
    reason: str
    verdict: Optional[ChainVerdict] = None
    entry_seq: Optional[int] = None


class ReviewRoom:
    """复核室：独立保管实到柜位、委托、保留期，按原入口可回溯。

    它不持有瓶、也不替保管点记账；瓶的保全链由外部传入，复核室独立验真
    后才决定是否受理。每个柜位同时只能被一只瓶占用（以前一单未走，当前
    单不得写成已交柜）。
    """

    def __init__(self, name: str, key_dir: KeyDirectory, cabinets: List[str]):
        self.name = name
        self._keys = key_dir
        key_dir.register(name)
        # cabinet -> 当前占用的 bottle_id（None / 缺席表示空柜）
        self._cabinet_occupant: Dict[str, Optional[str]] = {c: None for c in cabinets}
        # bottle_id -> 受理档案
        self._files: Dict[str, dict] = {}

    # ---- 柜位状态 --------------------------------------------------------
    def is_empty(self, cabinet: str) -> bool:
        return self._cabinet_occupant.get(cabinet, "<no-such-cabinet>") is None

    def occupant_of(self, cabinet: str) -> Optional[str]:
        return self._cabinet_occupant.get(cabinet)

    def _validate_commission(self, holder: str, commission) -> Optional[str]:
        if commission is None:
            return "缺少受理人委托，限制访问入库不予办理"
        # 委托必须指名本复核室、且在有效期内。
        if getattr(commission, "room", self.name) != self.name:
            return "委托不是开给本复核室的"
        if getattr(commission, "holder", holder) != holder:
            return "委托受理人与实际持单者不符"
        if getattr(commission, "valid", True) is False:
            return "委托已失效"
        return None

    # ---- 受理 ------------------------------------------------------------
    def intake(self, *, bottle, ledger: CustodyLedger, nonce: str,
               probe_kit, seal_lookup, cabinet: str, holder: str,
               retention_until: str, commission,
               source_location: str) -> IntakeResult:
        # 1) 柜必须存在且为空柜。
        if cabinet not in self._cabinet_occupant:
            return IntakeResult(False, None, f"柜 {cabinet} 不存在")
        occupant = self._cabinet_occupant[cabinet]
        if occupant is not None:
            # 以前一单仍占用：不得写成当前已交柜。
            return IntakeResult(False, cabinet,
                                f"柜 {cabinet} 已被以前一单 {occupant} 占用，当前单不得记为已交柜")

        # 2) 受理人委托必须有效。
        bad = self._validate_commission(holder, commission)
        if bad:
            return IntakeResult(False, cabinet, bad)

        # 3) 独立验真保全链（公共底线 + 两条证据路线）。
        verdict = verify_chain(ledger, self._keys, nonce, probe_kit, seal_lookup)
        if not verdict.accepted:
            return IntakeResult(False, cabinet,
                                "保全链不构成可接收依据: " + "; ".join(verdict.reasons()), verdict)

        # 4) 验的是“这只瓶”，不是外套标签。
        head = ledger.events[0].payload
        if head["bottle_id"] != bottle.bottle_id or head["content_fp"] != bottle.content_fp:
            return IntakeResult(False, cabinet, "凭证指向的内瓶与实际到室对象不一致")

        # 5) 见证入库：追加 INTAKE 事件并占用柜位。
        ev = ledger.log_intake(
            nonce=nonce, room=self.name, room_key=self._keys.key_of(self.name),
            bottle_id=bottle.bottle_id, content_fp=bottle.content_fp,
            cabinet=cabinet, holder=holder, retention_until=retention_until,
            from_location=source_location,
        )
        self._cabinet_occupant[cabinet] = bottle.bottle_id
        # 对含 INTAKE 在内的完整链重验一次，使返回结论覆盖复核室这一站。
        final = verify_chain(ledger, self._keys, nonce, probe_kit, seal_lookup)
        route = final.seal.route if final.seal.ok else final.ledger.route
        self._files[bottle.bottle_id] = {
            "cabinet": cabinet,
            "holder": holder,
            "retention_until": retention_until,
            "entry_seq": ev.seq,
            "route": route,
        }
        return IntakeResult(True, cabinet, "受理并见证入库", final, ev.seq)

    # ---- 按原入口回溯 ----------------------------------------------------
    def trace(self, bottle_id: str) -> Optional[dict]:
        """凭 bottle_id 查当时是哪一瓶、走过哪些站、入了哪个柜。"""
        if bottle_id not in self._files:
            return None
        return dict(self._files[bottle_id])

    def release(self, bottle_id: str) -> Optional[str]:
        """到期/取出后释放柜位，使其重新成为空柜。"""
        for cab, occ in list(self._cabinet_occupant.items()):
            if occ == bottle_id:
                self._cabinet_occupant[cab] = None
                self._files.pop(bottle_id, None)
                return cab
        return None


@dataclass
class Commission:
    """受理人委托：开给某复核室、指名持单者、可失效。"""

    holder: str
    room: str
    valid: bool = True
