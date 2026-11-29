"""施工票：在真实包组件上编制作业计划，并按可启动边界向电池柜签保。

计划的三要素（都会改变可停工的边界）：

1. 盘内核准的包：组件清单、角色与顺序来自 ``verify_package`` 的实际核准结果；
2. 当前允许启动的代次：由母程序的防回滚地板与停用班点决定旧代次还能不能启动；
3. 旧槽是否必须先移交：目标槽就是现役旧槽（或工单显式声明）时，
   写入一开始旧系统就不复存在，只能向前走到下一个可独立启动状态。

可独立启动状态（安全边界）：旧槽仍可依现行政策启动；或新槽系统组件
已齐（内核可独立启动）；或整套核准字节写完并切换试启。相邻安全边界
之间是不可停段，段的耗格即该段各写入步骤耗格之和。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from . import cabinet
from .controller import boot_block_reason
from .errors import PowerCut, StateError
from .packages import verify_package
from .security import set_digest, sha256_file
from .store import Store, add_event, utc_now

ACTIVE_STATUSES = ("issued", "in_progress")


def compile_work_plan(
    state: Dict[str, Any],
    machine_id: str,
    package_dir: str | Path,
    *,
    target_slot: str,
    component_order: Optional[List[str]] = None,
    cell_costs: Optional[Dict[str, int]] = None,
    activation_cells: int = 1,
    handover_first: Optional[bool] = None,
    base_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """在真实包组件上编制作业计划；不按固定机名分支，任何机器同规则。"""
    try:
        machine = state["machines"][machine_id]
    except KeyError as exc:
        raise StateError(f"未知机器号: {machine_id}") from exc
    if target_slot not in ("a", "b"):
        raise StateError("目标槽只能是 a 或 b")

    package_path = Path(str(package_dir))
    if not package_path.is_absolute() and base_dir is not None:
        package_path = base_dir / package_path
    approved = verify_package(package_path)

    components = list(approved.components)
    names = [c["name"] for c in components]
    if component_order is not None:
        if sorted(component_order) != sorted(names):
            raise StateError(f"组件顺序必须恰好覆盖包内组件: {sorted(names)}")
        rank = {name: i for i, name in enumerate(component_order)}
        components.sort(key=lambda c: rank[c["name"]])
    cell_costs = dict(cell_costs or {})
    unknown = sorted(set(cell_costs) - set(names))
    if unknown:
        raise StateError(f"耗格设置指向包外组件: {unknown}")
    costs: Dict[str, int] = {}
    for name in names:
        value = int(cell_costs.get(name, 1))
        if value < 0:
            raise StateError("组件耗格不能为负")
        costs[name] = value
    activation_cells = int(activation_cells)
    if activation_cells < 1:
        raise StateError("激活写入（整套复核+切换持久化）至少 1 格")

    old_slot = machine["active_slot"]
    old = machine["slots"].get(old_slot, {})
    old_generation = int(old.get("generation", 0))
    old_allowed = boot_block_reason(state, machine, old_generation) is None
    old_good = old.get("status") == "good" and old.get("last_result") != "fail"
    if handover_first is None:
        handover_first = target_slot == old_slot
    handover_first = bool(handover_first)
    fallback = old_allowed and old_good and not handover_first and target_slot != old_slot

    steps: List[Dict[str, Any]] = []
    for component in components:
        steps.append(
            {
                "kind": "write",
                "component": component["name"],
                "path": component["path"],
                "role": component.get("role", "companion"),
                "cells": costs[component["name"]],
            }
        )
    steps.append(
        {
            "kind": "activate",
            "component": None,
            "path": None,
            "role": "activation",
            "cells": activation_cells,
        }
    )

    final = len(steps)
    system_bounds = [i + 1 for i, step in enumerate(steps) if step["role"] == "system"]
    kernel_boundary = max(system_bounds) if system_bounds else None

    safe: set[int] = set()
    labels: Dict[int, str] = {}
    policy_notes: List[str] = []
    if fallback:
        safe = set(range(final + 1))
        policy_notes.append(
            f"旧槽 {old_slot}（第 {old_generation} 代）在现行政策下始终可启动，"
            "且施工不触碰旧槽：每个写入边界都可停工，实际需要保留额为 0 格。"
        )
        for boundary in safe:
            labels[boundary] = "旧槽可依现行政策启动：此边界可停工"
    else:
        if not old_allowed:
            policy_notes.append(
                f"现行启动政策已不允许第 {old_generation} 代启动，旧槽不能作为回退。"
            )
        if not old_good:
            policy_notes.append(f"旧槽 {old_slot} 未记录为 good，不能作为回退。")
        if handover_first:
            policy_notes.append(
                f"旧槽必须先移交：目标槽 {target_slot} 就是现役旧槽，"
                "第一笔写入后旧系统不复存在。"
            )
        if old_allowed and old_good:
            safe.add(0)
            labels[0] = f"起点：旧槽 {old_slot}（第 {old_generation} 代）仍可独立启动"
        if kernel_boundary is not None:
            safe.add(kernel_boundary)
            labels[kernel_boundary] = "系统组件已齐：新槽内核可独立启动"
        safe.add(final)
        labels[final] = "整套核准字节已写入并切换试启：新槽可独立启动"

    needs: List[int] = []
    for boundary in range(final + 1):
        if boundary in safe:
            needs.append(0)
        else:
            nxt = min(s for s in safe if s > boundary)
            needs.append(sum(steps[i]["cells"] for i in range(boundary, nxt)))

    # 不可停段 = 连续非安全边界的极大游程，向前后各扩到最近的安全边界。
    # 每个边界都可停工时没有任何一段需要保留电量。
    segments: List[Dict[str, Any]] = []
    boundary = 0
    while boundary <= final:
        if boundary in safe:
            boundary += 1
            continue
        run_start = boundary
        while boundary + 1 <= final and (boundary + 1) not in safe:
            boundary += 1
        run_end = boundary  # 游程内最后一个非安全边界
        begin = max(0, run_start - 1)
        end = run_end + 1
        seg_steps = steps[begin:end]
        segments.append(
            {
                "index": len(segments) + 1,
                "from_boundary": begin,
                "to_boundary": end,
                "cells": sum(s["cells"] for s in seg_steps),
                "steps": [s["component"] or s["kind"] for s in seg_steps],
            }
        )
        boundary += 1
    worst = max((s["cells"] for s in segments), default=0)

    boundaries = []
    for boundary in range(final + 1):
        if boundary in safe:
            label = labels[boundary]
        else:
            label = f"不可停段内：掉电后须靠已签电量再写 {needs[boundary]} 格才到下一个可独立启动状态"
        boundaries.append(
            {
                "boundary": boundary,
                "safe": boundary in safe,
                "cells_to_next_safe": needs[boundary],
                "label": label,
            }
        )

    return {
        "schema": "museum-work-plan/v1",
        "machine": machine_id,
        "package": str(package_path),
        "package_order_id": approved.order_id,
        "generation": approved.generation,
        "package_set_digest": approved.set_digest,
        "target_slot": target_slot,
        "old_slot": old_slot,
        "old_generation": old_generation,
        "old_generation_allowed": old_allowed,
        "old_slot_good": old_good,
        "handover_first": handover_first,
        "old_slot_fallback": fallback,
        "policy_notes": policy_notes,
        "steps": steps,
        "boundaries": boundaries,
        "segments": segments,
        "worst_case_cells": worst,
        "total_write_cells": sum(s["cells"] for s in steps),
    }


def format_plan(plan: Dict[str, Any]) -> str:
    lines = [
        f"施工票作业计划：{plan['machine']} ← {plan['package']}（第 {plan['generation']} 代）",
        f"  整套摘要: {plan['package_set_digest']}",
        f"  目标槽: {plan['target_slot']} / 旧槽: {plan['old_slot']}（第 {plan['old_generation']} 代）"
        f" / 旧槽须先移交: {'是' if plan['handover_first'] else '否'}"
        f" / 旧槽可作回退: {'是' if plan['old_slot_fallback'] else '否'}",
    ]
    for note in plan["policy_notes"]:
        lines.append(f"  政策说明: {note}")
    lines.append("  边界表（每个可能失去市电的写入边界）：")
    for b in plan["boundaries"]:
        mark = "可独立启动" if b["safe"] else "不可停段中"
        lines.append(f"    边界 {b['boundary']}: {mark}，到下一可启动状态还需 {b['cells_to_next_safe']} 格 — {b['label']}")
    if plan["segments"]:
        lines.append("  不可停段：")
        for seg in plan["segments"]:
            steps = ", ".join(seg["steps"])
            lines.append(
                f"    第 {seg['index']} 段: 边界 {seg['from_boundary']}→{seg['to_boundary']}，"
                f"{seg['cells']} 格（{steps}）"
            )
    else:
        lines.append("  不可停段：无（任意边界都可停工）")
    lines.append(f"  最坏一段: {plan['worst_case_cells']} 格 / 全程合计: {plan['total_write_cells']} 格")
    return "\n".join(lines)


def _ticket(state: Dict[str, Any], ticket_id: str) -> Dict[str, Any]:
    try:
        return state.get("work_tickets", {})[ticket_id]
    except KeyError as exc:
        raise StateError(f"未知施工票: {ticket_id}") from exc


def issue_ticket(
    store: Store,
    state: Dict[str, Any],
    *,
    machine_id: str,
    package_dir: str | Path,
    target_slot: str,
    mode: str,
    holder: str,
    component_order: Optional[List[str]] = None,
    cell_costs: Optional[Dict[str, int]] = None,
    activation_cells: int = 1,
    handover_first: Optional[bool] = None,
    base_dir: Optional[Path] = None,
    ticket_file: Optional[str] = None,
) -> Dict[str, Any]:
    machine = state["machines"].get(machine_id)
    if machine is None:
        raise StateError(f"未知机器号: {machine_id}")
    if machine.get("trial_slot"):
        raise StateError(f"{machine_id} 已有等待开机的试启槽 {machine['trial_slot']}；请先开机并取得回执")
    for existing in state.get("work_tickets", {}).values():
        if existing["machine"] == machine_id and existing["status"] in ACTIVE_STATUSES:
            raise StateError(f"{machine_id} 已有进行中的施工票 {existing['id']}")

    plan = compile_work_plan(
        state,
        machine_id,
        package_dir,
        target_slot=target_slot,
        component_order=component_order,
        cell_costs=cell_costs,
        activation_cells=activation_cells,
        handover_first=handover_first,
        base_dir=base_dir,
    )
    seq = int(state.get("next_workticket_seq", 1))
    state["next_workticket_seq"] = seq + 1
    ticket_id = f"WT-{seq:04d}"
    lease = cabinet.issue_lease(
        store,
        state,
        ticket_id=ticket_id,
        machine=machine_id,
        holder=holder,
        mode=mode,
        segments=plan["segments"],
        worst_case_cells=plan["worst_case_cells"],
        package_set_digest=plan["package_set_digest"],
        generation=plan["generation"],
        target_slot=target_slot,
    )
    ticket: Dict[str, Any] = {
        "id": ticket_id,
        "machine": machine_id,
        "holder": holder,
        "package": plan["package"],
        "target_slot": target_slot,
        "generation": plan["generation"],
        "package_set_digest": plan["package_set_digest"],
        "mode": mode,
        "lease_id": lease["lease_id"],
        "plan": plan,
        "status": "issued",
        "next_step": 0,
        "written": {},
        "ticket_file": ticket_file,
        "created_at": utc_now(),
    }
    state.setdefault("work_tickets", {})[ticket_id] = ticket
    add_event(
        store,
        state,
        "workticket_issued",
        f"施工票 {ticket_id} 开出：{machine_id} 目标槽 {target_slot}，服务 {mode}，"
        f"最坏一段 {plan['worst_case_cells']} 格，已签 {lease['cells_held']} 格"
        f"（保单 {lease['lease_id']}，不可追回）。",
        machine_id=machine_id,
        ticket_id=ticket_id,
        lease_id=lease["lease_id"],
        holder=holder,
        mode=mode,
        worst_case_cells=plan["worst_case_cells"],
    )
    store.save(state)
    return ticket


def _coverage_end(ticket: Dict[str, Any], lease: Dict[str, Any]) -> int:
    segments = ticket["plan"]["segments"]
    if not segments:
        return len(ticket["plan"]["steps"])
    covered = int(lease["covered_through_segment"])
    if covered <= 0:
        return 0
    return int(segments[covered - 1]["to_boundary"])


def _mark_under_construction(state: Dict[str, Any], ticket: Dict[str, Any], approved: Any) -> None:
    machine = state["machines"][ticket["machine"]]
    target = ticket["target_slot"]
    ticket["slot_previous"] = machine["slots"].get(target)
    machine["slots"][target] = {
        "generation": approved.generation,
        "status": "writing",
        "approved": True,
        "order_id": ticket["id"],
        "file_digests": dict(ticket["written"]),
        "set_digest": None,
        "written_shift": state["clock"]["shift"],
        "last_result": None,
    }
    if target == machine.get("active_slot"):
        machine["state"] = "ticket_write_in_progress"


def _execute_within_coverage(
    store: Store,
    state: Dict[str, Any],
    ticket: Dict[str, Any],
    *,
    power_loss_after: Optional[int] = None,
) -> None:
    plan = ticket["plan"]
    machine = state["machines"][ticket["machine"]]
    lease = cabinet.get_lease(state, ticket["lease_id"])
    coverage = _coverage_end(ticket, lease)
    steps = plan["steps"]
    approved = verify_package(plan["package"])
    if approved.set_digest != plan["package_set_digest"]:
        raise StateError("盘上包已变化：整套摘要与施工票不符，停止施工")
    target = ticket["target_slot"]

    while ticket["next_step"] < coverage:
        index = ticket["next_step"]
        step = steps[index]
        if step["kind"] == "write":
            data = (approved.payload_root / step["path"]).read_bytes()
            digest = store.write_bytes_to_slot(ticket["machine"], target, step["path"], data)
            if digest != approved.file_digests[step["path"]]:
                raise StateError(f"写入复核失败: {step['path']}")
            ticket["written"][step["path"]] = digest
            if index == 0:
                _mark_under_construction(state, ticket, approved)
            else:
                slot = machine["slots"].get(target)
                if slot and slot.get("status") == "writing":
                    slot["file_digests"] = dict(ticket["written"])
            add_event(
                store,
                state,
                "workticket_step",
                f"施工票 {ticket['id']}：已写入组件 {step['component']}（第 {index + 1} 步，"
                f"边界 {index + 1}，本步 {step['cells']} 格）。",
                machine_id=ticket["machine"],
                ticket_id=ticket["id"],
                component=step["component"],
                boundary=index + 1,
            )
        else:  # activate：整套复核 + 切换持久化
            if set(ticket["written"]) != set(approved.file_digests):
                raise StateError("整套组件未写齐，不能激活切换")
            if set_digest(ticket["written"]) != approved.set_digest:
                raise StateError("整套摘要与核准不符，不能激活切换")
            machine["slots"][target] = {
                "generation": approved.generation,
                "status": "written",
                "approved": True,
                "order_id": ticket["id"],
                "file_digests": dict(ticket["written"]),
                "set_digest": approved.set_digest,
                "components": approved.components,
                "written_shift": state["clock"]["shift"],
                "last_result": None,
            }
            machine["trial_slot"] = target
            machine["state"] = "trial_awaiting_boot"
            ticket["status"] = "awaiting_boot"
            add_event(
                store,
                state,
                "workticket_activated",
                f"施工票 {ticket['id']}：整套核准字节已写入 {target} 槽并切换试启；"
                "新槽已可独立启动，断电保全责任到此结束。",
                machine_id=ticket["machine"],
                ticket_id=ticket["id"],
                slot=target,
            )
            cabinet.complete_lease(
                store,
                state,
                ticket["lease_id"],
                reason="新槽已可独立启动，断电保全责任结束",
            )
        ticket["next_step"] = index + 1
        store.save(state)
        if power_loss_after is not None and ticket["next_step"] == power_loss_after:
            raise PowerCut(f"boundary-{ticket['next_step']}")


def run_ticket(
    store: Store,
    state: Dict[str, Any],
    ticket_id: str,
    *,
    power_loss_after: Optional[int] = None,
) -> Dict[str, Any]:
    ticket = _ticket(state, ticket_id)
    if ticket["status"] == "awaiting_boot":
        raise StateError("施工票已完成写入并切换试启，请用 boot 取得开机回执")
    if ticket["status"] not in ACTIVE_STATUSES:
        raise StateError(f"施工票状态为 {ticket['status']}，不能继续写入")
    lease = cabinet.get_lease(state, ticket["lease_id"])
    if lease["status"] != "active":
        raise StateError("保单已结算，不能继续写入")
    coverage = _coverage_end(ticket, lease)
    if ticket["next_step"] >= coverage:
        raise StateError(
            f"已到达已签供能的可独立启动边界 {ticket['next_step']}；"
            f"请先回柜签下一段（ticket-advance {ticket_id}）"
        )
    ticket["status"] = "in_progress"
    _execute_within_coverage(store, state, ticket, power_loss_after=power_loss_after)
    store.save(state)
    return ticket


def resume_ticket(
    store: Store,
    state: Dict[str, Any],
    ticket_id: str,
    *,
    power_loss_after: Optional[int] = None,
) -> Dict[str, Any]:
    ticket = _ticket(state, ticket_id)
    plan = ticket["plan"]
    approved = verify_package(plan["package"])
    if approved.set_digest != plan["package_set_digest"]:
        raise StateError("盘上包与施工票不符，停止恢复")
    target = ticket["target_slot"]
    for rel_path, digest in ticket["written"].items():
        actual = sha256_file(store.slot_dir(ticket["machine"], target) / rel_path)
        if actual != digest:
            raise StateError(f"已落盘字节复核失败: {rel_path}；落盘恢复不能证实")
    lease = cabinet.get_lease(state, ticket["lease_id"])
    next_step = int(ticket["next_step"])
    for seg in plan["segments"]:
        if seg["from_boundary"] < next_step < seg["to_boundary"]:
            if int(lease["covered_through_segment"]) < int(seg["index"]):
                raise StateError(
                    f"断电保全失效：停在第 {seg['index']} 段不可停段内（边界 {next_step}），"
                    f"但保单只签到第 {lease['covered_through_segment']} 段"
                )
    add_event(
        store,
        state,
        "workticket_resumed",
        f"施工票 {ticket_id} 掉电恢复：已落盘 {next_step} 步字节复核通过，在保全覆盖内继续。",
        machine_id=ticket["machine"],
        ticket_id=ticket_id,
        boundary=next_step,
    )
    if ticket["status"] == "awaiting_boot":
        store.save(state)
        return ticket
    if ticket["status"] not in ACTIVE_STATUSES:
        raise StateError(f"施工票状态为 {ticket['status']}，不能恢复写入")
    ticket["status"] = "in_progress"
    _execute_within_coverage(store, state, ticket, power_loss_after=power_loss_after)
    store.save(state)
    return ticket


def advance_ticket(store: Store, state: Dict[str, Any], ticket_id: str) -> Dict[str, Any]:
    ticket = _ticket(state, ticket_id)
    lease = cabinet.get_lease(state, ticket["lease_id"])
    coverage = _coverage_end(ticket, lease)
    if ticket["next_step"] < coverage:
        raise StateError(
            f"尚未到达已签段的终点边界（当前 {ticket['next_step']} / {coverage}），不能提前换签"
        )
    lease = cabinet.advance_lease(store, state, ticket["lease_id"])
    add_event(
        store,
        state,
        "workticket_advanced",
        f"施工票 {ticket_id} 在边界 {ticket['next_step']} 签下第 "
        f"{lease['covered_through_segment']} 段（{lease['cells_held']} 格）。",
        machine_id=ticket["machine"],
        ticket_id=ticket_id,
        segment=lease["covered_through_segment"],
    )
    store.save(state)
    return ticket


def query_ticket(
    state: Dict[str, Any],
    ticket_id: Optional[str] = None,
    *,
    ticket_body: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if ticket_id is None and ticket_body is not None:
        ticket_id = str(ticket_body.get("ticket_id") or "")
    ticket = _ticket(state, ticket_id or "")
    lease_q = cabinet.query_lease(state, ticket["lease_id"])
    plan = ticket["plan"]
    return {
        "ticket_id": ticket["id"],
        "machine": ticket["machine"],
        "holder": ticket["holder"],
        "status": ticket["status"],
        "mode": ticket["mode"],
        "next_step": int(ticket["next_step"]),
        "total_steps": len(plan["steps"]),
        "worst_case_cells": plan["worst_case_cells"],
        **lease_q,
    }


def format_ticket_query(query: Dict[str, Any]) -> str:
    powered = query["powered_segment"]
    powered_text = f"第 {powered} 段（共 {query['segment_count']} 段）" if powered else "无需供能段"
    can_other = "是" if query["can_sign_other"] else "否"
    if query["status"] in ("awaiting_boot", "completed"):
        journey = "施工已完成：新槽已可独立启动，断电保全责任已结算"
    elif query["full_journey_guaranteed"]:
        journey = "现在离站可包完整施工（全程已在保）"
    else:
        journey = f"现在离站不能包完整施工（只保到第 {query['covered_through_segment']} 段）"
    return "\n".join(
        [
            f"票 {query['ticket_id']} / 保单 {query['lease_id']}（持票人 {query['holder']}，机器 {query['machine']}）",
            f"  服务: {query['mode']} / 票状态: {query['status']} / 进度: {query['next_step']}/{query['total_steps']} 步",
            f"  已获供能: {powered_text}；持有电量: {query['cells_held']} 格（不可追回: {'是' if query['irrevocable'] else '否'}）",
            f"  柜中可签: {query['cabinet_free_cells']} 格 / 总量 {query['cabinet_capacity']} 格；其余电量还能签给另一台: {can_other}",
            f"  持票人视角答复: {journey}",
        ]
    )


def format_ticket_body_check(body: Dict[str, Any], problems: List[str]) -> str:
    lines = []
    if problems:
        lines.append("票体自检未通过：")
        lines.extend(f"  - {p}" for p in problems)
        return "\n".join(lines)
    lines.append("票体自检通过（holder_mac 与票内 holder_key 相符，票体离柜后未被改动）")
    covered = body.get("covered_through_segment", 0)
    total = len(body.get("segments", []))
    lines.append(
        f"  持票人: {body.get('holder')} / 机器: {body.get('machine')} / 服务: {body.get('mode')}"
    )
    lines.append(
        f"  承诺范围: 已获供能第 {covered} 段（共 {total} 段）；持有 {body.get('cells_held')} 格；"
        f"不可追回: {'是' if body.get('irrevocable') else '否'}；全程最坏一段 {body.get('worst_case_cells')} 格"
    )
    lines.append("  说明: 离线自检证明票体未被改动；柜台可凭柜钥匙与台账进一步核对。")
    return "\n".join(lines)
