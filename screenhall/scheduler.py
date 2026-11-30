"""逐拍调度器：在真实工序与开放点上计入受保护区的阻塞。

三种占区合同：
  naive 无保护：只按静态优先级抢屏口，持有人不会被提级 -> 可观测无界优先级反转；
  pip   继承  ：持有人仅在确有合格高等级等待者时被临时提级，
                等待者放弃/归还/嵌套返回时按依赖图恢复原序；
  pcp   天花板：拿区即按该区保护等级（天花板）运行，并做系统天花板准入检查。

每拍（tick）= 屏口一个调度节拍。任务的占区时刻 at 是“自身已执行拍数”，
因此阻塞期间不会提前走到下一道工序——抄到一半的数据不会被当成正式页。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .model import (
    PCP,
    PIP,
    DisplayRegion,
    Hall,
    Job,
    LEVEL_TITLE,
    PRIORITY_RANK,
)


@dataclass
class TraceEvent:
    t: int
    kind: str                       # dispatch/block/grant/boost/restore/release/miss/done
    job: str
    detail: str = ""


@dataclass
class WaitRecord:
    """记下哪笔请求真的在等、等哪片显示位、何时放弃。"""
    region: str
    requested_at: int
    granted_at: int | None = None
    released_at: int | None = None
    gave_up_at: int | None = None

    @property
    def wait_ticks(self) -> int | None:
        if self.granted_at is None:
            return None
        return self.granted_at - self.requested_at


@dataclass
class JobRuntime:
    job: Job
    state: str = "idle"             # idle/ready/running/blocked/done/missed
    executed: int = 0               # 已执行拍数（不含阻塞等待）
    started: int | None = None
    finished: int | None = None
    waits: list[WaitRecord] = field(default_factory=list)
    held: list[str] = field(default_factory=list)        # 持有的显示区（支持嵌套）
    boost_rank: int | None = None  # PIP/PCP 临时提级到的等级（None=本征级）

    @property
    def dyn_rank(self) -> int:
        return self.boost_rank if self.boost_rank is not None else self.job.rank

    def pending_request(self) -> WaitRecord | None:
        for wait in self.waits:
            if wait.granted_at is None and wait.gave_up_at is None:
                return wait
        return None


@dataclass
class RegionRuntime:
    spec: DisplayRegion
    holder: JobRuntime | None = None
    system_ceiling: int = 0         # 当前所有被持区域天花板的最大值
    held_since: int | None = None


@dataclass
class ScheduleResult:
    protocol: str
    hall: Hall
    horizon: int
    trace: list[TraceEvent]
    runtimes: dict[str, JobRuntime]
    regions: dict[str, RegionRuntime]
    schedulable: bool
    finished_at: int

    def job(self, name: str) -> JobRuntime:
        return self.runtimes[name]

    @property
    def misses(self) -> list[JobRuntime]:
        return [rt for rt in self.runtimes.values() if rt.state == "missed"]


class Scheduler:
    def __init__(self, hall: Hall, protocol: str):
        self.hall = hall
        self.protocol = protocol
        self.t = 0
        self.trace: list[TraceEvent] = []
        self.runtimes = {
            name: JobRuntime(job=job) for name, job in hall.jobs.items()
        }
        self.regions = {
            r.name: RegionRuntime(spec=r) for r in hall.regions.values()
        }

    # -- 入口 ----------------------------------------------------------------
    def run(self) -> ScheduleResult:
        while self.t < self.hall.horizon:
            self._admit_arrivals()
            self._check_deadlines()
            if self._all_finished():
                break
            self._recompute_priorities()
            current = self._pick_ready()
            if current is None:
                self.t += 1                       # 屏口空转记账
                continue
            self._step(current)
        for rt in self.runtimes.values():
            if rt.state in ("ready", "running", "blocked", "idle"):
                self._miss(rt, "开窗结束仍未渲示")
        return self._result()

    # -- 到达与截止 ----------------------------------------------------------
    def _admit_arrivals(self) -> None:
        for rt in self.runtimes.values():
            if rt.state == "idle" and rt.job.release <= self.t:
                rt.state = "ready"
                self._log("dispatch", rt, f"到达开窗（{LEVEL_TITLE[rt.job.level]}）")

    def _check_deadlines(self) -> None:
        for rt in list(self.runtimes.values()):
            # 恰好在截止拍渲示算按时（response <= deadline），越过截止拍才算违约
            if rt.state not in ("done", "missed") and self.t > rt.job.deadline:
                self._miss(rt, f"截止 {rt.job.deadline} 拍已过仍未渲示")

    def _miss(self, rt: JobRuntime, reason: str) -> None:
        # 放弃正在等待的请求：记下“何时放弃”，并退出区等待队列
        for wait in rt.waits:
            if wait.gave_up_at is None and wait.granted_at is None:
                wait.gave_up_at = self.t
        # 截止时若仍持区（naive 可能发生），原样释放显示位
        while rt.held:
            self._do_release(rt, abandoned=True)
        rt.state = "missed"
        rt.boost_rank = None
        self._log("miss", rt, reason)

    # -- 优先级：PIP 依赖图继承 / PCP 系统天花板 -----------------------------
    def _recompute_priorities(self) -> None:
        if self.protocol == PIP:
            self._recompute_pip()
        elif self.protocol == PCP:
            self._recompute_pcp()
        # naive：boost_rank 永远为 None

    def _recompute_pip(self) -> None:
        for rt in self.runtimes.values():
            rt.boost_rank = None
        # 边：等待者 -> 持有人；迭代到不动点，覆盖传递继承与嵌套持锁
        changed = True
        while changed:
            changed = False
            for region in self.regions.values():
                holder = region.holder
                if holder is None or holder.state == "missed":
                    continue
                for waiter in self._waiters_of(region):
                    source = waiter.boost_rank or waiter.job.rank
                    target = holder.boost_rank or holder.job.rank
                    if source > target:
                        holder.boost_rank = source
                        changed = True

    def _recompute_pcp(self) -> None:
        # 系统天花板 = 被持区域天花板的最大值；持有人拿区即提级，
        # 归还后随系统天花板下降自动恢复本征次序（嵌套返回同理）。
        for rt in self.runtimes.values():
            rt.boost_rank = None
        ceiling = 0
        for region in self.regions.values():
            if region.holder is not None:
                ceiling = max(ceiling, region.spec.ceiling_rank)
        for region in self.regions.values():
            region.system_ceiling = ceiling
            holder = region.holder
            if holder is not None and holder.state != "missed":
                holder.boost_rank = (
                    ceiling if ceiling > holder.job.rank else None
                )

    def _waiters_of(self, region: RegionRuntime) -> list[JobRuntime]:
        names = [
            rt for rt in self.runtimes.values()
            if rt.state == "blocked"
            and (wait := rt.pending_request()) is not None
            and wait.region == region.spec.name
        ]
        # 同区多等待者按动态优先级、再按请求时刻排队
        names.sort(key=lambda rt: (
            -rt.dyn_rank, rt.pending_request().requested_at
        ))
        return names

    # -- 调度选择 ------------------------------------------------------------
    def _pick_ready(self) -> JobRuntime | None:
        ready = [rt for rt in self.runtimes.values() if rt.state == "ready"]
        if not ready:
            return None
        ready.sort(key=lambda rt: (-rt.dyn_rank, rt.job.release, rt.job.name))
        return ready[0]

    def _step(self, rt: JobRuntime) -> None:
        if rt.started is None:
            rt.started = self.t
        rt.state = "running"
        self._log("dispatch", rt, f"占用屏口（动态级 {self._rank_label(rt.dyn_rank)}）")

        # 1) 开放点：先登记当前工序到达的占区请求（含 at=0 的首拍即入区），
        #    再兑现待决请求；被唤醒后也是先拿区、后干活
        self._open_new_requests(rt)
        pending = rt.pending_request()
        if pending is not None:
            self._try_grant(rt, pending)
            if rt.state == "blocked" or rt.state == "missed":
                return

        # 2) 执行一拍真实工序（阻塞期间不推进 executed，工序不会被抄一半）
        rt.executed += 1
        self.t += 1
        self._admit_arrivals()
        self._check_deadlines()
        if rt.state == "missed":
            return

        # 3) 执行后若到达新的占区开放点，登记并立即尝试加锁
        self._open_new_requests(rt)
        pending = rt.pending_request()
        if pending is not None:
            self._try_grant(rt, pending)
            if rt.state == "blocked" or rt.state == "missed":
                return

        # 4) 到达归还点：释放显示位（嵌套按栈序 LIFO）
        self._release_due(rt)
        if rt.state == "missed":
            return

        # 5) 完工判定
        if rt.executed >= rt.job.compute:
            if rt.held:
                self._miss(rt, "完工时仍持有显示位，工序描述不闭合")
                return
            rt.state = "done"
            rt.finished = self.t
            self._log("done", rt, f"渲示完成，交出正式页（完工 {self.t} 拍）")
        else:
            rt.state = "ready"

    def _open_new_requests(self, rt: JobRuntime) -> None:
        for op in rt.job.ops:
            if rt.executed != op.at or op.region in rt.held:
                continue
            already = any(
                w.region == op.region and w.gave_up_at is None
                for w in rt.waits
            )
            if not already:
                rt.waits.append(WaitRecord(op.region, requested_at=self.t))

    def _release_due(self, rt: JobRuntime) -> None:
        # 嵌套按 held 栈序 LIFO：仅当栈顶锁到归还点才释放，释放后再检查新栈顶
        ops_by_region = {op.region: op for op in rt.job.ops}
        while rt.held:
            top = rt.held[-1]
            top_op = ops_by_region[top]
            if rt.executed < top_op.release_at:
                break
            self._do_release(rt)

    def _try_grant(self, rt: JobRuntime, wait: WaitRecord) -> None:
        blocked = False
        region = self.regions[wait.region]
        if region.holder is rt:
            wait.granted_at = self.t
            return
        if region.holder is not None:
            rt.state = "blocked"
            blocked = True
            self._log("block", rt,
                      f"等待 {region.spec.bit_range_label()}，持有人={region.holder.job.name}")
        elif not self._admission_ok(rt):
            rt.state = "blocked"
            blocked = True
            ceiling = max(
                (r.system_ceiling for r in self.regions.values()
                 if r.holder is not None),
                default=region.spec.ceiling_rank,
            )
            self._log("block", rt,
                      f"被系统天花板挡在 {region.spec.bit_range_label()} 外"
                      f"（天花板级 {self._rank_label(ceiling)}）")
        else:
            region.holder = rt
            region.held_since = self.t
            rt.held.append(region.spec.name)
            wait.granted_at = self.t
            self._log("grant", rt, f"锁住 {region.spec.bit_range_label()}")
        # 无论拿到锁还是被挡：等待关系一变化，动态优先级立即重算并生效。
        # 先快照所有持有人的旧等级，重算后逐人对比，提级/降回都要留痕
        # （PIP 的提级正发生在“高等级等待者到达、本作业被挡”这一刻）。
        before = {name: rt.boost_rank for name, rt in self.runtimes.items()}
        self._recompute_priorities()
        for name, rt in self.runtimes.items():
            if rt.boost_rank != before[name] and self.protocol in (PIP, PCP):
                if rt.boost_rank is not None:
                    self._log("boost", rt,
                              f"临时提级至 {self._rank_label(rt.boost_rank)}"
                              f"（合同 {self.protocol}）")
        if blocked:
            return

    def _admission_ok(self, rt: JobRuntime) -> bool:
        if self.protocol != PCP:
            return True
        # 天花板准入：动态优先级必须严格高于当前系统天花板，否则连尝试都不发
        current_ceiling = max(
            (r.system_ceiling for r in self.regions.values() if r.holder is not None),
            default=0,
        )
        return rt.dyn_rank > current_ceiling

    def _do_release(self, rt: JobRuntime, abandoned: bool = False) -> None:
        region_name = rt.held.pop()
        region = self.regions[region_name]
        region.holder = None
        region.held_since = None
        for wait in rt.waits:
            if (wait.region == region_name and wait.released_at is None
                    and wait.granted_at is not None):
                wait.released_at = self.t
                break
        old_boost = rt.boost_rank
        self._log("release", rt,
                  f"{'放弃并释放' if abandoned else '归还'} {region.spec.bit_range_label()}")
        self._recompute_priorities()
        if rt.boost_rank is None and old_boost is not None:
            self._log("restore", rt, f"恢复本征级 {self._rank_label(rt.job.rank)}")
        elif rt.boost_rank != old_boost:
            label = self._rank_label(rt.boost_rank) if rt.boost_rank is not None \
                else self._rank_label(rt.job.rank)
            self._log("restore", rt, f"嵌套返回，动态级降回 {label}")
        # 唤醒该区上仍合格的最高等待者，下一拍开放点先拿区
        waiters = self._waiters_of(region)
        if waiters:
            head = waiters[0]
            head.state = "ready"
            self._log("dispatch", head,
                      f"{region.spec.bit_range_label()} 空闲，重新参与排队")

    # -- 收尾 ----------------------------------------------------------------
    def _all_finished(self) -> bool:
        return all(rt.state in ("done", "missed") for rt in self.runtimes.values())

    def _rank_label(self, rank: int) -> str:
        for level, value in PRIORITY_RANK.items():
            if value == rank:
                return f"{rank}/{LEVEL_TITLE[level]}"
        return str(rank)

    def _log(self, kind: str, rt: JobRuntime, detail: str = "") -> None:
        self.trace.append(TraceEvent(self.t, kind, rt.job.name, detail))

    def _result(self) -> ScheduleResult:
        schedulable = all(rt.state == "done" for rt in self.runtimes.values())
        finished_at = max(
            (rt.finished for rt in self.runtimes.values() if rt.finished is not None),
            default=self.t,
        )
        return ScheduleResult(
            protocol=self.protocol,
            hall=self.hall,
            horizon=self.hall.horizon,
            trace=self.trace,
            runtimes=self.runtimes,
            regions=self.regions,
            schedulable=schedulable,
            finished_at=finished_at,
        )


def schedule(hall: Hall, protocol: str) -> ScheduleResult:
    return Scheduler(hall, protocol).run()
