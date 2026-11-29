"""封存柜盘点的本地不可关联模型。

术语对照（题面 -> 本模型）：

- “人员段/第一本私簿” = 领袋环节，搬运主体只能看到 ``person_id -> bag_id``；
- “库房段/第二本私簿” = 到柜环节，搬运主体只能看到 ``bag_id -> locker_id``；
- “双簿路线” = 两组实名人员分段持有两本私簿，全清点期两组不得是同一自然人；
- “换袋路线” = 受托不透明换袋柜在同批可互换密封袋间私下重编转运号；
- “工牌” = 同一自然人可在两馆各持一张的临时凭据，换牌/退班不清空旧见闻；
- “核对席” = 受托的非公开角色，持有真实 ``人 -> 袋 -> 柜`` 映射用于验明交付。

本模块只做领域建模与可持久化观察记录；真正的判定入口见 :mod:`duty_tape.inventory.plans`
与 :mod:`duty_tape.inventory.verifier`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

# 观察事件种类：排班、领袋、移交、换袋、到柜。
EVT_SCHEDULE = "schedule"
EVT_PICKUP = "pickup"
EVT_HANDOFF = "handoff"
EVT_MIX = "mix"
EVT_ARRIVAL = "arrival"

OBSERVATION_EVENTS = (
    EVT_SCHEDULE,
    EVT_PICKUP,
    EVT_HANDOFF,
    EVT_MIX,
    EVT_ARRIVAL,
)

# 换袋柜公开可观察属性；空袋、不同重量、单独封签都借这里让两件袋不再可互换。
PUBLIC_ATTRIBUTES = ("empty", "weight", "seal_id")


@dataclass(frozen=True)
class Bag:
    """一件密封袋。

    ``bag_id`` 是换袋前的中间封袋号（人员段与库房段在双簿路线里的连接键）。
    ``transport_in``/``transport_out`` 是换袋柜两侧的转运号；不走换袋柜时
    两者都等于 ``bag_id``。公开属性是搬运方在柜外就能观察到的全部信息。
    """

    bag_id: str
    weight: int
    empty: bool = False
    seal_id: Optional[str] = None
    transport_in: Optional[str] = None
    transport_out: Optional[str] = None

    def public_attributes(self) -> Dict[str, object]:
        return {
            "empty": self.empty,
            "weight": self.weight,
            "seal_id": self.seal_id,
        }


@dataclass(frozen=True)
class Badge:
    """一张工牌：在某馆、某班次内签发给某个自然人。

    同一自然人可以同时在两馆各领一张工牌；工牌是馆内凭据，自然人身份
    （``subject``）才是并视图时归并见闻的键。
    """

    badge_id: str
    subject: str
    library: str
    shift_id: str


@dataclass
class Mover:
    """一名已核身搬运主体。

    核身后的不同主体互不串通、各自只看自己的记录；同一主体的所有工牌视图
    必须并起来（见 :meth:`MoverView.union_badges`）。
    """

    subject: str
    display_name: str
    badges: List[Badge] = field(default_factory=list)
    authenticated: bool = True

    def badge_ids(self) -> List[str]:
        return [b.badge_id for b in self.badges]

    def libraries(self) -> List[str]:
        return sorted({b.library for b in self.badges})


@dataclass
class MoverView:
    """一个搬运主体自己拥有的全部观察记录。

    关键不变量：记录只追加。换工牌、退班、清空终端都不允许删除条目——
    “没保存好某人的旧见闻”不能被记成“从未看到”。判定时按自然人 ``subject``
    归并，而不是按工牌归并。
    """

    subject: str
    display_name: str
    observations: List[Dict[str, object]] = field(default_factory=list)

    def add(self, observation: Dict[str, object]) -> None:
        if observation.get("subject") != self.subject:
            raise ValueError("观察记录的主体与视图归属不一致")
        # 以 (馆别, 事件号) 去重：两馆各有独立观察链，事件号可能相同，必须带馆别
        # 才能区分；同一馆内重复投递同一条回执不会产生新见闻。
        key = (observation.get("library"), observation.get("event_id"))
        if any((o.get("library"), o.get("event_id")) == key for o in self.observations):
            return
        self.observations.append(observation)

    def event_types(self) -> List[str]:
        return [str(o.get("event")) for o in self.observations]

    def bag_ids_seen(self) -> List[str]:
        seen: List[str] = []
        for o in self.observations:
            for key in ("bag_id", "transport_in", "transport_out"):
                value = o.get(key)
                if isinstance(value, str) and value not in seen:
                    seen.append(value)
        return seen

    def has_event(self, event: str) -> bool:
        return any(o.get("event") == event for o in self.observations)

    @staticmethod
    def union_badges(views: List["MoverView"]) -> "MoverView":
        """把同一自然人在两馆/多张工牌下的视图并成一个。"""
        if not views:
            raise ValueError("并视图至少需要一个视图")
        subjects = {v.subject for v in views}
        if len(subjects) != 1:
            raise ValueError(f"不能并不同自然人的视图: {sorted(subjects)}")
        merged = MoverView(subject=views[0].subject, display_name=views[0].display_name)
        for view in views:
            for observation in view.observations:
                merged.add(dict(observation))
        return merged


@dataclass
class MixSecret:
    """换袋柜一次私下重编号的真实映射（仅核对席/验证进程可读）。"""

    mix_id: str
    shift_id: str
    batch_id: str
    # transport_in -> transport_out，搬运方拿不到这张表。
    permutation: Dict[str, str]
    # transport_in -> bag_id，用于核对席还原真实交付对象。
    in_to_bag: Dict[str, str]


@dataclass
class MixerCabinet:
    """受托不透明换袋柜。

    柜内对同批至少两件、公开属性两两一致的可互换密封袋做一次私下置换，
    对外只给出柜转运号和公开可观察属性。置换本身记入 :class:`MixSecret`，
    不进入任何搬运主体视图。
    """

    mixer_id: str

    def interchangeable(self, bags: List[Bag]) -> bool:
        if len(bags) < 2:
            return False
        signatures = {tuple(sorted(b.public_attributes().items())) for b in bags}
        return len(signatures) == 1

    def mix(
        self,
        bags: List[Bag],
        *,
        mix_id: str,
        shift_id: str,
        batch_id: str,
        permutation: Optional[Dict[str, str]] = None,
    ) -> tuple[List[Bag], MixSecret, bool]:
        """返回换袋后的袋列表、保密置换、以及该批是否真的可互换。

        即使该批不可互换（空袋/重量不同/封签唯一），物理换号仍可发生，
        但 ``interchangeable`` 为 ``False``——验证进程据此拒绝“不知对应”的保证。
        """
        if len(bags) < 2:
            raise ValueError("换袋柜同一批至少需要两件密封袋")
        in_numbers = [b.transport_in or b.bag_id for b in bags]
        if permutation is None:
            # 默认做一个非恒等轮转，保证题面“私下重编转运号”确实发生。
            rotated = in_numbers[1:] + in_numbers[:1]
            permutation = dict(zip(in_numbers, rotated))
        if set(permutation.keys()) != set(in_numbers) or set(permutation.values()) != set(in_numbers):
            raise ValueError("换袋置换必须是同批转运号上的一个双射")

        out_bags: List[Bag] = []
        in_to_bag: Dict[str, str] = {}
        by_in = {b.transport_in or b.bag_id: b for b in bags}
        for transport_in in in_numbers:
            bag = by_in[transport_in]
            in_to_bag[transport_in] = bag.bag_id
            out_bags.append(
                Bag(
                    bag_id=bag.bag_id,
                    weight=bag.weight,
                    empty=bag.empty,
                    seal_id=bag.seal_id,
                    transport_in=transport_in,
                    transport_out=permutation[transport_in],
                )
            )
        secret = MixSecret(
            mix_id=mix_id,
            shift_id=shift_id,
            batch_id=batch_id,
            permutation=dict(permutation),
            in_to_bag=dict(in_to_bag),
        )
        return out_bags, secret, self.interchangeable(bags)
