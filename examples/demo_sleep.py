#!/usr/bin/env python3
"""休眠/唤醒课时演示：一笔“小板还没醒时触发”的急样订单。

核心问题（时钟在小板休眠时停摆，醒来这一笔采样算不算逾期？）：
  执行计数器休眠时停摆，唤醒计时器一直走。若把“醒来→第一条处理指令”
  的耗时当成全部响应，那么休眠里已经等掉的紧急样件会被错签为准时。

本演示用一块新教具（urgent_sampler.fw）与四块课时板卡，执行一堂课：
  1) event 唤醒 + 可核时标：全等待 4 格，合格，可签发。
  2) event 唤醒但无时标：表面 4 格虽快，缺睡醒交接核对，不给本班作证。
  3) poll 按硬件上限睡满两格：最不利全等待 6 格顶满，零相位余量，不可签发。
  4) poll 把单次休眠压到一格：留足余量，可签发（代价是无事空醒变多）。

全程离线、仅标准库。只动这块板的唤醒计时器与一处事件锁存位，
不延长程序从唤醒到放开中断所经过的工作。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fwstack.analyzer import analyze
from fwstack.deliver import build_config, save_config
from fwstack.interpreter import replay_urgent
from fwstack.model import SHARED
from fwstack.parser import parse_board_file, parse_program_file

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROG = os.path.join(ROOT, "examples/programs/urgent_sampler.fw")
BOARDS = os.path.join(ROOT, "examples/boards/urgent_boards.fwboard")
OUT = os.path.join(ROOT, "build")
os.makedirs(OUT, exist_ok=True)


def hr(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def run_case(tag: str, board_name: str, trigger: int = 0) -> dict:
    prog = parse_program_file(PROG)
    board = parse_board_file(BOARDS, board_name)
    result = analyze(prog, board)
    s = result.sleep
    cfg = build_config(result, SHARED)
    u = replay_urgent(cfg, trigger_at_us=trigger, mode="SAMPLE", base_dir=ROOT)
    tick = s.tick_us
    print(f"[{tag}] 板卡 {board_name}  唤醒来源 {u.wake_source}"
          + ("（可核时标）" if u.latch_timestamp else "（无时标）"))
    print(f"    合同 {u.deadline_us}us = {u.deadline_us // tick} 格；"
          f"一格 {tick}us，醒机 {u.wake_cost_us}us")
    print(f"    休眠内已等 {u.sleep_wait_us:5d}us  = {u.sleep_wait_us // tick} 格")
    print(f"    醒来→首条处理 {u.surface_from_wake_us:5d}us = "
          f"{u.surface_from_wake_us // tick} 格  <- 只这个数会误判准时")
    print(f"    醒来后计数钟   {u.counter_response_us:5d}us = "
          f"{u.counter_response_us // tick} 格")
    print(f"    真实全等待     {u.full_wait_us:5d}us = {u.full_wait_us // tick} 格")
    if u.signed:
        print("    结论：✓ 合格，可替本课签发回条")
    else:
        print("    结论：✗ 不可签发")
        for r in u.reasons:
            print(f"      - {r}")
    return {"cfg": cfg, "urgent": u, "result": result}


def main() -> None:
    hr("课时问题：时钟在休眠时停摆，醒来这笔采样算不算逾期？")
    print("执行计数器休眠时停摆、唤醒计时器一直走。下表每行都给“表面耗时”与")
    print("“真实全等待”两个数：前者只在醒后计时，后者把休眠里已经等掉的也补上。")

    hr("板一：event 唤醒 + 可核时标 —— 触发器与时标在睡醒交接中可核")
    a = run_case("可用", "CLASS_EVENT")
    save_config(a["cfg"], os.path.join(OUT, "urgent_event.json"))

    hr("板二：event 唤醒但关掉时标 —— 表面很快，仍不给本班作证")
    run_case("无时标", "CLASS_EVENT_NOLATCH")

    hr("板三：poll 按硬件上限睡满两格 —— 六格顶满、零相位余量")
    run_case("顶满", "CLASS_POLL")

    hr("板四：poll 把单次休眠压到一格 —— 留足相位余量，可签发")
    b = run_case("安全", "CLASS_POLL_SAFE", trigger=0)
    save_config(b["cfg"], os.path.join(OUT, "urgent_poll_safe.json"))

    hr("课堂结论")
    print("· 休眠时停摆的是执行计数器，不是唤醒计时器；逾期与否必须按“触发→出结果”")
    print("  的真实全等待算，不能只看“醒来→第一条处理指令”的表面耗时。")
    print("· event 唤醒把休眠等待压到只剩醒机一格，但必须带可核时标，否则不可签发。")
    print("· poll 按硬件上限睡满两格会把六格合同顶满，必须压缩单次休眠、多付空醒，")
    print("  才留得下相位余量。")
    print("· 以上只动唤醒计时器与一处事件锁存位；延长“唤醒→放开中断”的工作并不能")
    print("  替原合同兑现，反而会把表面耗时做大。")


if __name__ == "__main__":
    main()
