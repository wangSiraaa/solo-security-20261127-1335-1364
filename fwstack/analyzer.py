"""静态分析：调用图展开、栈峰值、中断封闭区间、最坏响应、内存放置。

所有时间单位微秒，栈单位字节。分析给出的是安全上界：
响应上界采用 R_L = W_L + C_L + Σ(高优先级到达数 × 高优先级处理时间)。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .model import HIGH, LOW, LEVELS, ISOLATED, SHARED, Board, Function, Program

_HIGHER = {HIGH: (), LOW: (HIGH,)}

# 交班（运行时模式切换）的两种收尾策略
DRAIN = "drain"        # 排空旧班：先彻底排空旧班全部在途帧，再开门放新班
EARLY = "early"        # 先上抄录班：新班先接新事件，旧班帧区冻结留底、不得触碰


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

    @property
    def ok(self) -> bool:
        return not self.gaps


@dataclass
class HandoverPolicy:
    """一种交班策略的静态承诺。

    retained_bytes：切换被核准瞬间必须原样保留、不得复用的内存（旧班冻结资源）。
    placement：该保留区在板卡空闲块中的具体放置（放不进则 start=None）。
    """
    name: str
    retained_bytes: int
    placement: RegionPlacement | None
    fits: bool
    note: str


@dataclass
class HandoverReport:
    """交班（运行时模式切换）交付件：边界、留存资源、在途事件处理依据。

    边界（boundary）——切换只允许发生在“无活动中断、且旧班前台已回到入口边界”的
    外沿点。低级中断保留调用者帧、又被高级中断暂停形成嵌套时，该状态在边界之外，
    此刻请求切换只能登记，不能生效。
    """
    from_mode: str
    to_mode: str
    # —— 允许切换的边界 ——
    boundary: str
    nested_unwind_us: int               # 任意嵌套（高打断低）从最深点完全退栈的最长时间
    drain_budget_us: int                # 排空旧班：切换登记后旧班彻底排空所需最长时间
    # —— 留存资源 ——
    policies: dict[str, HandoverPolicy]
    # —— 在途事件处理依据（归属规则）——
    ownership_rule: str
    in_flight: dict[str, dict]          # 每个等级在切换点可能在途的事件及其归属
    # —— 接班人模式许可 ——
    licensed_modes: list[str]
    permitted: bool
    reasons: list[str] = field(default_factory=list)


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


def handover_analysis(result: AnalysisResult, from_mode: str, to_mode: str,
                      licensed_modes: list[str] | None = None) -> HandoverReport:
    """依据已算好的实际开放点、嵌套路径与归属规则，给出运行时模式切换的交付件。

    纯静态：不回放具体事件列，只给出“在任意可达嵌套状态下请求切换”的安全边界与
    资源承诺。值班端再拿这份交付件去核对本机当下的帧、剩余时间与接班人许可。
    """
    prog = result.program
    board = result.board
    if from_mode not in prog.modes or to_mode not in prog.modes:
        raise ValueError(f"模式须取自 {sorted(prog.modes)}，收到 {from_mode!r}->{to_mode!r}")
    licensed = sorted(licensed_modes if licensed_modes is not None else prog.modes)
    reasons: list[str] = []

    low_lr = result.level_reports[LOW]
    high_lr = result.level_reports[HIGH]
    from_mr = result.mode_reports[from_mode]

    # ---- 边界 1：嵌套退栈时间 ---------------------------------------------
    # 低级中断保留前台/低级调用帧，又被高级中断暂停。最深嵌套状态 = 低级处理函数
    # 最深帧 + 高级处理函数峰值链；从该点完全退栈要走完高级剩余与低级剩余处理。
    # 用处理函数总执行时间作为“从进入到完全返回”的安全上界，嵌套退栈即两者之和。
    nested_unwind = high_lr.handler_time + low_lr.handler_time

    # ---- 边界 2：排空旧班预算 ---------------------------------------------
    # 排空旧班 = 在途嵌套链先退栈，再让旧班前台从最深调用点返回到入口边界。
    drain_budget = nested_unwind + from_mr.fg_time

    boundary = (
        "仅当 ctx==fg 且无活动 high/low 中断（中断栈均空）、旧班前台已回到入口"
        "边界时切换才生效；高打断低的嵌套状态在边界之外，此刻只能登记请求"
    )

    # ---- 留存资源：两种策略各需冻结的内存 --------------------------------
    # 排空旧班：旧班帧在开门前全部弹出，只需保住新班自身前台峰值。
    drain_need = max(mr.fg_peak for mr in result.mode_reports.values())
    # 先上抄录班：旧班最深前台帧 + 完整嵌套中断链原样冻结，新班另起一段前台帧。
    legacy_frozen = from_mr.fg_peak + low_lr.nested_peak
    early_need = legacy_frozen + result.mode_reports[to_mode].fg_peak

    policies: dict[str, HandoverPolicy] = {}
    if board is None:
        policies[DRAIN] = HandoverPolicy(
            DRAIN, drain_need, None, True,
            "未绑板卡：仅给出留存字节数，不做放置")
        policies[EARLY] = HandoverPolicy(
            EARLY, early_need, None, True,
            "未绑板卡：旧班冻结区 + 新班前台区，仅给出字节数")
    else:
        policies[DRAIN] = _place_legacy(board, DRAIN, drain_need,
                                        "drain_retained")
        policies[EARLY] = _place_legacy(board, EARLY, early_need,
                                        "frozen_legacy_plus_new")
        for pol in policies.values():
            if not pol.fits:
                reasons.append(
                    f"留存资源放不下[{pol.name}]: 需冻结 {pol.retained_bytes}B，"
                    "板卡空闲块无足够连续空间"
                )

    # ---- 在途事件处理依据：归属规则 ---------------------------------------
    ownership = (
        "事件归属按‘被受理（进入处理函数）时的在岗模式’记账，模式切换不改写已受理"
        "事件的归属：切换前已入队/已进入处理函数的 high、low 事件，连同暂停它的调用"
        "帧一起留在旧班记录；切换后新到达的事件才记到新班。两级处理函数不属任何模式，"
        "故归属取自被中断的前台上下文，而非处理函数自身。"
    )
    in_flight = {
        LOW: {
            "may_be_paused_by": [HIGH],
            "frames_kept": "低级调用帧 + 被其暂停的旧班前台帧",
            "owner": from_mode,
            "finish_budget_us": low_lr.handler_time,
        },
        HIGH: {
            "may_be_paused_by": [],
            "frames_kept": "高级处理帧（叠在低级链上时整链一并保留）",
            "owner": from_mode,
            "finish_budget_us": high_lr.handler_time,
        },
    }

    # ---- 接班人模式许可 ---------------------------------------------------
    if to_mode not in licensed:
        reasons.append(
            f"接班人只获 {licensed} 模式许可，不含目标模式 {to_mode!r}；"
            "抄录交付必须停止，不得据此切换"
        )

    return HandoverReport(
        from_mode=from_mode,
        to_mode=to_mode,
        boundary=boundary,
        nested_unwind_us=nested_unwind,
        drain_budget_us=drain_budget,
        policies=policies,
        ownership_rule=ownership,
        in_flight=in_flight,
        licensed_modes=licensed,
        permitted=not reasons,
        reasons=reasons,
    )


def _place_legacy(board: Board, policy: str, need: int, region_name: str) -> HandoverPolicy:
    """在板卡空闲块中为交班留存区找一段连续空间（复用放置搜索的判定口径）。"""
    free = board.free_gaps()
    placement = RegionPlacement(region_name, need, None, None)
    for base, size in sorted(free, key=lambda g: g[1], reverse=True):
        if size >= need:
            placement.start = base
            placement.end = base + need
            break
    note = {
        DRAIN: "旧班排空后开门，仅留存新班前台峰值所需连续栈",
        EARLY: "旧班最深前台帧+嵌套中断链冻结，新班前台另起一段，两者不得重叠",
    }[policy]
    return HandoverPolicy(policy, need, placement, placement.start is not None, note)
