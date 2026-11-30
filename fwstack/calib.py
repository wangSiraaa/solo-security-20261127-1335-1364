"""校准表的“双半写入 / 中断读口”一致性模型。

校准表含两项坐标，分前半、后半存放，**每项各带自己的修订标记**。更新席按工序
先写前半、再写后半；巡视读口可能在任一半落定时采样，于是可能读到“前半属于
新修订、后半仍属旧修订”的撕裂表。本模块负责：

* 证明哪些读取起点能返回**完整修订**（两半标记一致），哪些必落入撕裂窗口；
* 提供两种**有界**读法（禁止无限等待）：
  - ``read_single_table``：单份表，读取前后核对两半标记，必要时至多一次
    可说明的重读——即“正常读口”；不增加内存占用。
  - ``read_double_buffer``：双份表，全表写好后再交换有效引用，读侧无需等待，
    但多占一份表空间。
* 生成一张**双项卡**，读回时保留两项各自的修订标记；能否对外签出交给许可册
  （已从新版许可册撤名的来客，只把同一实测留在板内）。

时间单位微秒。“格”是叙述里的调度格：一格 ``CELL_US``，用 :func:`cell_of`
把绝对时间换算成从 1 开始计的第几格。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

# 叙述中的“格”=调度格；一格 100us，第三格末即 300us。
CELL_US = 100

# 每项坐标 = 2 个 32 位整数（8B）+ 修订标记（4B）。
ITEM_BYTES = 12
TABLE_BYTES = 2 * ITEM_BYTES


def cell_of(t: int, cell_us: int = CELL_US) -> int:
    """绝对时间 -> 从 1 开始计的第几格。"""
    return t // cell_us + 1


# ---------------------------------------------------------------------------
# 表与写入工序
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class CalibItem:
    """一项校准坐标 + 它自己的修订标记。"""
    coords: tuple[int, int]
    revision: int

    def __post_init__(self) -> None:
        if len(self.coords) != 2:
            raise ValueError("校准项必须是二维坐标 (x, y)")


@dataclass(frozen=True)
class CalibTable:
    """一张表的前半 / 后半。`consistent` 仅在两半修订标记相同时为真。"""
    first: CalibItem
    second: CalibItem

    @property
    def consistent(self) -> bool:
        return self.first.revision == self.second.revision

    @property
    def revision(self) -> int | None:
        return self.first.revision if self.consistent else None

    def pair(self) -> tuple[tuple[int, int], tuple[int, int]]:
        return (self.first.coords, self.second.coords)


@dataclass(frozen=True)
class WritePhase:
    """一次“半表写入落定”。address 是这一半实际写到的小板地址。"""
    half: str                       # "first" / "second"
    revision: int
    coords: tuple[int, int]
    at: int                         # 这一半落定的时刻（us）
    address: int | None = None


@dataclass(frozen=True)
class WritePlan:
    """一次修订的写入工序：前半先落定，后半后落定。"""
    revision: int
    first: WritePhase
    second: WritePhase

    def ordered(self) -> tuple[WritePhase, WritePhase]:
        return (self.first, self.second) if self.first.at <= self.second.at else (
            self.second, self.first)

    @property
    def torn_interval(self) -> tuple[int, int]:
        """撕裂窗口 [a, b)：读出点落在此区间内，两半必属不同修订。"""
        a, b = self.ordered()
        return (a.at, b.at)

    def table_at(self, t: int, previous: CalibTable) -> CalibTable:
        """按真实写入工序在时刻 t 采样半表：已落定的半取新值，未落定的半留旧值。"""
        first = (CalibItem(self.first.coords, self.first.revision)
                 if t >= self.first.at else previous.first)
        second = (CalibItem(self.second.coords, self.second.revision)
                  if t >= self.second.at else previous.second)
        return CalibTable(first, second)


def pair_is_verified(table: CalibTable, expected_revision: int | None = None) -> bool:
    """两半**成对**才算已核。

    两项各自“曾获核”（各自修订标记自洽）并不足以证明它们成对：唯有两半
    标记彼此相等、且（若指定）等于本轮目标修订，才返回 True。
    """
    if table.first.revision != table.second.revision:
        return False
    if expected_revision is not None and table.first.revision != expected_revision:
        return False
    return True


def boundary_windows(plan: WritePlan, previous_revision: int) -> list[dict]:
    """给出各读取边界的证明：哪些起点返回完整旧/新修订，哪些必撕裂。"""
    a, b = plan.torn_interval
    return [
        {"start": 0, "end": a, "torn": False, "revision": previous_revision,
         "note": "两半均未改写，完整旧修订"},
        {"start": a, "end": b, "torn": True, "revision": None,
         "note": "夹在两半写入之间，两半修订标记不一致（撕裂）"},
        {"start": b, "end": None, "torn": False, "revision": plan.revision,
         "note": "两半都落定，完整新修订"},
    ]


# ---------------------------------------------------------------------------
# 读法一：单份表 + 前后核对 + 至多一次重读（正常读口）
# ---------------------------------------------------------------------------
@dataclass
class ReadAttempt:
    at: int
    revision: int | None
    consistent: bool
    pair: tuple | None


@dataclass
class ReadCertificate:
    ok: bool
    method: str
    boundary: str
    deadline: int
    revision: int | None
    items: list[CalibItem]
    attempts: list[ReadAttempt]
    reason: str = ""

    @property
    def delivered_at(self) -> int:
        return self.attempts[-1].at if self.attempts else -1

    def within_deadline(self) -> bool:
        return self.ok and self.delivered_at <= self.deadline


def read_single_table(sample: Callable[[int], CalibTable], start_at: int, *,
                      boundary: str, deadline: int,
                      expected_revision: int | None = None,
                      retry_at: int | None = None,
                      max_rereads: int = 1) -> ReadCertificate:
    """正常读口：单份表，读前读后核对两半标记，撕裂时至多一次可说明的重读。

    重读次数被 ``max_rereads`` 硬性限制（默认 1），且一旦下一次重读会越过
    ``deadline`` 就停止——绝不无限等待。
    """
    attempts: list[ReadAttempt] = []
    t = start_at
    last_reason = ""
    for i in range(max_rereads + 1):
        tab = sample(t)
        attempts.append(ReadAttempt(
            t, tab.revision, tab.consistent,
            tab.pair() if tab.consistent else None))
        if pair_is_verified(tab, expected_revision):
            within = t <= deadline
            return ReadCertificate(
                within, "single-table/seqlock", boundary, deadline,
                tab.revision if within else None,
                [tab.first, tab.second] if within else [], attempts,
                "" if within else "读取完成晚于截止，拒绝签出")
        last_reason = (
            f"仅得旧修订 {tab.revision}，非本轮目标 {expected_revision}"
            if tab.consistent else "两半修订标记不一致（撕裂）")
        if i == max_rereads or retry_at is None:
            break
        t = retry_at
        if t > deadline:
            # 可说明的停止：重读点本身就已越过截止（尾项被推迟到更晚的格）。
            peek = sample(t)
            if pair_is_verified(peek, expected_revision):
                last_reason = (
                    f"完整修订 {peek.revision} 要到 {t}us（第 {cell_of(t)} 格）"
                    f"才可得，晚于 {deadline}us 截止")
            break
    return ReadCertificate(
        False, "single-table/seqlock", boundary, deadline, None, [], attempts,
        f"{last_reason}；已达重读上限或超截止，拒绝签出")


# ---------------------------------------------------------------------------
# 读法二：双份表 + 全表写好再交换有效引用
# ---------------------------------------------------------------------------
@dataclass
class DoubleBuffer:
    """两份表空间 + 一个有效引用；publish 在后台建好后原子换引用。"""
    banks: list[CalibTable]
    active: int = 0

    @property
    def active_table(self) -> CalibTable:
        return self.banks[self.active]

    def publish(self, table: CalibTable) -> None:
        inactive = 1 - self.active
        self.banks[inactive] = table
        self.active = inactive          # 有效引用交换（原子）


def read_double_buffer(buffer: DoubleBuffer, at: int, *, boundary: str,
                       deadline: int,
                       expected_revision: int | None = None) -> ReadCertificate:
    """双缓冲读口：只读有效引用指向的整表，天然不会撕裂；需等 publish 完成。"""
    tab = buffer.active_table
    ok = (pair_is_verified(tab, expected_revision) and at <= deadline)
    attempts = [ReadAttempt(at, tab.revision if ok else None,
                            tab.consistent, tab.pair() if ok else None)]
    return ReadCertificate(
        ok, "double-buffer/swap", boundary, deadline,
        tab.revision if ok else None,
        [tab.first, tab.second] if ok else [], attempts,
        "" if ok else "有效引用尚未指向目标修订或已超截止")


def buffer_bytes() -> int:
    """双缓冲比单份表多占的内存。"""
    return TABLE_BYTES


# ---------------------------------------------------------------------------
# 双项卡与许可册签出
# ---------------------------------------------------------------------------
@dataclass
class CalibrationCard:
    revision: int
    items: list[CalibItem]
    method: str
    boundary: str
    attempts: list[ReadAttempt]
    calibration_id: str
    writes: list[WritePhase]
    measurement_id: str
    windows: list[dict]
    cells: dict
    schema: str = "fwstack/calib-card/v1"

    def to_dict(self) -> dict:
        return {
            "schema": self.schema,
            "measurement_id": self.measurement_id,
            "calibration_id": self.calibration_id,
            "revision": self.revision,
            "method": self.method,
            "read_boundary": self.boundary,
            "items": [
                {"coords": list(it.coords), "revision": it.revision}
                for it in self.items
            ],
            # 读回时两项各自的修订标记必须都保留、且都等于卡面修订。
            "revision_markers": [it.revision for it in self.items],
            "writes": [
                {"half": w.half, "revision": w.revision,
                 "coords": list(w.coords), "at": w.at, "address": w.address}
                for w in self.writes
            ],
            "read_windows": self.windows,
            "cells": self.cells,
            "attempts": [
                {"at": a.at, "revision": a.revision,
                 "consistent": a.consistent,
                 "pair": [list(p) for p in a.pair] if a.pair else None}
                for a in self.attempts
            ],
            "delivered_at": (
                self.attempts[-1].at if self.attempts else None),
        }


@dataclass
class Recipient:
    name: str
    revoked: bool = False
    allowed_revisions: set[int] = field(default_factory=set)


@dataclass
class ReleaseDecision:
    released: bool
    retained_on_board: bool
    reason: str


def release_card(card: CalibrationCard, recipient: Recipient) -> ReleaseDecision:
    """许可册签出：已撤名或无权的来客，只把测量留在板内，不对外签出。"""
    if recipient.revoked:
        return ReleaseDecision(
            False, True,
            f"来客 {recipient.name} 已从新版许可册撤名：同一实测留在板内，不签出")
    if card.revision not in recipient.allowed_revisions:
        return ReleaseDecision(
            False, True,
            f"来客 {recipient.name} 无权拿修订 {card.revision}：测量留在板内")
    return ReleaseDecision(
        True, False, f"已向 {recipient.name} 签出修订 {card.revision} 的双项卡")


# ---------------------------------------------------------------------------
# 具体场景：首次读取夹在两半写入之间
# ---------------------------------------------------------------------------
@dataclass
class Scenario:
    previous: CalibTable
    plan: WritePlan
    cert: ReadCertificate
    windows: list[dict]
    calibration_id: str
    measurement_id: str
    cells: dict
    delayed_tail: ReadCertificate


def build_default_scenario(*, start_at: int = 100, retry_at: int = 200,
                           deadline: int = 300) -> Scenario:
    """复刻本单：前半在第二格前落定、尾项在第二格落定，首次读取夹在两半之间。

    * 前半（新修订 2 的第一项）在 80us 落定——第一格；
    * 后半（尾项）在 150us 落定——第二格（“尾项通常在第二格落定”）；
    * 首次读取起点 100us 恰在两半之间 -> 撕裂；
    * 正常读口在 200us 重读一次 -> 得完整新修订，早于第三格末（300us）。

    同时算出“把新表尾项推迟到第四格”（后半 350us 落定）的对照读数：为等尾项
    重读必须 400us > 300us 截止，无法在第三格末前交付。
    """
    base = 896                                   # 小板 calib 保留区起点
    previous = CalibTable(CalibItem((100, 200), 1), CalibItem((300, 400), 1))
    plan = WritePlan(
        revision=2,
        first=WritePhase("first", 2, (150, 250), 80, address=base),
        second=WritePhase("second", 2, (350, 450), 150, address=base + ITEM_BYTES),
    )
    delayed = WritePlan(
        revision=2,
        first=WritePhase("first", 2, (150, 250), 80, address=base),
        second=WritePhase("second", 2, (350, 450), 350,
                          address=base + ITEM_BYTES),
    )

    def sample(p: WritePlan) -> Callable[[int], CalibTable]:
        return lambda t: p.table_at(t, previous)

    cert = read_single_table(
        sample(plan), start_at,
        boundary="region:calib_window@calib_entry（正常读口）",
        deadline=deadline, expected_revision=2, retry_at=retry_at)
    delayed_cert = read_single_table(
        sample(delayed), start_at,
        boundary="region:calib_window@calib_entry（正常读口）",
        deadline=deadline, expected_revision=2, retry_at=delayed.second.at)

    return Scenario(
        previous=previous,
        plan=plan,
        cert=cert,
        windows=boundary_windows(plan, previous.revision),
        calibration_id="calib-2026-11-30-r1712",
        measurement_id="calib-card-0001",
        cells={
            "write_first": cell_of(plan.first.at),
            "write_second": cell_of(plan.second.at),
            "read_start": cell_of(start_at),
            "retry": cell_of(retry_at),
            "deadline_cell": cell_of(deadline - 1),
        },
        delayed_tail=delayed_cert,
    )


def card_from_scenario(scenario: Scenario) -> CalibrationCard:
    c = scenario.cert
    if not c.ok:
        raise ValueError(f"读口未取得完整新修订，不能生成卡：{c.reason}")
    return CalibrationCard(
        revision=c.revision,
        items=c.items,
        method=c.method,
        boundary=c.boundary,
        attempts=c.attempts,
        calibration_id=scenario.calibration_id,
        writes=[scenario.plan.first, scenario.plan.second],
        measurement_id=scenario.measurement_id,
        windows=scenario.windows,
        cells=scenario.cells,
    )
