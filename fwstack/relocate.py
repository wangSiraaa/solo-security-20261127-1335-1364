"""搬迁（迁位）：把两份归属明确的结果从固定格段逐件搬到新格段，中途重启不串位。

对应场景（“给采集板加一块保留区，老温度表能否沿用原单”）：

- 小板 RAM 里，前台表与两级异步中断采样器各占一个**固定格段**——即隔离栈接法
  （`isolated`）的两个栈区 `foreground_stack` / `interrupt_stack`；原地布局由
  `analyze()` 求出、并由交付配置的 `memory_layout` 落定（“已经装过的真实配置”）。
- 新外设再 `reserve` 一段（“外设计划占位”），原布局失效，两件都得另找存位。
- 两个结果即使**内容完全相等**，也必须交还各自的领取人：认领身份是
  ``(claimant, handle)``，兑付按**归属**定位，绝不按内容比对（否则会串位）。
- “更换格号的回条还没落定就重启”时，旧句柄不得指向另一家的保护区：搬迁凭条
  记每件当前落在 old / transition / new，重启后按凭条翻译，绝不交叉。

采用“停阅时一件件搬”的做法：临时只留搬运凭条与尚未办妥的结果；中途再次开机
按凭条区分“刚搬完”和“还没搬”。（另一套“先备整套新布局再统一改读句柄”会让
过渡位被一直占到启用，本模块不用。）

只依赖标准库。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from .deliver import fingerprint
from .model import ISOLATED


class RelocationError(Exception):
    pass


# ---------------------------------------------------------------------------
# 基础几何：格段
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Slot:
    """内存中的一段格子，带归属。两段即使尺寸相同也是不同格子。"""

    owner: str
    start: int
    size: int

    @property
    def end(self) -> int:
        return self.start + self.size

    def overlaps(self, other: "Slot | None") -> bool:
        if other is None:
            return False
        return self.start < other.end and other.start < self.end

    def describe(self) -> str:
        return f"{self.owner}[{self.start},{self.end})/{self.size}B"


@dataclass(frozen=True)
class Region:
    """板内一格（格图用），带用途标记。"""

    start: int
    size: int
    kind: str           # free / reserved / peripheral / occupied
    label: str = ""

    @property
    def end(self) -> int:
        return self.start + self.size


# ---------------------------------------------------------------------------
# 领单 / 读句柄
# ---------------------------------------------------------------------------


@dataclass
class Claim:
    """领取人 + 单号 + 报告内容 + 归属格段。

    认领身份是 ``(claimant, handle)``，而**归属**用 ``owner`` 指明这份报告原本
    落在哪个格段（foreground_stack / interrupt_stack）。报告内容可与他人完全
    相同，但兑付时只按归属定位，不得因内容相等而换手。
    """

    claimant: str
    handle: str
    report: str
    owner: str = ""

    def key(self) -> tuple[str, str]:
        return (self.claimant, self.handle)


# ---------------------------------------------------------------------------
# 运行端：谁批准维修、各格实际占用、仍未关的读句柄、过渡位仲裁
# ---------------------------------------------------------------------------


@dataclass
class TransitionLedger:
    """过渡位（临时盒）的授予台账，按先后记录，用于查“谁先拿走”。"""

    grants: list[tuple[int, str]] = field(default_factory=list)
    _seq: int = 0

    def claim(self, requester: str) -> int:
        self._seq += 1
        self.grants.append((self._seq, requester))
        return self._seq

    def holder(self) -> str | None:
        return self.grants[0][1] if self.grants else None

    def first_other(self, requester: str) -> str | None:
        """若过渡位已被**别的**操作先拿走，返回最早占用者。"""
        holder = self.holder()
        return holder if holder is not None and holder != requester else None

    def earliest_grants(self) -> list[tuple[int, str]]:
        return list(self.grants)

    def release(self, requester: str) -> None:
        self.grants = [g for g in self.grants if g[1] != requester]


@dataclass
class RuntimeState:
    """运行端独立管理的外部状态（与静态分析、交付配置分开）。"""

    approved_by: set[str] = field(default_factory=set)          # 谁已批准维修
    occupancy: dict[str, Slot] = field(default_factory=dict)    # 各格**实际**占用
    open_handles: dict[tuple[str, str], Claim] = field(default_factory=dict)
    transition: TransitionLedger = field(default_factory=TransitionLedger)

    def approve(self, who: str) -> None:
        self.approved_by.add(who)

    def is_approved(self) -> bool:
        return bool(self.approved_by)

    def open_claim(self, claim: Claim, slot: Slot) -> None:
        self.open_handles[claim.key()] = claim
        self.occupancy[slot.owner] = slot

    def close_claim(self, claim: Claim) -> None:
        self.open_handles.pop(claim.key(), None)

    def still_open(self) -> list[Claim]:
        return list(self.open_handles.values())


# ---------------------------------------------------------------------------
# 搬迁凭条
# ---------------------------------------------------------------------------


@dataclass
class MoveItem:
    owner: str
    size: int
    old_start: int
    new_start: int | None

    @property
    def old_slot(self) -> Slot:
        return Slot(self.owner, self.old_start, self.size)

    @property
    def new_slot(self) -> Slot | None:
        return None if self.new_start is None else Slot(self.owner, self.new_start, self.size)

    @property
    def moves(self) -> bool:
        return self.new_start is not None and self.new_start != self.old_start


@dataclass
class RelocationTicket:
    """从真实配置、归属、搬运途中保留的帧及外设计划占位生成的搬迁凭条。"""

    program: str
    board_from: str
    board_to: str
    items: dict[str, MoveItem]
    peripheral: Slot | None            # 外设计划占位
    transition: Slot | None            # 过渡位（临时盒）
    order: list[str]                   # 安全搬迁顺序
    staged: set[str]                   # 需经过渡位中转的归属
    retained_frames: dict[str, int]    # 搬运途中可能保留的帧（每件的字节量）
    basis: dict[str, str] = field(default_factory=dict)   # 迁位依据的指纹
    capacity_two: int = 0              # 过渡区容量（装得下两份结果）

    # -- 迁位依据是否仍然有效（只改程序须延后） ---------------------------
    def basis_problems(self, prog, old_board, new_board) -> list[str]:
        checks = {
            "program": (self.basis.get("program"), fingerprint(prog.source_text)),
            "board_from": (self.basis.get("board_from"), fingerprint(old_board.source_text)),
            "board_to": (self.basis.get("board_to"), fingerprint(new_board.source_text)),
        }
        problems: list[str] = []
        for key, (want, actual) in checks.items():
            if want is not None and want != actual:
                problems.append(
                    f"{key} 指纹失配：凭条基于 {want}，当前为 {actual}，"
                    "迁位依据已过期，须延后并重算"
                )
        return problems

    def moved_items(self) -> list[MoveItem]:
        return [it for it in self.items.values() if it.moves]

    def to_dict(self) -> dict:
        return {
            "program": self.program,
            "board_from": self.board_from,
            "board_to": self.board_to,
            "items": {
                o: {"size": it.size, "old_start": it.old_start, "new_start": it.new_start}
                for o, it in self.items.items()
            },
            "peripheral": _slot_dict(self.peripheral),
            "transition": _slot_dict(self.transition),
            "order": list(self.order),
            "staged": sorted(self.staged),
            "retained_frames": dict(self.retained_frames),
            "basis": dict(self.basis),
            "capacity_two": self.capacity_two,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "RelocationTicket":
        def slot(d):
            return None if d is None else Slot(d["owner"], d["start"], d["size"])

        items = {
            o: MoveItem(o, v["size"], v["old_start"], v["new_start"])
            for o, v in data["items"].items()
        }
        return cls(
            program=data["program"],
            board_from=data["board_from"],
            board_to=data["board_to"],
            items=items,
            peripheral=slot(data.get("peripheral")),
            transition=slot(data.get("transition")),
            order=list(data["order"]),
            staged=set(data.get("staged", [])),
            retained_frames=dict(data.get("retained_frames", {})),
            basis=dict(data.get("basis", {})),
            capacity_two=int(data.get("capacity_two", 0)),
        )


def save_ticket(ticket: RelocationTicket, path: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(ticket.to_dict(), fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def load_ticket(path: str) -> RelocationTicket:
    with open(path, "r", encoding="utf-8") as fh:
        return RelocationTicket.from_dict(json.load(fh))


def _slot_dict(s: Slot | None) -> dict | None:
    if s is None:
        return None
    return {"owner": s.owner, "start": s.start, "size": s.size}


# ---------------------------------------------------------------------------
# 凭条生成：真实配置 + 外设计划占位 -> 选址与安全顺序
# ---------------------------------------------------------------------------


def _peripheral_of(old_board, new_board) -> Slot | None:
    """new_board 上新增、old_board 上没有的保留区（按区间识别）。"""
    old = {(r.start, r.end) for r in old_board.reserved}
    for r in new_board.reserved:
        if (r.start, r.end) not in old:
            return Slot(r.name, r.start, r.size)
    return None


def _find_transition(new_board, avoid: list[Slot], need: int) -> Slot | None:
    """在 new_board 空闲块里找过渡位：容下所需，且不与旧/新格、外设重叠。

    new_board.free_gaps() 已排除所有 reserve（含外设计划占位）；这里再避开
    旧格与新格，得到可用的连续区间。
    """
    chunks: list[tuple[int, int]] = []
    for base, size in new_board.free_gaps():
        chunks.append((base, base + size))
    for av in sorted([s for s in avoid if s is not None], key=lambda s: s.start):
        nxt: list[tuple[int, int]] = []
        for c0, c1 in chunks:
            if av.end <= c0 or av.start >= c1:
                nxt.append((c0, c1))
            else:
                if c0 < av.start:
                    nxt.append((c0, av.start))
                if av.end < c1:
                    nxt.append((av.end, c1))
        chunks = nxt
    fits = [(c0, c1) for c0, c1 in chunks if c1 - c0 >= need]
    if not fits:
        return None
    c0, c1 = min(fits, key=lambda t: t[0])
    return Slot("__transition__", c0, need)


def _plan_order(items: dict[str, MoveItem]) -> tuple[list[tuple[str, str]], set[str]]:
    """给出安全搬迁的原子动作序列（“一件件搬”）。

    返回 (ops, staged)：ops 为 ("stage"|"move", owner) 列表；staged 为需要过渡位
    中转的归属集合。规则：任一时刻，只有“目标新格不与任何仍在原处的旧格重叠”
    的件才能落到新格；出现环时挑一件先镜像进过渡位、腾出其旧格再继续。
    """
    moved = {o: it for o, it in items.items() if it.moves}
    permanent = [it.old_slot for o, it in items.items() if not it.moves]
    live_old = {o: it.old_slot for o, it in moved.items()}
    pending = dict(moved)
    ops: list[tuple[str, str]] = []
    staged: set[str] = set()
    mirrored: list[str] = []          # 已在过渡位、尚未落到新格

    def target_free(owner: str, ns: Slot) -> bool:
        for other, slot in live_old.items():
            if other == owner:
                continue
            if ns.overlaps(slot):
                return False
        return not any(ns.overlaps(p) for p in permanent)

    while pending:
        # 1) 已镜像的件一旦落点腾空，立即落到新格
        ready = [o for o in mirrored
                 if pending[o].new_slot is not None and target_free(o, pending[o].new_slot)]
        if ready:
            owner = ready[0]
            ops.append(("move", owner))
            mirrored.remove(owner)
            pending.pop(owner)
            live_old.pop(owner, None)
            continue
        # 2) 旧格可直接腾出的件搬到新格
        direct = [o for o in pending if o not in mirrored
                  and pending[o].new_slot is not None
                  and target_free(o, pending[o].new_slot)]
        if direct:
            owner = direct[0]
            ops.append(("move", owner))
            pending.pop(owner)
            live_old.pop(owner, None)
            continue
        # 3) 环：借过渡位先镜像一件，腾出其旧格
        victim = next((o for o in pending if o not in mirrored), None)
        if victim is None:
            blocked = [o for o in pending
                       if pending[o].new_slot is not None
                       and any(pending[o].new_slot.overlaps(p) for p in permanent)]
            if blocked:
                raise RelocationError(
                    f"搬迁顺序无解：{blocked} 的新格与不动件的永久格重叠，"
                    "新布局本身不合法，须重算落位"
                )
            raise RelocationError("搬迁顺序无解：无法为剩余几件排出安全顺序")
        ops.append(("stage", victim))
        mirrored.append(victim)
        staged.add(victim)
        live_old.pop(victim, None)     # 旧格释放，内容在过渡位
    return ops, staged


def build_ticket(prog, old_board, new_board, stack_model: str = ISOLATED,
                 old_layout: list[dict] | None = None) -> RelocationTicket:
    """生成搬迁凭条。

    old_layout 可传入交付配置里的 ``memory_layout``（已经装过的真实配置）；
    缺省则对 old_board 现算。新格段由 new_board 现算。

    过渡区按本轮实际用到的**最大单件**裁剪（一件件搬，临时只留尚未办妥的一份）；
    凭条另记 ``capacity_two`` 为两份之和，仅作“过渡区装得下两份”的上界说明。
    """
    from .analyzer import analyze

    new_res = analyze(prog, new_board)
    if stack_model not in new_res.plans:
        raise RelocationError(f"栈接法 {stack_model} 不受支持")
    new_plan = new_res.plans[stack_model]
    if not new_plan.fits:
        raise RelocationError(
            "新布局在新板卡上放不进（外设占位后无合适格段）：老领单无法沿用，"
            "需换板卡或改用另一种栈接法"
        )
    new_by = {r.name: r for r in new_plan.regions}

    if old_layout is not None:
        old_regions = {r["name"]: (r["size"], r["start"]) for r in old_layout}
    else:
        old_res = analyze(prog, old_board)
        old_plan = old_res.plans[stack_model]
        if not old_plan.fits:
            raise RelocationError("旧布局本就放不进旧板卡，缺少可搬迁的真实配置")
        old_regions = {r.name: (r.size, r.start) for r in old_plan.regions}

    items: dict[str, MoveItem] = {}
    for name, (size, start) in old_regions.items():
        nr = new_by.get(name)
        items[name] = MoveItem(name, size, start, nr.start if nr else None)

    peripheral = _peripheral_of(old_board, new_board)
    moved = [it for it in items.values() if it.moves]
    capacity_two = sum(it.size for it in moved)          # 过渡区装得下两份

    order, staged = _plan_order(items)
    transition = None
    if staged:
        # 只需容下“一件件搬”时身位最大的那件
        need = max(items[o].size for o in staged)
        avoid = [it.old_slot for it in items.values()] + [
            it.new_slot for it in items.values() if it.new_slot is not None
        ]
        transition = _find_transition(new_board, avoid, need)
        if transition is None:
            raise RelocationError(
                "两件互为落点、需要过渡位中转，但新板卡上找不到足够大的过渡区："
                "搬迁不可安全完成"
            )

    retained = {it.owner: it.size for it in moved}
    return RelocationTicket(
        program=prog.name,
        board_from=old_board.name,
        board_to=new_board.name,
        items=items,
        peripheral=peripheral,
        transition=transition,
        order=[f"{kind}:{owner}" for kind, owner in order],
        staged=staged,
        retained_frames=retained,
        basis={
            "program": fingerprint(prog.source_text),
            "board_from": fingerprint(old_board.source_text),
            "board_to": fingerprint(new_board.source_text),
        },
        capacity_two=capacity_two,
    )


# ---------------------------------------------------------------------------
# 执行：停阅期间一件件搬、崩溃安全、按归属兑付
# ---------------------------------------------------------------------------

# 单件状态机：pending(old) -> [staged(transition)] -> moved(new)
_LOC_OLD = "old"
_LOC_TRANSITION = "transition"
_LOC_NEW = "new"


@dataclass
class JournalEntry:
    owner: str
    status: str      # pending / staged / moved
    location: str    # old / transition / new
    address: int
    step: int


@dataclass
class Relocator:
    """在停阅窗口内逐件搬迁，维护可回放凭条。

    - 运行端须先批准维修，否则拒绝动刀；
    - 过渡位若已被别的操作先拿走，须查清最早占用者并拒绝抢用；
    - 搬第二件时掉电：凭条区分“刚搬完/还没搬”，重启后按归属兑付旧领单。
    """

    ticket: RelocationTicket
    runtime: RuntimeState
    transition_requester: str = "relocation"

    _state: dict[str, JournalEntry] = field(default_factory=dict)
    _transition_owner: str | None = None
    _committed: bool = False
    _crashed: bool = False
    _moves_done: int = 0

    def __post_init__(self) -> None:
        for owner, it in self.ticket.items.items():
            self._state[owner] = JournalEntry(owner, "pending", _LOC_OLD, it.old_start, -1)
            self.runtime.occupancy[owner] = it.old_slot

    # -- 前置校验 ------------------------------------------------------------
    def _require_approved(self) -> None:
        if not self.runtime.is_approved():
            raise RelocationError("运行端尚未批准维修，不能搬迁")

    def _secure_transition(self) -> None:
        if not self.ticket.staged:
            return
        first = self.runtime.transition.first_other(self.transition_requester)
        if first is not None:
            raise RelocationError(
                f"过渡位已被 {first!r} 先拿走（早于本维修）；请先查清是谁先占用，勿抢用"
            )
        if self.runtime.transition.holder() is None:
            self.runtime.transition.claim(self.transition_requester)

    # -- 当前格 --------------------------------------------------------------
    def location_slot(self, owner: str) -> Slot | None:
        it = self.ticket.items[owner]
        loc = self._state[owner].location
        if loc == _LOC_OLD:
            return it.old_slot
        if loc == _LOC_NEW:
            return it.new_slot
        if loc == _LOC_TRANSITION:
            return self.ticket.transition
        return None

    def run(self, crash_at_move: int | None = None) -> list[dict]:
        """跑完整搬迁。

        crash_at_move=k：机子在第 k 次“落新格”**动作开始前**停下（1 起）。
        此前已完成的落位保留；此后尚未落位的件仍停在原处或过渡位，凭条可分辨。
        """
        self._require_approved()
        self._secure_transition()
        events: list[dict] = []
        for op in self.ticket.order:
            kind, owner = op.split(":", 1)
            entry = self._state[owner]
            if entry.status == "moved":
                continue
            if kind == "stage" and entry.location == _LOC_TRANSITION:
                continue                       # 重启后：这件刚搬进过渡位，跳过重复镜像
            if kind == "move" and crash_at_move is not None \
                    and self._moves_done + 1 == crash_at_move:
                self._crashed = True
                break
            ev = self._apply_action(kind, owner)
            events.append(ev)
        if not self._crashed:
            self._commit()
        return events

    def _apply_action(self, kind: str, owner: str) -> dict:
        it = self.ticket.items[owner]
        entry = self._state[owner]
        step = max(e.step for e in self._state.values()) + 1
        if kind == "stage":
            self._state[owner] = JournalEntry(owner, "staged", _LOC_TRANSITION,
                                              self.ticket.transition.start, step)
            self._transition_owner = owner
            return {"kind": "stage", "owner": owner,
                    "from": it.old_start, "at": self.ticket.transition.start, "step": step}
        src = entry.location
        self._state[owner] = JournalEntry(owner, "moved", _LOC_NEW, it.new_start, step)
        self.runtime.occupancy[owner] = it.new_slot
        if self._transition_owner == owner:
            self._transition_owner = None
        self._moves_done += 1
        return {"kind": "move", "owner": owner, "from": src,
                "at": it.new_start, "step": step}

    def _commit(self) -> None:
        """回条落定：此后旧句柄按凭条翻译到新格；释放过渡位。"""
        self._committed = True
        if self._transition_owner is None and self.ticket.staged:
            self.runtime.transition.release(self.transition_requester)

    # -- reboot / 兑付 -------------------------------------------------------
    def reboot(self) -> dict:
        """掉电重启：凭条区分刚搬完与还没搬；校验任何一家都不指向别家的格。"""
        self._crashed = False
        moved = [o for o, e in self._state.items() if e.status == "moved"]
        pending = [o for o, e in self._state.items() if e.status != "moved"]
        for owner in self._state:
            slot = self.location_slot(owner)
            if slot is None:
                continue
            for other in self._state:
                if other == owner:
                    continue
                other_slot = self.location_slot(other)
                if other_slot is not None and slot.overlaps(other_slot):
                    raise RelocationError(
                        f"重启校验失败：{owner} 当前格与 {other} 的格重叠，旧句柄会串位"
                    )
        if moved and not pending and not self._committed:
            self._commit()
        return {"moved": moved, "pending": pending, "committed": self._committed,
                "journal": self.journal()}

    def redeem(self, claim: Claim) -> dict:
        """持旧领单兑付：按**归属**定位本人那份报告，即使与他人内容完全相等。"""
        owner = claim.owner
        if owner not in self.ticket.items:
            raise RelocationError(
                f"领单的归属格 {owner!r} 不在本次搬迁范围，无法兑付"
            )
        slot = self.location_slot(owner)
        if slot is None:
            raise RelocationError(f"{owner} 无有效格段")
        return {
            "claimant": claim.claimant,
            "handle": claim.handle,
            "report": claim.report,
            "owner": owner,
            "slot": slot.describe(),
            "location": self._state[owner].location,
            "committed": self._committed,
        }

    def journal(self) -> list[JournalEntry]:
        return [self._state[o] for o in self.ticket.items]

    @property
    def committed(self) -> bool:
        return self._committed


# ---------------------------------------------------------------------------
# 板内空闲格图（交维修席）
# ---------------------------------------------------------------------------


def free_slot_map(board, peripheral: Slot | None = None,
                  occupied: dict[str, Slot] | None = None) -> list[Region]:
    """绘出整张格图：保留区、外设计划占位、各格实际占用、空闲块（按地址）。"""
    occupied = occupied or {}
    reserved_ranges = {(r.start, r.end) for r in board.reserved}
    marks: list[Region] = []
    for r in board.reserved:
        marks.append(Region(r.start, r.size, "reserved", r.name))
    if peripheral is not None and (peripheral.start, peripheral.end) not in reserved_ranges:
        # 外设计划占位若尚未写进 board.reserve，单独标出；已在保留区里则不重复
        marks.append(Region(peripheral.start, peripheral.size, "peripheral", peripheral.owner))
    for owner, slot in occupied.items():
        marks.append(Region(slot.start, slot.size, "occupied", owner))
    marks.sort(key=lambda s: s.start)

    regions: list[Region] = []
    cursor = 0
    for m in marks:
        if m.start > cursor:
            regions.append(Region(cursor, m.start - cursor, "free"))
        if m.start < cursor:
            raise RelocationError(
                f"格图重叠：{m.kind} {m.label} 起点 {m.start} 落在已占用区内"
            )
        regions.append(m)
        cursor = m.end
    if cursor < board.ram_total:
        regions.append(Region(cursor, board.ram_total - cursor, "free"))
    return regions


def render_slot_map(regions: list[Region]) -> str:
    """把格图渲染成等宽条，便于打印交维修席。"""
    lines = ["地址范围            大小  用途", "-" * 46]
    for s in regions:
        tag = {"free": "空闲", "reserved": "保留区", "peripheral": "外设",
               "occupied": "占用"}.get(s.kind, s.kind)
        label = f" {s.label}" if s.label else ""
        lines.append(f"[{s.start:>4},{s.end:>4})  {s.size:>4}B  {tag}{label}")
    free = sum(s.size for s in regions if s.kind == "free")
    lines.append("-" * 46)
    lines.append(f"空闲总量 {free}B")
    return "\n".join(lines)
