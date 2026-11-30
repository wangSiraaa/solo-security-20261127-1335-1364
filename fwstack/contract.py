"""事件服务合同：从静态分析结果推导可接的到达序列与在途请求的占用。

合同与真实处理路径（解释器）保持一致：

- 每级中断每周期可接正单数 = 固件声明的 arrivals per_period；
- 同级挂起槽位只有 1 个（解释器 queued 槽），槽位被占期间到达的同级新单
  不能许以正单，只能登记候补；
- 最迟启动 W_L（最长封闭区间）与最坏响应 R_L 从中断开放范围推导，
  超过最晚响应的到达序列不在可接范围内；
- 已应答但没完成的请求继续占用：其等级账位与处理预算保留到
  “到达时刻 + 最坏响应”为止，跨周期翻页不回收，同一保证不得重复出让。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .analyzer import AnalysisResult
from .model import HIGH, LOW, LEVELS

# 等级在受理处的业务角色：high=紧急样件（独立期限），low=普通样件
ROLE = {HIGH: "紧急", LOW: "普通"}

# 解释器为每级中断只留一个挂起槽位（见 interpreter._VM.queued）
QUEUE_SLOTS = 1


@dataclass
class LevelContract:
    level: str
    role: str                    # 紧急 / 普通
    arrivals_per_period: int     # 每周期可接正单份额
    queue_slots: int             # 同级挂起槽位数
    service_us: int              # C_L：单笔处理时间
    worst_latency_us: int        # 开放范围推导：到达 -> 启动
    worst_response_us: int       # 开放范围推导：到达 -> 完成
    deadline_us: int | None      # 板卡给定的最晚响应（紧急件的独立期限）

    def occupies_until(self, at: int) -> int:
        """已应答请求的处理预算被保留到该时刻（最坏响应上界）。

        跨周期翻页不回收：预算没还掉之前，新来者不能领走这份保证。
        """
        return at + self.worst_response_us


@dataclass
class ServiceContract:
    period_us: int
    period_load_us: int
    spare_us: int                          # 每周期空闲 = 周期 - 最少占用
    levels: dict[str, LevelContract]
    clauses: list[str] = field(default_factory=list)   # 人读合同条款
    gaps: list[str] = field(default_factory=list)      # 分析阶段违约项（空=在允许界限内）

    def level(self, lvl: str) -> LevelContract:
        return self.levels[lvl]


def build_contract(result: AnalysisResult) -> ServiceContract:
    """从一次静态分析结果生成事件服务合同。"""
    period = result.period if result.period is not None else 0
    levels: dict[str, LevelContract] = {}
    for lvl in LEVELS:
        lr = result.level_reports[lvl]
        levels[lvl] = LevelContract(
            level=lvl,
            role=ROLE[lvl],
            arrivals_per_period=lr.arrivals,
            queue_slots=QUEUE_SLOTS,
            service_us=lr.handler_time,
            worst_latency_us=lr.worst_latency,
            worst_response_us=lr.worst_response,
            deadline_us=lr.deadline,
        )
    spare = period - result.period_load if period else 0

    hi, lo = levels[HIGH], levels[LOW]
    clauses = [
        "【可接序列】每周期每等级可接正单："
        f"紧急(high) ≤ {hi.arrivals_per_period} 笔，普通(low) ≤ {lo.arrivals_per_period} 笔；"
        f"同级挂起槽位仅 {QUEUE_SLOTS} 个，槽位被占期间到达的同级新单不能许以正单，只能登记候补。",
        "【时间关系】从中断开放范围推导："
        f"紧急件到达后最迟 {hi.worst_latency_us}us 启动、{hi.worst_response_us}us 内完成"
        f"（独立期限 {hi.deadline_us}us）；"
        f"普通件最迟 {lo.worst_latency_us}us 启动、{lo.worst_response_us}us 内完成"
        f"（最晚 {lo.deadline_us}us）；会使实测响应超过期限的到达序列不可接。",
        "【在途占用】已应答但没完成的请求继续占用其等级账位与处理预算，直到"
        "“到达时刻 + 最坏响应”为止；该占用不随计数翻页回收，"
        "紧急件的保留资源不得因此发给新来者，同一保证不得重复出让。",
        "【补单】普通补单（超出基本份额）只能获候补；观察口没有未处理的紧急件时，"
        "信用政策可借紧急保留容量的可归还信用，紧急件到达即收回；"
        "静态政策下各等级保证互不挪用，迟来的普通候补只等本等级未来份额。",
    ]
    return ServiceContract(
        period_us=period,
        period_load_us=result.period_load,
        spare_us=spare,
        levels=levels,
        clauses=clauses,
        gaps=list(result.gaps),
    )
