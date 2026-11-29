from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from . import controller, recall as recall_mod
from .errors import CtlError, PowerCut
from .packages import verify_package
from .report import (
    format_all_markdown,
    format_door_report,
    format_machine_report,
    format_overview,
    format_recall_report,
    format_shift_records,
    shift_rows,
)
from .store import Store


def _load_json_file(path: str | Path) -> Dict[str, Any]:
    p = Path(path)
    try:
        value = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise CtlError(f"输入文件不存在: {p}") from exc
    except json.JSONDecodeError as exc:
        raise CtlError(f"输入 JSON 无效 {p}: {exc}") from exc
    if not isinstance(value, dict):
        raise CtlError(f"输入文件顶层必须是 JSON 对象: {p}")
    return value


def _store(args: argparse.Namespace) -> Store:
    return Store(args.state_dir)


def _load_state(store: Store) -> Dict[str, Any]:
    try:
        return store.load()
    except FileNotFoundError as exc:
        raise CtlError(str(exc)) from exc


def _print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def cmd_init(args: argparse.Namespace) -> int:
    store = _store(args)
    controller.initialize_state(
        store,
        force=args.force,
        deadline_shift=args.deadline_shift,
        package_dir=args.package,
    )
    print(format_overview(store.load()))
    print(f"\n持久状态: {store.state_path}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    pkg = verify_package(args.package)
    print(f"✅ 批准包核对通过: {pkg.order_id} 第{pkg.generation}代")
    print(f"   文件数={len(pkg.file_digests)} 组件数={len(pkg.components)}")
    print(f"   整套摘要={pkg.set_digest}")
    if args.json:
        _print_json(
            {
                "order_id": pkg.order_id,
                "generation": pkg.generation,
                "set_digest": pkg.set_digest,
                "file_digests": pkg.file_digests,
                "components": pkg.components,
            }
        )
    return 0


def cmd_install(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    order = _load_json_file(args.order)
    try:
        record = controller.install_order(
            store,
            state,
            order,
            base_dir=Path.cwd(),
            power_loss_after=args.power_loss_after,
            stage_only=args.stage_only,
        )
    except PowerCut as cut:
        print(f"⚡ 模拟掉电发生在持久化阶段 `{cut.phase}` 之后；进度已落盘。")
        print(f"   重新上电后运行: python -m museum_update --state-dir {store.root} resume")
        return cut.exit_code
    if record.get("phase") == "staged":
        print(f"✅ 安装单 {record['id']} 已把第 {record.get('generation')} 代写入 b 备用槽（不切换、不试启）。")
    else:
        print(f"✅ 安装单 {record['id']} 已完成写槽和切换，当前阶段={record['phase']}")
    print(format_overview(store.load()))
    return 0


def cmd_resume(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    orders = controller.resume_pending(store, state, args.machine)
    if not orders:
        print("没有未完成的持久安装单。")
    else:
        for order in orders:
            print(f"🔁 已接续 {order['id']} / {order['machine']}: {order['status']} ({order['phase']})")
    print(format_overview(store.load()))
    return 0


def cmd_boot(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    request = _load_json_file(args.input) if args.input else {}
    machine_id = args.machine or request.get("machine")
    if not machine_id:
        raise CtlError("boot 需要机器号，或在 --input JSON 中提供 machine")
    result = args.result or request.get("result", "pass")
    if result not in ("pass", "fail"):
        raise CtlError("开机输入 result 只能是 pass 或 fail")
    note = args.note or request.get("note", "")
    slot = args.slot or request.get("slot")
    receipt_path = args.receipt or request.get("receipt")
    receipt_data = _load_json_file(receipt_path) if receipt_path else None
    outcome = controller.boot_machine(
        store,
        state,
        machine_id,
        result,
        note=note,
        receipt_data=receipt_data,
        slot=slot,
    )
    fresh = store.load()
    if args.json:
        _print_json(outcome)
    elif outcome.get("blocked"):
        print(f"⛔ 开机被阻止: {outcome['reason']}")
    elif outcome.get("rolled_back"):
        print("↩️ 试启失败后已按持久回退条件恢复到旧槽，恢复自检通过。")
    elif outcome.get("disabled"):
        print(f"🛑 试启失败且不能原地恢复: {outcome.get('reason')}")
    else:
        print("✅ 开机自检回执已记录。")
    if not args.json:
        print(format_machine_report(fresh, machine_id))
    return 0 if not outcome.get("blocked") else 3


def cmd_commit(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    decision = controller.burn_bridge(
        store,
        state,
        args.machine,
        by=args.by,
        reason=args.reason,
        required_good_receipts=args.required_receipts,
        accept_early_risk=args.accept_early_risk,
    )
    if args.json:
        _print_json(decision)
    else:
        print(f"🔥 {args.machine} 已作出不可逆承诺，最低代次={decision['new_min_boot_generation']}。")
        print(format_machine_report(store.load(), args.machine))
    return 0


def cmd_advance(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    shift = controller.advance_shift(store, state, args.by)
    print(f"🕘 已前进到第 {shift} 班。")
    print(format_overview(store.load()))
    return 0


def cmd_reconcile(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    results = controller.reconcile_deadline(store, state, by=args.by)
    if args.json:
        _print_json(results)
    else:
        for r in results:
            print(f"- {r['machine']}: {r['action']}")
        print(format_overview(store.load()))
    return 0


def cmd_operate(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    record = controller.field_operation(
        store, state, args.machine, args.operation, operator=args.by
    )
    if args.json:
        _print_json(record)
    else:
        print(f"🛠️ 已登记 {args.machine} 现场操作（{record['contract']}）: {args.operation}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    if args.json:
        _print_json(state["clock"])
    else:
        print(format_overview(state))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    if args.json:
        _print_json(state["machines"][args.machine])
    else:
        print(format_machine_report(state, args.machine))
    return 0


def cmd_shifts(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    if args.json:
        _print_json(shift_rows(state, args.machine))
    else:
        print(format_shift_records(state, args.machine))
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    print(format_all_markdown(state))
    return 0


def _recall_request(args: argparse.Namespace) -> Dict[str, Any]:
    request: Dict[str, Any] = {}
    if getattr(args, "recall_file", None):
        request = _load_json_file(args.recall_file)
    recall_id = args.recall_id or request.get("recall_id")
    component = args.component or request.get("component")
    digests = args.digest or request.get("digests") or request.get("digests_sha256")
    if isinstance(digests, str):
        digests = [digests]
    by = args.by or request.get("by", "publisher")
    note = args.note or request.get("note", "")
    if not recall_id or not component or not digests:
        raise CtlError("召回单需要 recall_id、component 和至少一个 digest")
    return {"recall_id": recall_id, "component": component, "digests": digests, "by": by, "note": note}


def cmd_recall_issue(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    request = _recall_request(args)
    record = recall_mod.issue_recall(store, state, **request)
    if args.json:
        _print_json(record)
    else:
        print(
            f"📣 召回 {record['recall_id']} 已登记：组件 {record['component']}，"
            f"{len(record['digests'])} 个字节摘要（不按代次一刀切）。"
        )
        for digest in record["digests"]:
            print(f"   - {digest}")
    return 0


def cmd_recall_list(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    recalls = state.get("recalls", {})
    if args.json:
        _print_json(recalls)
        return 0
    if not recalls:
        print("尚无召回单。")
        return 0
    for rid, r in recalls.items():
        print(f"- {rid}: 组件 {r['component']}，{len(r['digests'])} 个摘要，状态 {r['status']}")
        for d in r["digests"]:
            print(f"    {d}")
    return 0


def cmd_recall_apply(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    report = recall_mod.assess_recall(
        store, state, args.recall_id, apply=not args.dry_run, by=args.by, note=args.note
    )
    if args.json:
        _print_json(report)
    else:
        print(format_recall_report(state, report))
    return 0


def cmd_recall_dispositions(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    report = recall_mod.assess_recall(store, state, args.recall_id, apply=False, by="repair-bench")
    if args.json:
        _print_json(report)
    else:
        print(format_recall_report(state, report))
    return 0


def cmd_replace(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    record = recall_mod.replace_slot(
        store,
        state,
        args.machine,
        args.slot,
        recall_id=args.recall_id,
        by=args.by,
        note=args.note,
    )
    if args.json:
        _print_json(record)
    else:
        print(f"♻️ {args.machine} {args.slot} 槽：{record['disposition_text']}")
        if record.get("replacement"):
            print(f"   接替自本机 {record['replacement']['from_slot']} 槽（第 {record['replacement']['from_generation']} 代）")
    return 0


def cmd_swap_active(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    slot = controller.swap_active_slot(
        store,
        state,
        args.machine,
        package_dir=args.package,
        by=args.by,
        note=args.note,
    )
    if args.json:
        _print_json(slot)
    else:
        print(
            f"🔁 {args.machine} 现役 {state['machines'][args.machine]['active_slot']} 槽已换为"
            f"经核验的第 {slot['generation']} 代未召回字节。"
        )
    return 0


def cmd_collect_usable(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    result = recall_mod.collect_usable(store, state, args.recall_id, by=args.by)
    if args.json:
        _print_json(result)
    else:
        print(f"📋 维修台移交召回 {args.recall_id} 的可用机器清单（策略 {result['strategy']}）")
        print(f"可用机器: {', '.join(result['usable_machines']) or '无'}")
        for entry in result["doors"]:
            print(f"  - 门 {entry['door']}: {entry['machine'] or '无'} ({entry['status']})")
        if result.get("shared_spare_pool"):
            print(f"共享备机池: {', '.join(result['shared_spare_pool'])}")
    return 0


def cmd_door_assign(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    placement = recall_mod.assign_door(
        store,
        state,
        args.door,
        args.machine,
        slot=args.slot,
        standby_machine=args.standby_machine,
    )
    if args.json:
        _print_json(placement)
    else:
        print(
            f"🚪 门 {args.door} 由 {placement['home_machine']} {placement['home_slot']} 槽值守"
            f"（{placement['strategy']}）"
            + (f"，事前锁备机 {placement['standby_machine']}" if placement.get("standby_machine") else "")
        )
    return 0


def cmd_door_confirm(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    placement = recall_mod.confirm_handoff(
        store, state, args.door, args.machine, by=args.by
    )
    if args.json:
        _print_json(placement)
    else:
        print(
            f"✅ 门 {args.door} 交接确认：由 {placement['wired_machine']} "
            f"{placement['wired_slot']} 槽接线接替。"
        )
    return 0


def cmd_door_unwire(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    placement = recall_mod.unwire_door(store, state, args.door, by=args.by)
    if args.json:
        _print_json(placement)
    else:
        doors = recall_mod.final_doors(state)
        entry = doors.get(args.door, {})
        print(
            f"🔌 已撤除门 {args.door} 的替机接线（原接 {placement.get('unwired_from')}）；"
            f"当前 {DOOR_TEXT(entry.get('status'))}"
        )
    return 0


def DOOR_TEXT(status: Optional[str]) -> str:
    return recall_mod.DOOR_LABELS.get(status or "", status or "未知")


def cmd_door_list(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    doors = recall_mod.final_doors(state)
    if args.json:
        _print_json(doors)
    else:
        print(format_door_report(state, doors))
    return 0


def cmd_door_query(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    result = recall_mod.door_query(state, args.recall_id)
    if args.json:
        _print_json(result)
    else:
        print(format_door_report(state, result, recall_id=args.recall_id))
    return 0


def cmd_collection_query(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    record = recall_mod.collection_query(state, args.recall_id)
    if record is None:
        raise CtlError(f"召回 {args.recall_id} 尚未由维修台移交可用机器清单")
    if args.json:
        _print_json(record)
    else:
        print(f"📋 召回 {args.recall_id} 曾移交的可用机器清单（策略 {record['strategy']}，班 {record['shift']}）")
        print(f"可用机器: {', '.join(record['usable_machines']) or '无'}")
        for entry in record["doors"]:
            print(f"  - 门 {entry['door']}: {entry['machine'] or '无'} ({entry['status']})")
        if record.get("shared_spare_pool"):
            print(f"共享备机池: {', '.join(record['shared_spare_pool'])}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="museum_update",
        description="虚构馆内终端双槽更新、试启回执、防回滚代次和掉电恢复控制器",
    )
    parser.add_argument("--state-dir", default=None, help="持久状态目录（默认 MUSEUM_STATE_DIR 或 ./state）")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--state-dir",
        default=argparse.SUPPRESS,
        help="持久状态目录；也可放在子命令后",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    original_add_parser = sub.add_parser

    def add_parser(*args: Any, **kwargs: Any) -> argparse.ArgumentParser:
        kwargs.setdefault("parents", []).append(common)
        return original_add_parser(*args, **kwargs)

    sub.add_parser = add_parser  # type: ignore[method-assign]

    p = sub.add_parser("init", help="初始化三台模拟机的同一起点")
    p.add_argument("--force", action="store_true")
    p.add_argument("--deadline-shift", type=int, default=3)
    p.add_argument("--package", default=None)
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("verify", help="只核对发布包")
    p.add_argument("package")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("install", help="按可修改的 JSON 安装单核对、写槽并切换试启")
    p.add_argument("order")
    p.add_argument("--power-loss-after", choices=["verified", "written", "switched"])
    p.add_argument(
        "--stage-only",
        action="store_true",
        help="只把合格字节写入非现役 b 备用槽，不切换、不试启",
    )
    p.set_defaults(func=cmd_install)

    p = sub.add_parser("resume", help="掉电后从持久安装单继续")
    p.add_argument("machine", nargs="?")
    p.set_defaults(func=cmd_resume)

    p = sub.add_parser("boot", help="模拟开机自检并提交 pass/fail 回执")
    p.add_argument("machine", nargs="?")
    p.add_argument("--input", help="可修改的开机请求 JSON；命令行参数优先")
    p.add_argument("--result", choices=["pass", "fail"], default=None)
    p.add_argument("--slot", choices=["a", "b"], help="显式指定模拟开机槽；默认优先试启槽，否则现役槽")
    p.add_argument("--note", default="")
    p.add_argument("--receipt", help="可选：提交外部回执 JSON，而不是由模拟设备生成")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_boot)

    p = sub.add_parser("commit", aliases=["burn-bridge"], help="提高最低代次，不可逆地烧掉回旧版的桥")
    p.add_argument("machine")
    p.add_argument("--by", default="maintainer")
    p.add_argument("--reason", required=True)
    p.add_argument("--required-receipts", type=int, default=2)
    p.add_argument(
        "--accept-early-risk",
        action="store_true",
        help="只有一次连续合格回执时，维护员显式承担第二次自检可能失败的风险",
    )
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_commit)

    p = sub.add_parser("advance-shift", help="前进逻辑班次")
    p.add_argument("--by", type=int, default=1)
    p.set_defaults(func=cmd_advance)

    p = sub.add_parser("reconcile", help="班点到达后强制处理旧代次和滞留试装")
    p.add_argument("--by", default="deadline-policy")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_reconcile)

    p = sub.add_parser("operate", help="登记一次现场操作")
    p.add_argument("machine")
    p.add_argument("--operation", required=True)
    p.add_argument("--by", default="field-staff")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_operate)

    p = sub.add_parser("status", help="显示三机总览")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("show", aliases=["explain", "records"], help="按机器号解释最终启动了什么")
    p.add_argument("machine")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("shifts", help="查询班次时间线，可按机器号过滤")
    p.add_argument("machine", nargs="?")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_shifts)

    p = sub.add_parser("report", help="输出全部 Markdown 记录")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("recall-issue", help="登记按组件字节摘要的召回单（不按代次）")
    p.add_argument("recall_id", nargs="?")
    p.add_argument("--component", help="被召回组件名，如 reader")
    p.add_argument("--digest", action="append", help="被召回组件的字节摘要；可重复")
    p.add_argument("--file", dest="recall_file", help="可修改的召回单 JSON")
    p.add_argument("--by", default=None)
    p.add_argument("--note", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_recall_issue)

    p = sub.add_parser("recall-list", help="列出已登记的召回单")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_recall_list)

    p = sub.add_parser(
        "recall-apply", help="按召回单执行逐机逐槽处置并记录门口服务"
    )
    p.add_argument("recall_id")
    p.add_argument("--by", default="repair-bench")
    p.add_argument("--note", default="")
    p.add_argument("--dry-run", action="store_true", help="只计算处置与接班候选，不落盘")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_recall_apply)

    p = sub.add_parser(
        "recall-dispositions", aliases=["recall-report"], help="只读查看逐机逐槽处置清单"
    )
    p.add_argument("recall_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_recall_dispositions)

    p = sub.add_parser("replace", help="用本机经核验的安全副本接替某召回槽（安全副本接替）")
    p.add_argument("machine")
    p.add_argument("slot", choices=["a", "b"])
    p.add_argument("--recall-id", default=None)
    p.add_argument("--by", default="repair-bench")
    p.add_argument("--note", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_replace)

    p = sub.add_parser("swap-active", help="把在役槽换为一份经核验的未召回包字节")
    p.add_argument("machine")
    p.add_argument("package", help="发布包目录，如 packages/gen6-clean")
    p.add_argument("--by", default="repair-bench")
    p.add_argument("--note", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_swap_active)

    p = sub.add_parser("collect-usable", help="维修台向展厅移交可用机器值守清单")
    p.add_argument("recall_id")
    p.add_argument("--by", default="repair-bench")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_collect_usable)

    p = sub.add_parser("door-assign", help="按真实接线安排某门值守机，可事前锁备机")
    p.add_argument("door")
    p.add_argument("machine")
    p.add_argument("--slot", default="a", choices=["a", "b"])
    p.add_argument("--standby-machine", default=None, help="事前为门位锁定的备机（闲置成本换断线可接班）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_door_assign)

    p = sub.add_parser("door-confirm", help="确认暂停门的备机交接，解除暂停")
    p.add_argument("door")
    p.add_argument("machine", nargs="?")
    p.add_argument("--by", default="exhibition-staff")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_door_confirm)

    p = sub.add_parser("door-unwire", help="撤除某门的替机接线，回到原机")
    p.add_argument("door")
    p.add_argument("--by", default="exhibition-staff")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_door_unwire)

    p = sub.add_parser("door-list", help="查看各门口当前值守与是否在服务")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_door_list)

    p = sub.add_parser("door-query", help="按召回号查回最后有哪些门继续服务")
    p.add_argument("recall_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_door_query)

    p = sub.add_parser("collection-query", help="按召回号查回维修台移交过的可用机器清单")
    p.add_argument("recall_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_collection_query)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.state_dir is None:
        args.state_dir = None  # Store resolves env/default
    try:
        return int(args.func(args) or 0)
    except CtlError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
