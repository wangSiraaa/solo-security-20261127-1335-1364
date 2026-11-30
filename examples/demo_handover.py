#!/usr/bin/env python3
"""交班（运行时模式切换）端到端演示，全程离线、仅用标准库。

依据实际开放点、嵌套路径与归属规则，先交付静态交班交付件，再按本机真实回放办理：
  1. 静态交付件：切换边界、两种收尾策略的留存资源、在途事件归属、接班人许可；
  2. drain 排空旧班：已接急报写入原班，开门前先到的抄录请求收存，开门后归新班；
  3. early 先上抄录班：旧班嵌套链冻结留底，新班事件早办但不得触碰冻结区；
  4. 负面 B：只移一个开放点 -> 指纹失配拒办；同源下收尾超承诺也判违约；
  5. 负面 C：接班人只获巡视权限 -> 抄录交付停止。
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fwstack.analyzer import DRAIN, EARLY, analyze, handover_analysis
from fwstack.deliver import build_config, verify_fingerprints
from fwstack.handover import HandoverError, run_handover
from fwstack.parser import parse_board_file, parse_program_file

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROG = os.path.join(ROOT, "examples/programs/sampler.fw")
PROG_LATE = os.path.join(ROOT, "examples/programs/sampler_late.fw")
BOARDS = os.path.join(ROOT, "examples/boards/boards.fwboard")
EVENTS = os.path.join(ROOT, "examples/events_handover.json")
OUT = os.path.join(ROOT, "build")
os.makedirs(OUT, exist_ok=True)


def hr(title):
    print("\n" + "=" * 76)
    print(title)
    print("=" * 76)


def show(hr_):
    for rec in hr_.records:
        print(f"  #{rec.seq} {rec.level:4s} 到达{rec.arrival:5d} 完成{rec.finished:5} "
              f"归属={rec.owner} [{rec.state}] 完件格={hr_.slot_of(rec.finished)}")
    for fr in hr_.frozen:
        print(f"  冻结旧帧区 属主={fr.owner} {fr.bytes}B {fr.frames}")
    print(f"  开门={hr_.opened_at}us 活动峰值={hr_.active_peak_bytes}B "
          f"留存={hr_.retained_bytes}B 收尾实测={hr_.teardown_us}us")
    print(f"  两班留件: { {k: [x['seq'] for x in v] for k, v in hr_.manifest().items()} }")


def main():
    prog = parse_program_file(PROG)
    board = parse_board_file(BOARDS, "HANDOVER")
    result = analyze(prog, board)
    cfg = build_config(result, "shared")
    report = handover_analysis(result, "SAMPLE", "CALIB")
    events = json.load(open(EVENTS, encoding="utf-8"))

    hr("一、静态交班交付件 SAMPLE(巡视)->CALIB(抄录)")
    print("边界:", report.boundary)
    print(f"嵌套退栈最长 {report.nested_unwind_us}us；排空预算 {report.drain_budget_us}us")
    for name, pol in report.policies.items():
        place = pol.placement.start if pol.placement and pol.placement.start is not None else "放不进"
        print(f"  策略 {name:5s} 留存 {pol.retained_bytes:4d}B -> {place}")
    print("归属:", report.ownership_rule)

    hr("二、drain 排空旧班：急报归原班，开门后抄录请求才归新班")
    plan = {"from_mode": "SAMPLE", "to_mode": "CALIB", "policy": DRAIN, "request_at": 1600}
    show(run_handover(cfg, events, plan, report, base_dir=ROOT, prog=prog, board=board))

    hr("三、early 先上抄录班：旧链冻结留底，新班早办且不碰冻结区")
    plan = {"from_mode": "SAMPLE", "to_mode": "CALIB", "policy": EARLY, "request_at": 1600}
    show(run_handover(cfg, events, plan, report, base_dir=ROOT, prog=prog, board=board))

    hr("四、负面 B：只移一个开放点 -> 旧交付件指纹失配，交班拒办")
    stale = dict(cfg)
    stale["program"] = dict(cfg["program"])
    stale["program"]["path"] = os.path.relpath(PROG_LATE, ROOT)
    for p in verify_fingerprints(stale, ROOT):
        print("  ✗", p)

    hr("五、负面 C：接班人只获巡视(SAMPLE)权限 -> 抄录交付停止")
    limited = handover_analysis(result, "SAMPLE", "CALIB", licensed_modes=["SAMPLE"])
    print("  静态核准:", limited.permitted, "原因:", limited.reasons)
    try:
        run_handover(cfg, events, plan, limited, base_dir=ROOT, prog=prog, board=board)
    except HandoverError as exc:
        print("  交班被拒绝:", exc)
    print("\n演示结束。")


if __name__ == "__main__":
    main()
