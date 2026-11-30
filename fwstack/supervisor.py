"""值班台：独立持有展演当前允许的等待与可复位部位，消费分析席的进度合同
与解释器回放推进事实，只对卡住的那一项干预，把另一项继续产生的样本
交给另一名领件员。

两种证法都喂同一套事实模型，值班台裁决逻辑不随实现变化：

- 固件业务节点记账（FirmwareProbe）：在函数业务点写进度要付采样预算，
  一个监督周期两格，受理/提交受资；中间 work 节点无预算可写，只能“未见”，
  等待本身不耗预算。
- 独立监督台（ExternalSupervisor）：不改任何函数，只核对取件序号、
  真实到达与提交证物；外部证物可能延迟，未见不等于故障，只有固定期限
  到期仍缺最后写入点才判卡。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .contract import (
    ACCEPT,
    FUNDED_KINDS,
    SUBMIT,
    WAIT,
    WORK,
    ProgressContract,
    TicketContract,
)

# 值班台对一张样单的裁决
RUNNING = "running"                       # 推进中，尚在固定期限内
WAITING_ALLOWED = "waiting_allowed"       # 在开放点按预约等待，不算故障
COMPLETED = "completed"                   # 最后写入点已在期限内提交
STUCK_RESET_REQUESTED = "stuck_reset_requested"     # 到期缺证物，已请求有限复位
STUCK_MAINTENANCE_ONLY = "stuck_maintenance_only"   # 部位锁定，仅挂维修

# 两名领件员：按展演（中断等级）命名，互不代收
CLERK_NAMES = {"high": "echo_clerk", "low": "sample_clerk"}


@dataclass
class Fact:
    """现场回放推进事实：某张样单在某时刻经过了某类里程碑。"""
    seq: int
    level: str
    kind: str
    t: int
    label: str = ""
    open_point: str | None = None
    visible: bool = True           # False=记账式实现无预算可写，仅“未见”
    source: str = "external"       # firmware / external


@dataclass
class Clerk:
    name: str
    level: str
    received: list[Fact] = field(default_factory=list)

    def receive(self, fact: Fact) -> None:
        self.received.append(fact)


class FirmwareProbe:
    """方案一：固件业务节点记账。

    每个监督周期给每张样单两格写点预算，受理与提交各预支一格；
    中间 work 节点不在受资清单内，写不出可见进度（未见），也不扣预算；
    等待开放点只标记暂停，不付采样预算。预算按 (等级, 取件序号) 独立，
    同一展演连续两张样单各自有两格，互不挤占。
    """

    def __init__(self, contracts: ProgressContract):
        self.contracts = contracts
        self.per_ticket = {lvl: tc.budget_slots for lvl, tc in contracts.tickets.items()}
        self.slots: dict[tuple[str, int], int] = {}
        self.facts: list[Fact] = []

    def _slot_key(self, level: str, seq: int) -> tuple[str, int]:
        key = (level, seq)
        if key not in self.slots:
            self.slots[key] = self.per_ticket[level]
        return key

    def progress(self, seq: int, level: str, kind: str, t: int,
                 label: str = "", open_point: str | None = None) -> Fact:
        visible = True
        key = self._slot_key(level, seq)
        if kind in FUNDED_KINDS:
            if self.slots[key] <= 0:
                visible = False                  # 预算耗尽，写点丢失=未见
            else:
                self.slots[key] -= 1
        elif kind == WORK:
            visible = False                      # 业务节点无预支预算，本就未见
        # WAIT 不耗预算：等待与已做的工作在这里被区分开
        fact = Fact(seq, level, kind, t, label, open_point,
                    visible=visible, source="firmware")
        self.facts.append(fact)
        return fact


class ExternalSupervisor:
    """方案二：独立监督台核对。不修改任何函数，只把可见证物转成事实；

    证物缺失的节点不产出事实（外部证物延迟/未见），是否故障交给值班台
    在固定期限上裁决，而不是在每个函数里猜。
    """

    def __init__(self, contracts: ProgressContract):
        self.contracts = contracts
        self.facts: list[Fact] = []

    def observe(self, seq: int, level: str, kind: str, t: int,
                label: str = "", open_point: str | None = None) -> Fact:
        fact = Fact(seq, level, kind, t, label, open_point,
                    visible=True, source="external")
        self.facts.append(fact)
        return fact


@dataclass
class _Runtime:
    seq: int
    arrival: int
    deadline: int
    accepted: Fact | None = None
    waits: list[Fact] = field(default_factory=list)
    work_visible: list[Fact] = field(default_factory=list)
    work_unseen: int = 0
    submit: Fact | None = None
    verdict: str = RUNNING
    finalized: bool = False          # 已出终局裁决（完成/卡住），后续 tick 不再改判


@dataclass
class DeskVerdict:
    level: str
    ticket: str
    seq: int | None
    state: str
    now: int
    detail: str
    clerk: str


class DutyDesk:
    """值班台：消费合同与事实，独立持有等待许可与复位/维修权限。

    事实按时间戳投递；tick(now) 只能看见 now 之前已到达的事实，因此同一
    样单在“两次进度确认之间”会先呈现允许等待/推进中，到期才出终局。
    """

    def __init__(self, contracts: ProgressContract):
        self.contracts = contracts
        self.clerks = {
            lvl: Clerk(CLERK_NAMES[lvl], lvl) for lvl in contracts.tickets
        }
        self.runtime: dict[str, _Runtime] = {}
        self._inbox: dict[str, list[Fact]] = {lvl: [] for lvl in contracts.tickets}
        self.stop_issue: set[str] = set()                 # 已停发的展演
        self.locked_sites: set[str] = set()               # 已锁定维修权限的部位
        self.reset_log: list[str] = []
        self.maintenance_tickets: list[str] = []
        self.verdicts: list[DeskVerdict] = []
        self.now = 0
        self.observer = None        # monitor 运行时挂上探针/外部监督台，便于取事实时刻

    # -- 派单 ---------------------------------------------------------------
    def issue(self, level: str, seq: int, arrival: int) -> _Runtime:
        if level in self.stop_issue:
            raise RuntimeError(
                f"{level} 样单已停发：上一张到期未提交，等待有限复位/维修，"
                "值班台不再派新单"
            )
        tc = self.contracts.tickets[level]
        rt = _Runtime(seq=seq, arrival=arrival, deadline=arrival + tc.term_us)
        self.runtime[level] = rt
        return rt

    # -- 现场事实先进收件箱，按观察时点放行 ----------------------------------
    def ingest(self, fact: Fact) -> None:
        if fact.level in self._inbox:
            self._inbox[fact.level].append(fact)

    def ingest_all(self, facts: list[Fact]) -> None:
        for fact in facts:
            self.ingest(fact)

    def _drain(self, level: str) -> None:
        rt = self.runtime.get(level)
        if rt is None:
            return
        inbox = self._inbox[level]
        due = [f for f in inbox if f.t <= self.now]
        if not due:
            return
        keep = [f for f in inbox if f.t > self.now]
        self._inbox[level] = keep
        for fact in due:
            if fact.kind == ACCEPT:
                rt.accepted = fact
            elif fact.kind == WAIT:
                rt.waits.append(fact)
            elif fact.kind == WORK:
                if fact.visible:
                    rt.work_visible.append(fact)
                else:
                    rt.work_unseen += 1
            elif fact.kind == SUBMIT:
                rt.submit = fact
                # 最后写入点到件，交给本展演的领件员；另一展演的样本永远不进这里
                self.clerks[fact.level].receive(fact)

    # -- 监督周期裁决 -------------------------------------------------------
    def tick(self, now: int) -> list[DeskVerdict]:
        self.now = now
        out: list[DeskVerdict] = []
        for level, rt in self.runtime.items():
            self._drain(level)
            if rt.finalized:
                continue
            tc = self.contracts.tickets[level]
            clerk = self.clerks[level].name
            if rt.submit is not None and rt.submit.t <= rt.deadline:
                rt.verdict = COMPLETED
                rt.finalized = True
                detail = (f"#{rt.seq} 在固定期限 {tc.term_us}us 内完成最后写入点"
                          f"（提交于 {rt.submit.t}us）")
            elif now <= rt.deadline:
                # 期限内：区分“按预约等待”与普通推进；未见节点不判故障
                if rt.waits and self._wait_within_allowance(rt, tc):
                    rt.verdict = WAITING_ALLOWED
                    bound = self._wait_bound(tc, rt.waits[-1])
                    base = rt.accepted.t if rt.accepted is not None else rt.arrival
                    detail = (f"#{rt.seq} 在开放点等待展示灯回执，"
                              f"受理后已等 {rt.waits[-1].t - base}us "
                              f"<= 允许上界 {bound}us，暂停不是故障")
                else:
                    rt.verdict = RUNNING
                    detail = (f"#{rt.seq} 推进中；可见业务点 {len(rt.work_visible)} 个，"
                              f"未见 {rt.work_unseen} 个，未见不等于缺失")
            else:
                rt.finalized = True
                detail = self._on_term_expired(level, rt, tc)
            v = DeskVerdict(level, tc.ticket, rt.seq, rt.verdict, now, detail, clerk)
            self.verdicts.append(v)
            out.append(v)
        return out

    def _wait_bound(self, tc: TicketContract, fact: Fact) -> int | None:
        for m in tc.milestones:
            if m.kind == WAIT and m.open_point == fact.open_point:
                return m.max_wait_us
        # 解释器开放点 id 带运行时路径，对不上时回退到该等级统一的封闭上界 W_L
        waits = tc.wait_milestones()
        return waits[0].max_wait_us if waits else None

    def _wait_within_allowance(self, rt: _Runtime, tc: TicketContract) -> bool:
        if len(rt.waits) > tc.allowed_waits:
            return False
        base = rt.accepted.t if rt.accepted is not None else rt.arrival
        for fact in rt.waits:
            bound = self._wait_bound(tc, fact)
            if bound is not None and fact.t - base > bound:
                return False
        return True

    # -- 到期处置：停发 + 有限复位（或仅挂维修） -----------------------------
    def _on_term_expired(self, level: str, rt: _Runtime,
                         tc: TicketContract) -> str:
        self.stop_issue.add(level)               # 到期停发该样单
        site = f"{tc.ticket}_site"
        missing = self._missing_milestones(rt, tc)
        head = (f"#{rt.seq} 固定期限 {tc.term_us}us 到期仍缺最后写入点"
                f"（缺证里程碑: {', '.join(missing)}），已停发 {tc.ticket} 样单；")
        if site in self.locked_sites:
            rt.verdict = STUCK_MAINTENANCE_ONLY
            note = head + (f"部位 {site} 的维修权限已被值班台锁定，仅能挂维修单，"
                           "不得擅动旁边那场展演")
            self.maintenance_tickets.append(
                f"MAINT[{site}] ticket=#{rt.seq} level={level} at={rt.deadline}us "
                f"missing={','.join(missing)}"
            )
            return note
        rt.verdict = STUCK_RESET_REQUESTED
        note = head + f"请求对 {site} 做有限复位（仅限本展演，相邻展演不动）"
        self.reset_log.append(f"RESET[{site}] ticket=#{rt.seq} level={level}")
        return note

    @staticmethod
    def _missing_milestones(rt: _Runtime, tc: TicketContract) -> list[str]:
        seen_kinds = set()
        if rt.accepted is not None:
            seen_kinds.add(ACCEPT)
        if rt.submit is not None:
            seen_kinds.add(SUBMIT)
        return [m.code for m in tc.milestones
                if m.kind in (ACCEPT, SUBMIT) and m.kind not in seen_kinds]

    # -- 复位权限管理 --------------------------------------------------------
    def lock_site(self, level: str) -> str:
        site = f"{self.contracts.tickets[level].ticket}_site"
        self.locked_sites.add(site)
        return site

    def apply_limited_reset(self, level: str) -> str:
        """真正执行有限复位：部位锁定时拒绝；任何情况下都不碰另一展演。"""
        tc = self.contracts.tickets[level]
        site = f"{tc.ticket}_site"
        if site in self.locked_sites:
            self.maintenance_tickets.append(
                f"MAINT[{site}] 复位申请被驳回：维修权限锁定，仅可挂维修"
            )
            return f"驳回：{site} 已锁定，只能挂维修，不能自行复位"
        self.stop_issue.discard(level)
        self.runtime.pop(level, None)
        self._inbox[level] = []
        self.reset_log.append(f"RESET-OK[{site}] 仅复位 {level} 展演")
        return f"已有限复位 {site}，{level} 展演重新派单；相邻展演状态未改动"
