"""分析台：静态核定受保护显示区的阻塞、抢占与占区合同。

只在真实工序与开放点上计阻塞：
  B_i = 低等级任务持有的、且天花板不低于 i 的显示区中，最长的一次临界区长度。
响应时间分析（固定优先级，单处理器，临界区长度按真实 hold 拍数）：
  R_i^(0) = C_i + B_i
  R_i^(k+1) = C_i + B_i + Σ_{j 优先级高于 i} ceil(R_i^k / T_j)·C_j
本教具任务均为单到达（T 取开窗 horizon），高等级干扰按其在窗口内的真实执行量计入。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .model import (
    NAIVE,
    PCP,
    PIP,
    PROTOCOLS,
    Hall,
    Job,
    LEVEL_TITLE,
    PRIORITY_RANK,
)
from .scheduler import ScheduleResult, schedule


@dataclass
class BlockingTerm:
    job: str
    region: str
    holder_level: str
    critical_hold: int
    bit_label: str


@dataclass
class JobAnalysis:
    job: Job
    compute: int
    blocking: int                       # B_i：一次入区阻塞上界
    blocking_terms: list[BlockingTerm]
    interference: int                   # 更高等级任务的抢占干扰
    response: int                       # R_i：最坏响应上界
    deadline: int
    meets: bool
    critical_section_end: int | None    # 相对 0 点，持区工序最晚释放时刻（含到达）
    critical_overruns_urgent: bool      # 低作业占区工序延到急报截止之后


@dataclass
class ContractReport:
    protocol: str
    allowed: bool
    reasons: list[str]
    region_contracts: list[str]         # 每片显示位的锁/释放合同
    system_ceiling: int


@dataclass
class HallAnalysis:
    hall: Hall
    job_reports: dict[str, JobAnalysis]
    contracts: dict[str, ContractReport]
    gaps: list[str] = field(default_factory=list)
    simulations: dict[str, ScheduleResult] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.gaps


def _blocking_for(target: Job, hall: Hall) -> list[BlockingTerm]:
    """B_i 的候选项：低等级任务持有、且该区天花板 >= i 的最长临界区。"""
    terms: list[BlockingTerm] = []
    for job in hall.jobs.values():
        if job.rank >= target.rank:
            continue
        for op in job.ops:
            region = hall.regions[op.region]
            if region.ceiling_rank >= target.rank:
                terms.append(BlockingTerm(
                    job=job.name,
                    region=region.name,
                    holder_level=job.level,
                    critical_hold=op.hold,
                    bit_label=region.bit_range_label(),
                ))
    return terms


def _response_time(job: Job, blocking: int, hall: Hall) -> tuple[int, int]:
    """固定优先级 RTA，返回 (干扰量, 收敛响应上界)。"""
    higher = [j for j in hall.jobs.values() if j.rank > job.rank]
    interference = sum(j.compute for j in higher)   # 单开窗：每个高作业至多完整抢一次
    response = job.compute + blocking
    # 单到达模型下高作业只算一次，RTA 一步即收敛；保留迭代骨架以承接周期扩展
    prev = -1
    while prev != response:
        prev = response
        interference = sum(
            math.ceil(response / hall.horizon) * j.compute for j in higher
        )
        response = job.compute + blocking + interference
    return interference, response


def analyze_hall(hall: Hall, run_simulations: bool = True) -> HallAnalysis:
    gaps: list[str] = []
    job_reports: dict[str, JobAnalysis] = {}
    urgent = _job_of_level(hall, "urgent")

    for job in sorted(hall.jobs.values(), key=lambda j: j.rank, reverse=True):
        terms = _blocking_for(job, hall)
        blocking = max((t.critical_hold for t in terms), default=0)
        interference, response = _response_time(job, blocking, hall)

        cs_end = None
        overrun = False
        for op in job.ops:
            end = job.release + op.release_at
            cs_end = max(cs_end or 0, end)
            # 仅低等级持有人的占区工序越过急报截止才构成拒排（急报自身不计）
            if urgent is not None and job.rank < urgent.rank and end > urgent.deadline:
                overrun = True
        meets = response <= job.deadline
        if not meets:
            gaps.append(
                f"响应违约: {job.name}（{LEVEL_TITLE[job.level]}）最坏响应 {response} 拍 "
                f"> 截止 {job.deadline} 拍（执行 {job.compute}，入区阻塞 {blocking}，"
                f"高等级干扰 {interference}）"
            )
        if overrun:
            region = hall.regions[job.ops[0].region].bit_range_label()
            gaps.append(
                f"拒排: {job.name} 对 {region} 的占区工序要到 {cs_end} 拍才释放，"
                f"已晚于急报 {urgent.name} 的截止 {urgent.deadline} 拍；"
                "按同一条件不能排课，原固件照旧，仅将该课室从显示许可除名，不出正式页"
            )
        job_reports[job.name] = JobAnalysis(
            job=job, compute=job.compute, blocking=blocking,
            blocking_terms=terms, interference=interference, response=response,
            deadline=job.deadline, meets=meets,
            critical_section_end=cs_end, critical_overruns_urgent=overrun,
        )

    contracts = {p: _contract_report(hall, p) for p in PROTOCOLS}
    # 注意：naive 不可交付是合同层面的事实（无防反转保证），不属于静态违约缺口；
    # 真正的缺口只来自响应违约与“占区越过急报截止”的拒排条件。

    simulations = {}
    if run_simulations:
        for protocol in PROTOCOLS:
            result = schedule(hall, protocol)
            simulations[protocol] = result

    return HallAnalysis(
        hall=hall,
        job_reports=job_reports,
        contracts=contracts,
        gaps=gaps,
        simulations=simulations,
    )


def _contract_report(hall: Hall, protocol: str) -> ContractReport:
    reasons: list[str] = []
    lines: list[str] = []
    system_ceiling = max(
        (r.ceiling_rank for r in hall.regions.values()), default=0
    )
    for region in sorted(hall.regions.values(), key=lambda r: r.start):
        ceiling = LEVEL_TITLE[_level_of_rank(region.ceiling_rank)]
        if protocol == PCP:
            lines.append(
                f"{region.bit_range_label()}：持证等级 {region.users}，天花板={ceiling}；"
                "拿区即升到天花板，系统天花板未降前低等级不得再取任何区"
            )
        elif protocol == PIP:
            lines.append(
                f"{region.bit_range_label()}：持证等级 {region.users}；"
                "仅当高等级请求真的在等时持有人提级，归还/放弃/嵌套返回即恢复原序"
            )
        else:
            lines.append(
                f"{region.bit_range_label()}：持证等级 {region.users}；"
                "无提级合同，持有人只按本征级运行，可被无关中等级无限插队"
            )
    if protocol == NAIVE:
        reasons.append(
            "naive 不提供防反转保证：急报被低持有人挡住时，中抄印可不断抢前，"
            "急报完成时间无界，不能作为可交付合同"
        )
    return ContractReport(
        protocol=protocol,
        allowed=protocol in (PIP, PCP),
        reasons=reasons,
        region_contracts=lines,
        system_ceiling=system_ceiling,
    )


def _job_of_level(hall: Hall, level: str) -> Job | None:
    for job in hall.jobs.values():
        if job.level == level:
            return job
    return None


def _level_of_rank(rank: int) -> str:
    for level, value in PRIORITY_RANK.items():
        if value == rank:
            return level
    return "?"


def urgent_waits_in_window(hall: Hall) -> bool:
    """同一开窗内是否存在真正等待的合格急报（动态继承只在此刻触发）。"""
    urgent = _job_of_level(hall, "urgent")
    if urgent is None:
        return False
    return any(
        op.region in hall.regions for op in urgent.ops
    ) and urgent.release < hall.horizon
