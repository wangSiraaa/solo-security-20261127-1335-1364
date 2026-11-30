"""静态分析：调用图展开、栈峰值、中断封闭区间、最坏响应、内存放置。

所有时间单位微秒，栈单位字节。分析给出的是安全上界：
响应上界采用 R_L = W_L + C_L + Σ(高优先级到达数 × 高优先级处理时间)。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .model import HIGH, LOW, LEVELS, ISOLATED, SHARED, Board, Function, Program

_HIGHER = {HIGH: (), LOW: (HIGH,)}



@dataclass
class OpenPoint:
    op_id: str
    function: str
    path: str
    mask: tuple[str, ...]


@dataclass
class Segment:
    t0: int
    t1: int
    mask: frozenset[str]
    depth: int


@dataclass
class ModeReport:
    name: str
    entry: str
    fg_peak: int
    fg_time: int
    max_closed: dict[str, int]
    open_points: list[OpenPoint]


@dataclass
class LevelReport:
    level: str
    handler: str
    arrivals: int
    handler_peak: int          # 处理函数调用树自身峰值
    handler_time: int          # C_L：处理函数总执行时间
    nested_peak: int           # 含高一级嵌套后的中断侧峰值（相对中断栈基址）
    max_closed: int            # W_L：本等级被持续屏蔽的最长时间（跨所有上下文）
    worst_latency: int         # 到达 -> 处理函数首条语句
    worst_response: int        # 到达 -> 处理完成
    deadline: int | None
    meets_deadline: bool | None


@dataclass
class RegionPlacement:
    name: str
    size: int
    start: int | None
    end: int | None


@dataclass
class StackPlan:
    model: str
    peak: int                              # 该接法需要的总栈量
    regions: list[RegionPlacement]
    fits: bool
    free_total: int
    gaps: list[str] = field(default_factory=list)


@dataclass
class SleepReport:
    """休眠/唤醒时限核算。

    计数钟（执行计数器）休眠时停摆，唤醒计时器一直走。急样若在休眠中触发，
    “醒来到第一条处理指令”只是表面响应，真正等待还包含触发点到醒来那段
    计数钟没有走过的休眠时间。R_full 才是合同上从触发到出结果的全等待。
    """
    tick_us: int
    wake_us: int
    max_sleep_us: int
    urgent_level: str
    urgent_deadline_us: int
    wake_source: str
    latch_timestamp: bool
    service_us: int              # 醒来后前台开放 + 切入中断 + 处理完急样所需
    poll_phase_us: int           # poll 策略最坏相位（触发恰在醒来检查后一格）
    sleep_wait_us: int           # 在休眠中已经等待的最长时间
    wake_cost_us: int            # 醒机代价（一格）
    surface_response_us: int     # 误以为的“响应”：醒来到第一条处理指令
    full_response_us: int        # 真实响应：触发点到出结果（含休眠等待）
    safe_sleep_us: int | None    # 单次安全休眠时限；None=无论怎样都超时
    meets_deadline: bool
    gaps: list[str] = field(default_factory=list)


@dataclass
class AnalysisResult:
    program: Program
    board: Board | None
    mode_reports: dict[str, ModeReport]
    level_reports: dict[str, LevelReport]
    plans: dict[str, StackPlan]
    open_points: list[OpenPoint]
    period_load: int
    period: int | None
    meets_period: bool | None
    gaps: list[str]
    sleep: SleepReport | None = None

    @property
    def ok(self) -> bool:
        return not self.gaps


class _Walker:
    """按语句顺序展开一个入口的完整时间线。"""

    def __init__(self, prog: Program, mode_name: str | None):
        self.prog = prog
        self.mode_name = mode_name
        self.segments: list[Segment] = []
        self.open_points: list[OpenPoint] = []
        self.peak = 0
        self.time = 0
        self.depth = 0
        self._op_seen: set[str] = set()

    def _eligible(self, fn: Function) -> bool:
        if fn.is_handler:
            return True
        if not fn.modes:
            return True
        return self.mode_name in fn.modes

    def run_entry(self, entry: str) -> None:
        self._walk(self.prog.functions[entry], (), frozenset())

    def _walk(self, fn: Function, path: tuple[int, ...], mask: frozenset[str]) -> None:
        if not self._eligible(fn):
            return
        self.depth += fn.frame
        self.peak = max(self.peak, self.depth)
        for idx, st in enumerate(fn.body):
            here = path + (idx,)
            kind = st[0]
            if kind == "call":
                callee = self.prog.functions[st[1]]
                self._walk(callee, here, mask)
            elif kind == "irq":
                action, levels = st[1], st[2]
                new_mask = set(mask)
                for lvl in levels:
                    if action == "on":
                        new_mask.add(lvl)
                    else:
                        new_mask.discard(lvl)
                if action == "on":
                    op_id = f"irq_on:{fn.name}:{'.'.join(map(str, here))}"
                    if op_id not in self._op_seen:
                        self._op_seen.add(op_id)
                        self.open_points.append(
                            OpenPoint(op_id, fn.name, ".".join(map(str, here)),
                                      tuple(l for l in LEVELS if l in new_mask))
                        )
                mask = frozenset(new_mask)
            elif kind == "region":
                region = st[1]
                rmask = frozenset(region.mask)
                op_id = f"region:{region.name}@{fn.name}:{'.'.join(map(str, here))}"
                if op_id not in self._op_seen:
                    self._op_seen.add(op_id)
                    self.open_points.append(
                        OpenPoint(op_id, fn.name, ".".join(map(str, here)), region.mask)
                    )
                self._walk_block(region.body, here, rmask)
        if fn.work:
            self.segments.append(Segment(self.time, self.time + fn.work, mask, self.depth))
            self.time += fn.work
        self.depth -= fn.frame

    def _walk_block(self, stmts: list, path: tuple[int, ...], mask: frozenset[str]) -> None:
        # 区间复用父函数帧：手工展开语句，不重复计帧
        for idx, st in enumerate(stmts):
            here = path + (idx,)
            kind = st[0]
            if kind == "call":
                self._walk(self.prog.functions[st[1]], here, mask)
            elif kind == "irq":
                action, levels = st[1], st[2]
                new_mask = set(mask)
                for lvl in levels:
                    if action == "on":
                        new_mask.add(lvl)
                    else:
                        new_mask.discard(lvl)
                mask = frozenset(new_mask)
            elif kind == "region":
                self._walk_block(st[1].body, here, frozenset(st[1].mask))


def _max_closed_window(segments: list[Segment], level: str) -> int:
    """该等级被持续屏蔽的最长连续时间（屏蔽期间更高优先级的执行由响应公式另行计入）。"""
    longest = cur = 0
    for seg in segments:
        if level in seg.mask:
            cur = 0
        else:
            cur += seg.t1 - seg.t0
            longest = max(longest, cur)
    return longest


def _handler_walk(prog: Program, handler_name: str) -> _Walker:
    walker = _Walker(prog, None)
    walker.run_entry(handler_name)
    return walker


def analyze(prog: Program, board: Board | None = None) -> AnalysisResult:
    gaps: list[str] = []

    # ---- 1. 每个互斥模式的前台时间线 -------------------------------------
    mode_reports: dict[str, ModeReport] = {}
    all_open: dict[str, OpenPoint] = {}
    for mname, mode in prog.modes.items():
        w = _Walker(prog, mname)
        w.run_entry(mode.entry)
        closed = {lvl: _max_closed_window(w.segments, lvl) for lvl in LEVELS}
        mode_reports[mname] = ModeReport(
            mname, mode.entry, w.peak, w.time, closed, list(w.open_points)
        )
        for op in w.open_points:
            all_open.setdefault(op.op_id, op)

    # ---- 2. 两级中断处理函数时间线与嵌套峰值 -----------------------------
    handler_walks: dict[str, _Walker] = {}
    level_reports: dict[str, LevelReport] = {}
    for lvl in LEVELS:
        isr = prog.isrs[lvl]
        hw = _handler_walk(prog, isr.handler)
        handler_walks[lvl] = hw

    # 低级处理函数被高级嵌套：在低级时间线上高级开放的最深点叠加高级峰值
    low_w = handler_walks[LOW]
    high_peak = handler_walks[HIGH].peak
    nested_low_peak = low_w.peak
    for seg in low_w.segments:
        if HIGH in seg.mask:
            nested_low_peak = max(nested_low_peak, seg.depth + high_peak)

    for lvl in LEVELS:
        isr = prog.isrs[lvl]
        hw = handler_walks[lvl]
        # W_L：前台各模式封闭区间 + 低级处理函数内部对高级的封闭区间
        closed_foreground = max(
            (mr.max_closed[lvl] for mr in mode_reports.values()), default=0
        )
        closed_in_lower = 0
        if lvl == HIGH:
            closed_in_lower = _max_closed_window(low_w.segments, HIGH)
        w_l = max(closed_foreground, closed_in_lower)

        interference = sum(
            prog.isrs[h].arrivals_per_period * handler_walks[h].time
            for h in _HIGHER[lvl]
        )
        latency = w_l + interference
        response = latency + hw.time
        deadline = board.deadlines[lvl] if board else None
        meets = None if deadline is None else response <= deadline
        if meets is False:
            gaps.append(
                f"响应违约: {lvl} 最坏响应 {response}us > 板卡最晚响应 {deadline}us"
                f"（封闭区间 {w_l}us，高优先级干扰 {interference}us，处理 {hw.time}us）"
            )
        level_reports[lvl] = LevelReport(
            lvl, isr.handler, isr.arrivals_per_period,
            hw.peak, hw.time,
            nested_low_peak if lvl == LOW else hw.peak,
            w_l, latency, response, deadline, meets,
        )

    # ---- 3. 两种栈接法的峰值 ---------------------------------------------
    shared_peaks: dict[str, int] = {}
    for mname, mr in mode_reports.items():
        w = _Walker(prog, mname)
        w.run_entry(mr.entry)
        peak = mr.fg_peak
        for seg in w.segments:
            for lvl in seg.mask:
                peak = max(peak, seg.depth + handler_walks[lvl].peak)
            if LOW in seg.mask and HIGH in seg.mask:
                peak = max(peak, seg.depth + nested_low_peak)
        shared_peaks[mname] = peak

    shared_peak = max(shared_peaks.values())
    fg_peak = max(mr.fg_peak for mr in mode_reports.values())
    irq_peak = max(nested_low_peak, handler_walks[HIGH].peak)

    # ---- 4. 采样周期占用 --------------------------------------------------
    period_load = max(mr.fg_time for mr in mode_reports.values()) + sum(
        prog.isrs[lvl].arrivals_per_period * handler_walks[lvl].time for lvl in LEVELS
    )
    meets_period = None
    if board is not None:
        meets_period = period_load <= board.sample_period
        if not meets_period:
            gaps.append(
                f"周期超载: 每周期最少占用 {period_load}us > 采样周期 {board.sample_period}us"
            )

    # ---- 5. 板卡内存放置 --------------------------------------------------
    plans: dict[str, StackPlan] = {}
    if board is not None:
        plans[SHARED] = _place_stack(
            board, SHARED,
            [RegionPlacement("main_stack", shared_peak, None, None)],
        )
        plans[ISOLATED] = _place_stack(
            board, ISOLATED,
            [
                RegionPlacement("foreground_stack", fg_peak, None, None),
                RegionPlacement("interrupt_stack", irq_peak, None, None),
            ],
        )
        for plan in plans.values():
            gaps.extend(plan.gaps)

    # ---- 6. 休眠/唤醒时限核算 --------------------------------------------
    sleep: SleepReport | None = None
    if board is not None and board.has_sleep_model:
        sleep = _analyze_sleep(prog, board, level_reports)
        gaps.extend(sleep.gaps)

    return AnalysisResult(
        program=prog,
        board=board,
        mode_reports=mode_reports,
        level_reports=level_reports,
        plans=plans,
        open_points=sorted(all_open.values(), key=lambda op: op.op_id),
        period_load=period_load,
        period=board.sample_period if board else None,
        meets_period=meets_period,
        gaps=gaps,
        sleep=sleep,
    )


def _analyze_sleep(prog: Program, board: Board,
                   level_reports: dict[str, LevelReport]) -> SleepReport:
    """核算休眠/唤醒下的急样时限。

    计数钟（执行计数器）在休眠时停摆，唤醒计时器始终在走。急样若在休眠中触发，
    真正等待 = 休眠中已经流逝的时间（只有唤醒计时器量得到）+ 醒机代价 + 醒来后
    前台放开中断与两级中断把急样处理完。只把“醒来→第一条处理指令”当全部响应，
    会漏掉休眠内的等待与处理本身，导致错签。

    两种唤醒来源（合同都按最不利等待算）：
      event：合规外设触发即唤醒，休眠等待近零，full = wake + service；
             但必须带可核的触发来源与时标（latch_timestamp），否则表面再快也
             不能替本班签发。
      poll ：定时醒来检查锁存触发，按最不利相位（触发恰在本次检查之后）计，
             需睡满一段再醒，full = sleep + wake + service；且要留一格相位余量，
             安全单次休眠 = deadline - 一格 - wake - service，往往要多次空醒。
    """
    tick = board.tick_us
    wake = board.wake_us
    max_sleep = board.max_sleep_us
    lvl = board.urgent_level
    deadline = board.urgent_deadline_us
    assert tick is not None and wake is not None and max_sleep is not None
    assert lvl is not None and deadline is not None

    lr = level_reports[lvl]
    service = lr.worst_response          # 计数钟恢复后：到达→处理完成（含封闭+处理+干扰）
    latency = lr.worst_latency           # 计数钟恢复后：到达→处理函数首条指令
    gaps: list[str] = []

    # 表面耗时：从“醒来（计数钟恢复）”量到第一条处理指令。这是最容易被
    # 误当“全部响应”的数——它既不含休眠里已经等掉的时间，也不含真正处理。
    surface = latency

    if board.wake_source == "event":
        # 触发即唤醒：休眠里等掉的就是醒机那一格（唤醒计时器走、计数钟未恢复）。
        sleep_wait = wake
        full = sleep_wait + service
        safe_sleep: int | None = max_sleep if full <= deadline else None
        if full > deadline:
            gaps.append(
                f"急样超时: event 全等待 {full}us（醒机 {wake}us + 处理 {service}us）"
                f" > 合同 {deadline}us，即使立即唤醒也不够"
            )
        if not board.latch_timestamp:
            gaps.append(
                "急样不可签发: event 唤醒缺少可核时标（latch_timestamp off），"
                f"触发器与时标无法在睡醒交接中核对；即便表面自醒来计仅 {surface}us，"
                "也不可替本课签发合格回条"
            )
    else:  # poll —— 定时醒来，须留一格相位余量
        margin = tick
        full = max_sleep + wake + service       # 硬件整段休眠下的最不利全等待
        sleep_wait = max_sleep + wake
        raw = deadline - margin - wake - service
        safe_sleep = None if raw < 0 else min(raw, max_sleep)
        if raw < 0:
            gaps.append(
                f"急样不可兑现: poll 醒来后（醒机 {wake}us + 处理 {service}us）已超出"
                f"合同减去一格相位余量的预算 {deadline - margin}us，缩短休眠也无济于事"
            )
        elif max_sleep > safe_sleep:
            capped = safe_sleep + wake + service
            gaps.append(
                f"急样超时: poll 若睡满硬件上限 {max_sleep}us，最不利全等待 {full}us"
                f"（休眠 {max_sleep}us + 醒机 {wake}us + 处理 {service}us）顶破合同 "
                f"{deadline}us 或吃光相位余量；安全单次休眠仅 {safe_sleep}us"
                f"（须每 {safe_sleep}us 空醒一次查锁存），此时全等待 {capped}us、"
                f"余量 {deadline - capped}us"
            )

    if board.wake_source == "event":
        meets = full <= deadline and board.latch_timestamp
    else:
        meets = safe_sleep is not None and max_sleep <= safe_sleep

    return SleepReport(
        tick_us=tick,
        wake_us=wake,
        max_sleep_us=max_sleep,
        urgent_level=lvl,
        urgent_deadline_us=deadline,
        wake_source=board.wake_source or "poll",
        latch_timestamp=board.latch_timestamp,
        service_us=service,
        poll_phase_us=(max_sleep if board.wake_source == "poll" else 0),
        sleep_wait_us=sleep_wait,
        wake_cost_us=wake,
        surface_response_us=surface,
        full_response_us=full,
        safe_sleep_us=safe_sleep,
        meets_deadline=meets,
        gaps=gaps,
    )


def _place_stack(board: Board, model: str, regions: list[RegionPlacement]) -> StackPlan:
    """在保留区之外的空闲块中放置各栈区。

    区域数很少（<=2），直接穷举每个区域落在哪块空闲块的可行组合，
    避免贪心因分配顺序制造本可避免的碎片。
    """
    free = sorted(board.free_gaps(), key=lambda g: g[1], reverse=True)
    free_total = sum(size for _, size in free)
    gaps: list[str] = []
    total_need = sum(r.size for r in regions)

    placement = _search_placement([r.size for r in regions], free)
    if placement is None:
        largest = max((s for _, s in free), default=0)
        if total_need > free_total:
            reason = (f"总需求 {total_need}B 超过空闲总量 {free_total}B，"
                      "无论如何重排都放不进")
        else:
            reason = (f"空闲总量 {free_total}B 虽够 {total_need}B，但保留区把内存切成碎片，"
                      f"最大连续空闲块仅 {largest}B，需重排保留区或改用另一种栈接法")
        for region in sorted(regions, key=lambda r: r.size, reverse=True):
            gaps.append(
                f"内存不足[{model}]: 栈区 {region.name} 需 {region.size}B 无处放置（{reason}）"
            )
    else:
        for region, (gap_idx, start) in zip(regions, placement):
            region.start = start
            region.end = start + region.size

    return StackPlan(model, total_need, regions, not gaps, free_total, gaps)


def _search_placement(sizes: list[int], free: list[tuple[int, int]]):
    """返回每个 size 的 (空闲块序号, 起始地址)，不可行返回 None。"""
    n = len(sizes)

    def recurse(i, block_used: list[int], chosen: list):
        if i == n:
            return chosen
        order = sorted(range(len(free)), key=lambda k: free[k][1] - block_used[k],
                       reverse=True)
        for gap_idx in order:
            base, block_size = free[gap_idx]
            start = base + block_used[gap_idx]
            if block_size - block_used[gap_idx] >= sizes[i]:
                block_used[gap_idx] += sizes[i]
                chosen.append((gap_idx, start))
                found = recurse(i + 1, block_used, chosen)
                if found is not None:
                    return found
                chosen.pop()
                block_used[gap_idx] -= sizes[i]
        return None

    # 先放大区域，显著收缩搜索空间
    order = sorted(range(n), key=lambda i: sizes[i], reverse=True)
    ordered_sizes = [sizes[i] for i in order]
    found = recurse(0, [0] * len(free), [])
    if found is None:
        return None
    result = [None] * n
    for idx, answer in zip(order, found):
        result[idx] = answer
    return result
