"""命令行入口：analyze / deliver / replay / check，全程离线。"""
from __future__ import annotations

import argparse
import json
import os
import sys

from .analyzer import analyze
from .contract import build_contracts
from .deliver import build_config, load_config, save_config, verify_fingerprints
from .interpreter import ReplayError, replay
from .model import ISOLATED, SHARED, LEVELS
from .monitor import EXTERNAL, FIRMWARE, run_external, run_firmware
from .parser import parse_board_file, parse_program_file
from .supervisor import (
    COMPLETED,
    STUCK_MAINTENANCE_ONLY,
    STUCK_RESET_REQUESTED,
    WAITING_ALLOWED,
)


def _print_analysis(result) -> None:
    print(f"程序 {result.program.name} 的静态分析结果"
          + (f"（板卡 {result.board.name}）" if result.board else "（未绑定板卡）"))
    print("=" * 72)
    for mr in result.mode_reports.values():
        print(f"[模式 {mr.name}] 入口 {mr.entry}  前台峰值 {mr.fg_peak}B  "
              f"前台执行 {mr.fg_time}us")
        print(f"    最长封闭区间: high {mr.max_closed['high']}us / "
              f"low {mr.max_closed['low']}us")
        print(f"    开放中断点 {len(mr.open_points)} 个:")
        for op in mr.open_points:
            print(f"      - {op.op_id}  开放={','.join(op.mask) or '无'}")
    print("-" * 72)
    for lr in result.level_reports.values():
        verdict = "—" if lr.meets_deadline is None else ("达标" if lr.meets_deadline else "违约")
        print(f"[中断 {lr.level}] handler={lr.handler} 到达上界 {lr.arrivals}/周期")
        print(f"    处理峰值 {lr.handler_peak}B  嵌套峰值 {lr.nested_peak}B  "
              f"处理时间 C={lr.handler_time}us  最长封闭 W={lr.max_closed}us")
        print(f"    最坏延迟 {lr.worst_latency}us  最坏响应 {lr.worst_response}us "
              f"最晚响应 {lr.deadline}us -> {verdict}")
    print("-" * 72)
    period_verdict = ("—" if result.meets_period is None
                      else "满足" if result.meets_period else "超载")
    print(f"每周期最少占用 {result.period_load}us / 采样周期 {result.period}us -> {period_verdict}")
    if result.plans:
        for plan in result.plans.values():
            print(f"[栈接法 {plan.model}] 需 {plan.peak}B，空闲总量 {plan.free_total}B")
            for r in plan.regions:
                where = "放不进" if r.start is None else f"[{r.start},{r.end})"
                print(f"    {r.name}: {r.size}B -> {where}")
            print(f"    结论: {'可装入' if plan.fits else '不可装入'}")
    print("=" * 72)
    if result.gaps:
        print("未获保证的具体缺口：")
        for g in result.gaps:
            print(f"  ✗ {g}")
    else:
        print("所有承诺（峰值/响应/周期/内存）均满足。")


def _split_board_ref(ref: str):
    """板卡引用形式：路径 或 路径:板卡名（仅在路径本身不存在时才按冒号拆分）。"""
    import os
    if not os.path.exists(ref) and ":" in ref:
        path, name = ref.rsplit(":", 1)
        return path, name
    return ref, None


def _cmd_analyze(args) -> int:
    prog = parse_program_file(args.program)
    board = parse_board_file(*_split_board_ref(args.board)) if args.board else None
    result = analyze(prog, board)
    _print_analysis(result)
    return 0 if result.ok else 2


def _cmd_deliver(args) -> int:
    prog = parse_program_file(args.program)
    board = parse_board_file(*_split_board_ref(args.board))
    result = analyze(prog, board)
    if result.gaps and not args.force:
        _print_analysis(result)
        print("\n存在缺口，拒绝交付。修复缺口或显式 --force（仍只能交付放得下的栈接法）。",
              file=sys.stderr)
        return 2
    try:
        cfg = build_config(result, args.stack_model)
    except ValueError as exc:
        print(f"交付失败: {exc}", file=sys.stderr)
        return 2
    save_config(cfg, args.out)
    print(f"已交付配置 {args.out}（栈接法 {args.stack_model}），"
          f"本地解释器可直接 replay；指纹已绑定程序与板卡源文件。")
    if result.gaps:
        print("注意：--force 交付，配置仍受限于已满足的内存/栈项，其余缺口见分析报告。",
              file=sys.stderr)
    return 0


def _cmd_replay(args) -> int:
    cfg = load_config(args.config)
    with open(args.events, "r", encoding="utf-8") as fh:
        event_list = json.load(fh)
    try:
        result = replay(cfg, event_list, mode=args.mode,
                        base_dir=args.base_dir)
    except ReplayError as exc:
        print(f"回放被拒绝: {exc}", file=sys.stderr)
        return 3
    print(f"回放记录（模式 {result.mode}，栈接法 {result.stack_model}）")
    print("-" * 72)
    for rec in result.records:
        print(f"#{rec.seq} {rec.level:4s} 到达={rec.arrival:5d}us "
              f"启动={rec.started if rec.started is not None else '-':>5} "
              f"完成={rec.finished if rec.finished is not None else '-':>5} "
              f"延迟={rec.latency if rec.latency is not None else '-':>5}us "
              f"响应={rec.response if rec.response is not None else '-':>5}us "
              f"[{rec.state}]")
    print(f"实测栈峰值 {result.peak_bytes}B / 配置容量 {result.capacity_bytes}B；"
          f"回放历时 {result.finished_at}us")
    if result.violations:
        print("回放违约：")
        for v in result.violations:
            print(f"  ✗ {v}")
    else:
        print("回放全部满足交付配置中的保证。")
    if args.json_out:
        data = {
            "ok": result.ok,
            "peak_bytes": result.peak_bytes,
            "capacity_bytes": result.capacity_bytes,
            "finished_at": result.finished_at,
            "records": [rec.__dict__ for rec in result.records],
            "violations": result.violations,
        }
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
    return 0 if result.ok else 2


def _cmd_check(args) -> int:
    cfg = load_config(args.config)
    problems = verify_fingerprints(cfg, base_dir=args.base_dir)
    if problems:
        for p in problems:
            print(f"✗ {p}")
        return 2
    print("✓ 程序与板卡指纹均与交付配置一致，峰值/响应保证仍然有效，可回放。")
    return 0


def _print_contract(contracts) -> None:
    print(f"进度合同（程序 {contracts.program} / 板卡 {contracts.board} / "
          f"模式 {contracts.mode}）")
    print("=" * 72)
    print(f"监督周期 {contracts.supervision_period_us}us；每张样单采集预算 "
          f"{contracts.total_budget_slots} 格（受理/提交各一，中间业务节点无预算=未见）")
    for lvl in LEVELS:
        tc = contracts.tickets[lvl]
        print(f"\n[样单 {tc.ticket}({lvl})] 固定期限 {tc.term_us}us，"
              f"允许等待 {tc.allowed_waits} 次，最坏响应上界 {tc.max_response_us}us")
        for m in tc.milestones:
            fund = "受资写点" if m.funded else "无预算/等待"
            extra = f" 等待上界 {m.max_wait_us}us" if m.max_wait_us else ""
            print(f"  {m.code} [{m.kind:6s}] {m.label}（{fund}）{extra}")


def _cmd_contract(args) -> int:
    prog = parse_program_file(args.program)
    board = parse_board_file(*_split_board_ref(args.board))
    result = analyze(prog, board)
    contracts = build_contracts(result, args.mode)
    _print_contract(contracts)
    if args.out:
        contracts.save(args.out)
        print(f"\n已写出合同 {args.out}")
    return 0


def _print_desk(desk, now: int, latest: list | None = None) -> None:
    print("-" * 72)
    shown = latest if latest is not None else desk.verdicts
    for v in shown:
        tag = {
            COMPLETED: "完成",
            WAITING_ALLOWED: "允许等待",
            STUCK_RESET_REQUESTED: "到期-请求有限复位",
            STUCK_MAINTENANCE_ONLY: "到期-仅挂维修",
        }.get(v.state, v.state)
        print(f"[{v.ticket} #{v.seq} -> 领件员 {v.clerk}] {tag} @ {v.now}us")
        print(f"    {v.detail}")
    for lvl, clerk in desk.clerks.items():
        print(f"领件员 {clerk.name} 已收 {len(clerk.received)} 份"
              f"（{'本展演样本' if clerk.received else '尚无最后写入点'}）")
    if desk.stop_issue:
        print(f"已停发展演: {sorted(desk.stop_issue)}")
    for note in desk.reset_log:
        print(f"  ↺ {note}")
    for note in desk.maintenance_tickets:
        print(f"  🔧 {note}")


def _cmd_supervise(args) -> int:
    cfg = load_config(args.config)
    with open(args.events, "r", encoding="utf-8") as fh:
        events = json.load(fh)
    prog = parse_program_file(
        os.path.join(args.base_dir, cfg["program"]["path"])
        if not os.path.isabs(cfg["program"]["path"]) else cfg["program"]["path"]
    )
    board = parse_board_file(
        os.path.join(args.base_dir, cfg["board"]["path"])
        if not os.path.isabs(cfg["board"]["path"]) else cfg["board"]["path"],
        cfg["board"]["name"],
    )
    contracts = build_contracts(analyze(prog, board), args.mode or next(iter(cfg["modes"])))
    drop = set(args.drop_evidence or [])
    runner = run_firmware if args.method == FIRMWARE else run_external
    try:
        desk, rep = runner(cfg, contracts, events,
                           contracts.mode, base_dir=args.base_dir,
                           drop_evidence=drop)
    except ReplayError as exc:
        print(f"回放被拒绝: {exc}", file=sys.stderr)
        return 3
    if args.lock_site:
        for lvl in args.lock_site:
            site = desk.lock_site(lvl)
            print(f"值班台已锁定部位 {site} 的维修权限")
    # 第一次进度确认：落在最早受理与最早等待/提交之间，专门捕捉“按预约
    # 等待展示灯回执”的中间态；没有等待点时也能看到推进中。
    started = sorted(r.started for r in rep.records if r.started is not None)
    finished = sorted(r.finished for r in rep.records if r.finished is not None)
    if started and finished:
        facts = desk.observer.facts if desk.observer is not None else []
        wait_ts = sorted(f.t for f in facts if f.kind == "wait" and f.t >= started[0])
        if wait_ts:
            mid = wait_ts[0]            # 等待点已可见、提交未到：正好核对允许等待
        else:
            mid = started[0] + max(1, (finished[0] - started[0]) // 2)
        latest = desk.tick(mid)
        print(f"-- 进度确认 @ {mid}us（固定期限内，两次确认之间）--")
        _print_desk(desk, mid, latest)
    # 第二次确认走到所有固定期限之后，做终局裁决
    end = max(r.arrival + contracts.tickets[r.level].term_us
              for r in rep.records) + 1
    print(f"-- 终局确认 @ {end}us（越过全部固定期限）--")
    latest = desk.tick(end)
    _print_desk(desk, end, latest)
    print(f"\n监督方式={args.method}（模式 {contracts.mode}，"
          f"故障注入抽证: {sorted(drop) or '无'}）")
    if args.json_out:
        data = {
            "method": args.method,
            "mode": contracts.mode,
            "dropped_evidence": sorted(drop),
            "verdicts": [v.__dict__ for v in desk.verdicts],
            "stop_issue": sorted(desk.stop_issue),
            "locked_sites": sorted(desk.locked_sites),
            "reset_log": desk.reset_log,
            "maintenance_tickets": desk.maintenance_tickets,
            "clerks": {c.name: [f.__dict__ for f in c.received]
                       for c in desk.clerks.values()},
        }
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        print(f"值班台裁决已留档 {args.json_out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fwstack",
        description="完全离线的固件栈检查与装板工具（普通调用/互斥模式/两级标记中断）",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("analyze", help="静态分析程序（可带板卡），报告峰值/响应/内存缺口")
    p.add_argument("program")
    p.add_argument("board", nargs="?")
    p.set_defaults(func=_cmd_analyze)

    p = sub.add_parser("deliver", help="生成可回放的交付配置 JSON")
    p.add_argument("program")
    p.add_argument("board")
    p.add_argument("--stack-model", choices=[SHARED, ISOLATED], required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--force", action="store_true", help="有非内存缺口时仍尝试交付")
    p.set_defaults(func=_cmd_deliver)

    p = sub.add_parser("replay", help="用本地解释器回放短事件列，取回采样记录")
    p.add_argument("config")
    p.add_argument("events")
    p.add_argument("--mode")
    p.add_argument("--base-dir", default=".")
    p.add_argument("--json-out")
    p.set_defaults(func=_cmd_replay)

    p = sub.add_parser("check", help="校验交付配置的源文件指纹是否仍有效")
    p.add_argument("config")
    p.add_argument("--base-dir", default=".")
    p.set_defaults(func=_cmd_check)

    p = sub.add_parser("contract", help="分析席为每级中断生成可执行进度合同")
    p.add_argument("program")
    p.add_argument("board")
    p.add_argument("--mode", required=True)
    p.add_argument("--out")
    p.set_defaults(func=_cmd_contract)

    p = sub.add_parser("supervise", help="值班台消费合同与回放事实，裁决等待/卡住/复位")
    p.add_argument("config")
    p.add_argument("events")
    p.add_argument("--mode")
    p.add_argument("--base-dir", default=".")
    p.add_argument("--method", choices=[FIRMWARE, EXTERNAL], default=EXTERNAL)
    p.add_argument("--drop-evidence", nargs="*", choices=LEVELS,
                   help="抽掉指定等级的最后写入证物，模拟该展演卡住")
    p.add_argument("--lock-site", nargs="*", choices=LEVELS,
                   help="锁定指定展演部位的维修权限（只能挂维修，不能自行复位）")
    p.add_argument("--json-out", help="把值班台裁决留档为 JSON")
    p.set_defaults(func=_cmd_supervise)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
