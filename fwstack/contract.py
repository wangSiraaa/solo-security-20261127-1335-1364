"""分析席：从装入模式、关键事件、程序开放点与有限等待上界，
为解释器将要接到的每一张样单生成可执行的进度合同。

合同不参与静态峰值/响应计算，它只把分析席已经证出的事实重新组织成
值班台可逐条核对的进度条款：

- 每张样单（一级中断一个展演）列出受理 -> 业务节点 -> 最后写入点的
  有序里程碑；
- 开放中断点（irq on / region 入口）是允许等待回执的“展示灯”，
  等待上界取该等级最长封闭区间 W_L（分析席的可证明上界）；
- 一个监督周期只给两格进度采集预算：受理点与最后写入点受资，
  中间业务节点不受资，固件式记账时它们只能处于“未见”。
全程仅用标准库。
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field

from .analyzer import AnalysisResult
from .model import HIGH, LEVELS, Program

# 里程碑性质
ACCEPT = "accept"      # 受理：样单进入处理函数
WAIT = "wait"          # 开放点：允许一次等待回执，暂停不算故障
WORK = "work"          # 业务节点：经过即已做的工作，记账式实现要付采样预算
SUBMIT = "submit"      # 最后写入点：提交证物，缺它即样件未到位

# 一个监督周期两格采集预算，分别预支给受理与提交
FUNDED_KINDS = (ACCEPT, SUBMIT)
BUDGET_SLOTS_PER_TICKET = 2
# 预约单允许一次等待展示灯回执
ALLOWED_WAITS = 1

CONTRACT_SCHEMA = "fwstack/contract/v1"


@dataclass
class Milestone:
    code: str                       # M0, M1, ... 合同内有序编号
    label: str                      # 对应函数/开放点的可读说明
    kind: str                       # accept / wait / work / submit
    funded: bool                    # 是否预支了采样预算写点
    open_point: str | None = None   # wait 节点对应的开放点 id
    max_wait_us: int | None = None  # wait 节点的有限等待上界 W_L


@dataclass
class TicketContract:
    ticket: str                          # 样单名：echo(high) / sample(low)
    level: str
    next_seq: int                        # 本周期下一张样单的取件序号
    mode: str
    issued_at: int
    term_us: int                         # 固定期限：板卡对该等级的最晚响应
    budget_slots: int                    # 本周期采集预算格数
    allowed_waits: int                   # 预约允许的等待回执次数
    max_response_us: int                 # 分析席给出的最坏响应上界
    milestones: list[Milestone] = field(default_factory=list)

    def submit_code(self) -> str:
        return self.milestones[-1].code

    def wait_milestones(self) -> list[Milestone]:
        return [m for m in self.milestones if m.kind == WAIT]


@dataclass
class ProgressContract:
    schema: str
    program: str
    board: str
    mode: str
    supervision_period_us: int           # 一个监督周期 = 一个采样周期
    total_budget_slots: int              # 每张样单两格
    tickets: dict[str, TicketContract]   # level -> 该展演的样单合同

    def to_dict(self) -> dict:
        return {
            "schema": self.schema,
            "program": self.program,
            "board": self.board,
            "mode": self.mode,
            "supervision_period_us": self.supervision_period_us,
            "total_budget_slots": self.total_budget_slots,
            "tickets": {lvl: asdict(tc) for lvl, tc in self.tickets.items()},
        }

    def save(self, path: str) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, ensure_ascii=False, indent=2)
            fh.write("\n")


# 展演（样单）命名：高级回声走 echo，低级采样走 sample
TICKET_NAMES = {HIGH: "echo", "low": "sample"}


def _walk_handler(stmts, prog: Program, handler: str, level: str,
                  w_l: int, out: list[Milestone], counter: list[int],
                  path: tuple[int, ...]) -> None:
    """按执行顺序展开处理函数语句，生成 wait/work 里程碑（受理与提交在外层补）。"""
    for idx, st in enumerate(stmts):
        here = path + (idx,)
        kind = st[0]
        if kind == "irq" and st[1] == "on":
            counter[0] += 1
            op_id = f"irq_on:{handler}:{'.'.join(map(str, here))}"
            out.append(Milestone(
                f"M{counter[0]}", f"{handler} 开放中断等待回执", WAIT,
                funded=False, open_point=op_id, max_wait_us=w_l,
            ))
        elif kind == "region":
            region = st[1]
            counter[0] += 1
            op_id = f"region:{region.name}@{handler}:{'.'.join(map(str, here))}"
            out.append(Milestone(
                f"M{counter[0]}", f"区间 {region.name} 入口等待回执", WAIT,
                funded=False, open_point=op_id, max_wait_us=w_l,
            ))
            _walk_handler(region.body, prog, handler, level, w_l,
                          out, counter, here)
        elif kind == "call":
            counter[0] += 1
            # 中间业务节点不受资：记账式实现无预算可写，只能保持未见
            out.append(Milestone(
                f"M{counter[0]}", f"业务节点 {st[1]}", WORK, funded=False,
            ))
            callee = prog.functions[st[1]]
            _walk_handler(callee.body, prog, st[1], level, w_l,
                          out, counter, here)


def build_contracts(result: AnalysisResult, mode: str,
                    issued_at: int = 0) -> ProgressContract:
    """分析席入口：为该模式下两级中断各生成一张样单进度合同。"""
    if mode not in result.program.modes:
        raise ValueError(f"程序没有模式 {mode!r}，可选 {sorted(result.program.modes)}")
    if result.board is None:
        raise ValueError("进度合同必须绑定板卡才能给出固定期限与监督周期")
    prog = prog0 = result.program
    tickets: dict[str, TicketContract] = {}
    for level in LEVELS:
        lr = result.level_reports[level]
        handler = prog.isrs[level].handler
        w_l = lr.max_closed
        milestones = [Milestone("M0", f"{handler} 受理样单", ACCEPT, funded=True)]
        counter = [0]
        _walk_handler(prog.functions[handler].body, prog, handler, level,
                      w_l, milestones, counter, ())
        milestones.append(Milestone(
            f"M{counter[0] + 1}", f"{handler} 返回/最后写入点", SUBMIT, funded=True,
        ))
        tickets[level] = TicketContract(
            ticket=TICKET_NAMES[level],
            level=level,
            next_seq=0,
            mode=mode,
            issued_at=issued_at,
            term_us=result.board.deadlines[level],
            budget_slots=BUDGET_SLOTS_PER_TICKET,
            allowed_waits=ALLOWED_WAITS,
            max_response_us=lr.worst_response,
            milestones=milestones,
        )
    return ProgressContract(
        schema=CONTRACT_SCHEMA,
        program=prog0.name,
        board=result.board.name,
        mode=mode,
        supervision_period_us=result.board.sample_period,
        total_budget_slots=BUDGET_SLOTS_PER_TICKET,
        tickets=tickets,
    )


def load_contracts(path: str) -> ProgressContract:
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if data.get("schema") != CONTRACT_SCHEMA:
        raise ValueError(f"{path}: 不支持的合同格式 {data.get('schema')!r}")
    tickets = {}
    for lvl, raw in data["tickets"].items():
        raw["milestones"] = [Milestone(**m) for m in raw["milestones"]]
        tickets[lvl] = TicketContract(**raw)
    return ProgressContract(
        schema=data["schema"],
        program=data["program"],
        board=data["board"],
        mode=data["mode"],
        supervision_period_us=data["supervision_period_us"],
        total_budget_slots=data["total_budget_slots"],
        tickets=tickets,
    )
