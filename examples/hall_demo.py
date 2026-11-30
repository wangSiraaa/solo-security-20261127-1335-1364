#!/usr/bin/env python3
"""screenhall 端到端演示，全程离线、仅用标准库。

幕一  三作业合办：低作业先入区、急报随后到、中作业在旁等待。
      naive 下中级抄印不断抢前，急报被无界挡住而错过截止；
      PIP（动态继承）与 PCP（拿区即按天花板）都让急报后来真正渲示，
      低作业两道工序完整，中作业也在自己规定时间完工。
幕二  占区工序延到急报截止之后：三种合同都救不回，按同一条件拒排，
      原固件照旧，仅把课室从显示许可除名，不出正式页。
幕三  嵌套持锁的 LIFO 提级/恢复，以及无高级等待者开窗不抬天花板。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from screenhall.analyzer import analyze_hall
from screenhall.guard import inspect, write_license, write_page
from screenhall.loader import load_hall_file
from screenhall.model import NAIVE, PIP, PCP, PROTOCOL_TITLE
from screenhall.scheduler import schedule

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HALL_DIR = os.path.join(ROOT, "examples/hall")
OUT = os.path.join(ROOT, "build/hall")
os.makedirs(OUT, exist_ok=True)


def hr(title: str) -> None:
    print("\n" + "=" * 76)
    print(title)
    print("=" * 76)


def verdict(result) -> str:
    if result.schedulable:
        return "全部按时渲示"
    return "错过者 " + ",".join(rt.job.name for rt in result.misses)


def act_one() -> None:
    hr("幕一：三作业合办——为什么把急报排第一仍救不了它")
    hall = load_hall_file(os.path.join(HALL_DIR, "three_job.json"))
    analysis = analyze_hall(hall)
    for jr in analysis.job_reports.values():
        print(f"  {jr.job.name}({jr.job.level}) C={jr.compute} B={jr.blocking} "
              f"R={jr.response}/截止{jr.deadline} -> {'达标' if jr.meets else '违约'}")
    print()
    for protocol in (NAIVE, PIP, PCP):
        result = analysis.simulations[protocol]
        h = result.job("H")
        wait = h.waits[0].wait_ticks if h.waits and h.waits[0].wait_ticks is not None else "-"
        print(f"  {PROTOCOL_TITLE[protocol]:18s} {verdict(result):12s} "
              f"急报完工={h.finished} 入区等待={wait} 拍  屏口完工={result.finished_at}")

    guard = inspect(hall, analysis)
    print("\n值守台核验：")
    for name, passed, detail in guard.checks:
        print(f"  [{'✓' if passed else '✗'}] {name}: {detail}")
    chosen = PIP
    result = schedule(hall, chosen)
    write_license(os.path.join(OUT, "license.json"), hall, analysis, guard, chosen)
    write_page(os.path.join(OUT, "page.json"), result)
    print(f"\n已按 {PROTOCOL_TITLE[chosen]} 签发显示许可，并只对真正完工的三笔作业写出正式页。")


def act_two() -> None:
    hr("幕二：低作业占区工序延到急报截止之后——同一条件不能排课")
    hall = load_hall_file(os.path.join(HALL_DIR, "overrun.json"))
    analysis = analyze_hall(hall)
    for gap in analysis.gaps:
        print(f"  ✗ {gap}")
    for protocol in (NAIVE, PIP, PCP):
        print(f"  {PROTOCOL_TITLE[protocol]:18s} {verdict(analysis.simulations[protocol])}")
    guard = inspect(hall, analysis)
    license_path = os.path.join(OUT, "overrun_license.json")
    write_license(license_path, hall, analysis, guard, PIP)
    page_path = os.path.join(OUT, "overrun_page.json")
    print(f"\n值守台 admitted={guard.admitted}：仅写除名记录 {os.path.basename(license_path)}，"
          f"正式页 {os.path.basename(page_path)} "
          f"{'存在(错误!)' if os.path.exists(page_path) else '不写出（正确）'}")


def act_three() -> None:
    hr("幕三：嵌套 LIFO 恢复 与 无高级等待者开窗")
    nested = load_hall_file(os.path.join(HALL_DIR, "nested.json"))
    result = schedule(nested, PIP)
    print("嵌套教室（PIP），低作业 L 的释放/恢复次序：")
    for ev in result.trace:
        if ev.job == "L" and ev.kind in ("release", "restore"):
            print(f"  t={ev.t:3d} {ev.kind:8s} {ev.detail}")
    print(f"  结论：{verdict(result)}，L 最终动态级={result.job('L').boost_rank}（恢复本征）")

    no_urgent = load_hall_file(os.path.join(HALL_DIR, "no_urgent.json"))
    pcp = schedule(no_urgent, PCP)
    ceiling = no_urgent.regions["DISP"].ceiling_rank
    print(f"\n无高级等待者开窗：DISP 天花板秩={ceiling}（中级），无任何人被抬到高级；"
          f"{verdict(pcp)}，其余作业节拍完整保留。")


if __name__ == "__main__":
    act_one()
    act_two()
    act_three()
    hr("演示结束")
