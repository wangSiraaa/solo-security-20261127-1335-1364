"""电池出借柜：按格签出带断电保全责任的保单。

柜中每一格电量同一时刻只能签给一张保单；已签出的保单**不可追回**，
只能由持票人本人在可独立启动边界交回并换下一段（分段服务），
或在新槽可独立启动后由柜台结算（全程服务）。

票体（凭据）由柜钥匙签名（cabinet_mac，柜台核对用），并内含一张
holder_key 自签（holder_mac）：持票人离柜断网后仍可仅凭票文件
自检票体未被改动；柜台则可凭柜钥匙与台账进一步核对真伪。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .errors import StateError
from .security import sign_payload, verify_signature
from .store import Store, add_event, new_device_secret, utc_now

MODE_FULL_JOURNEY = "full-journey"
MODE_SEGMENTED = "segmented"
MODES = (MODE_FULL_JOURNEY, MODE_SEGMENTED)

MODE_LABELS = {
    MODE_FULL_JOURNEY: "全程保单（接单时签走全程最坏格数）",
    MODE_SEGMENTED: "分段保单（只在每个可独立启动边界签下一段）",
}

TICKET_BODY_SCHEMA = "museum-work-ticket/v1"
_MAC_FIELDS = ("holder_mac", "cabinet_mac")


def _cabinet(state: Dict[str, Any]) -> Dict[str, Any]:
    cab = state.get("cabinet")
    if not cab:
        raise StateError("电池出借柜尚未初始化：请先运行 cabinet-init")
    return cab


def init_cabinet(store: Store, state: Dict[str, Any], capacity: int, *, force: bool = False) -> Dict[str, Any]:
    capacity = int(capacity)
    if capacity < 1:
        raise StateError("电池柜总量至少 1 格")
    if state.get("cabinet") and not force:
        raise StateError("电池柜已存在；如需重建请使用 --force（已有保单将作废）")
    state["cabinet"] = {
        "capacity": capacity,
        "secret": new_device_secret(),
        "next_lease_seq": 1,
        "leases": {},
        "holds": [],
    }
    add_event(store, state, "cabinet_init", f"电池出借柜上线：总量 {capacity} 格。")
    store.save(state)
    return state["cabinet"]


def free_cells(state: Dict[str, Any]) -> int:
    cab = _cabinet(state)
    held = sum(l["cells_held"] for l in cab["leases"].values() if l["status"] == "active")
    frozen = sum(h["cells"] for h in cab["holds"])
    return int(cab["capacity"]) - held - frozen


def get_lease(state: Dict[str, Any], lease_id: str) -> Dict[str, Any]:
    cab = _cabinet(state)
    try:
        return cab["leases"][lease_id]
    except KeyError as exc:
        raise StateError(f"未知保单号: {lease_id}") from exc


def freeze_cells(store: Store, state: Dict[str, Any], cells: int, *, ref: str, note: str = "") -> Dict[str, Any]:
    """为另一单冻结若干格；冻结不是保单，只缩小可签余额。"""
    _cabinet(state)
    cells = int(cells)
    if cells < 1:
        raise StateError("冻结格数至少 1 格")
    free = free_cells(state)
    if free < cells:
        raise StateError(f"柜中可签电量 {free} 格，不足以为 {ref} 冻结 {cells} 格")
    hold = {"ref": ref, "cells": cells, "note": note, "at": utc_now()}
    state["cabinet"]["holds"].append(hold)
    add_event(
        store,
        state,
        "cells_frozen",
        f"为另一单 {ref} 冻结 {cells} 格；柜中可签电量降至 {free_cells(state)} 格。",
    )
    store.save(state)
    return hold


def _mac_payload(body: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in body.items() if k not in _MAC_FIELDS}


def _sign_body(cab: Dict[str, Any], body: Dict[str, Any]) -> None:
    payload = _mac_payload(body)
    body["holder_mac"] = sign_payload(body["holder_key"], payload)
    body["cabinet_mac"] = sign_payload(cab["secret"], payload)


def selfcheck_ticket_body(body: Dict[str, Any]) -> List[str]:
    """持票人离线自检：只需票文件本身，不需要柜台状态。"""
    problems: List[str] = []
    if body.get("schema") != TICKET_BODY_SCHEMA:
        problems.append("票体 schema 不受支持")
    holder_key = body.get("holder_key")
    if not isinstance(holder_key, str) or not holder_key:
        problems.append("票体缺少 holder_key，无法自检")
    elif not verify_signature(holder_key, {**_mac_payload(body), "signature": body.get("holder_mac", "")}):
        problems.append("holder_mac 校验失败：票体离柜后被改动过")
    return problems


def verify_ticket_counter(state: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, List[str]]:
    """柜台核对：柜钥匙验 cabinet_mac，并与台账逐字段比对。

    返回 {"problems": [...], "notes": [...]}；problems 非空即核对失败。
    已结算保单若字段仍与台账一致，只记 note（凭据已失效，仅具审计意义）。
    """
    problems = selfcheck_ticket_body(body)
    notes: List[str] = []
    cab = _cabinet(state)
    if not verify_signature(cab["secret"], {**_mac_payload(body), "signature": body.get("cabinet_mac", "")}):
        problems.append("cabinet_mac 校验失败：不是本柜签出的票")
    lease = cab["leases"].get(body.get("lease_id"))
    if lease is None:
        problems.append("柜台台账中没有该保单号")
    else:
        if lease["ticket_id"] != body.get("ticket_id"):
            problems.append("票体施工票号与台账不一致")
        if lease["cells_held"] != body.get("cells_held"):
            problems.append("票面持有格数与台账不一致")
        if lease["covered_through_segment"] != body.get("covered_through_segment"):
            problems.append("票面已签段号与台账不一致")
        if lease["status"] != "active":
            notes.append(f"保单已结算（{lease['status']}），凭据已失效，仅具审计意义")
    return {"problems": problems, "notes": notes}


def issue_lease(
    store: Store,
    state: Dict[str, Any],
    *,
    ticket_id: str,
    machine: str,
    holder: str,
    mode: str,
    segments: List[Dict[str, Any]],
    worst_case_cells: int,
    package_set_digest: str,
    generation: int,
    target_slot: str,
) -> Dict[str, Any]:
    cab = _cabinet(state)
    if mode not in MODES:
        raise StateError(f"未知保单服务: {mode}（可选 {', '.join(MODES)}）")
    capacity = int(cab["capacity"])
    if worst_case_cells > capacity:
        raise StateError(
            f"作业计划最坏一段需 {worst_case_cells} 格，超过柜总量 {capacity} 格；"
            "任何时刻都签不出该段，不能开具施工票"
        )
    free = free_cells(state)
    if mode == MODE_FULL_JOURNEY:
        need = worst_case_cells
        covered = len(segments)
    else:
        need = segments[0]["cells"] if segments else 0
        covered = 1 if segments else 0
    if need > free:
        what = "全程最坏" if mode == MODE_FULL_JOURNEY else "首段"
        raise StateError(f"柜中可签电量 {free} 格，不足以签下{what}所需 {need} 格")

    seq = int(cab["next_lease_seq"])
    cab["next_lease_seq"] = seq + 1
    lease_id = f"BAT-{seq:04d}"
    now = utc_now()
    lease: Dict[str, Any] = {
        "lease_id": lease_id,
        "ticket_id": ticket_id,
        "machine": machine,
        "holder": holder,
        "mode": mode,
        "cells_held": need,
        "covered_through_segment": covered,
        "segment_count": len(segments),
        "segments": segments,
        "worst_case_cells": worst_case_cells,
        "irrevocable": True,
        "status": "active",
        "issued_at": now,
    }
    body: Dict[str, Any] = {
        "schema": TICKET_BODY_SCHEMA,
        "ticket_id": ticket_id,
        "lease_id": lease_id,
        "machine": machine,
        "holder": holder,
        "mode": mode,
        "generation": generation,
        "package_set_digest": package_set_digest,
        "target_slot": target_slot,
        "segments": segments,
        "worst_case_cells": worst_case_cells,
        "covered_through_segment": covered,
        "cells_held": need,
        "irrevocable": True,
        "issued_at": now,
        "updated_at": now,
        "holder_key": new_device_secret(),
    }
    _sign_body(cab, body)
    lease["ticket_body"] = body
    cab["leases"][lease_id] = lease
    add_event(
        store,
        state,
        "lease_issued",
        f"保单 {lease_id} 签出：{MODE_LABELS[mode]}，持票人 {holder}，"
        f"持有 {need} 格，已签段 {covered}/{len(segments)}；已签出的电量不可追回。",
        machine_id=machine,
        lease_id=lease_id,
        ticket_id=ticket_id,
        holder=holder,
        mode=mode,
        cells=need,
    )
    store.save(state)
    return lease


def advance_lease(store: Store, state: Dict[str, Any], lease_id: str) -> Dict[str, Any]:
    """分段服务：在可独立启动边界交回上一段、签下一段。

    若柜中可签电量（含本票交回的格数）不足以签下一段，则拒签且
    本票维持原状；已签给他人的电量一律不可追回。
    """
    cab = _cabinet(state)
    lease = get_lease(state, lease_id)
    if lease["status"] != "active":
        raise StateError(f"保单 {lease_id} 已结算，不能再签段")
    if lease["mode"] != MODE_SEGMENTED:
        raise StateError("全程保单在接单时已签走全程所需，无需逐段签收")
    segments = lease["segments"]
    covered = int(lease["covered_through_segment"])
    if covered >= len(segments):
        raise StateError("已签到最后一段，无需再签")
    nxt = segments[covered]
    free_if_swap = free_cells(state) + int(lease["cells_held"])
    if int(nxt["cells"]) > free_if_swap:
        raise StateError(
            f"第 {nxt['index']} 段需 {nxt['cells']} 格，柜中可签 {free_if_swap} 格"
            f"（含本票交回的 {lease['cells_held']} 格）；不能签下一段，"
            "已签给他人的电量不可追回"
        )
    lease["cells_held"] = int(nxt["cells"])
    lease["covered_through_segment"] = covered + 1
    body = dict(lease["ticket_body"])
    body.update(
        {
            "cells_held": lease["cells_held"],
            "covered_through_segment": lease["covered_through_segment"],
            "updated_at": utc_now(),
        }
    )
    _sign_body(cab, body)
    lease["ticket_body"] = body
    add_event(
        store,
        state,
        "lease_advanced",
        f"保单 {lease_id} 在可独立启动边界换签：第 {nxt['index']} 段 {nxt['cells']} 格。",
        machine_id=lease["machine"],
        lease_id=lease_id,
        ticket_id=lease["ticket_id"],
        segment=nxt["index"],
        cells=nxt["cells"],
    )
    store.save(state)
    return lease


def complete_lease(store: Store, state: Dict[str, Any], lease_id: str, *, reason: str) -> Dict[str, Any]:
    cab = _cabinet(state)
    lease = get_lease(state, lease_id)
    if lease["status"] != "active":
        return lease
    lease["status"] = "completed"
    lease["cells_held"] = 0
    lease["completed_at"] = utc_now()
    lease["completion_reason"] = reason
    body = dict(lease["ticket_body"])
    body.update(
        {
            "cells_held": 0,
            "settled": True,
            "updated_at": lease["completed_at"],
        }
    )
    _sign_body(cab, body)
    lease["ticket_body"] = body
    add_event(
        store,
        state,
        "lease_completed",
        f"保单 {lease_id} 结算：{reason}；格数已交回柜中，原凭据失效。",
        machine_id=lease["machine"],
        lease_id=lease_id,
        ticket_id=lease["ticket_id"],
    )
    store.save(state)
    return lease


def query_lease(state: Dict[str, Any], lease_id: str) -> Dict[str, Any]:
    """凭据查询：哪一段已获供能、其余电量是否还能签给另一台。"""
    cab = _cabinet(state)
    lease = get_lease(state, lease_id)
    free = free_cells(state)
    covered = int(lease["covered_through_segment"])
    total = int(lease["segment_count"])
    active = lease["status"] == "active"
    return {
        "lease_id": lease_id,
        "ticket_id": lease["ticket_id"],
        "machine": lease["machine"],
        "holder": lease["holder"],
        "mode": lease["mode"],
        "lease_status": lease["status"],
        "cells_held": int(lease["cells_held"]),
        "covered_through_segment": covered,
        "segment_count": total,
        "powered_segment": covered if covered else None,
        "full_journey_guaranteed": bool(active and covered >= total),
        "irrevocable": bool(lease["irrevocable"]),
        "cabinet_capacity": int(cab["capacity"]),
        "cabinet_free_cells": free,
        "can_sign_other": free > 0,
        "segments": lease["segments"],
    }


def cabinet_summary(state: Dict[str, Any]) -> Dict[str, Any]:
    cab = _cabinet(state)
    return {
        "capacity": int(cab["capacity"]),
        "free_cells": free_cells(state),
        "frozen_cells": sum(h["cells"] for h in cab["holds"]),
        "leases": list(cab["leases"].values()),
        "holds": list(cab["holds"]),
    }


def format_cabinet_status(state: Dict[str, Any]) -> str:
    summary = cabinet_summary(state)
    lines = [
        f"电池出借柜：总量 {summary['capacity']} 格 / 可签 {summary['free_cells']} 格 / "
        f"冻结 {summary['frozen_cells']} 格",
        "保单（已签出即不可追回）：",
    ]
    if not summary["leases"]:
        lines.append("  无")
    for lease in summary["leases"]:
        lines.append(
            f"  {lease['lease_id']} 票{lease['ticket_id']} 机{lease['machine']} "
            f"持票人{lease['holder']} {lease['mode']} 持有{lease['cells_held']}格 "
            f"已签段{lease['covered_through_segment']}/{lease['segment_count']} "
            f"状态{lease['status']}"
        )
    if summary["holds"]:
        lines.append("冻结（为另一单保留）：")
        for hold in summary["holds"]:
            note = f"（{hold['note']}）" if hold.get("note") else ""
            lines.append(f"  {hold['ref']}: {hold['cells']} 格{note}")
    return "\n".join(lines)
