from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from . import controller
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

    _add_transit_parsers(sub)
    return parser


def _add_transit_parsers(sub: Any) -> None:
    from . import transit as T

    def _route(value: str) -> list[str]:
        return [b.strip() for b in value.split(",") if b.strip()]

    p = sub.add_parser("transit-vocab", help="查看或设置分馆权限词表")
    p.add_argument("machine", help="M1/M2/M3")
    p.add_argument("vocabulary", nargs="?", choices=sorted(T.VOCABULARIES))
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_transit_vocab)

    p = sub.add_parser("transit-scope", help="不建单预查路径各段可承认用途")
    p.add_argument("--route", default="甲,乙,丙")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_transit_scope)

    p = sub.add_parser("transit-registry", help="发布/导出各馆词表与验证密钥登记簿")
    p.add_argument("--out", help="导出 JSON 供相邻机构离线核验")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_transit_registry)

    p = sub.add_parser("transit-recognize", help="按真实开机状态签出权限承认件")
    p.add_argument("--request", required=True)
    p.add_argument("--purpose", required=True, choices=T.ALL_USES)
    p.add_argument("--route", default="甲,乙,丙")
    p.add_argument("--refuse-reason", default="")
    p.add_argument("--out", help="写出承认件 JSON")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_transit_recognize)

    p = sub.add_parser("transit-verify", help="用登记簿离线核验承认件")
    p.add_argument("artefact")
    p.add_argument("--registry")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_transit_verify)

    p = sub.add_parser("transit-ticket", help="三方共同签核最窄共同票")
    p.add_argument("--ticket", required=True)
    p.add_argument("--purpose", default=T.READ_IN_PERSON, choices=T.ALL_USES)
    p.add_argument("--route", default="甲,乙,丙")
    p.add_argument("--signers", default="M1,M2,M3")
    p.add_argument("--version", default=None)
    p.add_argument("--out", help="写出票据 JSON")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_transit_ticket)

    p = sub.add_parser("transit-add-purpose", help="当日补进用途（须重新三方签票）")
    p.add_argument("--ticket", required=True)
    p.add_argument("--purpose", required=True, choices=T.ALL_USES)
    p.add_argument("--signers", default="M1,M2,M3")
    p.add_argument("--version", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_transit_add_purpose)

    p = sub.add_parser("transit-deliver", help="丙核完真实链后出件或给拒领回单")
    p.add_argument("--delivery", required=True)
    p.add_argument("--request", required=True)
    p.add_argument("--purpose", required=True, choices=T.ALL_USES)
    p.add_argument("--route", default="甲,乙,丙")
    p.add_argument("--via", choices=["joint-ticket", "leg-declarations"], required=True)
    p.add_argument("--ticket", default=None)
    p.add_argument("--ticket-version", default=None)
    p.add_argument("--customer", default=None)
    p.add_argument("--copy-serial", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_transit_deliver)

    p = sub.add_parser("transit-leg-declare", help="某段按现行词表出具受限声明")
    p.add_argument("--request", required=True)
    p.add_argument("--branch", required=True, choices=list(T.BRANCH_TO_MACHINE))
    p.add_argument("--purpose", required=True, choices=T.ALL_USES)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--offline", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_transit_leg_declare)

    p = sub.add_parser("transit-delegation", help="设置客户委托（持件人）")
    p.add_argument("--branch", required=True, choices=list(T.BRANCH_TO_MACHINE))
    p.add_argument("--customer", required=True)
    p.add_argument("--revoke", action="store_true")
    p.add_argument("--scope", default=T.HAND_APPROVED_COPY)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_transit_delegation)

    p = sub.add_parser("transit-contest", help="一份副本多份请求的交付交错判定")
    p.add_argument("--copy", required=True)
    p.add_argument("--claim", action="append", default=[], help="service:purpose:arrived[:signed_at]")
    p.add_argument("--onsite", default=None, help="无争议现场播放单的 service 名称")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_transit_contest)

    p = sub.add_parser("transit-audit", help="导出提请核验/交付的独立审计记录")
    p.add_argument("--out", help="写出 JSON 或 Markdown（按扩展名）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_transit_audit)

    p = sub.add_parser("transit-classify", help="按真实回退地板辨别某请求是否已失效")
    p.add_argument("--service", required=True)
    p.add_argument("--arrived", required=True,
                   choices=[T.CLAIM_PENDING, T.CLAIM_EVIDENCE, T.CLAIM_SIGNED, T.CLAIM_EXPIRED])
    p.add_argument("--generation", type=int, required=True)
    p.add_argument("--purpose", default=T.CLAIM_COPY, choices=[T.CLAIM_COPY, T.CLAIM_PLAY])
    p.add_argument("--branch", default="乙", choices=list(T.BRANCH_TO_MACHINE))
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_transit_classify)


def _load_transit_state(args: argparse.Namespace):
    from . import transit as T

    store = _store(args)
    state = _load_state(store)
    T.ensure_transit(state)
    return store, state


def _write_out(path: str, value: Any) -> None:
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def cmd_transit_vocab(args: argparse.Namespace) -> int:
    from . import transit as T

    store, state = _load_transit_state(args)
    if args.vocabulary:
        rec = T.set_machine_vocabulary(state, args.machine, args.vocabulary)
        store.save(state)
        if args.json:
            _print_json(rec)
        else:
            print(f"✅ {args.machine} 词表设为 {args.vocabulary}（epoch {rec['epoch']}，用途 {T.VOCABULARIES[args.vocabulary]['uses']}）")
        return 0
    vision = T.machine_vision(state, args.machine)
    if args.json:
        _print_json(vision)
    else:
        print(f"{args.machine} 词表={vision['vocabulary']}（epoch {vision['vocabulary_epoch']}）用途={vision['vocabulary_uses']}")
    return 0


def cmd_transit_scope(args: argparse.Namespace) -> int:
    from . import transit as T

    store, state = _load_transit_state(args)
    route = [b.strip() for b in args.route.split(",") if b.strip()]
    scope = T.path_scope(state, route)
    if args.json:
        _print_json(scope)
    else:
        for leg in scope["legs"]:
            print(f"- {leg['branch']}（{leg['machine']}）{leg['observation']} 可承认={leg['recognizable_labels']}")
        print(f"路径可委托交集: {scope['delegable_labels'] or '（无）'}  范围摘要={scope['scope_digest'][:24]}…")
        print(scope["note"])
    return 0


def cmd_transit_registry(args: argparse.Namespace) -> int:
    from . import transit as T

    store, state = _load_transit_state(args)
    registry = T.publish_registry(state)
    store.save(state)
    if args.out:
        _write_out(args.out, registry)
    if args.json:
        _print_json(registry)
    else:
        for mid, entry in registry.items():
            print(f"- {entry['branch']} {mid}: 词表={entry['vocabulary']} epoch={entry['epoch']} 用途={entry['uses']} 指纹={entry['fingerprint'][:16]}…")
        if args.out:
            print(f"已导出登记簿: {args.out}")
    return 0


def cmd_transit_recognize(args: argparse.Namespace) -> int:
    from . import transit as T

    store, state = _load_transit_state(args)
    route = [b.strip() for b in args.route.split(",") if b.strip()]
    artefact = T.make_recognition(
        state, request_id=args.request, route=route, purpose=args.purpose,
        refuse_reason=args.refuse_reason,
    )
    store.save(state)
    if args.out:
        _write_out(args.out, artefact)
    if args.json:
        _print_json(artefact)
    else:
        print(f"已签出承认件 {args.request}，可委托={artefact['delegable_scope']}，该用途支持={artefact['purpose_supported']}")
        if args.out:
            print(f"写出: {args.out}")
    return 0


def cmd_transit_verify(args: argparse.Namespace) -> int:
    from . import transit as T

    artefact = _load_json_file(args.artefact)
    registry = _load_json_file(args.registry) if args.registry else None
    if registry is None:
        _, state = _load_transit_state(args)
    else:
        state = None
    result = T.verify_recognition(state, artefact, registry=registry)
    if args.json:
        _print_json(result)
    else:
        print(("✅ 承认件可独立核验" if result["ok"] else "❌ 承认件不可核验"))
        for p in result["problems"]:
            print(f"   - {p}")
        print(f"重算可委托={result['recomputed_delegable_scope']} 用途={result['purpose']} 支持={result['purpose_supported']}")
    return 0 if result["ok"] else 2


def cmd_transit_ticket(args: argparse.Namespace) -> int:
    from . import transit as T

    store, state = _load_transit_state(args)
    route = [b.strip() for b in args.route.split(",") if b.strip()]
    signers = [s.strip() for s in args.signers.split(",") if s.strip()]
    try:
        ticket = T.create_joint_ticket(
            state, ticket_id=args.ticket, route=route, signers=signers,
            purpose=args.purpose, version=args.version,
        )
    except ValueError as exc:
        raise CtlError(str(exc)) from exc
    store.save(state)
    if args.out:
        _write_out(args.out, ticket)
    if args.json:
        _print_json(ticket)
    else:
        print(f"✅ 共同票 {ticket['ticket_id']} 已三方签核，冻结用途={ticket['purpose']} 版本={ticket['version']}")
        print(f"   签票时范围={ticket['delegable_scope_at_signing']} 范围摘要={ticket['scope_digest_at_signing'][:24]}…")
        if args.out:
            print(f"   写出: {args.out}")
    return 0


def cmd_transit_add_purpose(args: argparse.Namespace) -> int:
    from . import transit as T

    store, state = _load_transit_state(args)
    signers = [s.strip() for s in args.signers.split(",") if s.strip()]
    try:
        ticket = T.add_joint_purpose(
            state, ticket_id=args.ticket, purpose=args.purpose,
            signers=signers, new_version=args.version,
        )
    except ValueError as exc:
        raise CtlError(str(exc)) from exc
    store.save(state)
    if args.json:
        _print_json(ticket)
    else:
        print(f"✅ 用途 {args.purpose} 已补入并重新三方签票，新版本={ticket['version']}")
    return 0


def cmd_transit_deliver(args: argparse.Namespace) -> int:
    from . import transit as T

    store, state = _load_transit_state(args)
    route = [b.strip() for b in args.route.split(",") if b.strip()]
    if args.copy_serial:
        T.stock_escrow_copy(state, delivery_id=args.delivery, request_id=args.request, copy_serial=args.copy_serial)
    evidence: Dict[str, Any] = {"via": args.via}
    if args.ticket:
        evidence["ticket_id"] = args.ticket
        evidence["ticket_version"] = args.ticket_version
    result = T.final_chain_check(
        state, delivery_id=args.delivery, request_id=args.request, route=route,
        purpose=args.purpose, evidence=evidence, customer=args.customer,
    )
    store.save(state)
    if args.json:
        _print_json(result)
    else:
        rec = result["record"]
        if result["status"] == "delivered":
            print(f"✅ 丙已出有声文件，交付给 {result['released']['released_to']}（用途 {rec['purpose_label']}）")
        else:
            print(f"⛔ 丙给拒领回单 {rec['delivery_id']}：")
            for p in rec["problems"]:
                print(f"   - {p}")
    return 0 if result["status"] == "delivered" else 2


def cmd_transit_leg_declare(args: argparse.Namespace) -> int:
    from . import transit as T

    store, state = _load_transit_state(args)
    try:
        decl = T.declare_leg(
            state, request_id=args.request, branch=args.branch, purpose=args.purpose,
            leg_index=args.index, desk_online=not args.offline,
        )
    except ValueError as exc:
        raise CtlError(str(exc)) from exc
    store.save(state)
    if args.json:
        _print_json(decl)
    else:
        print(f"✅ {args.branch} 已出具受限声明（支持={decl['supported']}，用途={decl['restricted_uses']}）")
    return 0


def cmd_transit_delegation(args: argparse.Namespace) -> int:
    from . import transit as T

    store, state = _load_transit_state(args)
    rec = T.set_delegation(
        state, branch=args.branch, customer=args.customer, active=not args.revoke,
        scope=[s.strip() for s in args.scope.split(",") if s.strip()],
    )
    store.save(state)
    if args.json:
        _print_json(rec)
    else:
        print(f"{args.branch} 对客户 {args.customer} 的委托 active={rec['active']} 范围={rec['scope']}")
    return 0


def cmd_transit_contest(args: argparse.Namespace) -> int:
    from . import transit as T

    store, state = _load_transit_state(args)
    claims = []
    for spec in args.claim:
        parts = spec.split(":")
        service = parts[0]
        purpose = parts[1] if len(parts) > 1 else T.CLAIM_COPY
        arrived = parts[2] if len(parts) > 2 else T.CLAIM_PENDING
        signed_at = int(parts[3]) if len(parts) > 3 else 0
        claim = {"service": service, "purpose": purpose, "arrived": arrived, "signed_at": signed_at}
        if args.onsite and service == args.onsite:
            claim["has_on_site_order"] = True
        claims.append(claim)
    result = T.contest_copy(state, copy_label=args.copy, claims=claims)
    store.save(state)
    if args.json:
        _print_json(result)
    else:
        print(f"副本 {args.copy}: {result['status']}  交付给={result['released_to']}")
        for f in result.get("frozen", []):
            print(f"   - 冻结 {f['service']}：{f['reason']}")
        if result.get("onsite_settled"):
            print(f"   - 现场结算 {result['onsite_settled']}")
    return 0


def _transit_audit_markdown(state: Dict[str, Any]) -> str:
    transit = state.get("transit", {})
    lines = ["# 跨馆通行单权限承认与交付记录", ""]
    lines.append("## 各馆词表与真实运行")
    lines.append("")
    for mid, v in transit.get("vocabularies", {}).items():
        from . import transit as T

        vision = T.machine_vision(state, mid)
        lines.append(
            f"- {T.BRANCHES[mid]['name']} {mid}: 第 {vision['generation']} 代, 词表={v['name']}"
            f"(epoch {v['epoch']}), 运行={vision['running']}, 可承认={vision['effective_uses']}"
        )
    lines.append("")
    lines.append("## 共同票")
    for tid, ticket in transit.get("tickets", {}).items():
        lines.append(
            f"- {tid}: 用途={ticket['purpose']} 版本={ticket['version']} "
            f"签票时范围={ticket.get('delegable_scope_at_signing')}"
        )
    lines.append("")
    lines.append("## 承认件")
    for rid, rec in transit.get("recognitions", {}).items():
        lines.append(
            f"- {rid}: 用途={rec['purpose']} 可委托={rec['delegable_scope']} "
            f"支持={rec['purpose_supported']} 签名方={rec['signer']}"
        )
    lines.append("")
    lines.append("## 交付/拒领回单")
    for did, dl in transit.get("deliveries", {}).items():
        lines.append(f"- {did} [{dl['status']}]: 用途={dl['purpose']} 问题={dl['problems']}")
    lines.append("")
    lines.append("## 副本交错")
    for cid, res in transit.get("contested_copies", {}).items():
        lines.append(f"- {cid}: {res['status']} 交付给={res.get('released_to')} 冻结={res.get('frozen')}")
    lines.append("")
    lines.append("## 审计时间线")
    for ev in transit.get("audit", []):
        lines.append(f"- #{ev['seq']} [{ev['kind']}] {ev['message']}")
    return "\n".join(lines) + "\n"


def cmd_transit_audit(args: argparse.Namespace) -> int:
    store, state = _load_transit_state(args)
    transit = state["transit"]
    if args.out and args.out.endswith(".md"):
        Path(args.out).write_text(_transit_audit_markdown(state), encoding="utf-8")
    elif args.out:
        _write_out(args.out, transit)
    if args.json:
        _print_json(transit)
    else:
        print(_transit_audit_markdown(state))
        if args.out:
            print(f"已写出: {args.out}")
    return 0


def cmd_transit_classify(args: argparse.Namespace) -> int:
    from . import transit as T

    store, state = _load_transit_state(args)
    result = T.classify_claim(
        state, service=args.service, arrived=args.arrived,
        generation=args.generation, purpose=args.purpose, machine_branch=args.branch,
    )
    if args.json:
        _print_json(result)
    else:
        print(f"{args.service} 按真实地板归类为 {result['arrived']}（申报代次 {args.generation}）")
    return 0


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
