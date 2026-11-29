from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from . import controller
from . import business
from . import catalog as catalog_mod
from .errors import CatalogError, CtlError, PowerCut
from .packages import verify_package
from .report import (
    format_all_markdown,
    format_machine_report,
    format_overview,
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
        )
    except PowerCut as cut:
        print(f"⚡ 模拟掉电发生在持久化阶段 `{cut.phase}` 之后；进度已落盘。")
        print(f"   重新上电后运行: python -m museum_update --state-dir {store.root} resume")
        return cut.exit_code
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


# --------------------------------------------------------------------------
# 现场业务数据（目录代次、合同、权威介质、订单签回）
# --------------------------------------------------------------------------


def _load_business(store: Store):
    try:
        return business.BusinessStore(store), business.BusinessStore(store).load()
    except FileNotFoundError as exc:
        raise CtlError(str(exc)) from exc


def _entry_arg(args: argparse.Namespace) -> catalog_mod.CatalogEntry:
    import json as _json

    extensions = {}
    if args.extension:
        for pair in args.extension:
            if "=" not in pair:
                raise CtlError(f"--extension 需要 key=value 形式: {pair}")
            key, value = pair.split("=", 1)
            try:
                extensions[key] = _json.loads(value)
            except _json.JSONDecodeError:
                extensions[key] = value
    return catalog_mod.CatalogEntry(
        catalog_id=args.catalog_id,
        title=args.title or args.catalog_id,
        access=args.access,
        extensions=extensions,
    )


def cmd_catalog_init(args: argparse.Namespace) -> int:
    store = _store(args)
    entries = [
        catalog_mod.CatalogEntry(c.catalog_id, c.title or c.catalog_id, c.access, c.extensions)
        for c in (args.entry or [])
    ]
    state = business.initialize_business(
        store, force=args.force, contract=args.contract, initial_entries=entries
    )
    if args.json:
        _print_json({"contract": state["contract"], "entries": state["catalog"]})
    else:
        print(f"✅ 现场业务数据已初始化：合同={state['contract']}，唯一权威=五代兼容簿")
        print(f"   展目数={len(state['catalog'])}；权威指针: {store.root / 'media' / 'authority.json'}")
    return 0


def cmd_catalog_add(args: argparse.Namespace) -> int:
    store = _store(args)
    _, bstate = _load_business(store)
    entry = _entry_arg(args)
    business.add_or_update_entry(store, bstate, entry)
    if args.json:
        _print_json(entry.to_generic_dict())
    else:
        print(f"✅ 目录已登记/更新: {entry.catalog_id} access={entry.access}")
    return 0


def cmd_seat_reassign(args: argparse.Namespace) -> int:
    store = _store(args)
    _, bstate = _load_business(store)
    seat = business.reassign_seat(store, bstate, args.seat, args.seat_class)
    if args.json:
        _print_json(seat)
    else:
        print(f"✅ 席位 {args.seat} 现身份={seat['seat_class']}（活动槽未改动）")
    return 0


def cmd_trial_prepare(args: argparse.Namespace) -> int:
    store = _store(args)
    _, bstate = _load_business(store)
    digest = business.prepare_trial_ledger(store, bstate)
    if args.json:
        _print_json({"ledger": "v6", "digest": digest})
    else:
        print(f"🧪 六代新制簿已写出供试运行（权威未切换）: {digest}")
    return 0


def cmd_trial_read(args: argparse.Namespace) -> int:
    store = _store(args)
    _, bstate = _load_business(store)
    record = business.trial_read(
        store,
        bstate,
        machine_id=args.machine,
        catalog_id=args.catalog_id,
        seat_id=args.seat,
    )
    if args.json:
        _print_json(record)
    else:
        print(
            f"🧪 试运行仅显示: {record['catalog_id']} → {record['seat_id']} "
            f"判定={record['decision']}（未转正，无签回单）"
        )
    return 0


def cmd_order_place(args: argparse.Namespace) -> int:
    store = _store(args)
    _, bstate = _load_business(store)
    record = business.place_order(
        store,
        bstate,
        order_id=args.order_id,
        machine_id=args.machine,
        catalog_id=args.catalog_id,
        seat_id=args.seat,
    )
    if args.json:
        _print_json(record)
        return 0
    if record["status"] == business.FULFILLED:
        print(
            f"✅ 订单 {args.order_id} 已兑现：{record['receipt_id']} "
            f"{record['catalog_id']} → {record['seat_id']}（{record['running_generation']}代程序/"
            f"{record['authority_generation']}代权威）"
        )
    else:
        print(f"🚫 订单 {args.order_id} 未承接: {record['reason']}")
    return 0


def cmd_order_show(args: argparse.Namespace) -> int:
    store = _store(args)
    _, bstate = _load_business(store)
    record = business.get_order(bstate, args.order_id)
    _print_json(record)
    return 0


def cmd_promote(args: argparse.Namespace) -> int:
    store = _store(args)
    _, bstate = _load_business(store)
    try:
        promo = business.promote_authority(
            store,
            bstate,
            scheme=args.scheme,
            power_loss_after=args.power_loss_after,
        )
    except PowerCut as cut:
        print(f"⚡ 模拟掉电发生在权威交接阶段 `{cut.phase}` 之后；旧权威仍有效，进度已落盘。")
        print(f"   重新上电后运行: python -m museum_update --state-dir {store.root} catalog-resume")
        return cut.exit_code
    if args.json:
        _print_json(promo)
    else:
        snap = business.authority_snapshot(store)
        print(f"✅ 交接阶段={promo['phase']}；当前唯一权威={snap['medium_id']}（{snap['ledger_generation']}代）")
    return 0


def cmd_catalog_resume(args: argparse.Namespace) -> int:
    store = _store(args)
    _, bstate = _load_business(store)
    promo = business.resume_promotion(store, bstate)
    snap = business.authority_snapshot(store)
    if args.json:
        _print_json({"promotion": promo, "authority": snap})
    else:
        print(f"🔁 掉电恢复后交接阶段={promo['phase']}；唯一权威={snap['medium_id']}（{snap['ledger_generation']}代）")
    return 0


def cmd_authority_show(args: argparse.Namespace) -> int:
    store = _store(args)
    snap = business.authority_snapshot(store)
    _print_json(snap)
    return 0


def cmd_offline_view(args: argparse.Namespace) -> int:
    store = _store(args)
    _, bstate = _load_business(store)
    view = business.offline_view(
        store, bstate, machine_id=args.machine, catalog_id=args.catalog_id
    )
    if args.json:
        _print_json(view)
    else:
        flag = "可读" if view["readable"] else "密封不可读（失败关闭）"
        print(
            f"🔌 离线读取: {view['machine']}（{view['running_generation']}代程序）拿走 "
            f"{view['authority_medium']} → {view['catalog_id']} {flag}"
        )
    return 0


def cmd_export_v5(args: argparse.Namespace) -> int:
    store = _store(args)
    _, bstate = _load_business(store)
    try:
        payload = business.export_v5_equivalent(store, bstate)
    except CatalogError as exc:
        raise CtlError(str(exc)) from exc
    _print_json(payload)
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

    # --- 现场业务数据：目录代次、合同、权威介质、订单签回 -----------------
    p = sub.add_parser("catalog-init", help="初始化现场目录与服务合同，五代兼容簿成为唯一权威")
    p.add_argument("--force", action="store_true")
    p.add_argument(
        "--contract",
        choices=[business.ROLLBACK_SAFE, business.NEW_LEDGER],
        default=business.ROLLBACK_SAFE,
        help="客户下单前必须选定的服务路线",
    )
    p.add_argument(
        "--entry",
        action="append",
        type=_parse_entry_spec,
        help="初始展目，格式 catalog_id:access[:标题]，可重复",
    )
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_catalog_init)

    p = sub.add_parser("catalog-add", help="新增或更新一条目录展目（含六代馆内阅览状态）")
    p.add_argument("catalog_id")
    p.add_argument("--access", required=True, choices=sorted(catalog_mod.GEN6_STATES))
    p.add_argument("--title", default=None)
    p.add_argument("--extension", action="append", help="六代自定义扩展 key=value，可重复；五代忽略")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_catalog_add)

    p = sub.add_parser("seat-reassign", help="独立改变客户席号身份，不触碰活动槽")
    p.add_argument("seat")
    p.add_argument("seat_class", choices=[catalog_mod.SEAT_IN_HOUSE, catalog_mod.SEAT_LENDING])
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_seat_reassign)

    p = sub.add_parser("trial-prepare", help="把六代新制簿写到介质供试运行显示；权威不切换")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_trial_prepare)

    p = sub.add_parser("trial-read", help="六代试运行里仅显示，不产生真实签回单")
    p.add_argument("machine")
    p.add_argument("catalog_id")
    p.add_argument("seat")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_trial_read)

    p = sub.add_parser("order-place", help="从正常业务入口下单，按已选合同承接或明确未承接")
    p.add_argument("order_id")
    p.add_argument("machine")
    p.add_argument("catalog_id")
    p.add_argument("seat")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_order_place)

    p = sub.add_parser("order-show", help="按订单号查真实签回单/拒办留痕（不凭当前程序代号推定）")
    p.add_argument("order_id")
    p.set_defaults(func=cmd_order_show)

    p = sub.add_parser("promote", help="权威介质交接（转账），支持分阶段掉电注入")
    p.add_argument("scheme", choices=[business.ROLLBACK_SAFE, business.NEW_LEDGER])
    p.add_argument(
        "--power-loss-after",
        choices=[
            business.PHASE_PREPARED,
            business.PHASE_G6_WRITTEN,
            business.PHASE_V5_FROZEN,
        ],
    )
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_promote)

    p = sub.add_parser("catalog-resume", help="权威交接掉电重开后按持久阶段接续")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_catalog_resume)

    p = sub.add_parser("authority-show", help="查看当前唯一权威介质指针")
    p.set_defaults(func=cmd_authority_show)

    p = sub.add_parser("offline-view", help="模拟工作台断网拿走权威介质、按自身程序代次读取")
    p.add_argument("machine")
    p.add_argument("catalog_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_offline_view)

    p = sub.add_parser("export-v5", help="请求一份自称等效的五代账簿；含馆内阅览时拒绝")
    p.set_defaults(func=cmd_export_v5)
    return parser


def _parse_entry_spec(spec: str) -> argparse.Namespace:
    parts = spec.split(":", 2)
    if len(parts) < 2:
        raise argparse.ArgumentTypeError(
            f"展目格式应为 catalog_id:access[:标题]，得到 {spec!r}"
        )
    catalog_id, access = parts[0], parts[1]
    title = parts[2] if len(parts) == 3 else catalog_id
    if access not in catalog_mod.GEN6_STATES:
        raise argparse.ArgumentTypeError(f"未知访问状态 {access!r}，可选 {sorted(catalog_mod.GEN6_STATES)}")
    return argparse.Namespace(catalog_id=catalog_id, access=access, title=title, extensions={})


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
