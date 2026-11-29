"""Continued-use (续用) authorisation after a supplier seal is retired.

The simulator separates two gates that must *both* pass before an already
installed sixth-generation terminal may keep running after its supplier seal is
disabled:

1. A **continuation artifact** (续用件) compiled by the warehouse audit seat
   (核仓席) from the actual old installation, the approved package bytes, the
   museum bulletin and independent evidence (独立盘验 / 独立凭据).  The retired
   supplier's old approval stays queryable but can never carry the continuation
   promise on its own.
2. The **duty desk** (值班处) night-operation qualification and per-machine
   maintenance trust scope, checked at the target-slot trial boot on the
   original controller.

The governing rule chosen here is the *in-place* boundary: a confirmed in-place
combination is the continuation boundary, commitments are carried forward item
by item and a replaced part is withdrawn in a targeted way.  A new, unverified
combination is suspended (or quarantined when its two independently certified
parts are actually mis-paired); a trial never impersonates the original
no-downtime licence.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .errors import StateError
from .packages import VerifiedPackage
from .security import set_digest, sha256_bytes, sign_payload
from .store import Store, add_event, new_device_secret, utc_now

SCHEMA = "museum-continued-use/v1"

# Component bytes that belong to the approved package (must match
# scripts/build_package.py).  Only the base set is copied from the real package
# during seeding; these literals are the reference for the extra instances.
BASE_META: Dict[str, Dict[str, str]] = {
    "system/core.bin": {"supplier": "SUP-CORE", "seal": "active", "batch": "BATCH-ALPHA"},
    "system/selftest.bin": {"supplier": "SUP-CORE", "seal": "active", "batch": "BATCH-ALPHA"},
    "components/reader.pack": {"supplier": "SUP-A", "seal": "retired", "batch": "BATCH-ALPHA"},
    "components/index.pack": {"supplier": "SUP-B", "seal": "active", "batch": "BATCH-ALPHA"},
    "components/fonts.pack": {"supplier": "SUP-B", "seal": "active", "batch": "BATCH-ALPHA"},
}

# Same-generation instances that are *not* part of the approved package.
INSTANCE_BYTES: Dict[str, bytes] = {
    # A: older same-generation reader that was jointly inventoried in place.
    "A_READER_OLD": b"gen6 reader component; in-place instance R-OLD-1 (jointly inventoried)\n",
    # B: one same-generation replacement part that was checked on its own.
    "B_READER_REPL": b"gen6 reader component; same-generation replacement instance R2 (individually credentialed)\n",
    # D: two individually certified parts that do not pair with each other.
    "D_READER_MISPAIR": b"gen6 reader component; same-generation instance R7 batch BATCH-X\n",
    "D_INDEX_MISPAIR": b"gen6 archive index component; same-generation instance I9 batch BATCH-Y\n",
}

MAINTENANCE_WINDOW = {
    "window_id": "MW-NIGHT-1",
    "start_shift": 0,
    "end_shift": 1,
    "slot": "b",
    "note": "固定夜间维修窗口：条件在所有续用单之间保持一致",
}


def _digests(installed: Dict[str, Dict[str, Any]]) -> Dict[str, str]:
    return {path: info["digest"] for path, info in installed.items()}


def _sign(secret: str, body: Dict[str, Any]) -> str:
    return sign_payload(secret, body)


def _make_evidence(
    secret: str,
    *,
    evidence_id: str,
    kind: str,
    issuer: str,
    machine: str,
    covers: Dict[str, str],
    shift: int,
    combination_set_digest: Optional[str] = None,
) -> Dict[str, Any]:
    body: Dict[str, Any] = {
        "evidence_id": evidence_id,
        "type": kind,
        "issuer": issuer,
        "machine": machine,
        "covers": dict(covers),
        "combination_set_digest": combination_set_digest,
        "independent_of_supplier": True,
        "shift": shift,
    }
    body["signature"] = _sign(secret, body)
    body["disabled"] = False
    return body


def _enabled_evidence(machine: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [e for e in machine.get("evidence", []) if not e.get("disabled")]


def _evidence_covers(machine: Dict[str, Any], path: str, digest: str) -> List[Dict[str, Any]]:
    hits: List[Dict[str, Any]] = []
    for ev in _enabled_evidence(machine):
        if ev.get("covers", {}).get(path) == digest:
            hits.append(ev)
    return hits


def _joint_inventory(machine: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    installed = machine["installed_set_digest"]
    for ev in _enabled_evidence(machine):
        if ev["type"] == "inventory" and ev.get("combination_set_digest") == installed:
            return ev
    return None


def _confirmed_in_place(machine: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    record = machine.get("combination_record")
    if not record or record.get("set_digest") != machine["installed_set_digest"]:
        return None
    # An in-place confirmation is only trustworthy while the independent
    # evidence it derives from is still in force.
    linked = record.get("evidence_id")
    if linked and not any(
        e["evidence_id"] == linked and not e.get("disabled")
        for e in machine.get("evidence", [])
    ):
        return None
    return record


def _old_approval_for(machine: Dict[str, Any], path: str) -> Optional[Dict[str, Any]]:
    installed = machine["installed"].get(path)
    for approval in machine.get("old_approvals", []):
        if approval["component"] == path and installed and approval["digest"] == installed["digest"]:
            return approval
    return None


def _replaced_paths(machine: Dict[str, Any]) -> List[str]:
    approved = machine.get("approved_digests", {})
    return sorted(
        path
        for path, info in machine["installed"].items()
        if approved.get(path) != info["digest"]
    )


def evaluate(machine: Dict[str, Any]) -> Dict[str, Any]:
    """Return the continuation decision implied by current state."""
    retired = [p for p, info in machine["installed"].items() if info["seal"] == "retired"]
    missing = [
        p for p in retired
        if not _evidence_covers(machine, p, machine["installed"][p]["digest"])
    ]
    replaced = _replaced_paths(machine)
    batches = {machine["installed"][p]["batch"] for p in replaced}
    mispaired = len(replaced) >= 2 and len(batches) >= 2
    joint = _joint_inventory(machine)
    in_place = _confirmed_in_place(machine)

    if missing:
        return {
            "decision": "suspend",
            "reasons": [f"独立证据缺失或被撤：{', '.join(missing)}；旧供货批准不能独自承担续用"],
            "missing": missing, "replaced": replaced,
            "joint_record": None, "confirmed_in_place": in_place, "mispaired": mispaired,
        }
    if joint or in_place:
        if mispaired:
            return {
                "decision": "quarantine",
                "reasons": ["在位组合交叉批次不配对，整体隔离"],
                "missing": [], "replaced": replaced,
                "joint_record": joint, "confirmed_in_place": in_place, "mispaired": True,
            }
        basis = "独立合用盘验" if joint else "上次独立盘验确认的在位组合"
        return {
            "decision": "maintain",
            "reasons": [f"{basis}覆盖实际组合，可在位续用"],
            "missing": [], "replaced": replaced,
            "joint_record": joint, "confirmed_in_place": in_place, "mispaired": False,
        }
    if mispaired:
        return {
            "decision": "quarantine",
            "reasons": ["两件均单独有证，但实际拼接的组合批次不配对，整体隔离"],
            "missing": [], "replaced": replaced,
            "joint_record": None, "confirmed_in_place": in_place, "mispaired": True,
        }
    if replaced:
        return {
            "decision": "suspend",
            "reasons": [f"换入件 {', '.join(replaced)} 组成的新组合没有合用记录，定向撤回换入件，服务挂起"],
            "missing": [], "replaced": replaced,
            "joint_record": None, "confirmed_in_place": in_place, "mispaired": False,
        }
    return {
        "decision": "suspend",
        "reasons": ["缺少该组合的独立合用记录，无法签发续用"],
        "missing": [], "replaced": replaced,
        "joint_record": None, "confirmed_in_place": in_place, "mispaired": False,
    }


def _build_items(machine: Dict[str, Any], decision: str, missing: List[str]) -> List[Dict[str, Any]]:
    replaced = set(_replaced_paths(machine))
    items: List[Dict[str, Any]] = []
    for path, info in machine["installed"].items():
        evidence = _evidence_covers(machine, path, info["digest"])
        old = _old_approval_for(machine, path)
        item: Dict[str, Any] = {
            "path": path,
            "installed_digest": info["digest"],
            "supplier": info["supplier"],
            "seal": info["seal"],
            "batch": info["batch"],
            "replaced": path in replaced,
            "old_approval_id": old["approval_id"] if old else None,
            "old_approval_bytes_verified": bool(old),
            "independent_evidence": [
                {"evidence_id": e["evidence_id"], "type": e["type"], "issuer": e["issuer"]}
                for e in evidence
            ],
        }
        if decision == "quarantine":
            item["status"] = "quarantine"
            item["reason"] = "组合拼错/不配对，整体隔离"
        elif info["seal"] == "retired" and path in missing:
            item["status"] = "withdraw"
            item["reason"] = "独立证据缺失或被撤；旧供货批准仅可查询，不足以续用"
        elif decision == "suspend" and path in replaced:
            item["status"] = "withdraw"
            item["reason"] = "换入件所在的新组合没有合用记录，定向撤回该件"
        elif info["seal"] == "active":
            item["status"] = "continue"
            item["reason"] = "供货签章仍有效"
        else:
            item["status"] = "continue"
            item["reason"] = "由独立证据保全实际 digest，可在位续用"
        item["scope"] = (
            f"{machine['id']} 目标槽 {machine['target_slot']} "
            f"组合 {machine['installed_set_digest'][:20]}…"
        )
        items.append(item)
    return items


def issue_artifact(store: Store, state: Dict[str, Any], order_id: str) -> Dict[str, Any]:
    """核仓席：从实际旧安装、包字节、馆内公告和独立证据编成续用件。"""
    cu = _cu(state)
    order = _order(cu, order_id)
    machine = cu["machines"][order["machine"]]
    result = evaluate(machine)
    items = _build_items(machine, result["decision"], result["missing"])
    artifact = {
        "artifact_id": f"ART-{order_id}-S{state['clock']['shift']}",
        "order_id": order_id,
        "machine": machine["id"],
        "target_slot": order.get("target_slot", machine["target_slot"]),
        "shift": int(state["clock"]["shift"]),
        "bulletin_id": cu["bulletin"]["bulletin_id"],
        "maintenance_window": order.get("maintenance_window") or dict(MAINTENANCE_WINDOW),
        "installed_set_digest": machine["installed_set_digest"],
        "approved_set_digest": machine["approved_set_digest"],
        "joint_record_id": (result["joint_record"] or {}).get("evidence_id")
        or (result["confirmed_in_place"] or {}).get("record_id"),
        "confirmed_in_place": bool(result["confirmed_in_place"]),
        "decision": result["decision"],
        "reasons": result["reasons"],
        "items": items,
        "old_supplier_approval_sufficient": False,
        "issued_at": utc_now(),
    }
    order["artifact"] = artifact
    order["status"] = "issued"
    add_event(
        store, state, "continuation_issued",
        f"续用件 {artifact['artifact_id']}：机器 {machine['id']} 拟议 {result['decision']}。",
        machine_id=machine["id"], order_id=order_id, decision=result["decision"],
    )
    store.save(state)
    return artifact


def _validate_slot(
    store: Store, machine: Dict[str, Any], slot: str
) -> tuple[bool, str]:
    root = store.slot_dir(machine["id"], slot)
    if not root.is_dir():
        return False, f"槽目录不存在: {root}"
    mismatches: List[str] = []
    for path, info in machine["installed"].items():
        target = root / path
        if not target.is_file():
            mismatches.append(f"{path} 缺失")
            continue
        if sha256_bytes(target.read_bytes()) != info["digest"]:
            mismatches.append(f"{path} 摘要不符")
    if mismatches:
        return False, "; ".join(mismatches)
    return True, "槽内字节与续用件范围一致"


def _trial_receipt(
    cu: Dict[str, Any],
    machine: Dict[str, Any],
    *,
    order_id: str,
    slot: str,
    final: str,
    slot_valid: bool,
    trusted: bool,
    reasons: List[str],
    shift: int,
) -> Dict[str, Any]:
    seq = int(cu.get("next_receipt_seq", 1))
    cu["next_receipt_seq"] = seq + 1
    body: Dict[str, Any] = {
        "schema": "museum-continued-use-trial/v1",
        "receipt_id": f"CT-{machine['id']}-{seq:04d}",
        "order_id": order_id,
        "machine": machine["id"],
        "slot": slot,
        "final": final,
        "slot_valid": slot_valid,
        "trusted": trusted,
        "shift": shift,
        "reasons": list(reasons),
        "covers": _digests(machine["installed"]),
        "at": utc_now(),
    }
    body["signature"] = _sign(cu["secrets"]["duty_desk"], body)
    return body


def duty_trial_boot(store: Store, state: Dict[str, Any], order_id: str) -> Dict[str, Any]:
    """值班处：用实际收到的续用件与本机操作资格，在目标槽试启并真实决定。"""
    cu = _cu(state)
    order = _order(cu, order_id)
    machine = cu["machines"][order["machine"]]
    if not order.get("artifact"):
        raise StateError(f"续用单 {order_id} 尚未编成续用件，不能试启")
    result = evaluate(machine)
    slot = order.get("target_slot", machine["target_slot"])
    slot_valid, slot_detail = _validate_slot(store, machine, slot)
    duty = cu["duty_desk"]
    trusted = bool(
        duty.get("night_ops_active")
        and machine["id"] in duty.get("trusted_machines", [])
        and machine.get("local_qualification", {}).get("night_ops")
    )
    reasons = list(result["reasons"])
    if result["decision"] == "maintain" and not trusted:
        final = "suspend"
        reasons.append("值班处本机维修信任范围/夜间操作资格不覆盖该机，试启不能取得接班")
    elif result["decision"] == "maintain" and not slot_valid:
        final = "suspend"
        reasons.append(f"目标槽校验失败：{slot_detail}")
    elif result["decision"] == "maintain":
        final = "running"
        reasons.append("目标槽试启合格，维持运营")
    else:
        final = result["decision"]

    receipt = _trial_receipt(
        cu, machine, order_id=order_id, slot=slot, final=final,
        slot_valid=slot_valid, trusted=trusted, reasons=reasons,
        shift=int(state["clock"]["shift"]),
    )
    machine.setdefault("trial_receipts", []).append(receipt)
    order["trial"] = {
        "receipt_id": receipt["receipt_id"],
        "slot": slot,
        "slot_valid": slot_valid,
        "slot_detail": slot_detail,
        "trusted": trusted,
        "final": final,
        "reasons": reasons,
        "shift": int(state["clock"]["shift"]),
        "signature": receipt["signature"],
    }
    order["actual_status"] = final
    order["status"] = final
    add_event(
        store, state, "continued_use_trial",
        f"续用单 {order_id} 目标槽 {slot} 试启结论={final}。",
        machine_id=machine["id"], order_id=order_id, final=final,
    )
    store.save(state)
    return order


def query_order(state: Dict[str, Any], order_id: str) -> Dict[str, Any]:
    """凭单号查询：已校验槽位、独立凭据、实际运行/隔离状态。"""
    cu = _cu(state)
    order = _order(cu, order_id)
    machine = cu["machines"][order["machine"]]
    artifact = order.get("artifact")
    credentials = []
    if artifact:
        for item in artifact["items"]:
            for ev in item["independent_evidence"]:
                credentials.append(
                    {"path": item["path"], "evidence_id": ev["evidence_id"], "type": ev["type"]}
                )
    trial = order.get("trial") or {}
    reasons = trial.get("reasons") or (artifact["reasons"] if artifact else [])
    return {
        "order_id": order_id,
        "machine": machine["id"],
        "target_slot": order.get("target_slot", machine["target_slot"]),
        "artifact_id": artifact["artifact_id"] if artifact else None,
        "artifact_decision": artifact["decision"] if artifact else None,
        "slot_validated": trial.get("slot_valid"),
        "slot_detail": trial.get("slot_detail"),
        "independent_credentials": credentials,
        "old_supplier_approval_sufficient": False,
        "actual_status": order.get("actual_status", "not-tried"),
        "reasons": reasons,
    }


def set_evidence(store: Store, state: Dict[str, Any], order_id: str, evidence_id: str, disabled: bool) -> Dict[str, Any]:
    """库员/核仓席撤去或恢复某条独立证据，用于验证续用件是否定向撤回。"""
    cu = _cu(state)
    order = _order(cu, order_id)
    machine = cu["machines"][order["machine"]]
    for ev in machine.get("evidence", []):
        if ev["evidence_id"] == evidence_id:
            ev["disabled"] = disabled
            add_event(
                store, state, "evidence_disabled" if disabled else "evidence_restored",
                f"{machine['id']} 独立证据 {evidence_id} {'被撤去' if disabled else '已恢复'}。",
                machine_id=machine["id"], order_id=order_id, evidence_id=evidence_id,
            )
            store.save(state)
            return ev
    raise StateError(f"{machine['id']} 没有独立证据 {evidence_id}")


def set_trust(store: Store, state: Dict[str, Any], machine_id: str, trusted: bool) -> Dict[str, Any]:
    """只改变值班处本机维修信任范围。"""
    cu = _cu(state)
    if machine_id not in cu["machines"]:
        raise StateError(f"未知续用机器号: {machine_id}")
    scope = cu["duty_desk"].setdefault("trusted_machines", [])
    if trusted and machine_id not in scope:
        scope.append(machine_id)
    if not trusted and machine_id in scope:
        scope.remove(machine_id)
    add_event(
        store, state, "duty_trust_changed",
        f"值班处本机维修信任范围：{machine_id} {'加入' if trusted else '移出'}。",
        machine_id=machine_id, trusted=trusted,
    )
    store.save(state)
    return {"machine": machine_id, "trusted": trusted, "trusted_machines": list(scope)}


def replace_component(
    store: Store,
    state: Dict[str, Any],
    machine_id: str,
    path: str,
    *,
    instance: Optional[str] = None,
    data: Optional[bytes] = None,
    supplier: str = "SUP-A",
    seal: str = "retired",
    batch: str = "BATCH-REPL",
    by: str = "duty-desk",
) -> Dict[str, Any]:
    """中途替换一枚部件：只推进实际安装，绝不重写历史盘验或旧批准。"""
    cu = _cu(state)
    if machine_id not in cu["machines"]:
        raise StateError(f"未知续用机器号: {machine_id}")
    machine = cu["machines"][machine_id]
    if path not in machine["installed"]:
        raise StateError(f"{machine_id} 的组合里没有 {path}")
    if data is None:
        if instance is None or instance not in INSTANCE_BYTES:
            raise StateError(f"必须给出已知实例键或字节；可用: {sorted(INSTANCE_BYTES)}")
        data = INSTANCE_BYTES[instance]
    digest = store.write_bytes_to_slot(machine_id, machine["target_slot"], path, data)
    old = dict(machine["installed"][path])
    machine["installed"][path] = {"digest": digest, "supplier": supplier, "seal": seal, "batch": batch}
    machine["installed_set_digest"] = set_digest(_digests(machine["installed"]))
    record = {
        "shift": int(state["clock"]["shift"]),
        "path": path,
        "old_digest": old["digest"],
        "new_digest": digest,
        "new_batch": batch,
        "by": by,
        "note": "只更新实际安装；历史独立盘验与旧供货批准保持可查询、不被改写",
    }
    machine.setdefault("replacements", []).append(record)
    add_event(
        store, state, "component_replaced",
        f"{machine_id} 中途替换 {path}；未重写历史盘验/旧批准，需按新组合重新划定范围。",
        machine_id=machine_id, path=path, old_digest=old["digest"], new_digest=digest,
    )
    store.save(state)
    return record


def receipt_applicability(state: Dict[str, Any], machine_id: str) -> List[Dict[str, Any]]:
    """一次中途替换后，哪些已签回单仍能据以操作。

    回单按整组合签发。若替换发生在回单覆盖的路径上，该回单对整组合的接班
    授权失效；但它仍可作为未变部件的独立凭据据以操作，只对变更部件定向撤回。
    """
    cu = _cu(state)
    if machine_id not in cu["machines"]:
        raise StateError(f"未知续用机器号: {machine_id}")
    machine = cu["machines"][machine_id]
    current = _digests(machine["installed"])
    rows: List[Dict[str, Any]] = []
    for r in machine.get("trial_receipts", []):
        covers = r.get("covers", {})
        changed = [p for p, d in covers.items() if current.get(p) != d]
        still = [p for p, d in covers.items() if current.get(p) == d]
        rows.append(
            {
                "receipt_id": r["receipt_id"],
                "order_id": r["order_id"],
                "final": r["final"],
                "shift": r["shift"],
                "whole_combination_operable": not changed,
                "operable_paths": still,
                "withdrawn_paths": changed,
            }
        )
    return rows


def format_applicability(rows: List[Dict[str, Any]]) -> str:
    if not rows:
        return "（没有已签回单）"
    lines = []
    for r in rows:
        state_text = (
            "整组合仍可据以操作" if r["whole_combination_operable"]
            else f"整组合授权失效；仅未变部件 {', '.join(r['operable_paths']) or '无'} 仍可据以操作，"
                 f"变更部件 {', '.join(r['withdrawn_paths'])} 定向撤回"
        )
        lines.append(f"- {r['receipt_id']}（{r['order_id']}，班{r['shift']}，{r['final']}）: {state_text}")
    return "\n".join(lines)



# ---------------------------------------------------------------------------
# Seeding
# ---------------------------------------------------------------------------

def _cu(state: Dict[str, Any]) -> Dict[str, Any]:
    cu = state.get("continued_use")
    if not cu:
        raise StateError("状态中没有续用区；请先运行 init")
    return cu


def _order(cu: Dict[str, Any], order_id: str) -> Dict[str, Any]:
    try:
        return cu["orders"][order_id]
    except KeyError as exc:
        raise StateError(f"未知续用单号: {order_id}") from exc


def seed_continued_use(store: Store, state: Dict[str, Any], approved: VerifiedPackage) -> None:
    cu: Dict[str, Any] = {
        "schema": SCHEMA,
        "bulletin": {
            "bulletin_id": "NOTICE-G6-CONT-01",
            "issued_shift": 0,
            "retired_suppliers": ["SUP-A"],
            "continuation_allowed": True,
            "rule": (
                "供货签章停用的组件，仅当独立盘验或独立凭据保全其实际 digest，"
                "且馆内公告准许时，方可续用；旧供货批准可查询但不能独自承担续用承诺。"
            ),
        },
        "duty_desk": {
            "night_ops_active": True,
            "trusted_machines": ["C", "A", "B", "D"],
            "note": "值班处夜间操作资格与本机维修信任范围",
        },
        "secrets": {
            "independent_auditor": new_device_secret(),
            "duty_desk": new_device_secret(),
        },
        "next_receipt_seq": 1,
        "machines": {},
        "orders": {},
    }
    state["continued_use"] = cu
    indep = cu["secrets"]["independent_auditor"]
    approved_set = approved.set_digest
    approved_digests = dict(approved.file_digests)
    base_bytes = {
        path: (approved.payload_root / path).read_bytes() for path in approved.file_digests
    }

    specs: List[Dict[str, Any]] = [
        {"id": "C", "label": "常规终端 C", "serial": "CU-C-0003", "overrides": {},
         "continuous": False, "cannot_uninstall": False},
        {"id": "A", "label": "连续服务终端 A", "serial": "CU-A-0001", "overrides": {
            "components/reader.pack": (INSTANCE_BYTES["A_READER_OLD"], "SUP-A", "retired", "BATCH-ALPHA-OLD"),
        }, "continuous": True, "cannot_uninstall": True},
        {"id": "B", "label": "换件终端 B", "serial": "CU-B-0002", "overrides": {
            "components/reader.pack": (INSTANCE_BYTES["B_READER_REPL"], "SUP-A", "retired", "BATCH-X"),
        }, "continuous": False, "cannot_uninstall": False},
        {"id": "D", "label": "拼错组合终端 D", "serial": "CU-D-0004", "overrides": {
            "components/reader.pack": (INSTANCE_BYTES["D_READER_MISPAIR"], "SUP-A", "retired", "BATCH-X"),
            "components/index.pack": (INSTANCE_BYTES["D_INDEX_MISPAIR"], "SUP-B", "active", "BATCH-Y"),
        }, "continuous": False, "cannot_uninstall": False},
    ]

    for spec in specs:
        mid = spec["id"]
        target_slot = "b"
        installed: Dict[str, Dict[str, Any]] = {}
        for path, base in BASE_META.items():
            meta = dict(base)
            if path in spec["overrides"]:
                data, supplier, seal, batch = spec["overrides"][path]
                meta = {"supplier": supplier, "seal": seal, "batch": batch}
            else:
                data = base_bytes[path]
            digest = store.write_bytes_to_slot(mid, target_slot, path, data)
            installed[path] = {"digest": digest, **meta}

        installed_set = set_digest(_digests(installed))
        machine: Dict[str, Any] = {
            "id": mid,
            "label": spec["label"],
            "serial": spec["serial"],
            "target_slot": target_slot,
            "installed": installed,
            "installed_set_digest": installed_set,
            "approved_digests": approved_digests,
            "approved_set_digest": approved_set,
            "combination_record": None,
            "continuous_service_commitment": spec["continuous"],
            "cannot_uninstall": spec["cannot_uninstall"],
            "old_approvals": [],
            "evidence": [],
            "local_qualification": {"machine": mid, "night_ops": True},
            "trial_receipts": [],
        }

        # Every machine holds old supplier approvals whose bytes still verify
        # (the digest matches the actually installed component).  These stay
        # queryable but never suffice for a retired seal.
        for path, info in installed.items():
            if info["seal"] != "retired":
                continue
            machine["old_approvals"].append(
                {
                    "approval_id": f"OLD-{mid}-{path.split('/')[-1]}",
                    "component": path,
                    "supplier": info["supplier"],
                    "digest": info["digest"],
                    "seal_status": "retired",
                    "note": "旧供货批准，仅可查询",
                }
            )

        if mid == "C":
            machine["evidence"] = [
                _make_evidence(
                    indep, evidence_id="EV-C-INV-01", kind="inventory",
                    issuer="independent-auditor", machine=mid,
                    covers=_digests(installed), shift=0,
                    combination_set_digest=installed_set,
                ),
                _make_evidence(
                    indep, evidence_id="EV-C-CRED-READER", kind="credential",
                    issuer="independent-auditor", machine=mid,
                    covers={"components/reader.pack": installed["components/reader.pack"]["digest"]},
                    shift=0,
                ),
            ]
        elif mid == "A":
            # Last independent inventory confirmed A's actual in-place
            # combination; that record is the continuation boundary.
            inv = _make_evidence(
                indep, evidence_id="EV-A-INV-0007", kind="inventory",
                issuer="independent-auditor", machine=mid,
                covers=_digests(installed), shift=0,
                combination_set_digest=installed_set,
            )
            machine["evidence"] = [inv]
            machine["combination_record"] = {
                "record_id": "INV-A-0007",
                "set_digest": installed_set,
                "source": "independent-inventory",
                "evidence_id": "EV-A-INV-0007",
                "shift": 0,
            }
        elif mid == "B":
            machine["evidence"] = [
                _make_evidence(
                    indep, evidence_id="EV-B-CRED-READER", kind="credential",
                    issuer="independent-auditor", machine=mid,
                    covers={"components/reader.pack": installed["components/reader.pack"]["digest"]},
                    shift=0,
                ),
            ]
        elif mid == "D":
            machine["evidence"] = [
                _make_evidence(
                    indep, evidence_id="EV-D-CRED-READER", kind="credential",
                    issuer="independent-auditor", machine=mid,
                    covers={"components/reader.pack": installed["components/reader.pack"]["digest"]},
                    shift=0,
                ),
                _make_evidence(
                    indep, evidence_id="EV-D-CRED-INDEX", kind="credential",
                    issuer="independent-auditor", machine=mid,
                    covers={"components/index.pack": installed["components/index.pack"]["digest"]},
                    shift=0,
                ),
            ]
        cu["machines"][mid] = machine

    line_orders = [
        ("CU-C", "C", "常规终端：配对正确，两种独立证据齐备，本机资格有效"),
        ("CU-A", "A", "在位续用：上次独立盘验确认实际组合，今晚承诺持续服务且无法卸下"),
        ("CU-B", "B", "换件终端：更换一枚单独核过的同代件，新组合无合用记录"),
        ("CU-D", "D", "拼错组合：两件均单独有证，但实际拼接不配对"),
        ("CU-A-ALT", "A", "库员另加的续用单：与 CU-A 固定同一维修窗口条件"),
    ]
    for order_id, mid, note in line_orders:
        cu["orders"][order_id] = {
            "order_id": order_id,
            "machine": mid,
            "target_slot": cu["machines"][mid]["target_slot"],
            "maintenance_window": dict(MAINTENANCE_WINDOW),
            "note": note,
            "status": "new",
            "artifact": None,
            "trial": None,
            "actual_status": "not-tried",
        }

    add_event(
        store, state, "continued_use_seeded",
        "续用区已建立：终端 C/A/B/D 与五张续用单（含库员另加单）。",
    )


# ---------------------------------------------------------------------------
# Human-readable formatting
# ---------------------------------------------------------------------------

_DECISION_LABEL = {
    "maintain": "维持运营",
    "suspend": "挂起",
    "quarantine": "隔离",
    "running": "维持运营（已试启）",
    "not-tried": "尚未试启",
}


def format_artifact(artifact: Dict[str, Any]) -> str:
    lines = [
        f"续用件: {artifact['artifact_id']}（单号 {artifact['order_id']}）",
        f"机器 {artifact['machine']} / 目标槽 {artifact['target_slot']} / "
        f"维修窗口 {artifact['maintenance_window']['window_id']}",
        f"馆内公告: {artifact['bulletin_id']}；旧供货批准足以单独续用: 否",
        f"拟议结论: {_DECISION_LABEL.get(artifact['decision'], artifact['decision'])}",
    ]
    for reason in artifact["reasons"]:
        lines.append(f"  - 依据: {reason}")
    lines.append("逐件:")
    for item in artifact["items"]:
        evs = ", ".join(e["evidence_id"] for e in item["independent_evidence"]) or "无"
        old = item["old_approval_id"] or "无"
        lines.append(
            f"  - {item['path']} [{item['status']}] seal={item['seal']} batch={item['batch']} "
            f"独立证据={evs} 旧批准={old} 适用范围={item['scope']}；{item['reason']}"
        )
    return "\n".join(lines)


def format_order(view: Dict[str, Any]) -> str:
    lines = [
        f"# 续用单 {view['order_id']}（机器 {view['machine']} / 目标槽 {view['target_slot']}）",
        f"- 续用件: {view['artifact_id'] or '未编成'}"
        + (f"（拟议 {_DECISION_LABEL.get(view['artifact_decision'], view['artifact_decision'])}）"
           if view["artifact_decision"] else ""),
        f"- 已校验槽位: {view['slot_validated']}；{view['slot_detail'] or '未校验'}",
        f"- 实际运行/隔离状态: {_DECISION_LABEL.get(view['actual_status'], view['actual_status'])}",
        f"- 旧供货批准可独自续用: 否",
    ]
    if view["independent_credentials"]:
        lines.append("- 独立凭据:")
        for cred in view["independent_credentials"]:
            lines.append(f"  - {cred['path']}: {cred['evidence_id']} ({cred['type']})")
    else:
        lines.append("- 独立凭据: 无")
    if view["reasons"]:
        lines.append("- 原因:")
        for reason in view["reasons"]:
            lines.append(f"  - {reason}")
    return "\n".join(lines)

