from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from . import controller, emergency
from .errors import CtlError, PowerCut
from .packages import verify_package
from .report import (
    format_all_markdown,
    format_emergency_dispatch,
    format_emergency_overview,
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
# Emergency dispatch commands
# --------------------------------------------------------------------------- #
def _emergency(state: Dict[str, Any]) -> Dict[str, Any]:
    return state.setdefault("emergency", {})


def cmd_em_availability(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    availability = emergency.collect_availability(state)
    if args.mint:
        created = emergency.mint_vouchers_from_failures(store, state)
        state = store.load()
        if args.json:
            _print_json({"availability": availability, "minted": created})
        else:
            print(format_emergency_overview(state))
            print(f"\n已签发应急凭件 {len(created)} 份（成因可查）。")
        return 0
    store.save(state)
    if args.json:
        _print_json(availability)
    else:
        print(format_emergency_overview(state))
    return 0


def cmd_em_mint(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    voucher = emergency.mint_emergency_voucher(
        store,
        state,
        cause_kind=args.cause_kind,
        service=args.service,
        evidence=json.loads(args.evidence),
        material_class=args.material,
        subject_token=args.subject_token,
    )
    if args.json:
        _print_json(voucher)
    else:
        print(
            f"已签发应急凭件 {voucher['voucher_id']}: {voucher['cause']['kind']} / "
            f"{voucher['cause']['service']} 资料类={voucher['material_class']}"
        )
    return 0


def cmd_em_field_ticket(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    ticket = emergency.record_field_ticket(
        store,
        state,
        ticket_id=args.ticket_id,
        service=args.service,
        result=args.result,
        operator=args.by,
        note=args.note,
    )
    if args.json:
        _print_json(ticket)
    else:
        print(f"已登记现场办券 {ticket['ticket_id']} / {ticket['service']}: {ticket['result']}")
    return 0


def cmd_em_observe(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    obs = emergency.record_observation(
        store,
        state,
        service=args.service,
        kind=args.kind,
        token=args.token,
        machine=args.machine,
        consecutive_failures=args.consecutive_failures,
        detail=json.loads(args.detail) if args.detail else None,
    )
    if args.json:
        _print_json(obs)
    else:
        flag = "（已确认停机）" if obs.get("outage_confirmed") else ""
        print(f"已记录观测 {obs['observation_id']}: {obs['kind']} / {obs['service']}{flag}")
    return 0


def cmd_em_certify(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    cert = emergency.issue_acceptance_certificate(
        store,
        state,
        service=args.service,
        token=args.token,
        field_ticket_id=args.field_ticket_id,
    )
    print(f"已签发受理证 {cert['certificate_id']} / {cert['service']}")
    if args.json:
        _print_json(cert)
    return 0


def cmd_em_register(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    rec = emergency.register_appointment(
        store,
        state,
        appointment_id=args.appointment_id,
        name=args.name,
        ticket_rank=args.ticket_rank,
        service=args.service,
        precedence=args.precedence,
        precedence_reason=args.precedence_reason,
        special_protection=args.special_protection,
        original_voucher_id=args.original_voucher_id,
        old_vouchers=args.old_voucher or [],
        delegation=json.loads(args.delegation) if args.delegation else None,
        failure=json.loads(args.failure) if args.failure else None,
        unknown=args.unknown,
        subject_token=args.token,
    )
    if args.json:
        _print_json(rec)
    else:
        print(f"资格岗已登记 {rec['public_number']}（token={rec['token']}），仅授权复核可见姓名。")
    return 0


def cmd_em_proof(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    proof = emergency.issue_rank_proof(store, state, token=args.token)
    if args.json:
        _print_json(proof)
    else:
        print(
            f"已签发脱名排序凭件 {proof['proof_id']}："
            f"优先级={proof['ordering']['precedence']} 顺位={proof['ordering']['ticket_rank']}"
        )
    return 0


def cmd_em_public(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    table = emergency.public_rank_table(state)
    if args.json:
        _print_json(table)
    else:
        print("公开顺位表（不含特殊保障与姓名）:")
        for row in table:
            print(
                f"- {row['public_number']} 顺位={row['ticket_rank']} 优先级={row['precedence']}"
            )
    return 0


def cmd_em_subject(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    view = emergency.subject_view(state, args.token)
    if args.json:
        _print_json(view)
    else:
        print(f"你的受理号: {view['public_number']}（状态 {view['status']}；故障窗仅见此号）")
    return 0


def cmd_em_queue(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    queue = emergency.order_pending_queue(state)
    if args.json:
        _print_json(queue)
    else:
        print("调度台待办（仅排序条件，无身份）:")
        for row in queue:
            print(
                f"- token={row['token']} 优先级={row['ordering']['precedence']} "
                f"顺位={row['ordering']['ticket_rank']} 资料类={row['material_class']}"
            )
    return 0


def cmd_em_delegate(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    d = emergency.add_delegate(
        store,
        state,
        delegate_id=args.delegate_id,
        capacity=args.capacity,
        accepts=args.accept or [],
        scope=args.scope or [],
        qualified=not args.unqualified,
    )
    if args.json:
        _print_json(d)
    else:
        print(f"已登记代办点 {d['delegate_id']}：容量={d['capacity']} 受托范围={d['scope']}")
    return 0


def cmd_em_appoint(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    proof = state["emergency"]["eligibility"]["proofs"].get(args.proof_id)
    if not proof:
        raise CtlError(f"未知排序凭件: {args.proof_id}")
    out = emergency.appoint(
        store,
        state,
        voucher_id=args.voucher_id,
        proof=proof,
        delegate_id=args.delegate_id,
        by=args.by,
    )
    if args.json:
        _print_json(out)
    elif out["status"] == "scheduled":
        print(f"已按凭件 {args.voucher_id} 预约到 {out['delegate_id']}（token={out['token']}）。")
    else:
        print(f"预约被拒绝: {out['reason']}")
    return 0 if out["status"] == "scheduled" else 4


def cmd_em_transfer(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    out = emergency.transfer(
        store, state, token=args.token, delegate_id=args.delegate_id, by=args.by
    )
    if args.json:
        _print_json(out)
    elif out["status"] == "transferred":
        print(f"已单笔转交 {args.token} 至 {out['delegate_id']}（原 {out['from']}）。")
    else:
        print(f"转交被拒绝: {out['reason']}")
    return 0 if out["status"] == "transferred" else 4


def cmd_em_suspend(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    out = emergency.suspend(store, state, token=args.token, reason=args.reason)
    print(f"已挂起 {out['token']}: {out.get('reason')}")
    return 0


def cmd_em_complete(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    out = emergency.complete_at_temporary_terminal(
        store,
        state,
        delegate_id=args.delegate_id,
        token=args.token,
        service=args.service,
        ticket_no=args.ticket_no,
        by=args.by,
    )
    if out["status"] == "completed":
        print(f"临时点 {out['delegate_id']} 已实际受理 {args.service}（{out['acceptance_id']}）。")
        return 0
    print(f"受理被拒绝: {out['reason']}")
    return 4


def cmd_em_eligibility(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    out = emergency.evaluate_delegate_eligibility(state, args.token)
    if args.json:
        _print_json(out)
    else:
        verdict = "可派代办点" if out["eligible"] else "不可派代办点"
        print(f"{args.token}: {verdict}（{out['reason']}）")
    return 0


def cmd_em_observe_failure(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    failure = emergency.set_failure_observation(
        store,
        state,
        token=args.token,
        kind=args.kind,
        observation_id=args.observation_id,
        has_acceptance_cert=args.has_acceptance_cert,
    )
    if args.json:
        _print_json(failure)
    else:
        print(f"已更新 {args.token} 的失败观测为 {failure['kind']}。")
    return 0


def cmd_em_misassign(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    out = emergency.simulate_wrong_assignment(
        store,
        state,
        token=args.token,
        impostor_token=args.impostor_token,
        delegate_id=args.delegate_id,
    )
    if args.json:
        _print_json(out)
    else:
        print(f"已模拟误发：真实 {out['true_token']} → 同名 {out['impostor_token']}。")
    return 0


def cmd_em_appeal(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    out = emergency.appeal(
        store,
        state,
        token=args.token,
        brought_original=args.brought_original,
        by_token=args.by_token,
        statement=args.statement,
    )
    print(f"申诉 {out['appeal_id']}: {out['outcome']}")
    return 0


def cmd_em_review(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    out = emergency.review_error(
        store,
        state,
        about_token=args.about_token,
        requester_token=args.requester_token,
        note=args.note,
    )
    if args.json:
        _print_json(out)
    else:
        print(f"资格岗复核结果: {out['outcome']}（拒绝指名={out['refused_to_name']}）")
        print(f"作废的误发 token: {out['voided_tokens']}")
        print(f"可支持责任范围记录: {out['accountability']['supportable']}")
    return 0


def cmd_em_reconcile(args: argparse.Namespace) -> int:
    store = _store(args)
    state = _load_state(store)
    out = emergency.reconcile_by_original_appointment(
        store,
        state,
        token=args.token,
        original_appointment_id=args.original_appointment_id,
        brought_original=args.brought_original,
        replace_token=args.replace_token,
    )
    if args.json:
        _print_json(out)
    else:
        if out["outcome"] == "reprocessed":
            print(f"按原件补办：新脱名 token={out['new_token']}；作废={out['voided_tokens']}")
        elif out["outcome"] == "pending_evidence":
            print("原件未到：拒绝指名，暂留待证。")
        else:
            print(f"复核拒绝: {out.get('reason')}")
    return 0


def cmd_em_accountability(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    out = emergency.accountability_scope(state, token=args.token)
    if args.json:
        _print_json(out)
    else:
        print(f"制度={out['institution']}")
        for item in out["records"]:
            print(
                f"- {item['ledger_id']} [{item['event']}] token={item.get('subject_token')} "
                f"代办点={item.get('delegate_id')}"
            )
        print(f"受影响 token: {out['affected_tokens']}")
        print(out["note"])
    return 0


def cmd_em_lookup(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    results = emergency.lookup_temporary_acceptance(
        state,
        order_id=args.order_id,
        public_number=args.public_number,
        delegate_id=args.delegate_id,
        token=args.token,
    )
    if args.json:
        _print_json(results)
    else:
        print("临时点实际受理查询（重开后按老单）:")
        for r in results:
            print(
                f"- 代办点={r['delegate_id']} 受理号={r['public_number']} "
                f"持单人={r['holder_name']} 服务={r['service']} 票号={r['ticket_no']}"
            )
        if not results:
            print("- 无")
    return 0


def cmd_em_evidence(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    if args.room == "review":
        out = emergency.evidence_for_review_room(state, args.token)
    else:
        out = emergency.evidence_for_temporary_point(state, args.token)
    if args.json:
        _print_json(out)
    else:
        for key, value in out.items():
            print(f"- {key}: {value}")
    return 0


def cmd_em_report(args: argparse.Namespace) -> int:
    state = _load_state(_store(args))
    if args.public:
        print(format_emergency_overview(state))
    else:
        print(format_emergency_dispatch(state))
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

    # Emergency window -------------------------------------------------------
    p = sub.add_parser("em-availability", help="维护台从真实开机/现场办券收集可用性，可选签发凭件")
    p.add_argument("--mint", action="store_true", help="为已证实中断或明确失败签发应急凭件")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_availability)

    p = sub.add_parser("em-mint", help="维护台为指定成因签发应急凭件")
    p.add_argument("--cause-kind", required=True, choices=["service_interrupted", "order_failed", "outage_confirmed"])
    p.add_argument("--service", required=True)
    p.add_argument("--evidence", required=True, help="可追溯成因证据 JSON")
    p.add_argument("--material", default="fault-archive", choices=["public-service", "fault-archive", "private-orders"])
    p.add_argument("--subject-token")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_mint)

    p = sub.add_parser("em-field-ticket", help="记录一次真实后台现场办券")
    p.add_argument("ticket_id")
    p.add_argument("--service", required=True)
    p.add_argument("--result", choices=["pass", "fail"], required=True)
    p.add_argument("--by", default="backoffice")
    p.add_argument("--note", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_field_ticket)

    p = sub.add_parser("em-observe", help="观测设备记录前厅停机或到场者重试")
    p.add_argument("--service", required=True)
    p.add_argument("--kind", choices=["outage", "retry"], required=True)
    p.add_argument("--token")
    p.add_argument("--machine")
    p.add_argument("--consecutive-failures", type=int, default=0)
    p.add_argument("--detail", help="附加观测 JSON")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_observe)

    p = sub.add_parser("em-certify", help="为已受理的服务签发受理证")
    p.add_argument("--service", required=True)
    p.add_argument("--token")
    p.add_argument("--field-ticket-id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_certify)

    p = sub.add_parser("em-register", help="资格岗登记预约（含保密字段）")
    p.add_argument("--appointment-id", required=True)
    p.add_argument("--name")
    p.add_argument("--ticket-rank", type=int, required=True)
    p.add_argument("--service", default="backoffice")
    p.add_argument("--precedence", type=int, default=1)
    p.add_argument("--precedence-reason", default="")
    p.add_argument("--special-protection", action="store_true")
    p.add_argument("--original-voucher-id")
    p.add_argument("--old-voucher", action="append", default=[])
    p.add_argument("--delegation", help="原委托 JSON")
    p.add_argument("--failure", help="失败观测 JSON")
    p.add_argument("--unknown", action="store_true")
    p.add_argument("--token", help="显式指定受理 token（默认随机）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_register)

    p = sub.add_parser("em-proof", help="资格岗签发脱名、可独立验真的排序凭件")
    p.add_argument("token")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_proof)

    p = sub.add_parser("em-public", help="公开顺位表（无姓名、无特殊保障）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_public)

    p = sub.add_parser("em-subject", help="当事人故障窗内只能看到自己的受理号")
    p.add_argument("token")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_subject)

    p = sub.add_parser("em-queue", help="调度待办（仅排序条件，无身份）")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_queue)

    p = sub.add_parser("em-delegate", help="登记合规代办点、名额和受托范围")
    p.add_argument("delegate_id")
    p.add_argument("--capacity", type=int, required=True)
    p.add_argument("--accept", action="append", default=[], help="可接收资料类")
    p.add_argument("--scope", action="append", default=[], help="受托范围")
    p.add_argument("--unqualified", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_delegate)

    p = sub.add_parser("em-appoint", help="消费凭件，按脱名排序凭件实际预约")
    p.add_argument("--voucher-id", required=True)
    p.add_argument("--proof-id", required=True)
    p.add_argument("--delegate-id", required=True)
    p.add_argument("--by", default="dispatcher")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_appoint)

    p = sub.add_parser("em-transfer", help="单笔转交到另一代办点")
    p.add_argument("token")
    p.add_argument("--delegate-id", required=True)
    p.add_argument("--by", default="dispatcher")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_transfer)

    p = sub.add_parser("em-suspend", help="挂起一笔派位")
    p.add_argument("token")
    p.add_argument("--reason", required=True)
    p.set_defaults(func=cmd_em_suspend)

    p = sub.add_parser("em-complete", help="代办人在临时终端实际完成受理")
    p.add_argument("--delegate-id", required=True)
    p.add_argument("--token", required=True)
    p.add_argument("--service", required=True)
    p.add_argument("--ticket-no")
    p.add_argument("--by", default="delegate")
    p.set_defaults(func=cmd_em_complete)

    p = sub.add_parser("em-eligibility", help="判定某预约能否派往代办点")
    p.add_argument("token")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_eligibility)

    p = sub.add_parser("em-observe-failure", help="修改某预约的失败观测")
    p.add_argument("token")
    p.add_argument("--kind", required=True)
    p.add_argument("--observation-id")
    p.add_argument("--has-acceptance-cert", dest="has_acceptance_cert", action="store_true", default=None)
    p.add_argument("--no-acceptance-cert", dest="has_acceptance_cert", action="store_false")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_observe_failure)

    p = sub.add_parser("em-misassign", help="模拟工作人员把首份派位发给同名非本人")
    p.add_argument("--token", required=True)
    p.add_argument("--impostor-token", required=True)
    p.add_argument("--delegate-id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_misassign)

    p = sub.add_parser("em-appeal", help="资格岗处理逐人申诉")
    p.add_argument("token")
    p.add_argument("--brought-original", action="store_true")
    p.add_argument("--by-token")
    p.add_argument("--statement", default="")
    p.set_defaults(func=cmd_em_appeal)

    p = sub.add_parser("em-review", help="资格岗对误发作可复核处理（第三人申诉）")
    p.add_argument("--about-token", required=True)
    p.add_argument("--requester-token")
    p.add_argument("--note", default="")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_review)

    p = sub.add_parser("em-reconcile", help="按原件对位制补办/拒绝指名/暂留待证")
    p.add_argument("token")
    p.add_argument("--original-appointment-id", required=True)
    p.add_argument("--brought-original", action="store_true")
    p.add_argument("--replace-token")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_reconcile)

    p = sub.add_parser("em-accountability", help="向有权者出示可支持的责任范围")
    p.add_argument("--token")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_accountability)

    p = sub.add_parser("em-lookup", help="重开后按老单查临时点实际接了谁、办了哪项服务")
    p.add_argument("--order-id")
    p.add_argument("--public-number")
    p.add_argument("--delegate-id")
    p.add_argument("--token")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_lookup)

    p = sub.add_parser("em-evidence", help="按场地出示可用证据（review / temporary）")
    p.add_argument("token")
    p.add_argument("--room", choices=["review", "temporary"], default="temporary")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_em_evidence)

    p = sub.add_parser("em-report", help="应急调度与受控归责记录")
    p.add_argument("--public", action="store_true", help="仅输出公开安全视图")
    p.set_defaults(func=cmd_em_report)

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
