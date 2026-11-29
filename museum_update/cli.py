from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from . import controller
from . import reading_room as rr
from .errors import CtlError, PowerCut
from .packages import verify_package
from .report import (
    format_all_markdown,
    format_archive_report,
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


# --------------------------------------------------------------------------- #
# 旧签单承认与阅档室（archive）子命令
# --------------------------------------------------------------------------- #
def _save(args: argparse.Namespace, state: Dict[str, Any]) -> None:
    _store(args).save(state)


def cmd_maintainer_add(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    scope = _load_json_file(args.scope)
    record = rr.add_maintainer(
        store,
        state,
        employee_id=args.employee,
        name=args.name,
        hired_shift=args.hired_shift,
        retired_shift=args.retired_shift,
        scope=scope,
        by=args.by,
    )
    store.save(state)
    print(f"已登记维护员 {record['name']}（{record['employee_id']}）；退休日班 {record['retired_shift']} 起不得再签。")
    return 0


def cmd_scope_set(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    scope = _load_json_file(args.scope)
    rr.set_scope(store, state, employee_id=args.employee, scope=scope, by=args.by, reason=args.reason)
    store.save(state)
    print(f"已更新 {args.employee} 的当前任职范围；历史范围已保留。")
    return 0


def cmd_order_add(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    rr.add_work_order(
        store,
        state,
        order_id=args.order_id,
        maintainer_id=args.maintainer,
        machine=args.machine,
        shift=args.shift,
        generation=args.generation,
        operation=args.operation,
        card=args.card,
        signature_mark=args.signature,
        origin=args.origin,
    )
    store.save(state)
    print(f"已登记旧单 {args.order_id}；纸面签名 {args.signature} 只作记录，不作证明。")
    return 0


def cmd_order_recognize(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    result = rr.recognize(store, state, args.order_id)
    store.save(state)
    if args.json:
        _print_json(result)
    else:
        print(f"旧单 {args.order_id}: {result['label']}（{result['verdict']}）")
        for reason in result["reasons"]:
            print(f"  - {reason['code']}: {reason['detail']}")
        print(f"  纸面签名 {result['evidence']['claimed_signer']} 是否证明: 否")
    return 0


def cmd_counter_add(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    rr.add_counter_record(
        store,
        state,
        record_id=args.record_id,
        machine=args.machine,
        shift=args.shift,
        operation=args.operation,
        card=args.card,
        operator=args.operator,
        order_id=args.order_id,
    )
    store.save(state)
    print(f"已补登柜台受理记录 {args.record_id}。")
    return 0


def cmd_delegation_issue(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    rr.issue_delegation(
        store,
        state,
        delegation_id=args.delegation_id,
        order_id=args.order_id,
        party=args.party,
        holder=args.holder,
        by=args.by,
    )
    store.save(state)
    print(f"已签发持单委托 {args.delegation_id} → 当事人 {args.party}。")
    return 0


def cmd_delegation_revoke(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    rr.revoke_delegation(store, state, args.delegation_id, by=args.by, reason=args.reason)
    store.save(state)
    print(f"已撤回持单委托 {args.delegation_id}；窗口不再交件，旧单合法性记录不变。")
    return 0


def cmd_deliver(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    red = rr.deliver(store, state, args.order_id, by=args.by, delegation_id=args.delegation)
    store.save(state)
    if args.json:
        _print_json(red)
    else:
        print(f"已交付旧单 {args.order_id}（{red['redemption_id']}），出件人 {red['delivered_by']}。")
    return 0


def cmd_order_query(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    q = rr.query_order(store, state, args.order_id)
    store.save(state)
    if args.json:
        _print_json(q)
    else:
        print(f"旧单 {args.order_id}: {q['label']}（{q['verdict']}）")
        print(f"  受理依据: {q['acceptance_basis'] or '无'}")
        print(f"  授权来源: {q['authorization_sources'] or '不可查'}")
        print(f"  纸面签名 {q['claimed_signer']} 是否证明: 否")
        print(f"  是否已兑: {q['redeemed']}；出件人: {q['delivered_by'] or '无'}")
        if q["delegation"]:
            d = q["delegation"]
            print(f"  持单委托: {d['delegation_id']} → {d['party']}（{'有效' if d['active'] else '已撤回'}）")
    return 0


def cmd_credential_issue(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    receipt = rr.issue_recognition_credential(store, state, args.order_id, by=args.by)
    store.save(state)
    if args.json:
        _print_json(receipt)
    else:
        print(f"已出具承认凭证 {receipt['receipt_id']}（证据摘要 {receipt['evidence_digest']}）。")
    return 0


def cmd_receipt_query(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    q = rr.query_receipt(store, state, args.receipt_id)
    if args.json:
        _print_json(q)
    else:
        for k, v in q.items():
            print(f"{k}: {v}")
    return 0


def cmd_service_select(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    rr.select_service(store, state, args.service, lease_holder=args.holder, by=args.by)
    store.save(state)
    print(f"已租用 {args.service} 档案服务（租约持有人 {args.holder}）。")
    return 0


def cmd_witness_book(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    rr.book_witness(store, state, holder=args.holder, for_shift=args.for_shift, by=args.by)
    store.save(state)
    print(f"已为 {args.holder} 预约第 {args.for_shift} 班上门见证。")
    return 0


def cmd_witness_migrate(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    migrated = rr.witness_migrate(store, state, args.orders, by=args.by)
    store.save(state)
    print(f"已逐单迁入新名录: {migrated or '（无）'}。未露面的纸单日后不能凭已清理档案补验。")
    return 0


def cmd_witness_cleanup(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    outcome = rr.witness_cleanup(
        store,
        state,
        by=args.by,
        immediate=args.immediate,
        retain_backup=args.retain_backup,
        permit_retention_until=args.permit_retention_until,
    )
    store.save(state)
    print(f"换班清理完成：{outcome['outcome']}（原档状态 {outcome['volume_status']}）。")
    return 0


def cmd_controlled_verify(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    result = rr.controlled_verify(store, state, args.order_id)
    store.save(state)
    if args.json:
        _print_json(result)
    else:
        print(f"受控阅验旧单 {args.order_id}: {result['label']}（{result['verdict']}）")
        for reason in result["reasons"]:
            print(f"  - {reason['code']}: {reason['detail']}")
    return 0


def cmd_common_accept(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    result = rr.common_acceptance(
        store,
        state,
        args.order_id,
        witnessed=not args.no_witness,
        retention_permitted=not args.no_retention,
    )
    store.save(state)
    if args.json:
        _print_json(result)
    else:
        print(f"在见证且许可留档前提下，旧单 {args.order_id} 被两方案共同接下：{result['label']}。")
        print(f"  授权来源: {result['evidence']['authorization_sources']}")
    return 0


def cmd_archive_report(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    print(format_archive_report(state))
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

    # ---- 旧签单承认与阅档室交付 ----
    p = sub.add_parser("maintainer-add", help="登记维护员及其任职期和初始工作范围")
    p.add_argument("--employee", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--hired-shift", type=int, required=True)
    p.add_argument("--retired-shift", type=int, required=True)
    p.add_argument("--scope", required=True, help="工作范围 JSON 文件")
    p.add_argument("--by", default="curator")
    p.set_defaults(func=cmd_maintainer_add)

    p = sub.add_parser("scope-set", help="调整（收窄）维护员当前生效的工作范围")
    p.add_argument("employee")
    p.add_argument("--scope", required=True, help="工作范围 JSON 文件")
    p.add_argument("--by", default="curator")
    p.add_argument("--reason", required=True)
    p.set_defaults(func=cmd_scope_set)

    p = sub.add_parser("order-add", help="登记一张旧工作单（纸面签名只作记录）")
    p.add_argument("order_id")
    p.add_argument("--maintainer", required=True)
    p.add_argument("--machine", required=True)
    p.add_argument("--shift", type=int, required=True)
    p.add_argument("--generation", type=int, default=5)
    p.add_argument("--operation", required=True)
    p.add_argument("--card", required=True)
    p.add_argument("--signature", default="甲")
    p.add_argument(
        "--origin",
        choices=["paper", "new_terminal_resend"],
        default="paper",
        help="new_terminal_resend 表示在新台以第六代重发的同内容单据",
    )
    p.set_defaults(func=cmd_order_add)

    p = sub.add_parser("recognize", aliases=["order-recognize"], help="按真实开机、现场受理和任职范围判定旧单")
    p.add_argument("order_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_order_recognize)

    p = sub.add_parser("counter-add", help="用实际柜台补登一笔当时受理记录")
    p.add_argument("record_id")
    p.add_argument("--machine", required=True)
    p.add_argument("--shift", type=int, required=True)
    p.add_argument("--operation", required=True)
    p.add_argument("--card", required=True)
    p.add_argument("--operator", required=True)
    p.add_argument("--order-id", default=None)
    p.set_defaults(func=cmd_counter_add)

    p = sub.add_parser("delegation-issue", help="阅档室向当事人签发持单委托")
    p.add_argument("delegation_id")
    p.add_argument("--order-id", required=True)
    p.add_argument("--party", required=True)
    p.add_argument("--holder", default="reading-room")
    p.add_argument("--by", default="reading-room")
    p.set_defaults(func=cmd_delegation_issue)

    p = sub.add_parser("delegation-revoke", help="撤回现任当事人的持单委托（窗口不再交件）")
    p.add_argument("delegation_id")
    p.add_argument("--by", default="curator")
    p.add_argument("--reason", required=True)
    p.set_defaults(func=cmd_delegation_revoke)

    p = sub.add_parser("deliver", help="阅档室按持单委托与已兑记录办理实际交付")
    p.add_argument("order_id")
    p.add_argument("--delegation", default=None)
    p.add_argument("--by", default="reading-room")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_deliver)

    p = sub.add_parser("order-query", aliases=["open-order"], help="重开旧单：查受理依据、出件人、是否已兑")
    p.add_argument("order_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_order_query)

    p = sub.add_parser("credential-issue", help="为合法旧单出具签名承认凭证（供交接）")
    p.add_argument("order_id")
    p.add_argument("--by", default="archive")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_credential_issue)

    p = sub.add_parser("receipt-query", help="重开一张承认凭证/回单，可查结论与签名有效性")
    p.add_argument("receipt_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_receipt_query)

    p = sub.add_parser("service-select", help="选择唯一可租的设备档案服务（witness / controlled）")
    p.add_argument("service", choices=[rr.SERVICE_WITNESS, rr.SERVICE_CONTROLLED])
    p.add_argument("--holder", default="reading-room")
    p.add_argument("--by", default="curator")
    p.set_defaults(func=cmd_service_select)

    p = sub.add_parser("witness-book", help="预约退休日上门见证")
    p.add_argument("--holder", required=True)
    p.add_argument("--for-shift", type=int, required=True)
    p.add_argument("--by", default="curator")
    p.set_defaults(func=cmd_witness_book)

    p = sub.add_parser("witness-migrate", help="退休日前逐单把授权与签发事实迁入新名录")
    p.add_argument("orders", nargs="+")
    p.add_argument("--by", default="witness")
    p.set_defaults(func=cmd_witness_migrate)

    p = sub.add_parser("witness-cleanup", help="换班清理旧验核档；可同时许可留档供受控阅验")
    p.add_argument("--immediate", action="store_true")
    p.add_argument("--retain-backup", action="store_true")
    p.add_argument("--permit-retention-until", type=int, default=None)
    p.add_argument("--by", default="witness")
    p.set_defaults(func=cmd_witness_cleanup)

    p = sub.add_parser("controlled-verify", help="受控阅验：留存期限内凭完整原档判定晚来的单")
    p.add_argument("order_id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_controlled_verify)

    p = sub.add_parser("common-accept", help="在见证且许可留档前提下，判定两方案共同接下的正单")
    p.add_argument("order_id")
    p.add_argument("--no-witness", action="store_true")
    p.add_argument("--no-retention", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_common_accept)

    p = sub.add_parser("archive-report", help="输出旧签单与阅档室交付的 Markdown 记录")
    p.set_defaults(func=cmd_archive_report)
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
