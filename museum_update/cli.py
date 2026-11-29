from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from . import controller, tickets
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
# 读档票 / 断电接班
# ---------------------------------------------------------------------------

def _claim_from_args(args: argparse.Namespace) -> Dict[str, Any]:
    if args.claim_file:
        claim = _load_json_file(args.claim_file)
    else:
        claim = {"kind": args.claim_kind}
        if args.paper_secret is not None:
            claim["paper_secret"] = args.paper_secret
        if args.witness_secret is not None:
            claim["witness_secret"] = args.witness_secret
        if args.holder is not None:
            claim["holder"] = args.holder
    return claim


def cmd_ticket_open(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    try:
        record = tickets.open_ticket_order(
            store,
            state,
            args.machine,
            archive_ref=args.archive_ref,
            policy=args.policy,
            content_digest=args.content_digest,
            holder=args.holder,
            custodian_consent=args.custodian_consent,
            order_id=args.order_id,
            power_loss_after=args.power_loss_after,
        )
    except PowerCut as cut:
        print(f"⚡ 模拟掉电发生在读档阶段 `{cut.phase}` 之后；单据已落盘。")
        print(f"   重新上电后运行: python -m museum_update --state-dir {store.root} ticket-resume")
        return cut.exit_code
    if args.json:
        _print_json({k: record[k] for k in ("order_id", "policy", "stage", "machine", "archive_ref")})
    else:
        print(f"🎫 读档单 {record['order_id']}（{record['policy']}）已登记于 {record['machine']}，阶段={record['stage']}")
    return 0


def cmd_ticket_print(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    try:
        ticket = tickets.print_ticket(
            store, state, args.order_id, power_loss_after=args.power_loss_after
        )
    except PowerCut as cut:
        print(f"⚡ 模拟掉电发生在 `{cut.phase}` 之后；打印事实已落盘，取件仍待见证。")
        return cut.exit_code
    out = {k: ticket[k] for k in ("ticket_no", "order_id", "slot", "generation", "print_confirm", "valid")}
    out["paper_secret"] = ticket["paper_secret"]
    if args.json:
        _print_json(out)
    else:
        print(f"🖨️  {ticket['ticket_no']} 已由 {ticket['slot']} 槽第{ticket['generation']}代吐出；确认缺失，纸秘={ticket['paper_secret'][:12]}…")
    return 0


def cmd_ticket_pickup(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    pickup, transient = tickets.record_pickup(
        store,
        state,
        args.order_id,
        taken=args.taken,
        witness_known=not args.witness_unknown,
        by=args.by,
    )
    out = {"fact": pickup["fact"], "witness": pickup.get("witness")}
    if transient:
        out["self_witness_secret"] = transient
    if args.json:
        _print_json(out)
    else:
        extra = f"，自持见证秘密={transient}" if transient else ""
        print(f"✅ {args.order_id} 取件事实={pickup['fact']}{extra}")
    return 0


def cmd_ticket_amend(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    if args.to_unknown:
        pickup, _secret = tickets.amend_pickup_evidence(
            store, state, args.order_id, witness_known=False, by=args.by
        )
    elif args.restore:
        pickup, _secret = tickets.amend_pickup_evidence(
            store, state, args.order_id, witness_known=True, taken=args.taken, by=args.by
        )
    else:
        if args.consent is None:
            raise CtlError("修改受托范围必须显式给 --consent 或 --no-consent")
        scope = tickets.amend_custodian_scope(
            store, state, args.order_id, consent=args.consent, by=args.by
        )
        if args.json:
            _print_json(scope)
        else:
            print(f"🔒 {args.order_id} 受托许可={scope['holder_consent']}")
        return 0
    if args.json:
        _print_json(pickup)
    else:
        print(f"🔁 {args.order_id} 原交认定修正为 {pickup['fact']}")
    return 0


def cmd_ticket_handover(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    material = tickets.close_shift_for_handover(store, state, args.machine)
    if args.json:
        _print_json(material)
    else:
        if not material:
            print(f"{args.machine} 没有未结清读档单。")
        for item in material:
            print(
                f"- {item['order_id']} ({item['policy']}) 原设备={item['origin_machine']} "
                f"出票槽={item['printed_path']['slot'] if item['printed_path'] else '-'} "
                f"取件={item['pickup_fact']} 核销={item['redeem_state']} 阶段={item['stage']}"
            )
    return 0


def cmd_ticket_resume(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    order_ids = tickets.resume_ticket_pending(store, state)
    if args.json:
        _print_json({"resumed": order_ids})
    else:
        if not order_ids:
            print("没有掉电后待接续的读档单。")
        for oid in order_ids:
            print(f"🔁 {oid} 已按持久证据转入接班台")
    return 0


def cmd_ticket_redeem(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    event = tickets.receive_redeem_message(
        store, state, args.ticket_no, result=args.result, source_window=args.source
    )
    if args.json:
        _print_json(event)
    else:
        print(f"📨 {args.ticket_no} 核销消息={args.result}（{args.source}）已追加，历史交付不变")
    return 0


def cmd_ticket_stub(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    claim = _claim_from_args(args)
    try:
        stub = tickets.issue_history_stub(store, state, args.order_id, claim=claim, by=args.by)
    except tickets.TicketError as exc:
        print(f"拒绝: {exc}", file=sys.stderr)
        return 2
    if args.json:
        _print_json(stub)
    else:
        print(f"📄 历史存根 {stub['stub_no']}（grants_redemption=False）依据={stub['basis']}")
    return 0


def cmd_ticket_exchange(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    claim = _claim_from_args(args)
    try:
        ticket = tickets.exchange_ticket(
            store,
            state,
            args.order_id,
            claim=claim,
            by=args.by,
            power_loss_after=args.power_loss_after,
        )
    except PowerCut as cut:
        print(f"⚡ 模拟掉电发生在换号阶段 `{cut.phase}`：旧号已作废落盘，新号未生成。")
        print(f"   重新上电后运行 ticket-resume，再用同一订单号 ticket-exchange 续做。")
        return cut.exit_code
    out = {k: ticket[k] for k in ("ticket_no", "replaces", "slot", "generation", "valid")}
    out["paper_secret"] = ticket["paper_secret"]
    if args.json:
        _print_json(out)
    else:
        print(f"🔀 新票 {ticket['ticket_no']} 替换 {ticket['replaces']}；旧号已作废，纸秘={ticket['paper_secret'][:12]}…")
    return 0


def cmd_ticket_query(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    result = tickets.query_order(state, args.order_id)
    if args.json:
        _print_json(result)
    else:
        for key, value in result.items():
            print(f"- {key}: {value}")
    return 0


def cmd_ticket_outlook(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    claim = _claim_from_args(args)
    result = tickets.holder_outlook(state, args.order_id, claim)
    if args.json:
        _print_json(result)
    else:
        print(f"[{result['outlook']}] {args.order_id}: {result.get('reason', '可办理')}")
        for item in result["available_now"]:
            print(f"  可领: {item}")
    return 0


def cmd_ticket_release(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    claim = _claim_from_args(args)
    result = tickets.window_content_release(state, args.order_id, claim)
    if args.json:
        _print_json(result)
    else:
        mark = "允许" if result["release_printed_content"] else "禁止"
        print(f"🖨️  {mark}出打印内容：{result['reason']}")
    return 0 if result["release_printed_content"] else 2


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

    # --- 读档票 / 断电接班 ---
    claim_common = argparse.ArgumentParser(add_help=False)
    claim_common.add_argument("--claim-file", help="来办者证据 JSON；给定后忽略下列证据参数")
    claim_common.add_argument(
        "--claim-kind",
        choices=["bearer_paper", "custodian_holder", "content_only", "suffix_only", "verbal"],
        default="bearer_paper",
    )
    claim_common.add_argument("--paper-secret", default=None)
    claim_common.add_argument("--witness-secret", default=None)
    claim_common.add_argument("--holder", default=None)

    p = sub.add_parser("ticket-open", help="从现役打印路径开立读档票（bearer/custodian 二选一）")
    p.add_argument("machine")
    p.add_argument("--archive-ref", required=True)
    p.add_argument("--content-digest", required=True)
    p.add_argument("--policy", choices=[tickets.BEARER, tickets.CUSTODIAN], required=True)
    p.add_argument("--holder", default=None, help="仅 custodian：权利人姓名，只进受托柜")
    p.add_argument("--custodian-consent", action="store_true")
    p.add_argument("--order-id", default=None)
    p.add_argument("--power-loss-after", choices=["requested"])
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ticket_open)

    p = sub.add_parser("ticket-print", help="现役槽吐出纸票；打印确认缺失不等于取走")
    p.add_argument("order_id")
    p.add_argument("--power-loss-after", choices=["printed"])
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ticket_print)

    p = sub.add_parser("ticket-pickup", help="登记取件事实并生成自持见证/受托封存")
    p.add_argument("order_id")
    p.add_argument("--taken", action="store_true", help="纸被取走；缺省为未取走")
    p.add_argument("--witness-unknown", action="store_true", help="见证确知为未知，原交认定变 unknown")
    p.add_argument("--by", default="window-staff")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ticket_pickup)

    p = sub.add_parser("ticket-amend", help="只改当次取件见证，或只改受托留档范围")
    p.add_argument("order_id")
    p.add_argument("--to-unknown", action="store_true", help="取件见证改为未知，原交认定随之变")
    p.add_argument("--restore", action="store_true", help="恢复整个取件证据")
    p.add_argument("--taken", action="store_true", help="配合 --restore：恢复为已取走")
    p.add_argument("--consent", action="store_true", default=None, help="受托范围改为许可")
    p.add_argument("--no-consent", dest="consent", action="store_false", help="受托范围收回许可")
    p.add_argument("--by", default="window-staff")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ticket_amend)

    p = sub.add_parser("ticket-handover", help="下班换槽：生成接班台可查接手材料")
    p.add_argument("machine")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ticket_handover)

    p = sub.add_parser("ticket-resume", help="重新上电：按持久证据接续未结清单据/中断换号")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ticket_resume)

    p = sub.add_parser("ticket-redeem", help="追加核销/取消消息（迟到或重放不改写历史）")
    p.add_argument("ticket_no")
    p.add_argument("--result", choices=["redeemed", "cancelled"], required=True)
    p.add_argument("--source", required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ticket_redeem)

    p = sub.add_parser("ticket-stub", parents=[claim_common], help="出历史存根（永不新增兑付权）")
    p.add_argument("order_id")
    p.add_argument("--by", default="handover-desk")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ticket_stub)

    p = sub.add_parser("ticket-exchange", parents=[claim_common], help="有条件换号，旧号先作废")
    p.add_argument("order_id")
    p.add_argument("--by", default="handover-desk")
    p.add_argument("--power-loss-after", choices=["voided"])
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ticket_exchange)

    p = sub.add_parser("ticket-query", help="凭单号查原交、核销状态、实际新号")
    p.add_argument("order_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ticket_query)

    p = sub.add_parser("ticket-outlook", parents=[claim_common], help="持卡者查可交存根/有效换票/等待原因")
    p.add_argument("order_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ticket_outlook)

    p = sub.add_parser("ticket-release", parents=[claim_common], help="判断窗口能否向来办者再出打印内容")
    p.add_argument("order_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ticket_release)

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
