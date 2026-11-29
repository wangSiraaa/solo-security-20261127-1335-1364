"""四格取证循环匣：封件、两种事前合同、受托说明、事故保单与清运交接。

本模块只处理取证域，不修改原机更新状态机；``controller`` 在真实安装、写槽、
试启、失败、回退选择、恢复自检六个入口按序调用这里的入口。

关键边界（与需求逐条对应）：

- 每台设备只有一个 *在役* 四格匣；一格保存一个事件的完整封件，满了循环覆盖，
  除匣内格位与随状态原子落盘的登记索引外，清运前没有其它跨事件永久存储。
- 开发者在 *事前* 签订封存产品（``prehistory`` 前史匣 / ``consequence`` 后果匣）；
  合同一旦在失败后存在即不可改、不可补签。
- 前史匣在触发（本次试启失败）瞬间封匣：三格前史 + 失败事件，证明三次准备
  动作的先后；匣内没有后续回执，因此不能证明恢复成功。
- 后果匣保持在事故取证状态，直到回退选择与恢复自检两项后续回执到达；它只能
  保留一项最近准备 + 失败 + 两项后续，较早准备被覆盖。
- 受托席只按真正交出的封件出说明，三值区分：未观察 / 明确失败 / 证实成功；
  短摘要不替代原事件，跨试启的失败回执不得拼成本案。
- 清运时保管人把真实匣导出为不依赖原机日志的独立封套，交给另一进程；事故席
  只按自己持有的保单办理，证据可验与赔款可付是两件可分别查询的事。
"""
from __future__ import annotations

import secrets
from typing import Any, Dict, List, Optional, Tuple

from .errors import StateError
from .security import canonical_json, sha256_bytes, sign_payload
from .store import utc_now

CELL_COUNT = 4

# 同一轮按顺序留下的六项入口事件。
ENTRY_PACKAGE_CHANGE = "package_change"        # 负责人换包（安装核对通过）
ENTRY_COMPONENT_REPLACE = "component_replace"  # 更换受限组件（写槽复核通过）
ENTRY_TRIAL_BOOT = "trial_boot"                # 实际试启
ENTRY_BOOT_FAIL = "boot_fail"                  # 失败（事故触发事件）
ENTRY_ROLLBACK_SELECT = "rollback_select"      # 选择回退（后续回执 1）
ENTRY_RECOVERY_SELF_CHECK = "recovery_self_check"  # 恢复自检（后续回执 2）

ENTRY_KINDS = (
    ENTRY_PACKAGE_CHANGE,
    ENTRY_COMPONENT_REPLACE,
    ENTRY_TRIAL_BOOT,
    ENTRY_BOOT_FAIL,
    ENTRY_ROLLBACK_SELECT,
    ENTRY_RECOVERY_SELF_CHECK,
)

# 事前可选的两种封存产品。
PRODUCT_PREHISTORY = "prehistory"
PRODUCT_CONSEQUENCE = "consequence"
PRODUCTS = (PRODUCT_PREHISTORY, PRODUCT_CONSEQUENCE)

# 受托席三值观察结论。
OBS_UNOBSERVED = "unobserved"   # 未观察：格内没有可举证的原事件
OBS_FAIL = "fail"               # 明确失败：见到失败/未通过的原回执
OBS_SUCCESS = "success"         # 证实成功：见到成功回执原封件

VERDICTS = (OBS_UNOBSERVED, OBS_FAIL, OBS_SUCCESS)

BOX_LIVE = "live"               # 在役：仍在循环收录
BOX_SEALED = "sealed"           # 已封匣：格位冻结，不得再写入或覆盖
BOX_INCOMPLETE = "incomplete"   # 清运时仍未集齐回执的后果匣

CASE_OPEN = "open_collecting"   # 后果匣：等待两项后续回执
CASE_SEALED = "sealed"          # 已封匣的案件
CASE_UNSEALED_CLEARED = "unsealed_cleared"  # 清运时仍未封匣


# --------------------------------------------------------------------------- #
# 登记册
# --------------------------------------------------------------------------- #
def registry(state: Dict[str, Any]) -> Dict[str, Any]:
    """取得（必要时惰性创建）取证登记册。"""
    reg = state.get("forensics")
    if reg is None:
        reg = {
            "schema": "museum-forensics-registry/v1",
            "custody_secret": secrets.token_hex(32),
            "next_envelope_seq": 1,
            "next_box_seq": 1,
            "next_case_seq": 1,
            "next_statement_seq": 1,
            "next_claim_seq": 1,
            "live_box_by_machine": {},
            "boxes": {},
            "contracts": {},
            "cases": {},
            "statements": {},
            "statements_by_case": {},
            "policies": {},
            "claims": {},
            "custody_bundles": {},
        }
        state["forensics"] = reg
    return reg


def _secret(state: Dict[str, Any]) -> str:
    return registry(state)["custody_secret"]


# --------------------------------------------------------------------------- #
# 封件（完整事件封套）与封匣签名
# --------------------------------------------------------------------------- #
def _seal_envelope(state: Dict[str, Any], envelope: Dict[str, Any]) -> str:
    # sign_payload 只剔除名为 "signature" 的键；封件用 "seal"，故在放入 seal 前先算。
    body = {k: v for k, v in envelope.items() if k != "seal"}
    return sign_payload(_secret(state), body)


def verify_envelope(state: Dict[str, Any], envelope: Dict[str, Any]) -> bool:
    supplied = envelope.get("seal")
    if not isinstance(supplied, str):
        return False
    from .security import canonical_json as _cj
    import hashlib
    import hmac as _hmac
    body = {k: v for k, v in envelope.items() if k != "seal"}
    expected = _hmac.new(
        _secret(state).encode("utf-8"), _cj(body), hashlib.sha256
    ).hexdigest()
    return _hmac.compare_digest(expected, supplied)


def _seal_manifest(state: Dict[str, Any], manifest: Dict[str, Any]) -> str:
    body = {k: v for k, v in manifest.items() if k != "seal"}
    return sign_payload(_secret(state), body)


def _verify_manifest(state: Dict[str, Any], manifest: Dict[str, Any]) -> bool:
    supplied = manifest.get("seal")
    if not isinstance(supplied, str):
        return False
    import hashlib
    import hmac as _hmac
    body = {k: v for k, v in manifest.items() if k != "seal"}
    expected = _hmac.new(
        _secret(state).encode("utf-8"), canonical_json(body), hashlib.sha256
    ).hexdigest()
    return _hmac.compare_digest(expected, supplied)


def verify_box_manifest(state: Dict[str, Any], box: Dict[str, Any]) -> bool:
    manifest = box.get("seal_manifest")
    if not isinstance(manifest, dict) or not _verify_manifest(state, manifest):
        return False
    expected = [
        {
            "cell": cell["cell"],
            "envelope_id": cell.get("envelope", {}).get("envelope_id") if cell.get("envelope") else None,
            "seq": cell.get("seq"),
        }
        for cell in box["cells"]
    ]
    if manifest.get("cells") != expected:
        return False
    if manifest.get("box_id") != box["box_id"]:
        return False
    return all(
        cell.get("envelope") is None or verify_envelope(state, cell["envelope"])
        for cell in box["cells"]
    )

# --------------------------------------------------------------------------- #
# 四格匣
# --------------------------------------------------------------------------- #
def _new_box(state: Dict[str, Any], machine_id: str, reason: str) -> Dict[str, Any]:
    reg = registry(state)
    box_no = int(reg["next_box_seq"])
    reg["next_box_seq"] = box_no + 1
    box = {
        "box_id": f"BOX-{machine_id}-{box_no:03d}",
        "machine": machine_id,
        "status": BOX_LIVE,
        "capacity": CELL_COUNT,
        "write_cursor": 0,        # 下一次写入的格位
        "total_writes": 0,        # 单调写入计数（含覆盖）
        "cells": [{"cell": i, "seq": None, "envelope": None} for i in range(CELL_COUNT)],
        "opened_at": utc_now(),
        "opened_reason": reason,
        "sealed_case_id": None,
        "seal_manifest": None,
        "allocations": [
            {
                "at": utc_now(),
                "reason": reason,
                "machine": machine_id,
            }
        ],
    }
    reg["boxes"][box["box_id"]] = box
    reg["live_box_by_machine"][machine_id] = box["box_id"]
    return box


def _live_box(state: Dict[str, Any], machine_id: str, reason: str) -> Dict[str, Any]:
    """返回该设备当前可写的在役匣；没有则新开一只。"""
    reg = registry(state)
    box_id = reg["live_box_by_machine"].get(machine_id)
    if box_id is None:
        return _new_box(state, machine_id, reason)
    box = reg["boxes"][box_id]
    if box["status"] != BOX_LIVE:
        # 上一只已封/已结：程序自己受理下一单，另开一只物理匣，绝不改写已售封件。
        return _new_box(state, machine_id, reason)
    return box


def _overwrite_log(box: Dict[str, Any], cell: int, previous_id: Optional[str]) -> None:
    if previous_id is None:
        return
    box.setdefault("overwrites", []).append(
        {
            "at": utc_now(),
            "cell": cell,
            "overwritten_envelope_id": previous_id,
            "total_writes": box["total_writes"],
        }
    )


def emit_envelope(
    state: Dict[str, Any],
    machine_id: str,
    kind: str,
    payload: Dict[str, Any],
    *,
    receipt_id: Optional[str] = None,
) -> Dict[str, Any]:
    """把一个事件的完整封件写入在役四格匣的下一格（满则覆盖最旧格）。"""
    if kind not in ENTRY_KINDS:
        raise StateError(f"未知取证入口事件: {kind}")
    reg = registry(state)
    seq = int(reg["next_envelope_seq"])
    reg["next_envelope_seq"] = seq + 1
    envelope = {
        "schema": "museum-forensic-envelope/v1",
        "envelope_id": f"E-{machine_id}-{seq:05d}",
        "seq": seq,
        "machine": machine_id,
        "at": utc_now(),
        "kind": kind,
        "receipt_id": receipt_id,
        "payload": payload,
    }
    envelope["seal"] = _seal_envelope(state, envelope)
    box = _live_box(state, machine_id, f"收录 {kind}")
    if box["status"] != BOX_LIVE:
        raise StateError(f"{box['box_id']} 已封匣，不能再写入")
    cell_index = int(box["write_cursor"]) % CELL_COUNT
    cell = box["cells"][cell_index]
    previous_id = cell["envelope"]["envelope_id"] if cell.get("envelope") else None
    _overwrite_log(box, cell_index, previous_id)
    cell["seq"] = seq
    cell["envelope"] = envelope
    box["write_cursor"] = (cell_index + 1) % CELL_COUNT
    box["total_writes"] = int(box["total_writes"]) + 1
    return envelope


def _freeze_box(state: Dict[str, Any], box: Dict[str, Any], case_id: str, status: str) -> None:
    box["status"] = status
    box["sealed_case_id"] = case_id
    manifest = {
        "schema": "museum-forensic-box-seal/v1",
        "box_id": box["box_id"],
        "machine": box["machine"],
        "case_id": case_id,
        "sealed_at": utc_now(),
        "cells": [
            {
                "cell": c["cell"],
                "envelope_id": c["envelope"]["envelope_id"] if c.get("envelope") else None,
                "seq": c.get("seq"),
            }
            for c in box["cells"]
        ],
    }
    manifest["seal"] = _seal_manifest(state, manifest)
    box["seal_manifest"] = manifest
    # 封匣后该设备的在役匣索引清空；下一单进来时程序另开新匣。
    registry(state)["live_box_by_machine"].pop(box["machine"], None)


def box_snapshot(box: Dict[str, Any]) -> List[Optional[Dict[str, Any]]]:
    """按格位顺序返回封件（空格为 None），不做任何摘要替代。"""
    return [c.get("envelope") for c in box["cells"]]


def envelope_kinds_in_box(box: Dict[str, Any]) -> List[str]:
    return [c["envelope"]["kind"] for c in box["cells"] if c.get("envelope")]


# --------------------------------------------------------------------------- #
# 事前合同
# --------------------------------------------------------------------------- #
def sign_contract(
    state: Dict[str, Any],
    machine_id: str,
    product: str,
    *,
    by: str,
    order_id: Optional[str] = None,
) -> Dict[str, Any]:
    """事前签订封存产品。失败后不得改产品、不得补签。"""
    if product not in PRODUCTS:
        raise StateError(f"未知封存产品: {product}；可选 {PRODUCTS}")
    reg = registry(state)
    existing = reg["contracts"].get(machine_id)
    if existing is not None:
        raise StateError(
            f"{machine_id} 已在事前签订 {existing['product']} 封存合同；"
            "客户不得在看过后续结果后改合同"
        )
    contract = {
        "machine": machine_id,
        "product": product,
        "signed_by": by,
        "signed_at": utc_now(),
        "order_id": order_id,
        "immutable": True,
    }
    reg["contracts"][machine_id] = contract
    return contract


def get_contract(state: Dict[str, Any], machine_id: str) -> Optional[Dict[str, Any]]:
    return registry(state).get("contracts", {}).get(machine_id)


# --------------------------------------------------------------------------- #
# 事故触发与封匣
# --------------------------------------------------------------------------- #
def _new_case(
    state: Dict[str, Any],
    machine_id: str,
    product: str,
    trigger_envelope: Dict[str, Any],
    box: Dict[str, Any],
) -> Dict[str, Any]:
    reg = registry(state)
    case_no = int(reg["next_case_seq"])
    reg["next_case_seq"] = case_no + 1
    case_id = f"CASE-{machine_id}-{case_no:03d}"
    case = {
        "case_id": case_id,
        "machine": machine_id,
        "product": product,
        "box_id": box["box_id"],
        "trigger_envelope_id": trigger_envelope["envelope_id"],
        "trigger_receipt_id": trigger_envelope.get("receipt_id"),
        "opened_at": utc_now(),
        "status": CASE_SEALED if product == PRODUCT_PREHISTORY else CASE_OPEN,
        "sealed_at": utc_now() if product == PRODUCT_PREHISTORY else None,
    }
    reg["cases"][case_id] = case
    return case


def on_trial_failure(
    state: Dict[str, Any], machine_id: str, trigger_envelope: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """本次试启失败事件触发事故。

    一份事前合同只承保它签订后的第一次试启失败；首次触发后合同即标记用尽，
    后续轮次（如争议期内的第二张工单）属于“尚未签约”的记录，只留封件、不立案、
    不封匣，也不得事后补签。
    """
    reg = registry(state)
    contract = reg["contracts"].get(machine_id)
    if contract is None or contract.get("consumed_by"):
        return None
    box = reg["boxes"][_box_id_of_envelope(state, trigger_envelope)]
    product = contract["product"]
    case = _new_case(state, machine_id, product, trigger_envelope, box)
    contract["consumed_by"] = case["case_id"]
    contract["consumed_at"] = utc_now()
    if product == PRODUCT_PREHISTORY:
        # 触发瞬间封匣：三格前史 + 失败事件，格位立即冻结。
        _freeze_box(state, box, case["case_id"], BOX_SEALED)
        case["status"] = CASE_SEALED
        case["sealed_at"] = utc_now()
    else:
        # 后果匣保持事故取证状态，等两项后续回执；此时不封匣。
        case["status"] = CASE_OPEN
    return case


def _box_id_of_envelope(state: Dict[str, Any], envelope: Dict[str, Any]) -> str:
    for box in registry(state)["boxes"].values():
        for cell in box["cells"]:
            if cell.get("envelope") and cell["envelope"]["envelope_id"] == envelope["envelope_id"]:
                return box["box_id"]
    raise StateError(f"封件 {envelope.get('envelope_id')} 不在任何匣内")


def on_followup(
    state: Dict[str, Any], machine_id: str, envelope: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """后果匣收到后续回执；两项后续（回退选择 + 恢复自检）齐备且有成功回执才封匣。"""
    reg = registry(state)
    open_case = next(
        (
            c
            for c in reg["cases"].values()
            if c["machine"] == machine_id and c["status"] == CASE_OPEN
        ),
        None,
    )
    if open_case is None:
        return None
    box = reg["boxes"][open_case["box_id"]]
    kinds = envelope_kinds_in_box(box)
    has_rollback = ENTRY_ROLLBACK_SELECT in kinds
    has_recovery = ENTRY_RECOVERY_SELF_CHECK in kinds
    recovery_pass = any(
        c.get("envelope")
        and c["envelope"]["kind"] == ENTRY_RECOVERY_SELF_CHECK
        and c["envelope"]["payload"].get("result") == "pass"
        for c in box["cells"]
    )
    # 只有尝试没有成功回执：后果合同不得写已恢复，匣也不封。
    if has_rollback and has_recovery and recovery_pass:
        _freeze_box(state, box, open_case["case_id"], BOX_SEALED)
        open_case["status"] = CASE_SEALED
        open_case["sealed_at"] = utc_now()
    return open_case


# --------------------------------------------------------------------------- #
# 受托席：只凭真实封件出三值说明
# --------------------------------------------------------------------------- #
def _find_envelope(box: Dict[str, Any], kind: str) -> Optional[Dict[str, Any]]:
    for cell in box["cells"]:
        env = cell.get("envelope")
        if env and env["kind"] == kind:
            return env
    return None


def _order_verdict(box: Dict[str, Any], first: str, second: str) -> str:
    """两项原封件都在匣内且序号递增才证实先后；任一被覆盖即未观察。"""
    a = _find_envelope(box, first)
    b = _find_envelope(box, second)
    if a is None or b is None:
        return OBS_UNOBSERVED
    return OBS_SUCCESS if a["seq"] < b["seq"] else OBS_FAIL


def _recovery_verdict(box: Dict[str, Any]) -> Tuple[str, Optional[Dict[str, Any]]]:
    env = _find_envelope(box, ENTRY_RECOVERY_SELF_CHECK)
    if env is None:
        return OBS_UNOBSERVED, None
    return (OBS_SUCCESS if env["payload"].get("result") == "pass" else OBS_FAIL), env


def issue_statement(state: Dict[str, Any], case_id: str, *, by: str = "attestor-desk") -> Dict[str, Any]:
    """受托席基于已交出的真实匣出具说明；同一案件重复请求返回原说明（幂等）。"""
    reg = registry(state)
    if case_id in reg["statements_by_case"]:
        return reg["statements"][reg["statements_by_case"][case_id]]
    case = reg["cases"].get(case_id)
    if case is None:
        raise StateError(f"未知案号: {case_id}")
    box = reg["boxes"][case["box_id"]]
    if not verify_box_manifest(state, box) and box["status"] != BOX_LIVE:
        raise StateError(f"{box['box_id']} 封匣签名核验失败，不得出说明")
    product = case["product"]

    if product == PRODUCT_PREHISTORY:
        # 前史匣：可签换包→换组件、换组件→试启的次序；恢复回执不在匣内，永不签成功。
        facts = {
            "package_before_component": _order_verdict(
                box, ENTRY_PACKAGE_CHANGE, ENTRY_COMPONENT_REPLACE
            ),
            "component_before_trial": _order_verdict(
                box, ENTRY_COMPONENT_REPLACE, ENTRY_TRIAL_BOOT
            ),
            "recovery_to_allowed_slot": OBS_UNOBSERVED,
        }
        can_sign = (
            facts["package_before_component"] == OBS_SUCCESS
            and facts["component_before_trial"] == OBS_SUCCESS
        )
        scope = "前史匣：仅签三次准备动作先后；不签恢复成功"
    else:
        # 后果匣：较早准备已被覆盖则未观察；恢复只认真实成功回执。
        recovery, recovery_env = _recovery_verdict(box)
        facts = {
            "package_before_component": _order_verdict(
                box, ENTRY_PACKAGE_CHANGE, ENTRY_COMPONENT_REPLACE
            ),
            "component_before_trial": _order_verdict(
                box, ENTRY_COMPONENT_REPLACE, ENTRY_TRIAL_BOOT
            ),
            "recovery_to_allowed_slot": recovery,
        }
        can_sign = recovery == OBS_SUCCESS
        scope = "后果匣：仅签恢复结果；最早两项次序若被覆盖只能记未观察"
        if recovery_env is not None:
            facts["recovery_receipt_id"] = recovery_env.get("receipt_id")

    statement_no = int(reg["next_statement_seq"])
    reg["next_statement_seq"] = statement_no + 1
    statement_id = f"STMT-{statement_no:04d}"
    statement = {
        "statement_id": statement_id,
        "case_id": case_id,
        "machine": case["machine"],
        "product": product,
        "box_id": box["box_id"],
        "scope": scope,
        "facts": facts,
        "signed": bool(can_sign),
        "issued_by": by,
        "issued_at": utc_now(),
        "based_on_envelope_ids": [
            cell["envelope"]["envelope_id"] for cell in box["cells"] if cell.get("envelope")
        ],
        "trigger_envelope_id": case["trigger_envelope_id"],
    }
    reg["statements"][statement_id] = statement
    reg["statements_by_case"][case_id] = statement_id
    return statement


def observe_box(state: Dict[str, Any], machine_id: str) -> Dict[str, Any]:
    """对未立案（短于四条 / 无合同新委托）的在役匣做三值观察，不出路线说明。"""
    reg = registry(state)
    box_id = reg["live_box_by_machine"].get(machine_id)
    box = reg["boxes"][box_id] if box_id else None
    if box is None:
        return {
            "machine": machine_id,
            "box_id": None,
            "observed": False,
            "trial_boot": OBS_UNOBSERVED,
            "boot_fail": OBS_UNOBSERVED,
            "recovery_to_allowed_slot": OBS_UNOBSERVED,
        }
    fail_env = _find_envelope(box, ENTRY_BOOT_FAIL)
    recovery_env = _find_envelope(box, ENTRY_RECOVERY_SELF_CHECK)
    return {
        "machine": machine_id,
        "box_id": box["box_id"],
        "observed": True,
        "trial_boot": OBS_SUCCESS if _find_envelope(box, ENTRY_TRIAL_BOOT) else OBS_UNOBSERVED,
        "boot_fail": OBS_FAIL if fail_env else OBS_UNOBSERVED,
        "recovery_to_allowed_slot": (
            OBS_SUCCESS
            if recovery_env and recovery_env["payload"].get("result") == "pass"
            else (OBS_FAIL if recovery_env else OBS_UNOBSERVED)
        ),
        "envelope_count": sum(1 for c in box["cells"] if c.get("envelope")),
    }


# --------------------------------------------------------------------------- #
# 事故席：独立保单、免赔、事实说明与赔款分别可查
# --------------------------------------------------------------------------- #
def register_policy(
    state: Dict[str, Any],
    policy_id: str,
    machine_id: str,
    *,
    route: str,
    deductible: int = 0,
    limit: int = 1_000_000,
    by: str = "underwriter",
) -> Dict[str, Any]:
    if route not in PRODUCTS:
        raise StateError(f"保单路线必须是 {PRODUCTS}")
    reg = registry(state)
    if policy_id in reg["policies"]:
        raise StateError(f"保单 {policy_id} 已存在")
    policy = {
        "policy_id": policy_id,
        "machine": machine_id,
        "route": route,
        "deductible": int(deductible),
        "limit": int(limit),
        "registered_by": by,
        "registered_at": utc_now(),
        "active": True,
    }
    reg["policies"][policy_id] = policy
    return policy


def file_claim(
    state: Dict[str, Any],
    case_id: str,
    policy_id: str,
    *,
    loss_amount: int,
    by: str = "claims-desk",
) -> Dict[str, Any]:
    """事故席按自己持有的保单办理。证据可验 ≠ 赔款可付，两者分别记录。"""
    reg = registry(state)
    case = reg["cases"].get(case_id)
    if case is None:
        raise StateError(f"未知案号: {case_id}")
    policy = reg["policies"].get(policy_id)
    if policy is None:
        raise StateError(f"事故席不持有保单 {policy_id}")
    box = reg["boxes"][case["box_id"]]

    claim_no = int(reg["next_claim_seq"])
    reg["next_claim_seq"] = claim_no + 1
    claim_id = f"CLAIM-{claim_no:04d}"
    evidence_ok = verify_box_manifest(state, box)
    machine_match = policy["machine"] == case["machine"]
    route_match = policy["route"] == case["product"]

    payment = 0
    if evidence_ok and machine_match and route_match and policy.get("active"):
        payment = max(0, min(int(loss_amount) - int(policy["deductible"]), int(policy["limit"])))
        status = "paid" if payment > 0 else "within_deductible"
        reason = "按约封存、原件可验、机器与路线均匹配"
    else:
        status = "denied"
        reasons = []
        if not evidence_ok:
            reasons.append("封存证物核验失败")
        if not machine_match:
            reasons.append(f"保单只承保 {policy['machine']}，本案机为 {case['machine']}")
        if not route_match:
            reasons.append(f"保单路线 {policy['route']} 与封存路线 {case['product']} 不符")
        if not policy.get("active"):
            reasons.append("保单已停用")
        reason = "；".join(reasons)

    claim = {
        "claim_id": claim_id,
        "case_id": case_id,
        "policy_id": policy_id,
        "loss_amount": int(loss_amount),
        "evidence_verifiable": bool(evidence_ok),
        "machine_match": bool(machine_match),
        "route_match": bool(route_match),
        "status": status,
        "paid_amount": payment,
        "reason": reason,
        "filed_by": by,
        "filed_at": utc_now(),
    }
    reg["claims"][claim_id] = claim
    return claim


# --------------------------------------------------------------------------- #
# 清运：把真实匣交给不接触原机日志的另一进程
# --------------------------------------------------------------------------- #
def export_for_clearance(state: Dict[str, Any], case_id: str) -> Dict[str, Any]:
    """导出独立封套：自带匣、封件与封匣清单，验证不依赖 controller-state.json。"""
    reg = registry(state)
    case = reg["cases"].get(case_id)
    if case is None:
        raise StateError(f"未知案号: {case_id}")
    box = reg["boxes"][case["box_id"]]
    if box["status"] == BOX_LIVE:
        # 后果匣到清运仍未拿到成功回执：标记不完整，仍如实交出，不许写已恢复。
        box["status"] = BOX_INCOMPLETE
        case["status"] = CASE_UNSEALED_CLEARED
    bundle = {
        "schema": "museum-custody-bundle/v1",
        "exported_at": utc_now(),
        "case": {k: case[k] for k in case},
        "box": {k: v for k, v in box.items()},
    }
    bundle["bundle_digest"] = sha256_bytes(canonical_json(
        {"case": bundle["case"], "box": bundle["box"]}
    ))
    reg["custody_bundles"][case_id] = {
        "case_id": case_id,
        "box_id": box["box_id"],
        "bundle_digest": bundle["bundle_digest"],
        "exported_at": bundle["exported_at"],
        "box_status": box["status"],
    }
    return bundle


def verify_custody_bundle(bundle: Dict[str, Any], custody_secret: str) -> Dict[str, Any]:
    """另一进程（无原机日志）独立验证封套。返回逐封件与封匣清单的核验结果。"""
    import hashlib
    import hmac as _hmac

    if bundle.get("schema") != "museum-custody-bundle/v1":
        raise StateError("封套 schema 不受支持")
    body = {"case": bundle["case"], "box": bundle["box"]}
    digest_ok = sha256_bytes(canonical_json(body)) == bundle.get("bundle_digest")
    box = bundle["box"]
    manifest = box.get("seal_manifest")

    def _hmac_ok(obj: Dict[str, Any], seal_key: str) -> bool:
        supplied = obj.get(seal_key)
        if not isinstance(supplied, str):
            return False
        clean = {k: v for k, v in obj.items() if k != seal_key}
        expected = _hmac.new(
            custody_secret.encode("utf-8"), canonical_json(clean), hashlib.sha256
        ).hexdigest()
        return _hmac.compare_digest(expected, supplied)

    manifest_ok = bool(manifest) and _hmac_ok(manifest, "seal")
    envelopes = []
    for cell in box["cells"]:
        env = cell.get("envelope")
        if env is None:
            envelopes.append({"cell": cell["cell"], "envelope_id": None, "seal_ok": None})
            continue
        envelopes.append(
            {
                "cell": cell["cell"],
                "envelope_id": env["envelope_id"],
                "kind": env["kind"],
                "seal_ok": _hmac_ok(env, "seal"),
            }
        )
    all_env_ok = all(e["seal_ok"] is not False for e in envelopes)
    case_machine = bundle["case"]["machine"]
    machine_consistent = all(
        e["envelope_id"] is None or _bundle_env_machine(box, e["cell"], case_machine)
        for e in envelopes
    )
    return {
        "bundle_digest_ok": bool(digest_ok),
        "box_manifest_ok": bool(manifest_ok),
        "all_envelope_seals_ok": bool(all_env_ok),
        "machine_consistent": bool(machine_consistent),
        "box_status": box["status"],
        "envelopes": envelopes,
        "admissible": bool(digest_ok and manifest_ok and all_env_ok and machine_consistent),
    }


def _bundle_env_machine(box: Dict[str, Any], cell_index: int, machine_id: str) -> bool:
    env = box["cells"][cell_index].get("envelope")
    return bool(env and env.get("machine") == machine_id)


def custody_secret(state: Dict[str, Any]) -> str:
    """清运交接时把保管密钥带交另一进程（模拟带外移交）。"""
    return _secret(state)


def list_cases(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    return list(registry(state)["cases"].values())


def list_boxes(state: Dict[str, Any], machine_id: Optional[str] = None) -> List[Dict[str, Any]]:
    boxes = registry(state)["boxes"].values()
    if machine_id:
        boxes = [b for b in boxes if b["machine"] == machine_id]
    return list(boxes)


def get_case(state: Dict[str, Any], case_id: str) -> Dict[str, Any]:
    case = registry(state)["cases"].get(case_id)
    if case is None:
        raise StateError(f"未知案号: {case_id}")
    return case


def list_statements(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    return list(registry(state)["statements"].values())


def list_claims(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    return list(registry(state)["claims"].values())


def list_policies(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    return list(registry(state)["policies"].values())
