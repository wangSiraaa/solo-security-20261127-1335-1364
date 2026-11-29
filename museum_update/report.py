"""Human-readable reports and shift records."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .controller import STATE_LABELS, boot_block_reason
from . import reading_room as _rr


def shifts_remaining(state: Dict[str, Any]) -> int:
    clock = state["clock"]
    return max(0, int(clock["deadline_shift"]) - int(clock["shift"]))


def conclusion(machine: Dict[str, Any], state: Dict[str, Any]) -> str:
    mid = machine["id"]
    status = machine.get("state")
    last = machine.get("last_boot") or {}
    if status == "gen6_committed":
        return f"{mid} 最终运行第 6 代；回旧版的桥已烧，最低代次={machine['min_boot_generation']}。"
    if status == "gen6_active_uncommitted":
        return f"{mid} 最近实际启动第 6 代且自检合格，但尚未烧桥；第 5 代仍可按条件回退。"
    if status == "rolled_back_gen5":
        return f"{mid} 最终实际运行第 5 代（失败后已恢复）；尚未烧桥。"
    if status == "gen5_active":
        return f"{mid} 最终实际运行第 5 代。"
    if status == "trial_awaiting_boot":
        return f"{mid} 第 6 代仅写入/切换到试启槽，尚无开机合格回执，不能算接班。"
    if status == "disabled_repair_required":
        reason = machine.get("disabled_reason", "无法原地恢复")
        return f"{mid} 已停用，没有系统在运行；原因：{reason}。"
    if status == "retired_stopped":
        return f"{mid} 到班点后停用：第 5 代被禁止启动，第 6 代没有最近合格记录可承诺。"
    return f"{mid} 状态 {status}；最近开机记录={last}。"


def format_overview(state: Dict[str, Any]) -> str:
    shift = state["clock"]["shift"]
    deadline = state["clock"]["deadline_shift"]
    lines = [
        "馆内终端本地更新控制器",
        f"逻辑班点: 第 {shift} 班 / 统一停用点: 第 {deadline} 班 / 剩余班数: {shifts_remaining(state)}",
        "",
        "机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机",
        "------  ----  --------  -----------  ------  --------  --  ------------",
    ]
    for mid, m in state["machines"].items():
        active = m["slots"].get(m["active_slot"], {})
        last = m.get("last_boot") or {}
        last_text = (
            f"{last.get('generation')}代/{last.get('result')}@班{last.get('shift')}"
            if last
            else "无记录"
        )
        bridge = "已烧" if m["bridge_burned"] else "未烧"
        lines.append(
            "  ".join(
                [
                    mid,
                    m["label"],
                    STATE_LABELS.get(m["state"], m["state"]),
                    f"{m['active_slot']}:{active.get('generation', '空')}代",
                    str(m.get("trial_slot") or "-"),
                    str(m["min_boot_generation"]),
                    bridge,
                    last_text,
                ]
            )
        )
    return "\n".join(lines)


def _event_result(event: Dict[str, Any]) -> str:
    kind = event["kind"]
    if kind.endswith("_pass") or kind == "rollback_recovery":
        return "pass"
    if kind.endswith("_fail"):
        return "fail"
    if kind == "boot_blocked":
        return "blocked"
    if kind == "bridge_burned":
        return "commit"
    if kind in ("install_rejected", "machine_disabled", "retired_without_new_commit"):
        return "stop"
    return "-"


def shift_rows(state: Dict[str, Any], machine_id: Optional[str] = None) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for event in state.get("events", []):
        if machine_id and event.get("machine") != machine_id:
            continue
        details = event.get("details", {})
        rows.append(
            {
                "seq": event["seq"],
                "shift": event["shift"],
                "machine": event.get("machine") or "-",
                "kind": event["kind"],
                "generation": details.get("generation", ""),
                "result": _event_result(event),
                "message": event["message"],
            }
        )
    return rows


def format_shift_records(state: Dict[str, Any], machine_id: Optional[str] = None) -> str:
    rows = shift_rows(state, machine_id)
    lines = ["班  序号  机器  结果     代次  事件 / 说明", "--  ----  ----  -------  ----  ----------"]
    for r in rows:
        lines.append(
            f"{r['shift']:<2}  {r['seq']:<4}  {r['machine']:<4}  {r['result']:<7}  "
            f"{str(r['generation']):<4}  [{r['kind']}] {r['message']}"
        )
    return "\n".join(lines)


def format_machine_report(state: Dict[str, Any], machine_id: str) -> str:
    try:
        m = state["machines"][machine_id]
    except KeyError as exc:
        raise KeyError(f"未知机器号: {machine_id}") from exc

    shift = state["clock"]["shift"]
    lines: List[str] = []
    lines.append(f"# {machine_id}（{m['label']} / {m['serial']}）")
    lines.append("")
    lines.append(f"- 当前状态: **{STATE_LABELS.get(m['state'], m['state'])}** (`{m['state']}`)")
    lines.append(f"- 解释: {conclusion(m, state)}")
    lines.append(
        f"- 班点: 第 {shift} 班；距第 {state['clock']['deadline_shift']} 班停用点还有 "
        f"{shifts_remaining(state)} 个计数单位"
    )
    lines.append(
        f"- 启动槽: active={m['active_slot']}, trial={m.get('trial_slot') or '-'}, "
        f"rollback={m.get('rollback_slot') or '-'}"
    )
    for slot_name in sorted(m["slots"]):
        slot = m["slots"][slot_name]
        lines.append(
            f"  - {slot_name}: 第{slot.get('generation')}代, status={slot.get('status')}, "
            f"last_result={slot.get('last_result')}, set={str(slot.get('set_digest'))[:24]}…"
        )
    lines.append(
        f"- 最低可启动代次: {m['min_boot_generation']}（单调上升）；"
        f"回旧版桥: {'已烧毁/不可逆' if m['bridge_burned'] else '仍在'}"
    )
    old_gen = state["clock"]["retired_generation"]
    old_allowed = boot_block_reason(state, m, old_gen, shift) is None
    lines.append(f"- 第 {old_gen} 代在当前班点是否还能启动: {'是' if old_allowed else '否'}")
    lines.append(f"- 连续合格自检: {m.get('consecutive_good', 0)}")
    lines.append("- 有据可查的回退条件:")
    lines.append(f"  - {m['rollback_conditions']['human']}")

    if m.get("failures"):
        lines.append("- 已经见到的失败:")
        for f in m["failures"]:
            lines.append(
                f"  - 班{f['shift']} {f['slot']}槽/第{f['generation']}代 "
                f"回执 {f['receipt_id']}: {f.get('note') or '自检失败'}"
            )
    else:
        lines.append("- 已经见到的失败: 无")

    if m.get("decision"):
        d = m["decision"]
        lines.append("- 不可逆承诺记录:")
        lines.append(
            f"  - 班{d['shift']} 由 {d['by']} 执行；{d['old_min_boot_generation']}→"
            f"{d['new_min_boot_generation']}；理由: {d['reason']}"
        )

    if m.get("field_operations"):
        lines.append("- 现场操作:")
        for op in m["field_operations"]:
            lines.append(f"  - 班{op['shift']} {op['operator']}: {op['operation']}（{op['contract']}）")

    lines.append("")
    lines.append("## 历次试启动/恢复回执")
    if not m.get("receipts"):
        lines.append("- 无")
    for r in m["receipts"]:
        note = f"；{r['note']}" if r.get("note") else ""
        lines.append(
            f"- {r['receipt_id']} 班{r['shift']} {r['slot']}槽 第{r['generation']}代 "
            f"{r['kind']}={r['result']} (sig {r['signature'][:12]}…){note}"
        )

    lines.append("")
    lines.append("## 班次时间线")
    for row in shift_rows(state, machine_id):
        lines.append(f"- 班{row['shift']} #{row['seq']} [{row['kind']}] {row['message']}")
    lines.append("")
    return "\n".join(lines)


def format_all_markdown(state: Dict[str, Any]) -> str:
    parts = ["# 三台模拟机最终记录", "", "```text", format_overview(state), "```", ""]
    for mid in sorted(state["machines"]):
        parts.append(format_machine_report(state, mid))
    parts.append("## 全班次记录")
    parts.append("")
    parts.append("```text")
    parts.append(format_shift_records(state))
    parts.append("```")
    if state.get("archive"):
        parts.append(format_archive_report(state))
    return "\n".join(parts)


def _verdict_note(order: Dict[str, Any]) -> str:
    rec = order.get("recognition") or {}
    codes = ", ".join(r["code"] for r in rec.get("reasons", [])) or "-"
    label = _rr.VERDICT_LABELS.get(order.get("legal_status"), order.get("legal_status"))
    return f"{label}（{codes}）"


def format_archive_report(state: Dict[str, Any]) -> str:
    summary = _rr.archive_summary(state)
    lines: List[str] = ["", "# 旧签单承认与阅档室交付记录", "", "## 维护员与当前任职范围", ""]
    if not summary["maintainers"]:
        lines.append("- 无")
    for emp, info in summary["maintainers"].items():
        lines.append(
            f"- {info['name']}（{emp}）：任职班 {info['hired_shift']}–{info['retired_shift'] - 1}，"
            f"退休日班 {info['retired_shift']}；当前范围 {info['scope']}"
        )

    lines.extend(["", "## 旧单结论（签名不当作证明）", ""])
    if not summary["orders"]:
        lines.append("- 无")
    for oid, info in summary["orders"].items():
        order = state["archive"]["orders"][oid]
        redeem = "已兑" if info["redeemed"] else "未兑"
        by = f"，出件人 {info['delivered_by']}" if info["delivered_by"] else ""
        lines.append(
            f"- {oid}：{_verdict_note(order)}；纸面签名={info['claimed_signer']}；{redeem}{by}"
        )

    lines.extend(["", "## 档案服务与设备", ""])
    svc = summary["services"]
    lines.append(f"- 已选服务: {svc['selected'] or '未选'}")
    lines.append(f"- 上门见证已预约: {svc['witness_booked']}；已迁入名录: {svc['migrated'] or '无'}")
    lines.append(f"- 永久清除承诺: {svc['permanent_purge_promise']}；无限期留档: {svc['indefinite_retention_promise']}")
    lines.append(f"- 受控阅验留存期限: {svc['controlled_retention_until']}")
    vol = summary["volume"]
    lines.append(f"- 原档册 {vol['id']}: 状态={vol['status']}，卷内档案号={vol['contents']}")

    lines.extend(["", "## 持单委托与已兑记录", ""])
    if not summary["delegations"]:
        lines.append("- 无委托")
    for d in summary["delegations"]:
        state_text = "有效" if d["active"] else f"已撤回（{d['revoked_reason']}）"
        lines.append(f"- {d['delegation_id']} → {d['party']}（单 {d['order_id']}）：{state_text}")
    if not summary["redemptions"]:
        lines.append("- 无已兑记录")
    for r in summary["redemptions"]:
        lines.append(
            f"- {r['redemption_id']}：单 {r['order_id']}，委托 {r['delegation_id']}，"
            f"向 {r['party']} 交付，出件人 {r['delivered_by']}，班 {r['shift']}"
        )
    lines.append("")
    return "\n".join(lines)
