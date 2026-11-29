from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from . import controller, witness
from .errors import CtlError, PowerCut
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


# ---------------------------------------------------------------------------
# Witness sealing / borrow window commands
# ---------------------------------------------------------------------------


def _seal_summary(seal: Dict[str, Any]) -> str:
    ev = seal.get("evidence", {})
    if seal["service"] == "clock":
        detail = f"时间范围=[{ev.get('possible_low')}, {ev.get('possible_high')}]"
    else:
        detail = f"前序={ev.get('prev_seal_id') or '（链首）'}"
    return (
        f"{seal['seal_id']} {seal['machine']} {seal['service']} 底片={seal['film_digest'][:18]}… "
        f"开机回执={seal['boot']['receipt_id']} 身份#{seal['boot']['epoch']} {detail}"
    )


def cmd_witness_install(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    calibration = _load_json_file(args.calibration) if args.calibration else None
    record = witness.install_witness(
        store,
        state,
        args.machine,
        service=args.service,
        drift_bound=args.drift_bound,
        drift_unit=args.drift_unit,
        calibration=calibration,
    )
    if args.json:
        _print_json(record)
    else:
        print(f"🔧 {args.machine} 已安装见证头: {record['service']}")
    return 0


def cmd_seal(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    seal = witness.issue_seal(
        store,
        state,
        args.machine,
        film_digest=args.film,
        boot_receipt_id=args.boot_receipt,
        boot_epoch=args.boot_epoch,
        slot=args.slot,
        local_tick=args.local_tick,
        previous_seal_id=args.previous_seal,
        note=args.note or "",
    )
    if args.json:
        _print_json(seal)
    else:
        print(f"🖋️ 已签发封存单: {_seal_summary(seal)}")
    return 0


def cmd_loan_register(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    record = witness.register_loan(
        store,
        state,
        loan_id=args.loan_id,
        film_digest=args.film,
        venue_territories=args.territory,
        note=args.note or "",
    )
    if args.json:
        _print_json(record)
    else:
        print(f"📜 已登记借约 {record['loan_id']}，使用地域={record['venue_territories']}")
    return 0


def cmd_master_register(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    record = witness.register_master(
        store,
        state,
        master_id=args.master_id,
        film_digest=args.film,
        holder=args.holder,
    )
    if args.json:
        _print_json(record)
    else:
        print(f"🗄️ 已登记母版 {record['master_id']}（{record['holder']}）")
    return 0


def cmd_pair_submit(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    pair = witness.submit_pair(
        store,
        state,
        pair_id=args.pair_id,
        seal_a=args.seal_a,
        seal_b=args.seal_b,
        loan_id=args.loan,
        master_id=args.master,
        venue=args.venue,
        arrive_order=args.arrive or None,
        note=args.note or "",
    )
    view = witness.pair_view(state, pair["pair_id"])
    if args.json:
        _print_json(view)
    else:
        _print_pair_view(view)
    return 0


def cmd_pair_resolve(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    witness.resolve_pair(
        store,
        state,
        args.pair_id,
        loan_id=args.loan,
        master_id=args.master,
        decide_by=args.by,
        reason=args.reason or "",
    )
    view = witness.pair_view(state, args.pair_id)
    if args.json:
        _print_json(view)
    else:
        _print_pair_view(view)
    return 0


def cmd_pair_show(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    view = witness.pair_view(state, args.pair_id)
    if args.json:
        _print_json(view)
    else:
        _print_pair_view(view)
    return 0


def cmd_lookup(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    result = witness.lookup(state, args.ident)
    if args.json:
        _print_json(result)
        return 0
    kind = result["kind"]
    if kind == "pair":
        _print_pair_view({k: result[k] for k in (
            "pair_id", "status", "reason", "seals", "machines", "arrival_order",
            "arrival_order_is_evidence", "ordering", "override", "master",
            "borrow_slip", "loan_id", "venue",
        )})
    elif kind == "slip":
        slip = result["slip"]
        print(f"🎫 借用件 {slip['slip_id']}（唯一）")
        print(f"   母版={slip['master_id']} 场馆={slip['venue']} 借约={slip['loan_id']}")
        print(f"   在先={slip['early_machine']}({slip['early_seal']}) 在后={slip['late_machine']}({slip['late_seal']})")
        print(f"   依据: {slip['ordering_reason']}")
        print()
        _print_pair_view(result["pair"])
    else:
        print(_seal_summary(result["seal"]))
    return 0


def cmd_power_loss(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    count = controller.mark_power_loss(store, state, args.machine, note=args.note or "")
    if args.json:
        _print_json({"machine": args.machine, "power_loss_count": count})
    else:
        print(f"⚡ 已记录 {args.machine} 掉电（累计 {count} 次）；开机身份改由持久成功启动台账认定。")
    return 0


def cmd_pair_whatif(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    seals = state.get("seals", {})
    a = seals.get(args.seal_a)
    b = seals.get(args.seal_b)
    if a is None or b is None:
        raise CtlError("封存单不存在")
    decision = witness.evaluate(
        a,
        b,
        seals,
        clock_drift_override=args.clock_drift,
        drop_predecessor=args.drop_predecessor,
    )
    if args.json:
        _print_json(decision)
    else:
        print(f"🧪 反事实证据判定: {decision['earlier']} — {decision['reason']}")
    return 0


def _print_pair_view(view: Dict[str, Any]) -> None:
    status = view["status"]
    icon = {"issued": "✅", "pending": "⏳"}.get(status, "•")
    print(f"{icon} 申领对 {view['pair_id']} 状态={status}")
    print(f"   封存单: {view['seals']}")
    print(f"   收件顺序={view.get('arrival_order') or '-'}（收件顺序不作先后证据）")
    ordering = view.get("ordering") or {}
    if ordering:
        print(f"   证据判定: {ordering.get('earlier')} — {ordering.get('reason')}")
    if view.get("override"):
        print(f"   契约处理: {view['override']['kind']} — {view['override']['reason']}")
    master = view["master"]
    print(f"   母版: {master.get('master_id')} 状态={master.get('status')} 持有={master.get('holder')}")
    if view.get("borrow_slip"):
        print(f"   借用件: {view['borrow_slip']['slip_id']}（唯一）")
    print(f"   结论: {view['reason']}")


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

    # -- witness / sealing ------------------------------------------------
    p = sub.add_parser("witness-install", help="开馆前安装经校验的见证头（钟头或接力头）")
    p.add_argument("machine")
    p.add_argument("--service", required=True, choices=list(witness.SERVICE_TYPES))
    p.add_argument("--drift-bound", type=float, default=2)
    p.add_argument("--drift-unit", default="ticks")
    p.add_argument("--calibration", help="可选：可信校准 JSON")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_witness_install)

    p = sub.add_parser("seal", help="以某次真实成功开机为根签发封存单")
    p.add_argument("machine")
    p.add_argument("--film", required=True, help="底片摘要")
    p.add_argument("--boot-receipt", default=None)
    p.add_argument("--boot-epoch", type=int, default=None)
    p.add_argument("--slot", choices=["a", "b"], default=None)
    p.add_argument("--local-tick", type=float, default=None, help="钟头：自校准以来的本地刻度")
    p.add_argument("--previous-seal", default=None, help="接力头：必须先读到的前一张签收")
    p.add_argument("--note", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_seal)

    # -- borrow window ----------------------------------------------------
    p = sub.add_parser("loan-register", help="登记当期首展借约")
    p.add_argument("loan_id")
    p.add_argument("--film", required=True)
    p.add_argument("--territory", action="append", required=True, help="可重复：允许使用的地域")
    p.add_argument("--note", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_loan_register)

    p = sub.add_parser("master-register", help="登记实际在库母版")
    p.add_argument("master_id")
    p.add_argument("--film", required=True)
    p.add_argument("--holder", default="vault")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_master_register)

    p = sub.add_parser("pair-submit", help="受理两馆独立封存单并尝试签发唯一借用件")
    p.add_argument("pair_id")
    p.add_argument("--seal-a", required=True)
    p.add_argument("--seal-b", required=True)
    p.add_argument("--loan", required=True)
    p.add_argument("--master", required=True)
    p.add_argument("--venue", required=True)
    p.add_argument("--arrive", action="append", help="可重复：馆内实际收件顺序（仅记录，不作证据）")
    p.add_argument("--note", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_pair_submit)

    p = sub.add_parser("pair-resolve", help="有效证据出现后重审未决申领对")
    p.add_argument("pair_id")
    p.add_argument("--loan", default=None)
    p.add_argument("--master", default=None)
    p.add_argument("--by", default=None)
    p.add_argument("--reason", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_pair_resolve)

    p = sub.add_parser("pair-show", help="查看申领对处理结果")
    p.add_argument("pair_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_pair_show)

    p = sub.add_parser("lookup", help="用单个单号查回申领对/借用件/封存单")
    p.add_argument("ident")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_lookup)

    p = sub.add_parser("power-loss", help="记录一次模拟掉电（本地计数可能重头开始）")
    p.add_argument("machine")
    p.add_argument("--note", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_power_loss)

    p = sub.add_parser("pair-whatif", help="不落盘地重算两张封存单的证据判定（契约反事实）")
    p.add_argument("seal_a")
    p.add_argument("seal_b")
    p.add_argument("--clock-drift", type=float, default=None, help="钟头：放宽/收紧校准界限（相对中心）")
    p.add_argument("--drop-predecessor", action="store_true", help="接力头：撤去实际收到的前序签收")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_pair_whatif)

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
