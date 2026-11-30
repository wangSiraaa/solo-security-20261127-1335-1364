"""完整演练场景的装配（事实世界 + 告示版本 + 课程委托）。

时间线（全局单调 seq；同 seq 事件顺序不影响判定，因为清洁切断看的是
序号之间）——基线轮次 R1：

    1  甲 过共用料斗 H1（名义甲线，实际过斗事实由料斗拥有者签名）
    2  乙 过共用料斗 H1（名义乙线）
    3  料斗登记“待清洁”（空时间，不切断窗口）
    4  丙 走物理旁路 B1（带物理凭单 V-丙）
    5  料斗真实清洁回执 CLEAN-R1-5（切断前后批）
    6  丁 过共用料斗 H1（清洁之后）
    7-10 四袋实到回单（工坊签收，到货顺序 甲→乙→丙→丁）
    11 检测席告示 N-甲：R1、真实批次 BATCH-陶土-甲、处理位置 H1、seq=11

场景族：

* :func:`baseline_world`            上述基线；
* :func:`notice_moved_to_bypass`    告示位置改成旁路丙所在的 B1；
* :func:`notice_other_round`        告示来源换成真正的另一轮 R2；
* :func:`clean_receipt_removed`     恢复甲告示、独立去掉丁之前的清洁回执；
* :func:`bad_facts_world`           伪造签名/越权/缺凭单/只有待清洁等退化输入。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .model import (
    BYPASS,
    CUSTODIAN,
    HOPPER,
    HOPPER_OWNER,
    LAB,
    LINE_BING,
    LINE_JIA,
    LINE_YI,
    WORKSHOP,
    WORKSHOP_OWNER,
    KeyBook,
    SignedEnvelope,
    arrival,
    bypass_pass,
    clean_pending,
    clean_receipt,
    hopper_pass,
    notice,
)

BAGS = ("甲", "乙", "丙", "丁")
ROUND = "R1"
MATERIALS = {"甲": "粗陶土", "乙": "粗陶土", "丙": "细陶土", "丁": "釉用陶土"}

SEG_JIA = "SEG_JIA"
SEG_YI = "SEG_YI"
SEG_BING = "SEG_BING"
SEGMENTS = (SEG_JIA, SEG_YI, SEG_BING)


@dataclass
class World:
    """一个自洽的事实世界：密钥簿 + 已签名信封（按时间线）。"""

    book: KeyBook
    envelopes: List[SignedEnvelope]
    bag_ids: Optional[Tuple[str, ...]] = None
    materials: Dict[str, str] = field(default_factory=lambda: dict(MATERIALS))

    def __post_init__(self) -> None:
        if self.bag_ids is not None:
            return
        # 默认从“合格”转运事实汇总袋号：被账本拒收的伪造/越权事实所涉
        # 袋号不得进入裁决袋集合。
        from .model import Ledger

        ledger = Ledger(self.book)
        seen = []
        for env in self.envelopes:
            if ledger.ingest(env):
                bag = env.payload.get("bag_id")
                if bag and bag not in seen:
                    seen.append(bag)
        self.bag_ids = tuple(seen)

    def ledger(self) -> "Ledger":  # noqa: F821 - 运行期导入避免环
        from .model import Ledger

        led = Ledger(self.book)
        for env in self.envelopes:
            led.ingest(env)
        return led


class WorldBuilder:
    """按时间线装配事实；seq 由计数器单调分配，杜绝重号。"""

    def __init__(self) -> None:
        self.book = KeyBook()
        for role in (LAB, HOPPER_OWNER, WORKSHOP_OWNER, CUSTODIAN, *SEGMENTS):
            self.book.issue(role)
        self._seq = 0
        self.envelopes: List[SignedEnvelope] = []

    def _next(self) -> int:
        self._seq += 1
        return self._seq

    def hopper(self, bag: str, nominal_line: Optional[str] = None, round_id: str = ROUND):
        env = self.book.sign(HOPPER_OWNER,
                             hopper_pass(bag, self._next(), round_id, nominal_line))
        self.envelopes.append(env)
        return env

    def bypass(self, bag: str, voucher: Optional[str] = None, round_id: str = ROUND):
        env = self.book.sign(HOPPER_OWNER,
                             bypass_pass(bag, self._next(), round_id, voucher))
        self.envelopes.append(env)
        return env

    def pending_clean(self, round_id: str = ROUND):
        self.envelopes.append(
            self.book.sign(HOPPER_OWNER, clean_pending(self._next(), round_id)))

    def clean(self, round_id: str = ROUND, receipt: Optional[str] = None):
        self.envelopes.append(
            self.book.sign(HOPPER_OWNER, clean_receipt(self._next(), round_id, receipt)))

    def arrivals(self, order: Tuple[str, ...] = BAGS, round_id: str = ROUND):
        for bag in order:
            self.envelopes.append(
                self.book.sign(WORKSHOP_OWNER, arrival(bag, self._next(), WORKSHOP, round_id)))

    def lab_notice(self, notice_id: str, bag: str, location: str,
                   round_id: str = ROUND, batch: Optional[str] = None):
        seq = self._next()
        env = self.book.sign(
            LAB, notice(notice_id, round_id, bag, location, seq,
                        batch or f"BATCH-陶土-{bag}-{round_id}"))
        self.envelopes.append(env)
        return env

    def forge(self, signer: str, payload: dict) -> SignedEnvelope:
        """用未登记密钥伪造一个信封（必被账本拒收）。"""

        from .crypto import mac

        rogue = b"rogue-key-not-in-keybook-0000000000000"
        return SignedEnvelope(signer=signer, payload=dict(payload), tag=mac(rogue, payload))

    def world(self) -> World:
        return World(self.book, list(self.envelopes))


# ---------------------------------------------------------------------------
# 场景装配
# ---------------------------------------------------------------------------

def _common_flow(b: WorldBuilder, *, with_real_clean: bool = True) -> None:
    """甲→乙过斗、待清洁空时间、丙旁路、（真实清洁）、丁过斗、四袋实到。"""

    b.hopper("甲", LINE_JIA)
    b.hopper("乙", LINE_YI)
    b.pending_clean()
    b.bypass("丙", voucher="V-丙")
    if with_real_clean:
        b.clean(receipt="CLEAN-R1-5")
    b.hopper("丁", LINE_YI)
    b.arrivals()


def baseline_world() -> World:
    b = WorldBuilder()
    _common_flow(b)
    b.lab_notice("N-甲", "甲", HOPPER)
    return b.world()


def notice_moved_to_bypass() -> World:
    """告示发生位置改成旁路 B1（丙实际走旁路之处）。"""

    b = WorldBuilder()
    _common_flow(b)
    b.lab_notice("N-甲-旁路", "甲", BYPASS)
    return b.world()


def notice_other_round() -> World:
    """告示来源换成真正的另一轮 R2（事实仍全部发生在 R1）。"""

    b = WorldBuilder()
    _common_flow(b)
    b.lab_notice("N-甲-R2", "甲", HOPPER, round_id="R2", batch="BATCH-陶土-甲-R2")
    return b.world()


def clean_receipt_removed() -> World:
    """恢复甲在 H1 的告示，但独立去掉丁之前的真实清洁回执。

    “待清洁”登记保留——它必须被证明不具切断效力，于是丁与甲、乙同处
    未切断窗口，丁也得暂缓。
    """

    b = WorldBuilder()
    _common_flow(b, with_real_clean=False)
    b.lab_notice("N-甲", "甲", HOPPER)
    return b.world()


def bad_facts_world() -> Tuple[World, List[SignedEnvelope]]:
    """退化输入：伪造料斗事实、越权签名、旁路缺凭单、只有待清洁。

    返回 ``(世界, 应被账本拒收的坏信封)``。

    * 伪造（未登记密钥）与越权（工坊签料斗事实）信封在 **资格层** 被
      账本拒收留痕；
    * 旁路缺凭单在密码层仍由料斗合法签名，故进入账本，但在 **业务层**
      因凭单不完整被路由判为 UNRESOLVED（fail-closed，不放行）；
    * 全程只有“待清洁”登记、没有真实清洁回执，污染窗不被切断。
    """

    b = WorldBuilder()
    b.hopper("甲", LINE_JIA)
    b.hopper("乙", LINE_YI)
    b.pending_clean()                       # 只有待清洁，没有真实回执
    b.bypass("丙", voucher=None)            # 合法签名但凭单不完整 -> UNRESOLVED
    b.hopper("丁", LINE_YI)
    b.arrivals()
    b.lab_notice("N-甲", "甲", HOPPER)

    # 伪造：未登记密钥冒充料斗拥有者
    forged = b.forge(HOPPER_OWNER, hopper_pass("戊", b._next(), ROUND))
    # 越权：工坊无权签料斗事实
    overreach = b.book.sign(WORKSHOP_OWNER, hopper_pass("己", b._next(), ROUND))
    bad = [forged, overreach]
    b.envelopes.extend([forged, overreach])
    return b.world(), bad


# ---------------------------------------------------------------------------
# 两套架构对同一世界的并行办理
# ---------------------------------------------------------------------------

def run_central(world: World):
    from .central import ImpactDesk

    desk_key = world.book.key_of(LAB)  # 演示复用检测席密钥做版本哈希
    desk = ImpactDesk(world.book, desk_key, list(world.bag_ids))
    for env in world.envelopes:
        desk.ingest(env)
    return desk


def run_segmented(world: World, *, corrupt_scope: bool = False):
    from .segmented import SegmentMesh

    keys = {name: world.book.key_of(name) for name in (HOPPER_OWNER, *SEGMENTS)}
    # 段架构里料斗段名使用 HOPPER 资源名；映射拥有者密钥。
    keys = {HOPPER: world.book.key_of(HOPPER_OWNER),
            **{name: world.book.key_of(name) for name in SEGMENTS}}
    mesh = SegmentMesh(world.book, keys, list(world.bag_ids))
    verdicts = mesh.replay(world.ledger(), corrupt_scope=corrupt_scope)
    return mesh, verdicts
