#!/usr/bin/env python3
"""受理处四幕演示：上一轮末尾的积压还没消，下一轮新来的合格事件怎样兑付？

幕一（基准）：第 9 格尾来一笔普通、第 10 格刚来一笔紧急，各在自己登记的
    周期内，跨格实交。
幕二（加重）：只把上游低级处理加重到旧积压跨过边界，引入相同两单——
    保留急件、挪普通到待办；合同同时标出固件已超出允许界限。
幕三（恢复界限）：恢复允许的固件界限，另一合法急件先领走余量，
    第二申请不得收到同一空格的承诺。
幕四（两种政策）：同一课表、同一板、同一接件权下，静态互不挪用 vs
    两格账位的可归还共享信用；已受理的普通与紧急正单在两种政策下同样兑现。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fwstack.analyzer import analyze
from fwstack.contract import build_contract
from fwstack.deliver import build_config
from fwstack.desk import ACCEPTED, CREDIT, PENDING, REJECTED, SERVED, STATIC, TOPUP
from fwstack.desk import AcceptanceDesk, Request
from fwstack.model import SHARED
from fwstack.parser import parse_board_file, parse_program_file

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROG = os.path.join(ROOT, "examples/programs/sampler.fw")
PROG_HEAVY = os.path.join(ROOT, "examples/programs/sampler_heavy.fw")
BOARDS = os.path.join(ROOT, "examples/boards/boards.fwboard")

BOARD = parse_board_file(BOARDS, "NANO")
P = BOARD.sample_period          # 课表每格 20000us


def hr(title: str) -> None:
    print("\n" + "=" * 76)
    print(title)
    print("=" * 76)


def make_desk(prog_path: str, policy: str) -> tuple[AcceptanceDesk, object]:
    prog = parse_program_file(prog_path)
    result = analyze(prog, BOARD)
    contract = build_contract(result)
    cfg = build_config(result, SHARED)
    return AcceptanceDesk(cfg, contract, policy=policy, base_dir=ROOT), contract


def show_tokens(desk: AcceptanceDesk) -> None:
    print("接件凭据：")
    for tok in desk.tokens.values():
        slot = f"账位 {tok.slot}" if tok.slot else "无账位"
        credit = f"（抵押 {tok.credit}）" if tok.credit else ""
        print(f"  [{tok.status:10s}] {tok.request:6s} 第 {tok.period} 格 {slot}{credit}"
              f"  {tok.reason}")


def show_receipts(desk: AcceptanceDesk, receipts: dict) -> None:
    print("原名下的回执：")
    for name, rec in receipts.items():
        if rec.state == SERVED:
            print(f"  [办完] {name:6s} 到达 {rec.arrival}us -> 启动 {rec.started}us "
                  f"-> 完成 {rec.finished}us  响应 {rec.response}us  {rec.detail}")
        else:
            print(f"  [候补] {name:6s} {rec.detail}")
    for port, rep in desk.replays.items():
        verdict = "全部达标" if rep.ok else f"违约 {rep.violations}"
        print(f"  解释器回放（观察口 {port}，课表 {rep.periods} 格）：{verdict}，"
              f"实测栈峰值 {rep.peak_bytes}B，历时 {rep.finished_at}us")


def act_one() -> None:
    hr("幕一（基准）：第 9 格尾一笔普通 + 第 10 格初一笔紧急，跨周期各接一笔并实交")
    desk, contract = make_desk(PROG, STATIC)
    desk.register_port("SAMPLE", 9, 10)
    desk.submit(Request("N-9", "SAMPLE", "low", 9 * P + 19000))    # 第 9 格尾
    desk.submit(Request("U-10", "SAMPLE", "high", 10 * P + 100))   # 第 10 格刚开
    show_tokens(desk)
    show_receipts(desk, desk.run())
    print("结论：两笔各在自己登记的周期内，都被受理并在解释器上真实兑付（实交）。")


def act_two() -> None:
    hr("幕二（加重）：只把上游低级处理加重到旧积压跨过边界，相同两单 + 新来的普通件")
    desk, contract = make_desk(PROG_HEAVY, STATIC)
    print("加重版固件的静态结论（超出允许的固件界限，合同已标注）：")
    for g in contract.gaps:
        print(f"  ✗ {g}")
    desk.register_port("SAMPLE", 9, 10)
    desk.submit(Request("N-9", "SAMPLE", "low", 9 * P + 19000))    # 与幕一相同的两单
    desk.submit(Request("U-10", "SAMPLE", "high", 10 * P + 100))
    desk.submit(Request("N-10", "SAMPLE", "low", 10 * P + 50))     # 第 10 格新来的普通件
    show_tokens(desk)
    show_receipts(desk, desk.run())
    print("结论：N-9 的处理跨过格子边界（旧积压），其保留预算不随计数翻页回收；")
    print("      急件 U-10 走独立保留容量照常兑付（保留急件），")
    print("      新来的普通件 N-10 因第 10 格 low 账位仍被在途占用而挪到待办。")


def act_three() -> None:
    hr("幕三（恢复界限）：另一合法急件先领走余量，第二申请不得收到同一空格的承诺")
    desk, contract = make_desk(PROG, STATIC)
    assert not contract.gaps, "恢复基线固件后合同应当全部可兑现"
    print("已恢复允许的固件界限（合同无违约项）。")
    desk.register_port("SAMPLE", 9, 10)
    desk.submit(Request("U-9", "SAMPLE", "high", 9 * P + 19900))   # 合法急件，领走余量
    desk.submit(Request("U-10a", "SAMPLE", "high", 10 * P + 50))   # 第二申请
    desk.submit(Request("U-10b", "SAMPLE", "high", 10 * P + 120))  # 第三申请
    show_tokens(desk)
    show_receipts(desk, desk.run())
    slots = [t.slot for t in desk.tokens.values() if t.slot]
    assert len(slots) == len(set(slots)), "同一保证不得重复出让"
    print("结论：U-9 跨期占用不随翻页回收；U-10a 领到的是另一空格（不是 U-9 那格），")
    print("      U-10b 时本格紧急保证已许完，不得收到同一空格的承诺，挪到待办。")


def act_four() -> None:
    hr("幕四（两种政策）：同一课表/板/接件权下，静态互不挪用 vs 可归还共享信用")
    for policy, label in ((STATIC, "静态：各抢占路径的保证互不挪用"),
                          (CREDIT, "信用：两格账位管理跨期占用与可归还共享信用")):
        desk, _ = make_desk(PROG, policy)
        desk.register_port("SAMPLE", 11)
        desk.submit(Request("N-reg", "SAMPLE", "low", 11 * P + 100))
        desk.submit(Request("N-top", "SAMPLE", "low", 11 * P + 200, kind=TOPUP))
        print(f"\n-- 政策 {policy}（{label}）--")
        show_tokens(desk)
        show_receipts(desk, desk.run())

    desk, _ = make_desk(PROG, CREDIT)
    desk.register_port("SAMPLE", 11)
    desk.submit(Request("N-reg", "SAMPLE", "low", 11 * P + 100))
    desk.submit(Request("N-top", "SAMPLE", "low", 11 * P + 200, kind=TOPUP))
    desk.submit(Request("U-a", "SAMPLE", "high", 11 * P + 300))
    desk.submit(Request("U-b", "SAMPLE", "high", 11 * P + 400))
    print("\n-- 信用政策下两笔紧急件到达：抵押的信用被收回，同一保证不重复出让 --")
    show_tokens(desk)
    show_receipts(desk, desk.run())
    print("结论：两种政策兑现已受理的普通与紧急正单完全一致；差别只在普通补单——")
    print("      静态政策下候补多等本等级未来份额，信用政策下借紧急余量即格兑付，")
    print("      紧急件一到信用即收回，同一保证从不重复出让。")


if __name__ == "__main__":
    act_one()
    act_two()
    act_three()
    act_four()
    hr("演示结束")
