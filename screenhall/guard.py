"""值守台：开机运行前核验当日屏口出租情况、读件人与预留内存。

只有核验全部通过才签发“显示许可”（license）。被分析台拒排的课室：
原固件照旧不动，仅将课室从当前显示许可中除名，且不产出正式页。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from .analyzer import HallAnalysis
from .model import Hall, PIP, PCP, PROTOCOL_TITLE
from .scheduler import ScheduleResult


@dataclass
class GuardReport:
    hall_name: str
    admitted: bool = False
    checks: list[tuple[str, bool, str]] = field(default_factory=list)
    denied_reasons: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(passed for _, passed, _ in self.checks)


def inspect(hall: Hall, analysis: HallAnalysis,
            reserved_memory: list[tuple[int, int]] | None = None) -> GuardReport:
    """开机前核验。reserved_memory 为已被别的外设占用的 (start, end) 区间。"""
    report = GuardReport(hall_name=hall.name)
    reserved_memory = reserved_memory or []

    # 1. 单屏口：同一时刻只能交一个持证作业（模型本身即单处理器，校验任务表自洽）
    single_cpu = len(hall.jobs) >= 1 and hall.horizon > 0
    report.checks.append((
        "单屏口持证", single_cpu,
        f"{len(hall.jobs)} 笔作业共用 1 个屏口，开窗 {hall.horizon} 拍"
    ))

    # 2. 读件人：每个受保护区的持证名单与任务实际使用一致
    readers_ok = True
    detail = []
    for region in hall.regions.values():
        actual = sorted({
            job.level for job in hall.jobs.values()
            if any(op.region == region.name for op in job.ops)
        })
        declared = sorted(region.users)
        ok = set(actual) <= set(declared)
        readers_ok &= ok
        detail.append(f"{region.name} 声明持证 {declared}，实际读件 {actual}")
    report.checks.append((
        "读件人持证一致", readers_ok, "；".join(detail)
    ))

    # 3. 预留内存：受保护显示位不得与已预留区间相撞
    mem_ok = True
    mem_detail = []
    for region in hall.regions.values():
        hit = [
            (s, e) for (s, e) in reserved_memory
            if region.start < e and region.end > s
        ]
        mem_ok &= not hit
        mem_detail.append(
            f"{region.bit_range_label()} {'撞预留 ' + str(hit) if hit else '落在空闲显示位'}"
        )
    report.checks.append(("预留内存无冲突", mem_ok, "；".join(mem_detail)))

    # 4. 显示许可：分析台必须给出可调度的防反转合同（PIP/PCP 至少一种兑现）
    schedulable_protocols = [
        p for p in (PIP, PCP)
        if p in analysis.simulations and analysis.simulations[p].schedulable
    ]
    static_ok = all(r.meets and not r.critical_overruns_urgent
                    for r in analysis.job_reports.values())
    license_ok = static_ok and bool(schedulable_protocols)
    report.checks.append((
        "显示许可", license_ok,
        ("可签发，防反转合同："
         + "、".join(PROTOCOL_TITLE[p] for p in schedulable_protocols))
        if license_ok else "静态分析存在拒排/违约，课室从显示许可除名"
    ))
    if not license_ok:
        report.denied_reasons.extend(analysis.gaps)

    report.admitted = report.ok
    return report


def write_license(path: str, hall: Hall, analysis: HallAnalysis,
                  guard: GuardReport, chosen_protocol: str) -> None:
    """签发显示许可 JSON；被拒课室只写除名记录，绝不写正式页。"""
    payload = {
        "schema": "screenhall/license/v1",
        "hall": hall.name,
        "admitted": guard.admitted,
        "chosen_protocol": chosen_protocol if guard.admitted else None,
        "checks": [
            {"name": name, "passed": passed, "detail": detail}
            for name, passed, detail in guard.checks
        ],
        "regions": [
            {"name": r.name, "bits": [r.start, r.end], "users": list(r.users),
             "ceiling_rank": r.ceiling_rank}
            for r in hall.regions.values()
        ],
        "denied_reasons": guard.denied_reasons,
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def write_page(path: str, result: ScheduleResult) -> None:
    """正式页：只收录真正渲示完成（done）的作业，missed 一律不写。"""
    pages = []
    for name, rt in sorted(result.runtimes.items()):
        if rt.state != "done":
            continue
        pages.append({
            "job": name,
            "level": rt.job.level,
            "release": rt.job.release,
            "started": rt.started,
            "finished": rt.finished,
            "deadline": rt.job.deadline,
            "response": rt.finished - rt.job.release,
            "on_time": rt.finished <= rt.job.deadline,
            "holds": [
                {
                    "region": w.region,
                    "requested": w.requested_at,
                    "granted": w.granted_at,
                    "released": w.released_at,
                    "wait_ticks": w.wait_ticks,
                }
                for w in rt.waits if w.granted_at is not None
            ],
        })
    payload = {
        "schema": "screenhall/page/v1",
        "hall": result.hall.name,
        "protocol": result.protocol,
        "schedulable": result.schedulable,
        "pages": pages,
        "excluded": [
            name for name, rt in result.runtimes.items() if rt.state != "done"
        ],
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
