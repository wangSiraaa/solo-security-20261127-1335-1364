"""运行时交班（模式切换）解释器：在一次连续回放里完成两班交接。

与单周期 replay 的区别：本模块允许在时间线中途提出模式切换，并严格按静态交付件
（fwstack.analyzer.handover_analysis）给出的边界与留存资源执行两种收尾策略：

- drain 排空旧班：切换请求先登记，等旧班在途的高/低级中断嵌套完全退栈、旧班前台
  回到入口边界后才开门；开门前先到的抄录（新班）请求被收存，开门后才受理。
- early 先上抄录班：请求即刻生效，旧班调用帧连同嵌套中断链原样挂起冻结在独立旧
  帧区；新班在另一段栈上先接新事件（可早办），物理上不得触碰冻结区；新班前台到
  边界后恢复旧链收尾，已受理事件归属始终是旧班。

归属规则（与静态交付件一致）：事件按“被受理（进入处理函数）时的在岗模式”记账，
切换不改写已受理事件的归属。两班对同一组事件各持一份可查留件（manifest）。

时间以微秒连续推进，另按 slot_us（默认 1000us，即一“格”）给出落格序号，便于
核对“最迟第 N 格返回/出件”的承诺。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .analyzer import DRAIN, EARLY, HandoverReport
from .interpreter import Frame, Event
from .model import HIGH, LOW, LEVELS, Program
from .parser import parse_board_file, parse_program_file

_PRIORITY = {HIGH: 1, LOW: 0}


class HandoverError(Exception):
    pass


@dataclass
class HandoverRecord:
    """一条事件在两班联合留件中的记账。owner 是受理它时的在岗模式。"""
    seq: int
    level: str
    arrival: int
    started: int | None = None
    finished: int | None = None
    owner: str | None = None
    state: str = "arrived"                  # arrived/held/queued/serving/served

    @property
    def response(self) -> int | None:
        return None if self.finished is None else self.finished - self.arrival


@dataclass
class FrozenRegion:
    """被冻结的旧班帧区：属主、冻结时刻、字节量与帧名，新班不得触碰。"""
    owner: str
    frozen_at: int
    bytes: int
    frames: list[str]


@dataclass
class _ShiftState:
    """一个班的完整执行现场：前台栈 + 两级中断栈 + 当前上下文。"""
    mode: str
    fg: list[Frame] = field(default_factory=list)
    isr: dict[str, list[Frame]] = field(default_factory=lambda: {HIGH: [], LOW: []})
    ctx: str = "fg"

    def depth(self) -> int:
        return sum(f.func.frame for f in self.fg) + sum(
            f.func.frame for stk in self.isr.values() for f in stk
        )

    def isr_active(self) -> bool:
        return bool(self.isr[HIGH] or self.isr[LOW])

    def at_boundary(self) -> bool:
        return self.ctx == "fg" and not self.isr_active() and not self.fg


@dataclass
class HandoverResult:
    ok: bool
    policy: str
    requested_at: int
    opened_at: int | None
    from_mode: str
    to_mode: str
    slot_us: int
    records: list[HandoverRecord]
    frozen: list[FrozenRegion]
    active_peak_bytes: int
    retained_bytes: int
    teardown_us: int | None = None              # 请求点 -> 在途旧班事件全部收尾的实测时间
    teardown_budget_us: int | None = None       # 旧交付件承诺的收尾上限
    violations: list[str] = field(default_factory=list)
    ledger: dict[str, list[int]] = field(default_factory=dict)

    def slot_of(self, t: int | None) -> int | None:
        return None if t is None else t // self.slot_us

    def manifest(self) -> dict:
        """两班各自可查的留件：同一组事件按归属班分列。"""
        return {
            mode: [
                {
                    "seq": rec.seq, "level": rec.level,
                    "arrival": rec.arrival, "started": rec.started,
                    "finished": rec.finished, "response": rec.response,
                    "owner": rec.owner, "state": rec.state,
                }
                for rec in self.records if rec.owner == mode
            ]
            for mode in self.ledger
        }


class _HandoverVM:
    def __init__(self, prog: Program, board, cfg: dict, plan: dict,
                 events: list[Event], report: HandoverReport, slot_us: int):
        self.prog = prog
        self.board = board
        self.cfg = cfg
        self.report = report
        self.slot_us = slot_us

        self.from_mode = plan["from_mode"]
        self.to_mode = plan["to_mode"]
        self.policy = plan["policy"]
        self.request_at = int(plan["request_at"])
        # 可选：旧交付件承诺的“请求点 -> 在途嵌套完全收尾”最长时间（剩余时间核对）
        self.teardown_budget = (int(plan["teardown_budget_us"])
                                if plan.get("teardown_budget_us") is not None else None)
        if self.policy not in (DRAIN, EARLY):
            raise HandoverError(f"未知交班策略 {self.policy!r}")

        self.events = sorted(events, key=lambda e: (e.at, -_PRIORITY[e.level]))
        self.records = {e.seq: HandoverRecord(e.seq, e.level, e.at) for e in events}

        # 两班现场：cur 是当前在岗班；frozen_shift 保存被挂起的旧班（early）。
        self.cur = _ShiftState(self.from_mode)
        self.frozen_shift: _ShiftState | None = None
        self.frozen: list[FrozenRegion] = []
        self.active_mode = self.from_mode

        self.t = 0
        self.queued: dict[str, Event | None] = {HIGH: None, LOW: None}
        self.active_seqs: list[int] = []
        self.request_seen = False
        self.opened = False
        self.opened_at: int | None = None
        self.hold_new: list[Event] = []          # drain 开门前收存的新班请求

        self.active_peak = 0
        self.retained = 0
        self.teardown_us: int | None = None      # 请求点 -> 最后一个在途旧班事件收尾

    # -- 栈记账 --------------------------------------------------------------
    def _charge(self) -> None:
        self.active_peak = max(self.active_peak, self.cur.depth())

    def _top(self) -> Frame:
        stk = self.cur.fg if self.cur.ctx == "fg" else self.cur.isr[self.cur.ctx]
        return stk[-1]

    def _push_frame(self, fn: Function) -> Frame:
        stmts = list(fn.body) + ([("work", fn.work)] if fn.work else [])
        frame = Frame(fn, stmts)
        if self.cur.ctx == "fg":
            self.cur.fg.append(frame)
        else:
            self.cur.isr[self.cur.ctx].append(frame)
        self._charge()
        return frame

    # -- 事件注入 ------------------------------------------------------------
    def _inject(self) -> None:
        self._maybe_register_request()
        for ev in self.events:
            rec = self.records[ev.seq]
            if rec.state != "arrived" or ev.at > self.t:
                continue
            if self.policy == DRAIN and self.request_seen and not self.opened:
                rec.state = "held"               # 开门前先到的新班材料收存
                self.hold_new.append(ev)
                continue
            if self.queued[ev.level] is None:
                self.queued[ev.level] = ev
                rec.state = "queued"

    def _pump(self) -> None:
        while True:
            choice = None
            for lvl in (HIGH, LOW):
                ev = self.queued[lvl]
                if ev is None or lvl not in self._top().mask:
                    continue
                if self.cur.ctx == HIGH or self.cur.ctx == lvl:
                    continue
                choice = lvl
                break
            if choice is None:
                return
            self._enter_isr(choice)
            self._run()
            self._leave_isr(choice)

    def _enter_isr(self, level: str) -> None:
        ev = self.queued[level]
        self.queued[level] = None
        rec = self.records[ev.seq]
        rec.started = self.t
        rec.owner = self.active_mode             # 归属 = 受理时在岗模式
        rec.state = "serving"
        self.cur.ctx = level
        self.active_seqs.append(ev.seq)
        fn = self.prog.functions[self.prog.isrs[level].handler]
        self._push_frame(fn)

    def _leave_isr(self, level: str) -> None:
        seq = self.active_seqs.pop()
        rec = self.records[seq]
        rec.finished = self.t
        rec.state = "served"
        self.cur.isr[level].clear()
        self.cur.ctx = LOW if self.cur.isr[LOW] else "fg"
        self._charge()

    def _eligible(self, fn: Function) -> bool:
        if fn.is_handler or not fn.modes:
            return True
        return self.active_mode in fn.modes

    # -- 语句执行（在当前班上） ----------------------------------------------
    def _run(self) -> None:
        stk = self.cur.fg if self.cur.ctx == "fg" else self.cur.isr[self.cur.ctx]
        while stk:
            self._inject()
            frame = stk[-1]
            if frame.pc >= len(frame.stmts):
                stk.pop()
                self._charge()
                if not stk:
                    return
                continue
            st = frame.stmts[frame.pc]
            frame.pc += 1
            self._step(st, frame, stk)

    def _step(self, st, frame: Frame, stk: list[Frame]) -> None:
        kind = st[0]
        if kind == "work":
            self.t += st[1]
            self._inject()
        elif kind == "call":
            callee = self.prog.functions[st[1]]
            if not self._eligible(callee):
                return
            child = self._push_frame(callee)
            child.mask = frame.mask
            self._pump()
        elif kind == "irq":
            action, levels = st[1], st[2]
            cur = set(frame.mask)
            for lvl in levels:
                (cur.add if action == "on" else cur.discard)(lvl)
            frame.mask = frozenset(cur)
            if action == "on":
                self._pump()
        elif kind == "region":
            region = st[1]
            frame.mask = frozenset(region.mask)
            self._pump()
            self._run_region(region.body, frame)

    def _run_region(self, body: list, owner: Frame) -> None:
        for st in body:
            kind = st[0]
            if kind == "call":
                callee = self.prog.functions[st[1]]
                if not self._eligible(callee):
                    continue
                child = self._push_frame(callee)
                child.mask = owner.mask
                self._pump()
                self._run()
            elif kind == "irq":
                action, levels = st[1], st[2]
                cur = set(owner.mask)
                for lvl in levels:
                    (cur.add if action == "on" else cur.discard)(lvl)
                owner.mask = frozenset(cur)
                if action == "on":
                    self._pump()
            elif kind == "region":
                old = owner.mask
                owner.mask = frozenset(st[1].mask)
                self._pump()
                self._run_region(st[1].body, owner)
                owner.mask = old

    # -- 交班边界 ------------------------------------------------------------
    def _maybe_register_request(self) -> None:
        if self.request_seen or self.t < self.request_at:
            return
        self.request_seen = True
        if self.policy == EARLY:
            self._freeze_and_open()
        # drain：仅登记，开门等旧班嵌套退栈且前台回到入口边界

    def _freeze_and_open(self) -> None:
        # 旧班现场（含在途高/低级嵌套链与被暂停的前台帧）整链挂起冻结
        size = self.cur.depth()
        if size:
            names = [f.func.name for f in self.cur.fg] + [
                f.func.name for lvl in (LOW, HIGH) for f in self.cur.isr[lvl]
            ]
            self.frozen.append(FrozenRegion(self.cur.mode, self.t, size, names))
        self.frozen_shift = self.cur
        # 新班在另一段空栈上上岗；冻结区留存，活动栈与冻结区不重叠
        self.cur = _ShiftState(self.to_mode)
        self.active_mode = self.to_mode
        self.opened = True
        self.opened_at = self.t
        self._retained_snapshot()
        entry = self.prog.functions[self.cfg["modes"][self.to_mode]]
        self._push_frame(entry)
        self._run()
        self._retained_snapshot()
        # 新班到边界后，恢复旧链收尾，归属仍是旧班
        self._resume_frozen()

    def _resume_frozen(self) -> None:
        if self.frozen_shift is None:
            return
        old = self.frozen_shift
        self.frozen_shift = None
        self.cur = old
        self.active_mode = old.mode
        # 恢复后先把在途中断链走完，再让旧前台退到入口边界
        if old.isr_active() or old.fg:
            self._run()
        self._retained_snapshot()

    def _open_drain(self) -> None:
        self.opened = True
        self.opened_at = self.t
        self.active_mode = self.to_mode
        self.cur = _ShiftState(self.to_mode)
        for ev in self.hold_new:                  # 收存的新班请求放回挂起槽
            if self.queued[ev.level] is None:
                self.queued[ev.level] = ev
                self.records[ev.seq].state = "queued"
        self.hold_new = []
        entry = self.prog.functions[self.cfg["modes"][self.to_mode]]
        frame = self._push_frame(entry)
        self._inject()
        self._pump()                            # 先在入口开放点受理收存的新班请求
        self._run()
        self._retained_snapshot()

    def _retained_snapshot(self) -> None:
        frozen_bytes = sum(fr.bytes for fr in self.frozen)
        self.retained = max(self.retained, frozen_bytes + self.cur.depth())

    # -- 主驱动 --------------------------------------------------------------
    def run(self) -> HandoverResult:
        self._push_frame(self.prog.functions[self.cfg["modes"][self.from_mode]])
        self._run_foreground()
        self._drain_tail()
        # early：若新班已先收尾、旧链仍待恢复
        if self.frozen_shift is not None:
            self._resume_frozen()
            self._drain_tail()
        return self._build_result()

    def _run_foreground(self) -> None:
        stk = self.cur.fg
        while stk:
            self._inject()
            frame = stk[-1]
            if frame.pc >= len(frame.stmts):
                stk.pop()
                self._charge()
                if not stk and self.policy == DRAIN and self.request_seen and not self.opened:
                    self._pump()
                    if not self.cur.isr_active():
                        self._open_drain()
                        return
                continue
            st = frame.stmts[frame.pc]
            frame.pc += 1
            self._step(st, frame, stk)

    def _drain_tail(self) -> None:
        while True:
            self._inject()
            if (self.policy == DRAIN and not self.opened and self.request_seen
                    and self.cur.at_boundary()):
                self._open_drain()
            pending = [ev for ev in self.queued.values() if ev is not None]
            if not pending:
                break
            level = HIGH if self.queued[HIGH] is not None else LOW
            self.cur.ctx = level
            self._enter_isr(level)
            self._run()
            self._leave_isr(level)
        if (self.policy == DRAIN and not self.opened and self.request_seen
                and self.cur.at_boundary()):
            self._open_drain()

    def _build_result(self) -> HandoverResult:
        ledger = {self.from_mode: [], self.to_mode: []}
        for rec in self.records.values():
            if rec.owner is not None:
                ledger.setdefault(rec.owner, []).append(rec.seq)
        # 在途事件：请求点之前已到达、且归属旧班的事件；取其最晚收尾相对请求点的时长
        in_flight = [r for r in self.records.values()
                     if r.arrival <= self.request_at and r.owner == self.from_mode
                     and r.finished is not None]
        if in_flight:
            self.teardown_us = max(r.finished for r in in_flight) - self.request_at
        violations = list(self._violations())
        return HandoverResult(
            ok=not violations,
            policy=self.policy,
            requested_at=self.request_at,
            opened_at=self.opened_at,
            from_mode=self.from_mode,
            to_mode=self.to_mode,
            slot_us=self.slot_us,
            records=sorted(self.records.values(), key=lambda r: r.seq),
            frozen=self.frozen,
            active_peak_bytes=self.active_peak,
            retained_bytes=max(self.retained, self.active_peak),
            teardown_us=self.teardown_us,
            teardown_budget_us=self.teardown_budget,
            violations=violations,
            ledger=ledger,
        )

    def _violations(self) -> list[str]:
        if self.policy == DRAIN and self.frozen:
            yield "排空旧班策略却留下冻结帧区：旧班未排空即开门"
        for rec in self.records.values():
            if rec.state == "serving":
                yield f"事件 #{rec.seq} 交班结束时仍在处理中，嵌套未收尾"
            if rec.state == "held":
                yield f"事件 #{rec.seq} 仍处于收存未受理状态，新班未开门取件"
        if (self.teardown_budget is not None and self.teardown_us is not None
                and self.teardown_us > self.teardown_budget):
            yield (f"在途嵌套收尾实测 {self.teardown_us}us 超过旧交付件承诺 "
                   f"{self.teardown_budget}us：开放点已后移，旧交接不得办，需重新分析交付")
        pol = self.report.policies.get(self.policy)
        if pol is not None and self.retained > pol.retained_bytes:
            yield (f"实测留存 {self.retained}B 超过交付件[{self.policy}]承诺 "
                   f"{pol.retained_bytes}B：嵌套收尾超出切换交付件的承诺")
        if self.to_mode not in self.report.licensed_modes:
            yield (f"接班人模式许可 {self.report.licensed_modes} 不含 {self.to_mode!r}，"
                   "抄录交付应停止")


def run_handover(cfg: dict, event_list: list[dict], plan: dict,
                 report: HandoverReport, base_dir: str = ".",
                 slot_us: int = 1000, prog=None, board=None) -> HandoverResult:
    """按交班计划在一次连续回放里完成两班交接。

    plan: {from_mode, to_mode, policy(drain/early), request_at}
    report: handover_analysis 给出的静态交付件（边界/留存/归属/许可）。
    prog/board 可直接传入已解析对象（教学/测试用）；缺省按配置源路径与指纹重载。
    """
    if prog is None or board is None:
        import os
        prog_path, board_path = cfg["program"]["path"], cfg["board"]["path"]
        if not os.path.isabs(prog_path):
            prog_path = os.path.join(base_dir, prog_path)
            board_path = os.path.join(base_dir, board_path)
        prog = parse_program_file(prog_path)
        board = parse_board_file(board_path, cfg["board"]["name"])

    for key in ("from_mode", "to_mode", "policy", "request_at"):
        if key not in plan:
            raise HandoverError(f"交班计划缺少字段 {key!r}")
    if plan["from_mode"] not in cfg["modes"] or plan["to_mode"] not in cfg["modes"]:
        raise HandoverError(f"交班模式须取自配置 {sorted(cfg['modes'])}")
    if plan["policy"] not in (DRAIN, EARLY):
        raise HandoverError(f"未知交班策略 {plan['policy']!r}")
    if plan["to_mode"] not in report.licensed_modes:
        raise HandoverError(
            f"接班人只获 {report.licensed_modes} 模式许可，不含 {plan['to_mode']!r}；"
            "拒绝开班（抄录交付停止）"
        )

    events = [Event(at=int(e["at"]), level=e["level"], seq=i)
              for i, e in enumerate(event_list)]
    for ev in events:
        if ev.level not in LEVELS:
            raise HandoverError(f"事件等级 {ev.level!r} 非法")
    return _HandoverVM(prog, board, cfg, plan, events, report, slot_us).run()
