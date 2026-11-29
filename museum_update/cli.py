from __future__ import annotations

import argparse
import json
import secrets
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import controller, transport
from . import receiving as receiving_domain
from .errors import CtlError, PowerCut, TransportError
from .packages import verify_package
from .report import (
    format_all_markdown,
    format_machine_report,
    format_overview,
    format_shift_records,
    shift_rows,
)
from .store import Store
from .transport import (
    BOX_JOINT_SEAL,
    CAP_BAG,
    CAP_BOX,
    PER_BAG_CHAIN,
    BagSpec,
    FreightStore,
)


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


# --------------------------------------------------------------------------- #
# Freight (transport witness + receiving duty store) commands
# --------------------------------------------------------------------------- #


def _freight_store(args: argparse.Namespace) -> FreightStore:
    return FreightStore(args.freight_dir)


def _load_transport(freight: FreightStore) -> Dict[str, Any]:
    try:
        return json.loads(freight.transport_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise CtlError("货运状态未初始化，请先运行 freight-init") from exc


def _load_receiving(freight: FreightStore) -> Dict[str, Any]:
    try:
        return json.loads(freight.receiving_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise CtlError("值班库状态未初始化，请先运行 freight-init") from exc


def cmd_freight_init(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    freight.ensure_dirs()
    if freight.exists() and not args.force:
        raise CtlError(f"货运状态已存在: {freight.transport_path}（--force 可重置）")
    freight.save_transport(transport.initial_transport_state())
    freight.save_receiving(receiving_domain.initial_receiving_state())
    print(f"✅ 货运/值班库状态已初始化: {freight.root}")
    return 0


def cmd_register_vehicle(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    state = _load_transport(freight)
    transport.register_vehicle(
        freight, state, args.vehicle, args.device, secret=secrets.token_hex(16)
    )
    print(f"✅ 车辆 {args.vehicle} 绑定唯一上车见证设备 {args.device}")
    return 0


def cmd_register_station(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    state = _load_transport(freight)
    transport.register_station(
        freight, state, args.station, name=args.name, capability=args.capability
    )
    print(f"✅ 接驳站 {args.station} 能力={args.capability}")
    return 0


def cmd_register_route(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    state = _load_transport(freight)
    stations = [s.strip() for s in args.stations.split(",") if s.strip()]
    transport.register_route(freight, state, args.route, stations)
    print(f"✅ 路线 {args.route}: {' -> '.join(stations)}")
    return 0


def _bag_specs(freight: FreightStore, bag_configs: List[Dict[str, Any]]) -> List[BagSpec]:
    specs: List[BagSpec] = []
    for item in bag_configs:
        approval_path = Path(item["approval_package"])
        if not approval_path.is_absolute():
            approval_path = Path.cwd() / approval_path
        source_dir = Path(item["source_dir"])
        if not source_dir.is_absolute():
            source_dir = Path.cwd() / source_dir
        specs.append(
            BagSpec(
                bag_id=item["bag_id"],
                role=item["role"],
                source_dir=source_dir,
                approval_package=approval_path,
                approval_order_id=item["approval_order_id"],
                files=list(item["files"]),
                source_bag_id=item.get("source_bag_id", ""),
            )
        )
    return specs


def cmd_ship(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    state = _load_transport(freight)
    config = _load_json_file(args.config)
    instrument = BOX_JOINT_SEAL if config["instrument_type"] == "box" else PER_BAG_CHAIN
    consignment = transport.ship_consignment(
        freight,
        state,
        consignment_id=config["consignment_id"],
        instrument_type=instrument,
        vehicle_id=config["vehicle_id"],
        route_id=config["route_id"],
        bag_specs=_bag_specs(freight, config["bags"]),
        seal_designation=config.get("seal_designation"),
    )
    print(
        f"✅ 发运席签发交运件 {consignment['consignment_id']}"
        f"（{'整箱共同责任封交件' if instrument == BOX_JOINT_SEAL else '分袋封运链'}，"
        f"{len(consignment['bags'])} 袋，车 {consignment['vehicle_id']}）"
    )
    return 0


def cmd_handoff(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    state = _load_transport(freight)
    leg = transport.handoff(
        freight,
        state,
        args.consignment,
        withdraw_scope=args.withdraw_scope,
        withdraw_bag_id=args.withdraw_bag,
        reason=args.reason,
    )
    if leg.get("witness") is None or (
        isinstance(leg.get("witness"), dict) and any(v is None for v in leg["witness"].values())
    ):
        print(f"⚠️ 第 {leg['seq']} 程 {leg['station_id']} 完成交接，但对应保护见证已撤（无签名见证）")
    else:
        print(f"✅ 第 {leg['seq']} 程 {leg['station_id']} 合法交接，见证已登记，盘点完整")
    return 0


def cmd_arrive(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    state = _load_transport(freight)
    transport.mark_arrived(freight, state, args.consignment)
    print(f"🚚 交运件 {args.consignment} 抵达目的馆交接点")
    return 0


def cmd_evaluate(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    state = _load_transport(freight)
    result = transport.evaluate_arrival(state, args.consignment)
    if args.json:
        _print_json(result)
        return 0
    print(f"交运件 {args.consignment} 可装机范围评估（仅按运送见证，与字节摘要无关）:")
    for bag_id, decision in result["bag_decisions"].items():
        mark = "可入场" if decision["eligible"] else "封存"
        print(f"- {bag_id}: {mark} — {decision['reason']}")
    return 0


def cmd_register_location(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    state = _load_receiving(freight)
    receiving_domain.register_location(freight, state, args.location, note=args.note)
    print(f"✅ 值班库登记待验库位 {args.location}")
    return 0


def cmd_occupy_location(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    state = _load_receiving(freight)
    receiving_domain.occupy_location(freight, state, args.location, args.reference)
    print(f"🚧 库位 {args.location} 已被其他单 {args.reference} 占用")
    return 0


def cmd_release_location(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    state = _load_receiving(freight)
    receiving_domain.release_location(freight, state, args.location)
    print(f"🔓 库位 {args.location} 已释放")
    return 0


def cmd_register_rule(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    state = _load_receiving(freight)
    roles = [r.strip() for r in args.roles.split(",") if r.strip()]
    receiving_domain.register_assembly_rule(
        freight, state, args.rule, machine_id=args.machine, required_roles=roles, note=args.note
    )
    print(f"✅ 装配规则 {args.rule}（机 {args.machine}）要求角色 {sorted(roles)}")
    return 0


def cmd_receive(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    tstate = _load_transport(freight)
    rstate = _load_receiving(freight)
    record = receiving_domain.receive_consignment(
        freight, tstate, rstate, args.consignment, quarantine_location=args.location
    )
    if record["held"]:
        print(f"🚧 {record['hold_reason']}")
        return 0
    admitted = [b for b, d in record["bag_decisions"].items() if d["eligible"]]
    sealed = [b for b, d in record["bag_decisions"].items() if not d["eligible"]]
    print(f"✅ 值班库收货：入场可装 {admitted or '无'}；封存待验 {sealed or '无'}")
    return 0


def cmd_reprocess(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    tstate = _load_transport(freight)
    rstate = _load_receiving(freight)
    record = receiving_domain.reprocess_after_location_release(
        freight, tstate, rstate, args.consignment
    )
    print(f"✅ 库位释放后重新收取完成（held={record['held']}）")
    return 0


def cmd_book_contract(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    state = _load_receiving(freight)
    roles = [r.strip() for r in args.roles.split(",") if r.strip()]
    contract = receiving_domain.book_contract(
        freight,
        state,
        contract_id=args.contract,
        customer=args.customer,
        machine_id=args.machine,
        assembly_rule_id=args.rule,
        expected_roles=roles,
        note=args.note,
    )
    print(
        f"📝 合同 {args.contract} 取得候选回单 {contract['candidate_receipt_no']}；"
        "候选回单不锁定底盘"
    )
    return 0


def cmd_designate(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    tstate = _load_transport(freight)
    rstate = _load_receiving(freight)
    bag_ids = [b.strip() for b in args.bags.split(",") if b.strip()]
    receiving_domain.designate_combination(
        freight,
        tstate,
        rstate,
        contract_id=args.contract,
        consignment_id=args.consignment,
        bag_ids=bag_ids,
    )
    print(f"🔒 组合 {bag_ids} 已指定给合同 {args.contract}（底盘此刻才锁定）")
    return 0


def cmd_release_failed_trial(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    state = _load_receiving(freight)
    receiving_domain.release_designation_after_failed_trial(freight, state, args.contract)
    print(f"↩️ 合同 {args.contract} 试启失败（未签收），预留已释放，底盘可另行指定")
    return 0


def cmd_make_release_note(args: argparse.Namespace) -> int:
    config = _load_json_file(args.config)
    note = {
        "release_note_id": config["release_note_id"],
        "freight_state_dir": args.freight_dir,
        "consignment_id": config["consignment_id"],
        "bag_ids": list(config["bag_ids"]),
        "contract_id": config.get("contract_id"),
    }
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(note, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"✅ 放行单（装机闸门凭据）已写出: {out}")
    return 0


def cmd_signoff(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    state = _load_receiving(freight)
    note = receiving_domain.signoff(freight, state, release_note_id=args.release_note)
    print(f"🖋️ 试启合格后签收完成，袋 {note['bag_ids']} 已消耗，合同={note.get('contract_id')}")
    return 0


def cmd_void_contract(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    state = _load_receiving(freight)
    receiving_domain.void_contract(freight, state, args.contract, reason=args.reason)
    print(f"🗑️ 合同 {args.contract} 已在签收前作废")
    return 0


def cmd_inventory(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    state = _load_receiving(freight)
    result = receiving_domain.physical_inventory(state)
    if args.json:
        _print_json(result)
        return 0
    print(f"实物盘点：共 {result['total_bags']} 袋")
    for status, bag_ids in result["bags_by_status"].items():
        print(f"- {status} ({len(bag_ids)}): {bag_ids}")
    print("待验库位占用:")
    for loc, ref in result["locations"].items():
        print(f"- {loc}: {ref or '空闲'}")
    return 0


def cmd_waybill(args: argparse.Namespace) -> int:
    freight = _freight_store(args)
    tstate = _load_transport(freight)
    rstate = _load_receiving(freight)
    view = transport.waybill_view(tstate, rstate, args.consignment)
    if args.json:
        _print_json(view)
        return 0
    print(f"运单 {args.consignment}（{view['instrument_type']} / {view['vehicle_id']} / {view['route_id']}）状态={view['status']}")
    print("每一袋处置:")
    for line in view["bags"]:
        print(
            f"- {line['bag_id']} [{line['role']}] 批准={line['approval_order_id']} "
            f"运输={line['transport_status']} 库房={line['store_status']} "
            f"库位={line['location']} 合同={line['contract_id'] or '-'} 处置={line['disposition']}"
        )
    print("可查询时间线:")
    for event in view["timeline"]:
        print(f"- [{event['domain']}/{event['kind']}] {event['message']}")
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

    # ---- freight subcommands: transport witness + receiving store ----
    fp = sub.add_parser("freight-init", help="初始化发运/值班库货运状态")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--force", action="store_true")
    fp.set_defaults(func=cmd_freight_init)

    fp = sub.add_parser("register-vehicle", help="登记车辆与其唯一上车见证设备")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--vehicle", required=True)
    fp.add_argument("--device", required=True)
    fp.set_defaults(func=cmd_register_vehicle)

    fp = sub.add_parser("register-station", help="登记接驳站及其整箱/分袋能力")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--station", required=True)
    fp.add_argument("--name", default="")
    fp.add_argument("--capability", choices=[CAP_BOX, CAP_BAG], required=True)
    fp.set_defaults(func=cmd_register_station)

    fp = sub.add_parser("register-route", help="登记按顺序经过的接驳站路线")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--route", required=True)
    fp.add_argument("--stations", required=True, help="逗号分隔的站号序列")
    fp.set_defaults(func=cmd_register_route)

    fp = sub.add_parser("ship", help="发运席核验批准字节并签发交运件")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--config", required=True, help="交运件 JSON（封装/盘点/封交指定）")
    fp.set_defaults(func=cmd_ship)

    fp = sub.add_parser("handoff", help="在下一接驳站登记合法交接与见证")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--consignment", required=True)
    fp.add_argument("--withdraw-scope", choices=["box", "bag"], default=None)
    fp.add_argument("--withdraw-bag", default=None)
    fp.add_argument("--reason", default="")
    fp.set_defaults(func=cmd_handoff)

    fp = sub.add_parser("arrive", help="交运件走完路线抵达目的馆")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--consignment", required=True)
    fp.set_defaults(func=cmd_arrive)

    fp = sub.add_parser("evaluate", help="按见证链评估每袋可装机范围")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--consignment", required=True)
    fp.add_argument("--json", action="store_true")
    fp.set_defaults(func=cmd_evaluate)

    fp = sub.add_parser("register-location", help="值班库登记到货待验库位")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--location", required=True)
    fp.add_argument("--note", default="")
    fp.set_defaults(func=cmd_register_location)

    fp = sub.add_parser("occupy-location", help="用其他单占用待验库位")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--location", required=True)
    fp.add_argument("--reference", required=True)
    fp.set_defaults(func=cmd_occupy_location)

    fp = sub.add_parser("release-location", help="释放被占用的待验库位")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--location", required=True)
    fp.set_defaults(func=cmd_release_location)

    fp = sub.add_parser("register-rule", help="登记目的机装配规则（所需袋角色）")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--rule", required=True)
    fp.add_argument("--machine", required=True)
    fp.add_argument("--roles", required=True, help="逗号分隔的角色集合")
    fp.add_argument("--note", default="")
    fp.set_defaults(func=cmd_register_rule)

    fp = sub.add_parser("receive", help="值班库凭实物见证和库位规则收货/封存")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--consignment", required=True)
    fp.add_argument("--location", required=True)
    fp.set_defaults(func=cmd_receive)

    fp = sub.add_parser("reprocess", help="库位释放后重新收取被封存的夜到件")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--consignment", required=True)
    fp.set_defaults(func=cmd_reprocess)

    fp = sub.add_parser("book-contract", help="登记合同候选回单（不锁定底盘）")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--contract", required=True)
    fp.add_argument("--customer", required=True)
    fp.add_argument("--machine", required=True)
    fp.add_argument("--rule", required=True)
    fp.add_argument("--roles", required=True)
    fp.add_argument("--note", default="")
    fp.set_defaults(func=cmd_book_contract)

    fp = sub.add_parser("designate", help="到货席把验证过的组合指定给一家合同")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--contract", required=True)
    fp.add_argument("--consignment", required=True)
    fp.add_argument("--bags", required=True, help="逗号分隔的袋号集合")
    fp.set_defaults(func=cmd_designate)

    fp = sub.add_parser("release-failed-trial", help="试启失败未签收时释放合同预留")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--contract", required=True)
    fp.set_defaults(func=cmd_release_failed_trial)

    fp = sub.add_parser("make-release-note", help="生成装机闸门放行单 JSON")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--config", required=True)
    fp.add_argument("--output", required=True)
    fp.set_defaults(func=cmd_make_release_note)

    fp = sub.add_parser("signoff", help="实际装机试启合格后签收并消耗实物袋")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--release-note", required=True)
    fp.set_defaults(func=cmd_signoff)

    fp = sub.add_parser("void-contract", help="签收前作废合同（已签收合同拒绝作废）")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--contract", required=True)
    fp.add_argument("--reason", required=True)
    fp.set_defaults(func=cmd_void_contract)

    fp = sub.add_parser("inventory", help="值班库实物盘点")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--json", action="store_true")
    fp.set_defaults(func=cmd_inventory)

    fp = sub.add_parser("waybill", help="货主凭运单查询每一袋的处置")
    fp.add_argument("--freight-dir", required=True)
    fp.add_argument("--consignment", required=True)
    fp.add_argument("--json", action="store_true")
    fp.set_defaults(func=cmd_waybill)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.state_dir is None:
        args.state_dir = None  # Store resolves env/default
    try:
        return int(args.func(args) or 0)
    except (CtlError, TransportError) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
