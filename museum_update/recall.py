"""Component recall, per-slot disposition, verified replacements, and door service.

Recall is keyed to *bytes*: the publisher lists the SHA-256 digests of a
component that must come out of service.  Any machine slot -- the active
slot, the standby ``b`` slot, or the factory fifth generation -- whose
recorded file digest matches is affected.  A second generation-6 package with
different component bytes can therefore stay in service even though it is the
same generation.

The repair bench produces a per-machine, per-slot disposition list:

* standby / non-active bytes hit  -> ``quarantine_spare`` (封存备件);
* the in-service slot hits, floor and deadline policy still allow the other
  slot's system -> an operator can copy that verified safe system into the
  in-service slot with ``replace_slot`` (``replaced``, 安全副本接替);
* otherwise the in-service component is stopped (``deactivate_active``,
  停用在役组件).

The exhibition watches doors from the usable-machine list the bench hands
over.  A substitute is a *different, verified* machine whose safe ``b`` bytes
are wired to a paused door; the wire is confirmed only after the door paused.
A pre-locked standby skips the pause but costs idle capacity.  A recall number
can always be queried for which doors are still served, including after the
controller restarts.
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Tuple

from .errors import StateError
from .security import canonical_json, sha256_bytes
from .store import Store, add_event, utc_now


DISPOSITIONS = {
    "quarantine_spare": "封存备件：非现役槽命中召回，已就地封存，不得用于接替",
    "deactivate_active": "停用在役组件：现役槽命中召回且无经核验的安全副本接替",
    "replaced": "已用安全副本接替：现役槽的召回字节已由经核验的安全副本接替",
    "no_action": "不命中召回，保持原状",
    "unknown": "槽状态不可复核，需现场人工确认",
}


class _MemoryStore:
    """Event sink for read-only previews (state events only, no journal)."""

    append_journal = staticmethod(lambda event: None)
    save = staticmethod(lambda state: None)


_MEMORY_STORE = _MemoryStore()


def _event(
    store: Optional[Store],
    state: Dict[str, Any],
    kind: str,
    message: str,
    *,
    machine_id: Optional[str] = None,
    **details: Any,
) -> Dict[str, Any]:
    return add_event(
        store or _MEMORY_STORE, state, kind, message, machine_id=machine_id, **details
    )


# --------------------------------------------------------------------------- #
# Slot accessors                                                               #
# --------------------------------------------------------------------------- #


def slot_generation(machine: Dict[str, Any], slot: str) -> Optional[int]:
    info = machine.get("slots", {}).get(slot)
    return int(info["generation"]) if info else None


def slot_source(machine: Dict[str, Any], slot: str) -> Optional[str]:
    info = machine.get("slots", {}).get(slot)
    if not info:
        return None
    return info.get("source") or ("gen5" if info.get("generation") == 5 else "gen6_package")


def slot_file_digests(machine: Dict[str, Any], slot: str) -> Dict[str, str]:
    return dict((machine.get("slots", {}).get(slot) or {}).get("file_digests") or {})


def slot_components(machine: Dict[str, Any], slot: str) -> List[Dict[str, Any]]:
    return list((machine.get("slots", {}).get(slot) or {}).get("components") or [])


def slot_set_digest(machine: Dict[str, Any], slot: str) -> Optional[str]:
    return (machine.get("slots", {}).get(slot) or {}).get("set_digest")


def present_slots(machine: Dict[str, Any]) -> List[str]:
    return sorted(machine.get("slots", {}))


def slot_hits(
    machine: Dict[str, Any], slot: str, recall: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """Components in a slot whose recorded digest is on the recall list."""
    digests = slot_file_digests(machine, slot)
    hit_digests = set(recall["digests"])
    hits: List[Dict[str, Any]] = []
    for comp in slot_components(machine, slot):
        if comp.get("name") != recall["component"]:
            continue
        actual = digests.get(comp.get("path"))
        if actual is not None and actual in hit_digests:
            hits.append(
                {
                    "name": comp.get("name"),
                    "path": comp.get("path"),
                    "digest": actual,
                    "role": comp.get("role"),
                }
            )
    return hits


def recalled_by(
    state: Dict[str, Any], machine: Dict[str, Any], slot: str
) -> Optional[Dict[str, Any]]:
    """First registered recall whose bytes match this slot, if any."""
    for record in state.get("recalls", {}).values():
        if slot_hits(machine, slot, record):
            return record
    return None


def slot_serving(state: Dict[str, Any], machine: Dict[str, Any], slot: str) -> bool:
    """Whether a slot's bytes are fit to serve right now."""
    info = machine.get("slots", {}).get(slot) or {}
    if info.get("status") not in ("good", "written"):
        return False
    marker = info.get("recall") or {}
    if marker.get("result") in ("quarantined", "deactivated"):
        return False
    if recalled_by(state, machine, slot) is not None:
        return False
    return True


# --------------------------------------------------------------------------- #
# Recall registry                                                              #
# --------------------------------------------------------------------------- #


def issue_recall(
    store: Store,
    state: Dict[str, Any],
    *,
    recall_id: str,
    component: str,
    digests: List[str],
    by: str = "publisher",
    note: str = "",
) -> Dict[str, Any]:
    recall_id = str(recall_id or "").strip()
    component = str(component or "").strip()
    if not recall_id:
        raise StateError("召回单需要 recall_id")
    if not component:
        raise StateError("召回单需要 component 名称")
    canonical = sorted({str(d).strip() for d in digests if str(d).strip()})
    if not canonical:
        raise StateError("召回单至少需要一个组件字节摘要")
    recalls = state.setdefault("recalls", {})
    existing = recalls.get(recall_id)
    if existing is not None:
        if existing.get("component") != component or sorted(existing.get("digests", [])) != canonical:
            raise StateError(f"召回号 {recall_id} 已存在且内容不同；召回单不可就地改写")
        return existing
    record = {
        "recall_id": recall_id,
        "component": component,
        "digests": canonical,
        "digests_sha256": sha256_bytes(canonical_json(canonical)),
        "issued_at": utc_now(),
        "issued_shift": int(state["clock"]["shift"]),
        "by": by,
        "note": note,
        "status": "open",
    }
    recalls[recall_id] = record
    _event(
        store,
        state,
        "recall_issued",
        f"发布组件召回 {recall_id}：{component} 的 {len(canonical)} 个字节摘要列入召回。",
        recall_id=recall_id,
        component=component,
    )
    store.save(state)
    return record


def get_recall(state: Dict[str, Any], recall_id: str) -> Dict[str, Any]:
    try:
        return state["recalls"][recall_id]
    except KeyError as exc:
        raise StateError(f"未知召回号: {recall_id}") from exc


# --------------------------------------------------------------------------- #
# Disposition computation                                                      #
# --------------------------------------------------------------------------- #


def slot_disposition(
    machine: Dict[str, Any], slot: str, recall: Dict[str, Any]
) -> Dict[str, Any]:
    info = machine.get("slots", {}).get(slot) or {}
    hits = slot_hits(machine, slot, recall)
    marker = info.get("recall") or {}
    active = slot == machine.get("active_slot")
    replacement = info.get("replacement")

    if replacement:
        disposition = "replaced"
    elif hits or marker.get("result") in ("quarantined", "deactivated"):
        disposition = "deactivate_active" if active else "quarantine_spare"
    elif info.get("status") in ("empty", "failed", "bad", "quarantined"):
        disposition = "unknown"
    else:
        disposition = "no_action"

    digests = slot_file_digests(machine, slot)
    return {
        "machine": machine["id"],
        "slot": slot,
        "role": "active" if active else "standby",
        "generation": slot_generation(machine, slot),
        "source": slot_source(machine, slot),
        "status": info.get("status"),
        "recalled": bool(hits) or bool(marker),
        "disposition": disposition,
        "disposition_text": DISPOSITIONS[disposition],
        "hits": hits,
        "file_set_sha256": sha256_bytes(canonical_json(digests)) if digests else None,
        "recorded_set_digest": slot_set_digest(machine, slot),
        "quarantined_at": info.get("quarantined_at"),
        "replacement": replacement,
    }


def _safe_donor_slot(
    state: Dict[str, Any], machine: Dict[str, Any], exclude: str, recall: Dict[str, Any]
) -> Optional[str]:
    """Highest-generation same-machine slot that is byte-safe and may boot."""
    from .controller import boot_block_reason

    floor = int(machine.get("min_boot_generation", 5))
    best, best_gen = None, -1
    for slot in sorted(machine.get("slots", {})):
        if slot == exclude:
            continue
        info = machine["slots"][slot]
        if info.get("status") not in ("good", "written"):
            continue
        if slot_hits(machine, slot, recall):
            continue
        if (info.get("recall") or {}).get("result") in ("quarantined", "deactivated"):
            continue
        generation = int(info.get("generation", 0))
        if generation < floor:
            continue
        if boot_block_reason(state, machine, generation) is not None:
            continue
        if generation > best_gen:
            best, best_gen = slot, generation
    return best


def _apply_replacement(
    store: Optional[Store],
    state: Dict[str, Any],
    machine: Dict[str, Any],
    slot: str,
    donor_slot: str,
    recall: Optional[Dict[str, Any]],
    *,
    by: str,
    note: str,
) -> None:
    donor = machine["slots"][donor_slot]
    donor_generation = int(donor.get("generation", 0))
    donor_digests = dict(donor.get("file_digests") or {})
    if store is not None:
        copied = store.copy_verified_payload(
            machine["id"], slot, store.slot_dir(machine["id"], donor_slot), list(donor_digests)
        )
        if copied != donor_digests:
            raise StateError("接替副本写槽后复核摘要不一致")
    target = machine["slots"][slot]
    target.update(
        {
            "generation": donor_generation,
            "status": "good",
            "approved": True,
            "order_id": donor.get("order_id"),
            "file_digests": donor_digests,
            "set_digest": donor.get("set_digest") or sha256_bytes(canonical_json(donor_digests)),
            "components": copy.deepcopy(donor.get("components") or []),
            "source": slot_source(machine, donor_slot) or "gen6_package",
            "last_result": "pass",
            "last_self_check_shift": int(state["clock"]["shift"]),
            "replacement": {
                "recall_id": recall["recall_id"] if recall else None,
                "from_slot": donor_slot,
                "from_generation": donor_generation,
                "at": utc_now(),
                "by": by,
                "note": note,
            },
        }
    )
    target["recall"] = {
        "recall_id": recall["recall_id"] if recall else None,
        "result": "replaced",
        "component": recall["component"] if recall else None,
        "at": utc_now(),
        "by": by,
    }
    if slot == machine.get("active_slot"):
        machine["state"] = "gen6_active_uncommitted" if donor_generation >= 6 else "gen5_active"
        machine["consecutive_good"] = 0
        machine.pop("recalled_stop", None)
    _event(
        store,
        state,
        "replacement_copied",
        f"{machine['id']} {slot} 槽的召回字节已由本机 {donor_slot} 槽经核验的第 "
        f"{donor_generation} 代安全副本接替。",
        machine_id=machine["id"],
        recall_id=recall["recall_id"] if recall else None,
        slot=slot,
        from_slot=donor_slot,
    )


def _quarantine(
    state: Dict[str, Any], machine: Dict[str, Any], slot: str, recall: Dict[str, Any], *, by: str
) -> None:
    target = machine["slots"][slot]
    target["status"] = "quarantined"
    target["quarantined_at"] = utc_now()
    target["recall"] = {
        "recall_id": recall["recall_id"],
        "result": "quarantined",
        "component": recall["component"],
        "at": utc_now(),
        "by": by,
    }
    _event(
        None,
        state,
        "slot_quarantined",
        f"{machine['id']} {slot} 槽命中召回，封存为备件，不得用于接替。",
        machine_id=machine["id"],
        recall_id=recall["recall_id"],
        slot=slot,
    )


def _deactivate(
    state: Dict[str, Any], machine: Dict[str, Any], slot: str, recall: Dict[str, Any], *, by: str
) -> None:
    target = machine["slots"][slot]
    target["status"] = "recalled"
    target["recall"] = {
        "recall_id": recall["recall_id"],
        "result": "deactivated",
        "component": recall["component"],
        "at": utc_now(),
        "by": by,
    }
    machine["state"] = "recalled_stopped"
    machine["recalled_stop"] = {
        "recall_id": recall["recall_id"],
        "slot": slot,
        "generation": int(target.get("generation", 0)),
        "at": utc_now(),
    }
    _event(
        None,
        state,
        "active_deactivated",
        f"{machine['id']} 现役 {slot} 槽命中召回且无经核验的安全副本，停用在役组件，机器停止服务。",
        machine_id=machine["id"],
        recall_id=recall["recall_id"],
        slot=slot,
    )


def _resolve_recall(
    store: Optional[Store], state: Dict[str, Any], recall: Dict[str, Any], *, by: str, note: str
) -> List[Dict[str, Any]]:
    """Quarantine standby hits and deactivate in-service hits.

    Automatic replacement is deliberately *not* performed here: whether any
    same-machine copy may lawfully take over depends on the min-boot floor and
    deadline policy, so that is an explicit operator action (``replace_slot``).
    """
    entries: List[Dict[str, Any]] = []
    for machine in state["machines"].values():
        for slot in present_slots(machine):
            entry = slot_disposition(machine, slot, recall)
            info = machine["slots"][slot]
            if entry["hits"] and not info.get("replacement"):
                if entry["role"] == "active":
                    _deactivate(state, machine, slot, recall, by=by)
                else:
                    _quarantine(state, machine, slot, recall, by=by)
                entry = slot_disposition(machine, slot, recall)
            entries.append(entry)
    return entries


def replace_slot(
    store: Store,
    state: Dict[str, Any],
    machine_id: str,
    slot: str,
    *,
    recall_id: Optional[str] = None,
    by: str = "repair-bench",
    note: str = "",
) -> Dict[str, Any]:
    """Copy a same-machine verified safe system into a recalled slot (安全副本接替)."""
    machine = state["machines"].get(machine_id)
    if machine is None:
        raise StateError(f"未知机器号: {machine_id}")
    if slot not in machine.get("slots", {}):
        raise StateError(f"{machine_id} 没有 {slot} 槽；现有槽: {sorted(machine.get('slots', {}))}")
    recall = get_recall(state, recall_id) if recall_id else None
    donor = _safe_donor_slot(state, machine, slot, recall or {"component": "n/a", "digests": []})
    if donor is None:
        raise StateError(
            f"{machine_id} 没有满足最低代次/停用班点、且字节安全的本机可接替槽；"
            "无法用安全副本接替，只能停用或由替机接线"
        )
    _apply_replacement(store, state, machine, slot, donor, recall, by=by, note=note)
    store.save(state)
    return slot_disposition(machine, slot, recall or {"component": "n/a", "digests": []})


def _machine_usable(
    state: Dict[str, Any], machine: Dict[str, Any]
) -> Tuple[bool, str]:
    if machine.get("state") in ("disabled_repair_required", "retired_stopped", "recalled_stopped"):
        return False, f"机器登记为 {machine['state']}"
    active = machine.get("active_slot")
    if not slot_serving(state, machine, active):
        return False, "现役槽命中召回或不可用"
    if int(slot_generation(machine, active) or 0) < int(machine.get("min_boot_generation", 5)):
        return False, "现役代次低于最低可启动代次"
    return True, "现役系统可服务"


# --------------------------------------------------------------------------- #
# Door service                                                                 #
# --------------------------------------------------------------------------- #


DOOR_LABELS = {
    "served_by_original": "原机继续服务",
    "served_by_replacement": "原机经安全副本接替后服务",
    "served_by_substitute": "替机（安全副本）接线接班",
    "served_by_locked_standby": "事前锁定备机接班",
    "paused_needs_loan": "暂停，等待集中调借/交接",
    "paused_until_handoff": "暂停，待确认交接",
    "paused_no_usable_machine": "暂停，无可用机器",
}


def final_doors(state: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """What each exhibition door is actually served by right now.

    Priority: if the home machine's own operative slot is byte-safe, the door
    stays (or returns) on the original machine even if a substitute wire is
    present.  Only when the home system is recalled/paused does a confirmed
    substitute wire (or a pre-locked standby) keep the door open.
    """
    doors: Dict[str, Dict[str, Any]] = {}
    for door, placement in sorted(state.get("door_placements", {}).items()):
        home_mid = placement.get("home_machine") or placement.get("machine")
        home_slot = placement.get("home_slot") or placement.get("slot")
        home = state["machines"].get(home_mid) if home_mid else None
        wire_mid = placement.get("wired_machine")
        wire_slot = placement.get("wired_slot")
        serving, served_by, status = False, home_mid, "paused_needs_loan"
        replacement_from = None

        if home is not None and home_slot and slot_serving(state, home, home_slot):
            serving, served_by, status = True, home_mid, "served_by_original"
            info = home.get("slots", {}).get(home_slot) or {}
            replacement_from = (info.get("replacement") or {}).get("from_slot")
            if replacement_from:
                status = "served_by_replacement"
        elif (
            placement.get("handoff_confirmed")
            and wire_mid
            and wire_mid != home_mid
            and wire_mid in state["machines"]
            and slot_serving(state, state["machines"][wire_mid], wire_slot)
        ):
            serving, served_by, status = True, wire_mid, "served_by_substitute"
        elif placement.get("standby_machine"):
            sb = state["machines"].get(placement["standby_machine"])
            if sb is not None and slot_serving(state, sb, placement.get("standby_slot") or "b"):
                serving, served_by, status = True, placement["standby_machine"], "served_by_locked_standby"

        actual_slot = home_slot if served_by == home_mid else wire_slot
        actual_gen = None
        if served_by in state["machines"] and actual_slot:
            actual_gen = slot_generation(state["machines"][served_by], actual_slot)
        doors[door] = {
            "door": door,
            "machine": served_by,
            "home_machine": home_mid,
            "home_slot": home_slot,
            "wired_machine": wire_mid,
            "wired_slot": wire_slot,
            "slot": actual_slot,
            "generation": actual_gen,
            "serving": serving,
            "status": status,
            "status_text": DOOR_LABELS.get(status, status),
            "replacement_from": replacement_from,
            "strategy": placement.get("strategy"),
            "standby_machine": placement.get("standby_machine"),
        }
    return doors


def _collection_summary(doors: Dict[str, Dict[str, Any]]) -> str:
    return "; ".join(f"{d}={doors[d]['status']}" for d in sorted(doors))


def door_query(state: Dict[str, Any], recall_id: str) -> Dict[str, Dict[str, Any]]:
    """Door-by-door answer for a recall number, first pass vs. now."""
    live = final_doors(state)
    first: Dict[str, Dict[str, Any]] = {}
    for event in state.get("recall_processing", {}).get(recall_id, {}).get("events", []):
        for d in event.get("doors", []):
            first.setdefault(d["door"], d)
    history = state.get("handoff_history", {})
    result: Dict[str, Dict[str, Any]] = {}
    for door, entry in live.items():
        merged = dict(entry)
        merged["recall_id"] = recall_id
        merged["first_pass_status"] = (first.get(door) or {}).get("status")
        merged["status_consistent"] = (
            first.get(door) is None or first[door].get("status") == entry["status"]
        )
        merged["takeover_history"] = list(history.get(door, []))
        merged["collection_summary"] = _collection_summary(live)
        result[door] = merged
    return result


# --------------------------------------------------------------------------- #
# Assessment / processing                                                      #
# --------------------------------------------------------------------------- #


def _machine_view(state: Dict[str, Any], machine: Dict[str, Any], recall: Dict[str, Any]) -> Dict[str, Any]:
    entries = [slot_disposition(machine, s, recall) for s in present_slots(machine)]
    usable, why = _machine_usable(state, machine)
    placement = state.get("door_placements", {}).get(machine["id"])
    return {
        "machine": machine["id"],
        "assessment": {"usable": usable, "reason": why},
        "door_lock_evaluation": {
            "strategy": placement.get("strategy") if placement else None,
            "door": placement.get("door") if placement else None,
            "locked": bool(placement and placement.get("standby_machine")),
        },
        "slots": entries,
    }


def _build_report(state: Dict[str, Any], recall_id: str, *, applied: bool) -> Dict[str, Any]:
    recall = get_recall(state, recall_id)
    machines = [_machine_view(state, m, recall) for m in state["machines"].values()]
    usable = sorted(mid for mid, m in state["machines"].items() if _machine_usable(state, m)[0])
    return {
        "recall_id": recall_id,
        "recall": recall,
        "shift": int(state["clock"]["shift"]),
        "component": recall["component"],
        "applied": applied,
        "machines": machines,
        "doors": door_query(state, recall_id),
        "usable_machines": usable,
    }


def assess_recall(
    store: Optional[Store],
    state: Dict[str, Any],
    recall_id: str,
    *,
    apply: bool = True,
    by: str = "repair-bench",
    note: str = "",
) -> Dict[str, Any]:
    """Per-machine, per-slot disposition list for one recall number."""
    get_recall(state, recall_id)  # validate before any mutation
    if not apply:
        scratch = copy.deepcopy(state)
        _resolve_recall(None, scratch, get_recall(scratch, recall_id), by=by, note=note)
        return _build_report(scratch, recall_id, applied=False)

    recall = get_recall(state, recall_id)
    entries = _resolve_recall(store, state, recall, by=by, note=note)
    doors = final_doors(state)
    usable = sorted(mid for mid, m in state["machines"].items() if _machine_usable(state, m)[0])
    processing = state.setdefault("recall_processing", {}).setdefault(recall_id, {})
    event = {
        "at": utc_now(),
        "shift": int(state["clock"]["shift"]),
        "by": by,
        "note": note,
        "dispositions": [
            {
                "machine": e["machine"],
                "slot": e["slot"],
                "disposition": e["disposition"],
                "generation": e["generation"],
                "recalled": e["recalled"],
                "replacement_from": (e.get("replacement") or {}).get("from_slot"),
            }
            for e in entries
        ],
        "doors": [
            {"door": d, "machine": doors[d]["machine"], "status": doors[d]["status"]}
            for d in sorted(doors)
        ],
        "usable_machines": usable,
    }
    processing.setdefault("events", []).append(event)
    if store is not None:
        _event(
            store,
            state,
            "recall_applied",
            f"按召回 {recall_id} 完成逐机逐槽处置。",
            recall_id=recall_id,
        )
        store.save(state)
    return _build_report(state, recall_id, applied=True)


# --------------------------------------------------------------------------- #
# Door assignment, substitution, and handoff                                   #
# --------------------------------------------------------------------------- #


def assign_door(
    store: Store,
    state: Dict[str, Any],
    door: str,
    machine_id: str,
    *,
    slot: str = "a",
    standby_machine: Optional[str] = None,
) -> Dict[str, Any]:
    machine = state["machines"].get(machine_id)
    if machine is None:
        raise StateError(f"未知机器号: {machine_id}")
    if slot not in machine.get("slots", {}):
        raise StateError(f"{machine_id} 没有 {slot} 槽，不能安排到门口 {door}")
    if standby_machine:
        if standby_machine not in state["machines"]:
            raise StateError(f"未知备机: {standby_machine}")
        if "b" not in state["machines"][standby_machine].get("slots", {}):
            raise StateError(f"{standby_machine} 没有 b 备槽，不能作为门 {door} 的锁定备机")
    placements = state.setdefault("door_placements", {})
    for p in placements.values():
        if p.get("door") == door:
            continue
        if p.get("home_machine") == machine_id:
            raise StateError(f"{machine_id} 已值守门 {p['door']}，同一借机不能同时守两扇门")
    placement = {
        "door": door,
        "home_machine": machine_id,
        "home_slot": slot,
        "wired_machine": machine_id,
        "wired_slot": slot,
        "strategy": "strategic-lock" if standby_machine else "onsite-loan",
        "standby_machine": standby_machine,
        "standby_slot": "b" if standby_machine else None,
        "handoff_confirmed": False,
        "assigned_at": utc_now(),
        "assigned_shift": int(state["clock"]["shift"]),
    }
    placements[door] = placement
    _event(
        store,
        state,
        "door_assigned",
        f"展厅门 {door} 由 {machine_id} {slot} 值守（{placement['strategy']}）。"
        + (f" 事前锁备机 {standby_machine}。" if standby_machine else ""),
        machine_id=machine_id,
        door=door,
        strategy=placement["strategy"],
        standby_machine=standby_machine,
    )
    store.save(state)
    return placement


def confirm_handoff(
    store: Store,
    state: Dict[str, Any],
    door: str,
    machine_id: Optional[str] = None,
    *,
    by: str = "exhibition-staff",
) -> Dict[str, Any]:
    """Wire a paused door to a different, verified machine's safe ``b`` slot.

    A shared on-site pool requires the door to pause until this confirmation;
    the same borrowed machine may never guard two doors at once.
    """
    placement = state.get("door_placements", {}).get(door)
    if not placement:
        raise StateError(f"门 {door} 没有值守记录，无法确认交接")
    home = placement.get("home_machine")
    candidates: List[str] = []
    for mid, other in state["machines"].items():
        if mid == home:
            continue
        b = other.get("slots", {}).get("b")
        if not b or b.get("status") not in ("good", "written"):
            continue
        if not slot_serving(state, other, "b"):
            continue
        candidates.append(mid)
    prelocked = placement.get("standby_machine")
    if machine_id is None:
        if prelocked in candidates:
            machine_id = prelocked
        elif candidates:
            machine_id = sorted(candidates)[0]
        else:
            raise StateError(f"门 {door} 暂无经核验的替机可确认交接")
    if machine_id not in candidates:
        raise StateError(f"{machine_id} 的 b 备槽不是经核验的安全副本，不能接替门 {door}")
    for other_door, other in state["door_placements"].items():
        if (
            other_door != door
            and other.get("handoff_confirmed")
            and other.get("wired_machine") == machine_id
            and other.get("wired_machine") != other.get("home_machine")
        ):
            raise StateError(f"{machine_id} 已接线接替门 {other_door}，同一借机不能同时守两扇门")
    placement.update(
        {
            "wired_machine": machine_id,
            "wired_slot": "b",
            "handoff_confirmed": True,
            "handoff_from": home,
            "handoff_at": utc_now(),
            "handoff_by": by,
        }
    )
    state.setdefault("handoff_history", {}).setdefault(door, []).append(
        {
            "action": "confirmed",
            "door": door,
            "from_machine": home,
            "to_machine": machine_id,
            "to_slot": "b",
            "at": placement["handoff_at"],
            "by": by,
        }
    )
    _event(
        store,
        state,
        "handoff_confirmed",
        f"门 {door} 交接确认：{machine_id} 的 b 安全副本接替，暂停解除。",
        machine_id=machine_id,
        door=door,
    )
    store.save(state)
    return placement


def unwire_door(
    store: Store, state: Dict[str, Any], door: str, *, by: str = "exhibition-staff"
) -> Dict[str, Any]:
    """Remove a substitute's wiring from a door and return it to its home machine."""
    placement = state.get("door_placements", {}).get(door)
    if not placement:
        raise StateError(f"门 {door} 没有值守记录")
    removed = placement.get("wired_machine")
    placement.update(
        {
            "wired_machine": placement.get("home_machine"),
            "wired_slot": placement.get("home_slot"),
            "handoff_confirmed": False,
            "unwired_from": removed,
            "unwired_at": utc_now(),
        }
    )
    placement.pop("handoff_from", None)
    _event(
        store,
        state,
        "door_unwired",
        f"门 {door} 撤除替机接线（原接 {removed}），回到原机接线；若原机仍被召回，门暂停。",
        door=door,
        unwired_from=removed,
    )
    store.save(state)
    return placement


def collect_usable(
    store: Store, state: Dict[str, Any], recall_id: str, *, by: str = "repair-bench"
) -> Dict[str, Any]:
    """The bench hands the exhibition the usable-machine watch list.

    Guards are arranged by real cabling: one borrowed machine never covers two
    doors at once; a needed handoff keeps the door paused until confirmed.
    """
    get_recall(state, recall_id)  # validate
    usable = {mid for mid, m in state["machines"].items() if _machine_usable(state, m)[0]}
    strategic = any(p.get("standby_machine") for p in state.get("door_placements", {}).values())
    live = final_doors(state)

    # Pass 1: doors that already have a working guard take no substitution.
    taken: set = set()
    assignments: Dict[str, Dict[str, Any]] = {}
    for door, entry in live.items():
        if entry["serving"]:
            assignments[door] = {
                "door": door,
                "machine": entry["machine"],
                "status": entry["status"],
            }
            taken.add(entry["machine"])

    # Pass 2: paused doors draw a substitute; one borrowed machine, one door.
    for door, placement in sorted(state.get("door_placements", {}).items()):
        if door in assignments:
            continue
        standby = placement.get("standby_machine")
        if strategic and standby in usable and standby not in taken:
            mid, status = standby, "served_by_locked_standby"
        else:
            spare = sorted((usable - taken) - {placement.get("home_machine")})
            if spare:
                mid, status = spare[0], "paused_until_handoff"
            else:
                mid, status = None, "paused_no_usable_machine"
        if mid is not None:
            taken.add(mid)
        assignments[door] = {"door": door, "machine": mid, "status": status}

    result = {
        "recall_id": recall_id,
        "strategy": "strategic-lock" if strategic else "onsite-shared-loan",
        "usable_machines": sorted(usable),
        "doors": [assignments[d] for d in sorted(assignments)],
        "shared_spare_pool": sorted(usable - taken),
    }
    state.setdefault("collections", {})[recall_id] = {
        "at": utc_now(),
        "shift": int(state["clock"]["shift"]),
        "by": by,
        **result,
    }
    _event(
        store,
        state,
        "usable_collected",
        f"维修台移交召回 {recall_id} 的可用机器清单（{result['strategy']}）。",
        recall_id=recall_id,
    )
    store.save(state)
    return result


def collection_query(state: Dict[str, Any], recall_id: str) -> Optional[Dict[str, Any]]:
    return state.get("collections", {}).get(recall_id)
