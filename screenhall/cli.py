"""命令行入口：analyze（分析台）/ run（值守台核验后开机）/ trace（逐拍节拍）。"""
from __future__ import annotations

import argparse
import sys

from .analyzer import analyze_hall
from .guard import inspect, write_license, write_page
from .loader import HallSpecError, load_hall_file
from .model import LEVEL_TITLE, PROTOCOLS, PROTOCOL_TITLE
from .scheduler import schedule


def _print_analysis(analysis) -> None:
    hall = analysis.hall
    print(f"课室 {hall.name} 的分析台核定结果（开窗 {hall.horizon} 拍）")
    print("=" * 76)
    print("受保护显示寄存区：")
    for region in hall.regions.values():
        print(f"  {region.bit_range_label()}  持证等级 {list(region.users)}  "
              f"天花板={LEVEL_TITLE[_rank_level(region.ceiling_rank)]}")
    print("-" * 76)
    for jr in sorted(analysis.job_reports.values(),
                     key=lambda r: r.job.rank, reverse=True):
        job = jr.job
        print(f"[{job.name} {LEVEL_TITLE[job.level]}] 到达 {job.release}  "
              f"执行 {jr.compute} 拍  截止 {jr.deadline}")
        if jr.blocking_terms:
            for term in jr.blocking_terms:
                print(f"    阻塞项: {term.bit_label} 由 {term.job}("
                      f"{LEVEL_TITLE[term.holder_level]})持有，临界区 {term.critical_hold} 拍")
        print(f"    B={jr.blocking} 拍  高等级干扰={jr.interference} 拍  "
              f"最坏响应 R={jr.response} 拍 -> {'达标' if jr.meets else '违约'}")
        if jr.critical_overruns_urgent:
            print("    ✗ 占区工序释放晚于急报截止：按同一条件不能排课，"
                  "课室除名且不出正式页")
    print("-" * 76)
    for protocol in PROTOCOLS:
        contract = analysis.contracts[protocol]
        print(f"[占区合同 {protocol} — {PROTOCOL_TITLE[protocol]}] "
              f"{'可交付' if contract.allowed else '不可交付'}")
        for line in contract.region_contracts:
            print(f"    {line}")
        for reason in contract.reasons:
            print(f"    ✗ {reason}")
    print("-" * 76)
    if analysis.simulations:
        for protocol in PROTOCOLS:
            sim = analysis.simulations[protocol]
            verdict = "全部按时渲示" if sim.schedulable else "有作业未兑现"
            print(f"回放 {protocol:5s}: {verdict}，屏口完工于 {sim.finished_at} 拍"
                  + ("，错过者 " + ",".join(j.job.name for j in sim.misses)
                     if sim.misses else ""))
    print("=" * 76)
    if analysis.gaps:
        print("未获保证的具体缺口：")
        for gap in analysis.gaps:
            print(f"  ✗ {gap}")
    else:
        print("所有承诺（阻塞/响应/截止/显示位）均满足，可签发显示许可。")


def _rank_level(rank: int) -> str:
    from .model import PRIORITY_RANK
    for level, value in PRIORITY_RANK.items():
        if value == rank:
            return level
    return "?"


def _print_trace(result) -> None:
    print(f"课室 {result.hall.name} 合同 {result.protocol}"
          f"（{PROTOCOL_TITLE[result.protocol]}）的逐拍节拍")
    print("=" * 76)
    for ev in result.trace:
        print(f"t={ev.t:4d}  {ev.kind:8s} {ev.job:3s}  {ev.detail}")
    print("-" * 76)
    for name, rt in sorted(result.runtimes.items()):
        waits = [w for w in rt.waits if w.granted_at is not None]
        total_wait = sum(w.wait_ticks for w in waits)
        print(f"{name}({LEVEL_TITLE[rt.job.level]}) 状态={rt.state} "
              f"启动={rt.started} 完工={rt.finished} 截止={rt.job.deadline} "
              f"累计入区等待={total_wait} 拍")
    print("=" * 76)
    print("可调度：" + ("是，三作业均在各自截止前真正渲示"
                       if result.schedulable else "否，存在未兑现作业"))


def _cmd_analyze(args) -> int:
    hall = load_hall_file(args.hall)
    analysis = analyze_hall(hall)
    _print_analysis(analysis)
    return 0 if analysis.ok else 2


def _cmd_run(args) -> int:
    hall = load_hall_file(args.hall)
    analysis = analyze_hall(hall)
    guard = inspect(hall, analysis, reserved_memory=_parse_reserved(args.reserve))
    for name, passed, detail in guard.checks:
        print(f"[{'✓' if passed else '✗'}] {name}: {detail}")
    if not guard.admitted:
        print("\n值守台拒不开机：")
        for reason in guard.denied_reasons:
            print(f"  ✗ {reason}")
        if args.license:
            write_license(args.license, hall, analysis, guard, args.protocol)
            print(f"已把除名记录写入 {args.license}（不写正式页）。")
        return 2
    result = schedule(hall, args.protocol)
    _print_trace(result)
    if args.license:
        write_license(args.license, hall, analysis, guard, args.protocol)
        print(f"显示许可已签发：{args.license}")
    if args.page:
        write_page(args.page, result)
        print(f"正式页已写出（仅含真正完工的作业）：{args.page}")
    return 0 if result.schedulable else 2


def _cmd_trace(args) -> int:
    hall = load_hall_file(args.hall)
    result = schedule(hall, args.protocol)
    _print_trace(result)
    return 0 if result.schedulable else 2


def _parse_reserved(values: list[str]) -> list[tuple[int, int]]:
    out = []
    for value in values:
        part = value.split(":")
        if len(part) != 2:
            raise HallSpecError(f"预留区间格式应为 起:止，实际 {value!r}")
        out.append((int(part[0], 0), int(part[1], 0)))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="screenhall",
        description="受保护显示寄存区的优先级反转分析台与值守台（离线、纯标准库）",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("analyze", help="静态核定阻塞/响应/占区合同与拒排条件")
    p.add_argument("hall")
    p.set_defaults(func=_cmd_analyze)

    p = sub.add_parser("run", help="值守台核验通过后按合同开机，并可签发许可/正式页")
    p.add_argument("hall")
    p.add_argument("--protocol", choices=PROTOCOLS, default="pip")
    p.add_argument("--reserve", action="append", default=[],
                   help="已预留内存区间 起:止（可重复），显示位与之相撞则拒开机")
    p.add_argument("--license")
    p.add_argument("--page")
    p.set_defaults(func=_cmd_run)

    p = sub.add_parser("trace", help="只回放某合同的逐拍节拍")
    p.add_argument("hall")
    p.add_argument("--protocol", choices=PROTOCOLS, default="pip")
    p.set_defaults(func=_cmd_trace)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except HallSpecError as exc:
        print(f"课室描述被拒: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
