"""核库席：对每个有效槽和组件按实际可访问性出具交接件。

交接件两类结论：

- ``access_terminated``（读受资格终止）：许可已随馆退出/epoch 轮换失效，
  或槽内已无该组件；凭据链证明“读不到”；
- ``material_erased``（材料实际清除）：清除后复核槽内确无字节，且登记
  介质已回到库内，可由报废库进一步处置。

核库席**不凭口头状态下结论**：外派未归设备的槽无法实地复核时，只能依据
历次安装边界出具 ``pending_verification`` 待核件，并写明待核理由。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .errors import StateError, VerificationError
from .reading import ReadingStore, reading_event
from .store import utc_now


def _new_handoff_id(state: Dict[str, Any]) -> str:
    seq = int(state.get("next_handoff_seq", 1))
    state["next_handoff_seq"] = seq + 1
    return f"HANDOFF-{seq:04d}"


def _license_is_live(state: Dict[str, Any], license_id: Optional[str]) -> tuple[bool, str]:
    if not license_id:
        return False, "无许可记录"
    lic = state.get("licenses", {}).get(license_id)
    if not lic:
        return False, f"未知许可 {license_id}"
    if state.get("revocations", {}).get(license_id):
        return False, "许可已在撤销登记册中注销"
    library = state["libraries"].get(lic["library"])
    if not library or library["status"] != "active":
        return False, f"{lic['library']} 已退出，受托关系终止"
    if int(lic["read_epoch"]) != int(library["read_epoch"]):
        return False, f"许可 epoch {lic['read_epoch']} 已被轮换到 {library['read_epoch']}"
    return True, "许可有效"


def audit_reading_slot(
    rstore: ReadingStore,
    state: Dict[str, Any],
    *,
    machine_id: str,
    slot: str,
    application_id: str,
) -> List[Dict[str, Any]]:
    """对一台设备的一个读档槽逐组件核对，产出交接件列表。"""
    machine = state["machines"].get(machine_id)
    if not machine:
        raise StateError(f"未知设备: {machine_id}")
    info = machine.get("reading_slots", {}).get(slot)
    if not info:
        raise StateError(f"{machine_id} 没有读档槽 {slot}")

    handoffs: List[Dict[str, Any]] = []
    dispatched = machine["location"] == "dispatched"
    installed = dict(info.get("installed_digests") or {})
    ever_installed = dict(info.get("ever_installed_digests") or installed)
    live, license_reason = _license_is_live(state, info.get("license_id"))
    actual = rstore.slot_material_digests(machine_id, slot) if not dispatched else {}

    # 逐组件：安装边界里出现过的每件材料都要给结论。
    tracked = sorted(
        set(ever_installed) | set(installed) | set(actual) | set(state["donation"]["materials"])
    )
    for rel_path in tracked:
        expected = state["donation"]["materials"][rel_path]
        if dispatched:
            # 设备在外，无法实地核对可访问性；只能引用安装边界和许可状态。
            conclusion = "pending_verification"
            basis = (
                f"设备外派至 {machine.get('dispatched_to')} 未归，无法实地复核；"
                f"安装边界登记 {rel_path} "
                + ("曾预装可读副本" if rel_path in ever_installed else "从未预装可读字节")
                + f"；许可状态：{license_reason}"
            )
            accessible_now: Optional[bool] = None
            actual_digest = None
        else:
            actual_digest = actual.get(rel_path)
            if actual_digest is None:
                # 槽内已无字节：区分“从未装过”与“已实际清除”。
                if rel_path in ever_installed:
                    conclusion = "material_erased"
                    basis = f"{rel_path} 曾按申请 {info.get('application_id')} 预装，清除后复核槽内无此字节"
                else:
                    conclusion = "access_terminated"
                    basis = f"安装边界显示 {rel_path} 从未写入该槽；本机仅持共享许可，现场连接资格：{license_reason}"
                accessible_now = False
            elif actual_digest != expected:
                raise VerificationError(f"{machine_id}/{slot} 的 {rel_path} 实际摘要与底片登记不符")
            elif not live:
                conclusion = "access_terminated"
                basis = f"字节仍在槽内但读受资格已终止：{license_reason}"
                accessible_now = False
            else:
                conclusion = "still_readable"
                basis = f"槽内字节与底片摘要一致且许可有效：{license_reason}"
                accessible_now = True

        record = {
            "handoff_id": _new_handoff_id(state),
            "application_id": application_id,
            "machine": machine_id,
            "slot": slot,
            "kind": "reading-component",
            "rel_path": rel_path,
            "expected_digest": expected,
            "actual_digest": actual_digest,
            "accessible_now": accessible_now,
            "license_id": info.get("license_id"),
            "license_live": live if not dispatched else False,
            "mode": info.get("mode"),
            "conclusion": conclusion,
            "basis": basis,
            "issued_by": "核库席",
            "at": utc_now(),
        }
        handoffs.append(record)
        state.setdefault("handoffs", []).append(record)

    reading_event(
        rstore,
        state,
        "slot_audited",
        f"核库席对 {machine_id}/{slot} 出具 {len(handoffs)} 份逐组件交接件。",
        machine_id=machine_id,
        application_id=application_id,
        conclusions=sorted({h["conclusion"] for h in handoffs}),
    )
    rstore.save(state)
    return handoffs


def audit_machine(
    rstore: ReadingStore,
    state: Dict[str, Any],
    *,
    machine_id: str,
    application_id: str,
) -> Dict[str, Any]:
    """对一台设备的全部有效读档槽出具交接件，并归并设备级待核理由。"""
    machine = state["machines"].get(machine_id)
    if not machine:
        raise StateError(f"未知设备: {machine_id}")
    all_handoffs: List[Dict[str, Any]] = []
    for slot in sorted(machine.get("reading_slots", {})):
        all_handoffs.extend(
            audit_reading_slot(
                rstore,
                state,
                machine_id=machine_id,
                slot=slot,
                application_id=application_id,
            )
        )

    open_reason: Optional[str] = None
    if machine["location"] == "dispatched":
        had_copy = any(
            info.get("installed_digests")
            for info in machine.get("reading_slots", {}).values()
        )
        # 以历次安装边界的不可变记录为准：槽位即便后来清空，也曾真持一份。
        boundary_copy = any(
            rec.get("machine") == machine_id and rec.get("copy_present_at_install")
            for rec in state.get("installations", {}).values()
        )
        had_copy = had_copy or boundary_copy
        if had_copy:
            open_reason = (
                f"外派机 {machine_id} 未归且安装边界显示曾预装可读副本，"
                "原件回库不能证明该副本已清除，必须待设备归库实地复核"
            )
        else:
            open_reason = (
                f"外派机 {machine_id} 未归，但安装边界可证实从未在该机存放可读内容；"
                "不得仅凭设备在外断言仍存一份，归库后补做零字节复核即可闭环"
            )

    summary = {
        "application_id": application_id,
        "machine": machine_id,
        "location": machine["location"],
        "handoff_ids": [h["handoff_id"] for h in all_handoffs],
        "conclusions": sorted({h["conclusion"] for h in all_handoffs}),
        "open_reason": open_reason,
        "at": utc_now(),
    }
    reading_event(
        rstore,
        state,
        "machine_audited",
        f"设备 {machine_id} 核库完成：{summary['conclusions']}"
        + (f"；待核：{open_reason}" if open_reason else "；无待核项。"),
        machine_id=machine_id,
        application_id=application_id,
        open_reason=open_reason,
    )
    rstore.save(state)
    return {"summary": summary, "handoffs": all_handoffs}


def audit_donation(
    rstore: ReadingStore,
    state: Dict[str, Any],
    *,
    application_id: str,
) -> Dict[str, Any]:
    """整笔捐赠层面的核库汇总：供报废库判断能否签全销凭据。"""
    machine_reports = []
    all_open: List[str] = []
    all_conclusions: List[str] = []
    for machine_id in sorted(state["machines"]):
        report = audit_machine(
            rstore,
            state,
            machine_id=machine_id,
            application_id=application_id,
        )
        machine_reports.append(report["summary"])
        all_conclusions.extend(report["summary"]["conclusions"])
        if report["summary"]["open_reason"]:
            all_open.append(report["summary"]["open_reason"])

    # 源底片/登记介质层面：还有哪件在设备槽里、哪件已回库。
    media_rows = []
    for media_id, media in sorted(state["media"].items()):
        media_rows.append(
            {
                "media_id": media_id,
                "rel_path": media["rel_path"],
                "status": media["status"],
                "holder": media["holder"],
                "loaded_machine": media.get("loaded_machine"),
            }
        )

    entrusted = {lic["library"] for lic in state.get("licenses", {}).values()}
    active_libraries = [
        lib_id
        for lib_id in entrusted
        if state["libraries"][lib_id]["status"] == "active"
    ]
    readable_copies = []
    for mid, m in state["machines"].items():
        if m["location"] == "dispatched":
            for slot, info in m.get("reading_slots", {}).items():
                if info.get("installed_digests"):
                    readable_copies.append(f"{mid}/{slot}（外派未归，曾装副本）")
            continue
        for slot, info in m.get("reading_slots", {}).items():
            if rstore.slot_material_digests(mid, slot):
                live, _ = _license_is_live(state, info.get("license_id"))
                if live:
                    readable_copies.append(f"{mid}/{slot}（在库且仍可读）")

    ready_for_depot = not active_libraries and not all_open and not readable_copies
    summary = {
        "application_id": application_id,
        "donation_id": state["donation"]["id"],
        "active_libraries": active_libraries,
        "dispatched_open_reasons": all_open,
        "still_readable_copies": readable_copies,
        "media": media_rows,
        "machine_reports": machine_reports,
        "conclusion_set": sorted(set(all_conclusions)),
        "ready_for_depot_certification": ready_for_depot,
        "at": utc_now(),
    }
    reading_event(
        rstore,
        state,
        "donation_audited",
        f"捐赠 {state['donation']['id']} 核库汇总："
        f"在馆有效阅览室={active_libraries or '无'}，待核={len(all_open)} 项，"
        f"仍可读副本={readable_copies or '无'}；"
        f"可送报废库签全销={'是' if ready_for_depot else '否'}。",
        application_id=application_id,
        ready=ready_for_depot,
    )
    rstore.save(state)
    return summary


def explain_installation_boundaries(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """输出历次实际安装边界，供共享模式在两馆都退后证明复制范围。"""
    rows = []
    for app_id, rec in sorted(state["installations"].items()):
        rows.append(
            {
                "application_id": app_id,
                "machine": rec["machine"],
                "library": rec["library"],
                "mode": rec["mode"],
                "slot": rec["slot"],
                "readable_copy_present": rec.get(
                    "copy_present_at_install", rec["readable_copy_present"]
                ),
                "materials": rec.get(
                    "installed_materials_at_install",
                    sorted(rec.get("installed_digests", {})),
                ),
                "dispatched_to": rec.get("dispatched_to"),
            }
        )
    return rows
