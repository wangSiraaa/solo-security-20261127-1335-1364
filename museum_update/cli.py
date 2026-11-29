from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from . import audit as audit_mod
from . import controller
from . import depot as depot_mod
from . import reading as reading_mod
from .errors import CtlError, PowerCut
from .packages import verify_package
from .reading import ReadingStore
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
# 读档 / 退出 / 核库 / 报废库
# ---------------------------------------------------------------------------

def _reading_store(args: argparse.Namespace) -> ReadingStore:
    return ReadingStore(_store(args))


def _load_reading(rstore: ReadingStore) -> Dict[str, Any]:
    try:
        return rstore.load()
    except FileNotFoundError as exc:
        raise CtlError(str(exc)) from exc


def cmd_reading_init(args: argparse.Namespace) -> int:
    rstore = _reading_store(args)
    state = reading_mod.initialize_reading(rstore, force=args.force, donation_id=args.donation)
    depot_mod.initialize_depot(rstore, state)
    if args.json:
        _print_json({"donation": state["donation"], "libraries": list(state["libraries"])})
    else:
        print(
            f"✅ 读档域已建立：捐赠 {args.donation}，阅览室 {list(state['libraries'])}，"
            f"登记介质 {sorted(state['media'])}"
        )
    return 0


def cmd_reading_install(args: argparse.Namespace) -> int:
    rstore = _reading_store(args)
    state = _load_reading(rstore)
    order = _load_json_file(args.order)
    record = reading_mod.install_reading(rstore, state, order)
    if args.json:
        _print_json(record)
    else:
        print(
            f"✅ 申请 {record['application_id']}：{record['machine']} 按 {record['mode']} 配置读档槽 "
            f"{record['slot']}；槽内可读材料 {len(record['installed_digests'])} 件；许可 {record['license_id']}"
        )
    return 0


def cmd_reading_read(args: argparse.Namespace) -> int:
    rstore = _reading_store(args)
    state = _load_reading(rstore)
    result = reading_mod.read_archive(
        rstore,
        state,
        machine_id=args.machine,
        slot=args.slot,
        rel_path=args.material,
        license_id=args.license,
        library_id=args.library,
    )
    if args.json:
        _print_json(result)
    else:
        print(f"✅ 实际读到 {result['rel_path']}（来源 {result['source']}，许可 {result['license_id']}）")
    return 0


def cmd_library_exit(args: argparse.Namespace) -> int:
    rstore = _reading_store(args)
    state = _load_reading(rstore)
    result = reading_mod.exit_library(
        rstore,
        state,
        library_id=args.library,
        application_id=args.application,
    )
    if args.json:
        _print_json(result)
    else:
        print(
            f"🔌 {args.library} 已退出：epoch {result['old_epoch']}→{result['new_epoch']}，"
            f"撤销许可 {result['revoked_licenses']}"
        )
    return 0


def cmd_machine_dispatch(args: argparse.Namespace) -> int:
    rstore = _reading_store(args)
    state = _load_reading(rstore)
    reading_mod.dispatch_machine(
        rstore,
        state,
        machine_id=args.machine,
        destination=args.to,
        application_id=args.application,
    )
    print(f"🚚 {args.machine} 已外派至 {args.to}")
    return 0


def cmd_machine_return(args: argparse.Namespace) -> int:
    rstore = _reading_store(args)
    state = _load_reading(rstore)
    reading_mod.return_machine(rstore, state, machine_id=args.machine, note=args.note)
    print(f"📥 {args.machine} 已归库，等待核库席逐槽核对")
    return 0


def cmd_reading_wipe(args: argparse.Namespace) -> int:
    rstore = _reading_store(args)
    state = _load_reading(rstore)
    record = reading_mod.wipe_reading_slot(
        rstore,
        state,
        machine_id=args.machine,
        slot=args.slot,
        application_id=args.application,
    )
    if args.json:
        _print_json(record)
    else:
        print(f"🧹 {args.machine}/{args.slot} 已实际清除 {len(record['removed'])} 件，复核剩余 {len(record['remaining'])} 件")
    return 0


def cmd_audit_machine(args: argparse.Namespace) -> int:
    rstore = _reading_store(args)
    state = _load_reading(rstore)
    report = audit_mod.audit_machine(
        rstore, state, machine_id=args.machine, application_id=args.application
    )
    if args.json:
        _print_json(report)
    else:
        print(f"📋 核库席交接件（{args.machine} / 申请 {args.application}）")
        for h in report["handoffs"]:
            print(f"- {h['handoff_id']} {h['rel_path']}: {h['conclusion']} — {h['basis']}")
        if report["summary"]["open_reason"]:
            print(f"待核理由: {report['summary']['open_reason']}")
    return 0


def cmd_audit_donation(args: argparse.Namespace) -> int:
    rstore = _reading_store(args)
    state = _load_reading(rstore)
    summary = audit_mod.audit_donation(rstore, state, application_id=args.application)
    if args.json:
        _print_json(summary)
    else:
        print(f"📋 捐赠 {summary['donation_id']} 核库汇总（申请 {args.application}）")
        print(f"- 有效阅览室: {summary['active_libraries'] or '无'}")
        print(f"- 仍可读副本: {summary['still_readable_copies'] or '无'}")
        print(f"- 待核: {summary['dispatched_open_reasons'] or '无'}")
        print(f"- 可送报废库签全销: {'是' if summary['ready_for_depot_certification'] else '否'}")
    return 0


def cmd_audit_boundaries(args: argparse.Namespace) -> int:
    rstore = _reading_store(args)
    state = _load_reading(rstore)
    rows = audit_mod.explain_installation_boundaries(state)
    if args.json:
        _print_json(rows)
    else:
        print("申请号  设备  阅览室  模式  槽  曾装可读副本  外派")
        for r in rows:
            print(
                f"{r['application_id']}  {r['machine']}  {r['library']}  {r['mode']}  "
                f"{r['slot']}  {'是' if r['readable_copy_present'] else '否'}  {r['dispatched_to'] or '-'}"
            )
    return 0


def cmd_depot_init(args: argparse.Namespace) -> int:
    rstore = _reading_store(args)
    state = _load_reading(rstore)
    depot_mod.initialize_depot(rstore, state)
    print("🏛️ 报废库库位与凭据登记册已就绪")
    return 0


def cmd_depot_receive(args: argparse.Namespace) -> int:
    rstore = _reading_store(args)
    state = _load_reading(rstore)
    media_ids = [m.strip() for m in args.media.split(",") if m.strip()]
    result = depot_mod.receive_media(
        rstore, state, media_ids=media_ids, application_id=args.application
    )
    if args.json:
        _print_json(result)
    else:
        print(f"📦 报废库实收 {result['received']}；少件 {result['missing'] or '无'}")
    return 0


def cmd_depot_certify(args: argparse.Namespace) -> int:
    rstore = _reading_store(args)
    state = _load_reading(rstore)
    audit_summary = None
    if args.with_audit:
        audit_summary = audit_mod.audit_donation(
            rstore, state, application_id=args.application
        )
    cert = depot_mod.request_certification(
        rstore,
        state,
        application_id=args.application,
        audit_summary=audit_summary,
        note=args.note or "",
    )
    if args.json:
        _print_json(cert)
    else:
        label = {
            depot_mod.CERT_FULL: "全销凭据",
            depot_mod.CERT_PARTIAL: "部分销毁凭据",
            depot_mod.CERT_HOLD: "暂存（不签证）",
        }[cert["kind"]]
        print(f"🏁 {cert['cert_id']} {label}")
        print(f"   {cert['decision']}")
        if cert["blockers"]:
            print(f"   阻断项: {cert['blockers']}")
    return 0 if cert["kind"] != depot_mod.CERT_HOLD else 4


def cmd_depot_reopen(args: argparse.Namespace) -> int:
    rstore = _reading_store(args)
    state = _load_reading(rstore)
    result = depot_mod.reopen_application(rstore, state, application_id=args.application)
    if args.json:
        _print_json(result)
    else:
        print(f"🔎 申请 {args.application} 追查：")
        for row in result["media_trace"]:
            print(
                f"- {row['media_id']} {row['rel_path']}: status={row['status']} holder={row['holder']} "
                f"可访问={row['accessible_now']} 凭据={row['certificates'] or '无'}"
            )
    return 0


def cmd_custody_close(args: argparse.Namespace) -> int:
    rstore = _reading_store(args)
    state = _load_reading(rstore)
    donation = depot_mod.close_custody(rstore, state, application_id=args.application)
    print(f"🔒 捐赠 {donation['id']} 保管义务已随申请 {args.application} 关闭")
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

    # -- 读档域：底片、许可、退出、核库、报废库 --------------------------------
    p = sub.add_parser("reading-init", help="建立一份源底片、两阅览室和登记介质的读档域")
    p.add_argument("--force", action="store_true")
    p.add_argument("--donation", default="DON-0001")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_reading_init)

    p = sub.add_parser("reading-install", help="按安装单配置终端可读资料边界（独立副本/共享原件）")
    p.add_argument("order")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_reading_install)

    p = sub.add_parser("reading-read", help="凭有效许可实际读档，按本地可访问性核对")
    p.add_argument("machine")
    p.add_argument("--slot", default="r")
    p.add_argument("--material", required=True)
    p.add_argument("--license", required=True, dest="license")
    p.add_argument("--library", default=None)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_reading_read)

    p = sub.add_parser("library-exit", help="阅览室退馆：epoch 轮换，旧许可即时失效")
    p.add_argument("library")
    p.add_argument("--application", required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_library_exit)

    p = sub.add_parser("machine-dispatch", help="登记设备外派（去外村等），归库前只能出待核件")
    p.add_argument("machine")
    p.add_argument("--to", required=True)
    p.add_argument("--application", required=True)
    p.set_defaults(func=cmd_machine_dispatch)

    p = sub.add_parser("machine-return", help="外派设备归库登记")
    p.add_argument("machine")
    p.add_argument("--note", default="")
    p.set_defaults(func=cmd_machine_return)

    p = sub.add_parser("reading-wipe", help="实际清除设备读档槽字节并复核")
    p.add_argument("machine")
    p.add_argument("--slot", default="r")
    p.add_argument("--application", required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_reading_wipe)

    p = sub.add_parser("audit-machine", help="核库席对一台设备逐槽逐组件出交接件")
    p.add_argument("machine")
    p.add_argument("--application", required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_audit_machine)

    p = sub.add_parser("audit-donation", help="核库席对整笔捐赠出汇总，判断能否送报废库全销")
    p.add_argument("--application", required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_audit_donation)

    p = sub.add_parser("audit-boundaries", help="列出历次实际安装边界（共享模式证明复制范围）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_audit_boundaries)

    p = sub.add_parser("depot-init", help="初始化报废库库位和凭据登记册")
    p.set_defaults(func=cmd_depot_init)

    p = sub.add_parser("depot-receive", help="报废库按实际送到的登记介质清点接收")
    p.add_argument("--application", required=True)
    p.add_argument("--media", required=True, help="逗号分隔的介质号，如 MED-001,MED-002")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_depot_receive)

    p = sub.add_parser("depot-certify", help="报废库依送验介质和保管条件签全销/部分凭据或暂存")
    p.add_argument("--application", required=True)
    p.add_argument("--with-audit", action="store_true", help="先让核库席出整笔捐赠汇总")
    p.add_argument("--note", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_depot_certify)

    p = sub.add_parser("depot-reopen", help="按原申请号追到每件介质已处理或留存的理由")
    p.add_argument("--application", required=True)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_depot_reopen)

    p = sub.add_parser("custody-close", help="所有受托结束且设备归库后关闭捐赠保管义务")
    p.add_argument("--application", required=True)
    p.set_defaults(func=cmd_custody_close)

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
