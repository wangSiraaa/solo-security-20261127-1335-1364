"""Rental desk: transferable one-time trial-boot seals, two handover models,
and settlement / cross-record invariants.

The dual-slot controller (``controller.py``) owns the machine's real boot
state: writing the spare slot, the one-time trial boot, rollback and the
monotonic minimum boot generation.  This module adds the *commercial* layer on
top of it and deliberately never bypasses those guarantees:

* A **trial-boot seal** (试启封签) is issued by the install desk *before* the
  first real boot and is signed so it can be physically transferred from the
  install desk -> lessor -> tenant.  It binds exactly ``(machine, serial,
  install_id, package_set_digest, generation)`` for *this* installation and
  *this* package set.
* Two mutually exclusive handover business models:

  - ``witnessed`` (见证交机): the lessor spends the machine's one-time first
    trial boot before the customer arrives and only hands over a machine whose
    result is a trustworthy pass.  On failure the rent is withheld.
  - ``sealed`` (完整首启交机): the tenant takes the still-complete, unspent
    opportunity and unseals it at their own receiving end.  The deposit only
    becomes rent after that end's first receipt is obtained.

The product declares one of them the official business (``official_mode``).
Even so both models stay *representable* because each order must be able to be
audited; what is forbidden is getting the two outcomes out of the same spent
first boot.

Hard invariants enforced here (each maps to a unit test):

1. A seal (and any receipt used for it) must match this machine's serial, this
   ``install_id`` and this ``package_set_digest``.  Another machine or another
   install round can never stand in for this machine's measured trial.
2. A passing signed receipt records who *actually experienced* the boot.  It
   can never be back-filled into a different person's first boot.
3. The first trial opportunity is spent exactly once and is never reset to
   "unopened" by a customer change, a machine swap or a slot rollback.
4. One customer signoff releases at most one collection and only to the order
   it belongs to.  Moving a signoff to another order blocks payment to the
   original order.
5. A sealed-customer deposit is a held liability, never revenue of an already
   delivered (verified) machine; a witnessed delivery cannot also deliver the
   seal, and a sealed delivery cannot also produce a pass proof.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from . import controller
from .errors import StateError, VerificationError
from .security import sha256_bytes, sign_payload, verify_signature
from .store import Store, add_event, utc_now


SCHEMA = "museum-rental/v1"
SEAL_SCHEMA = "museum-trial-seal/v1"
SIGNOFF_SCHEMA = "museum-recovery-signoff/v1"
COLLECTION_SCHEMA = "museum-collection/v1"
MODES = ("witnessed", "sealed")
OFFICIAL_DEFAULT = "sealed"


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _rental(state: Dict[str, Any]) -> Dict[str, Any]:
    rental = state.get("rental")
    if not isinstance(rental, dict):
        raise StateError("该状态没有租用台数据；请用新版本重新 `init`")
    return rental


def _machine(state: Dict[str, Any], machine_id: str) -> Dict[str, Any]:
    try:
        return state["machines"][machine_id]
    except KeyError as exc:
        raise StateError(f"未知机器号: {machine_id}") from exc


def _order(rental: Dict[str, Any], order_id: str) -> Dict[str, Any]:
    try:
        return rental["orders"][order_id]
    except KeyError as exc:
        raise StateError(f"未知租用单: {order_id}") from exc


def _seal(rental: Dict[str, Any], seal_id: str) -> Dict[str, Any]:
    try:
        return rental["seals"][seal_id]
    except KeyError as exc:
        raise StateError(f"未知试启封签: {seal_id}") from exc


def _find_receipt(machine: Dict[str, Any], receipt_id: str) -> Dict[str, Any]:
    for receipt in machine.get("receipts", []):
        if receipt.get("receipt_id") == receipt_id:
            return receipt
    raise StateError(f"机器 {machine['id']} 上没有回执 {receipt_id}")


def _next_id(rental: Dict[str, Any], key: str) -> int:
    value = int(rental.get(key, 1))
    rental[key] = value + 1
    return value


def _seal_body(seal: Dict[str, Any]) -> Dict[str, Any]:
    """Only the immutable identity is signed; mutable transfer/spend state is not.

    That keeps the seal physically *transferable*: the same signed blob the
    install desk hands out still verifies after the lessor/tenant records who
    received it or after the first boot consumes it.
    """
    keys = (
        "schema",
        "seal_id",
        "machine",
        "device_serial",
        "install_id",
        "install_order_id",
        "generation",
        "package_set_digest",
        "issued_shift",
        "issued_at",
        "issued_by",
    )
    return {k: seal.get(k) for k in keys}


def _sign_desk(rental: Dict[str, Any], payload: Dict[str, Any]) -> str:
    return sign_payload(rental["desk_secret"], payload)


def sign_seal(rental: Dict[str, Any], seal: Dict[str, Any]) -> None:
    seal["signature"] = _sign_desk(rental, _seal_body(seal))


def verify_seal(rental: Dict[str, Any], seal: Dict[str, Any]) -> None:
    body = _seal_body(seal)
    if not verify_signature(rental["desk_secret"], {**body, "signature": seal.get("signature")}):
        raise VerificationError(f"试启封签 {seal.get('seal_id')} 的签名无效")
    if seal.get("schema") != SEAL_SCHEMA:
        raise VerificationError(f"试启封签 {seal.get('seal_id')} schema 不受支持")


# ---------------------------------------------------------------------------
# product declaration
# ---------------------------------------------------------------------------
def declare_product_mode(
    store: Store,
    state: Dict[str, Any],
    mode: str,
    *,
    by: str,
    reason: str = "",
) -> Dict[str, Any]:
    """Declare which of the two conflicting models is the official business."""
    if mode not in MODES:
        raise StateError(f"营业模式只能是 {MODES}")
    rental = _rental(state)
    product = rental["product"]
    if product.get("official_mode") and product["official_mode"] != mode:
        # Allowed to change the *product* decision, but it is recorded and never
        # reopens any already-spent first boot.
        product.setdefault("history", []).append(
            {
                "shift": state["clock"]["shift"],
                "at": utc_now(),
                "from": product["official_mode"],
                "to": mode,
                "by": by,
                "reason": reason,
            }
        )
    product.update(
        {
            "official_mode": mode,
            "decided_by": by,
            "decided_shift": state["clock"]["shift"],
            "note": reason or product.get("note", ""),
        }
    )
    add_event(
        store,
        state,
        "rental_product_mode",
        f"产品宣布正式营业模式为 {mode}。",
        mode=mode,
        by=by,
        reason=reason,
    )
    store.save(state)
    return product


# ---------------------------------------------------------------------------
# seals
# ---------------------------------------------------------------------------
def _pending_install(machine: Dict[str, Any]) -> Dict[str, Any]:
    """The install round presently parked before first boot."""
    slot_name = machine.get("trial_slot")
    if not slot_name:
        raise StateError(
            f"{machine['id']} 当前没有停在首次启动前的试启槽（可能已试启或未安装）"
        )
    slot = machine["slots"].get(slot_name)
    if not slot or not slot.get("install_id"):
        raise StateError(f"{machine['id']} 的试启槽缺少本次安装编号，无法签发封签")
    return slot


def issue_seal(
    store: Store,
    state: Dict[str, Any],
    machine_id: str,
    *,
    by: str = "install-desk",
) -> Dict[str, Any]:
    """Install desk issues a transferable seal for the pending install."""
    rental = _rental(state)
    machine = _machine(state, machine_id)
    if machine.get("first_boot_consumed"):
        raise StateError(
            f"{machine_id} 的首次试启已经实际花掉，不能补签或重新封存为未开封"
        )
    slot = _pending_install(machine)

    existing = machine.get("seal_id")
    if existing and existing in rental["seals"]:
        seal = rental["seals"][existing]
        if seal.get("install_id") == slot["install_id"]:
            raise StateError(f"{machine_id} 本次安装已经签发过封签 {existing}")

    seq = _next_id(rental, "next_seal_seq")
    seal = {
        "schema": SEAL_SCHEMA,
        "seal_id": f"SEAL-{machine_id}-{seq:04d}",
        "machine": machine_id,
        "device_serial": machine["serial"],
        "install_id": slot["install_id"],
        "install_order_id": slot.get("order_id"),
        "generation": int(slot["generation"]),
        "package_set_digest": slot["set_digest"],
        "state": "sealed",
        "issued_shift": state["clock"]["shift"],
        "issued_at": utc_now(),
        "issued_by": by,
        "first_boot_receipt_id": None,
        "experiencer": None,
        "received_by": None,
        "signature": None,
    }
    sign_seal(rental, seal)
    rental["seals"][seal["seal_id"]] = seal
    machine["seal_id"] = seal["seal_id"]
    add_event(
        store,
        state,
        "seal_issued",
        f"安装席为本机本次安装签发可移交试启封签 {seal['seal_id']}。",
        machine_id=machine_id,
        seal_id=seal["seal_id"],
        install_id=seal["install_id"],
        package_set_digest=seal["package_set_digest"],
    )
    store.save(state)
    return seal


def export_seal(state: Dict[str, Any], seal_id: str) -> Dict[str, Any]:
    """Return the signed seal blob; verifiable wherever the desk key is held."""
    rental = _rental(state)
    seal = _seal(rental, seal_id)
    verify_seal(rental, seal)
    return dict(seal)


def verify_seal_blob(state: Dict[str, Any], blob: Dict[str, Any]) -> bool:
    rental = _rental(state)
    verify_seal(rental, blob)
    return True


# ---------------------------------------------------------------------------
# receipt <-> seal binding  (invariants 1 & 2)
# ---------------------------------------------------------------------------
def validate_receipt_for_seal(
    state: Dict[str, Any], seal: Dict[str, Any], receipt_id: str
) -> Dict[str, Any]:
    """A receipt only counts for the seal's own machine + install + byte set."""
    rental = _rental(state)
    verify_seal(rental, seal)
    machine = _machine(state, seal["machine"])
    receipt = _find_receipt(machine, receipt_id)
    if not verify_signature(machine["device_secret"], receipt):
        raise VerificationError(f"回执 {receipt_id} 的设备签名无效")
    if receipt.get("machine") != seal["machine"]:
        raise VerificationError("回执机器号与封签不一致")
    if receipt.get("device_serial") != seal["device_serial"]:
        raise VerificationError("回执设备序列号与封签不一致")
    if receipt.get("install_id") != seal["install_id"]:
        raise VerificationError(
            "回执来自另一轮安装，不能顶替本机本次安装的实测"
        )
    if receipt.get("package_set_digest") != seal["package_set_digest"]:
        raise VerificationError("回执整套摘要与封签本套内容不一致")
    if int(receipt.get("generation", 0)) != int(seal["generation"]):
        raise VerificationError("回执代次与封签不一致")
    return receipt


# ---------------------------------------------------------------------------
# rental orders
# ---------------------------------------------------------------------------
def create_order(
    store: Store,
    state: Dict[str, Any],
    *,
    machine_id: str,
    mode: str,
    customer: Optional[str] = None,
    deposit: float = 0.0,
    rent: float = 0.0,
    currency: str = "CNY",
    by: str = "rental-desk",
) -> Dict[str, Any]:
    if mode not in MODES:
        raise StateError(f"营业模式只能是 {MODES}")
    rental = _rental(state)
    machine = _machine(state, machine_id)
    seal_id = machine.get("seal_id")
    if not seal_id:
        raise StateError(f"{machine_id} 尚无试启封签；请先由安装席签发")
    seal = _seal(rental, seal_id)
    verify_seal(rental, seal)
    if seal["state"] != "sealed":
        raise StateError(
            f"{machine_id} 的首次试启机会已 {seal['state']}，不能按未开封出租"
        )
    if machine.get("first_boot_consumed"):
        raise StateError(f"{machine_id} 的首次试启已经花掉，不能重新作为原封机会出租")
    if mode == "sealed" and not customer:
        raise StateError("完整首启交机必须指定租客 (customer)")

    for existing in rental["orders"].values():
        if existing.get("seal_id") == seal_id and existing.get("status") in (
            "open",
            "delivered",
        ):
            raise StateError(
                f"封签 {seal_id} 已被未结租用单 {existing['rental_order_id']} 占用"
            )

    seq = _next_id(rental, "next_order_seq")
    order = {
        "rental_order_id": f"RL-{seq:04d}",
        "machine": machine_id,
        "seal_id": seal_id,
        "install_id": seal["install_id"],
        "package_set_digest": seal["package_set_digest"],
        "generation": seal["generation"],
        "mode": mode,
        "official_mode_at_creation": rental["product"].get("official_mode"),
        "customer": customer,
        "deposit": {
            "amount": float(deposit),
            "currency": currency,
            "status": "held",  # held | converted | refund_due | none
        },
        "rent": {
            "amount": float(rent),
            "currency": currency,
            "status": "uncollected",  # uncollected | collected | withheld
        },
        "phase": "created",
        "status": "open",
        "first_boot": None,
        "handover": None,
        "signoff_id": None,
        "collection_id": None,
        "revenue_booked": False,
        "superseded_by": None,
        "replaces": None,
        "created_shift": state["clock"]["shift"],
        "created_at": utc_now(),
        "created_by": by,
    }
    if float(deposit) == 0.0:
        order["deposit"]["status"] = "none"
    rental["orders"][order["rental_order_id"]] = order
    machine["rental_order_id"] = order["rental_order_id"]
    machine["handover_mode"] = mode
    add_event(
        store,
        state,
        "rental_order_created",
        f"租用单 {order['rental_order_id']} 建立：{mode} 模式，绑定封签 {seal_id}。",
        machine_id=machine_id,
        rental_order_id=order["rental_order_id"],
        seal_id=seal_id,
        mode=mode,
    )
    store.save(state)
    return order


def boot_first(
    store: Store,
    state: Dict[str, Any],
    order_id: str,
    *,
    result: str,
    experiencer: str,
    note: str = "",
) -> Dict[str, Any]:
    """Perform (or accept) the machine's one-time first trial boot for an order."""
    if result not in ("pass", "fail"):
        raise StateError("开机结果只能是 pass 或 fail")
    rental = _rental(state)
    order = _order(rental, order_id)
    if order["status"] not in ("open", "delivered"):
        raise StateError(f"租用单 {order_id} 状态 {order['status']}，不能再次首启")
    if order.get("first_boot"):
        raise StateError(f"租用单 {order_id} 已经记录过首次启动，机会只能花一次")

    machine = _machine(state, order["machine"])
    seal = _seal(rental, order["seal_id"])
    verify_seal(rental, seal)
    if seal["state"] != "sealed":
        raise StateError(f"封签 {seal['seal_id']} 已是 {seal['state']}，不能再首启")
    if machine.get("first_boot_consumed"):
        raise StateError(f"{machine['id']} 的首次试启已经实际花掉，不能重置为未开封")

    # Model-specific "who may spend the first boot".
    if order["mode"] == "witnessed":
        if order.get("customer") and experiencer == order["customer"]:
            raise StateError("见证交机必须由出租方在客户到场前实际用掉首次试启")
    else:  # sealed
        if not order.get("customer") or experiencer != order["customer"]:
            raise StateError("完整首启交机只能由租客在自己的接收端实际用掉首次试启")
        if order.get("handover") is None:
            raise StateError("完整首启交机必须先交付未开封机会，再由租客在接收端首启")

    slot_name = machine.get("trial_slot")
    if not slot_name:
        raise StateError(f"{machine['id']} 没有停在首次启动前的试启槽")
    slot = machine["slots"][slot_name]
    if slot.get("install_id") != order["install_id"]:
        raise StateError("当前试启槽来自另一轮安装，不能顶替本单的实测")

    outcome = controller.boot_machine(
        store,
        state,
        order["machine"],
        result,
        note=note,
        slot=slot_name,
        receipt_extra={
            "seal_id": seal["seal_id"],
            "rental_order_id": order_id,
            "experiencer": experiencer,
            "first_boot_of_install": order["install_id"],
        },
    )
    receipt = outcome["receipt"]
    # The controller may have rolled back / disabled; the receipt is immutable.
    validate_receipt_for_seal(state, seal, receipt["receipt_id"])

    seal["state"] = "consumed"
    seal["first_boot_receipt_id"] = receipt["receipt_id"]
    seal["experiencer"] = experiencer
    sign_seal(rental, seal)
    machine["first_boot_consumed"] = True
    machine["first_boot_consumed_order"] = order_id
    order["first_boot"] = {
        "receipt_id": receipt["receipt_id"],
        "result": result,
        "experiencer": experiencer,
        "shift": int(state["clock"]["shift"]),
        "rolled_back": bool(outcome.get("rolled_back")),
        "blocked": bool(outcome.get("blocked")),
        "disabled": bool(outcome.get("disabled")),
    }

    if result == "fail":
        order["status"] = "failed"
        order["phase"] = "first_boot_failed"
        order["rent"]["status"] = "withheld"
        if order["deposit"]["status"] == "held":
            order["deposit"]["status"] = "refund_due"
        add_event(
            store,
            state,
            "rental_first_boot_failed",
            f"租用单 {order_id} 首次试启实测失败：扣住租金、定金不入账。",
            machine_id=order["machine"],
            rental_order_id=order_id,
            receipt_id=receipt["receipt_id"],
        )
    else:
        order["phase"] = "first_boot_recorded"
        add_event(
            store,
            state,
            "rental_first_boot_pass",
            f"租用单 {order_id} 首次试启实测合格；经历者={experiencer}。",
            machine_id=order["machine"],
            rental_order_id=order_id,
            receipt_id=receipt["receipt_id"],
            experiencer=experiencer,
        )
    store.save(state)
    return order


def handover(
    store: Store,
    state: Dict[str, Any],
    order_id: str,
    *,
    to: Optional[str] = None,
    by: str = "rental-desk",
) -> Dict[str, Any]:
    """Write the handover receipt (回单); the item depends on the business model."""
    rental = _rental(state)
    order = _order(rental, order_id)
    if order.get("handover"):
        raise StateError(f"租用单 {order_id} 已经交机")
    if order["status"] not in ("open",):
        raise StateError(f"租用单 {order_id} 状态 {order['status']}，不能交机")
    machine = _machine(state, order["machine"])
    seal = _seal(rental, order["seal_id"])
    verify_seal(rental, seal)
    recipient = to or order.get("customer") or f"holder-of-{order['seal_id']}"

    if order["mode"] == "witnessed":
        fb = order.get("first_boot") or {}
        if fb.get("result") != "pass":
            raise StateError("见证交机必须先有本机合格实测，才能交出可用机器")
        if machine.get("first_boot_consumed") is not True:
            raise StateError("见证交机要求首次试启已实际用掉")
        if seal["state"] != "consumed":
            raise StateError("见证交机要求封签已被本机实测消耗")
        item = "verified_machine"
        basis = fb.get("receipt_id")
    else:  # sealed
        if seal["state"] != "sealed" or machine.get("first_boot_consumed"):
            raise StateError("完整首启交机必须交出尚未用掉的原封机会")
        item = "first_trial_boot_right"
        basis = None
        seal["received_by"] = recipient
        sign_seal(rental, seal)

    order["handover"] = {
        "shift": state["clock"]["shift"],
        "at": utc_now(),
        "to": recipient,
        "by": by,
        "item": item,
        "basis_receipt_id": basis,
        "seal_id": seal["seal_id"],
        "install_id": order["install_id"],
        "package_set_digest": order["package_set_digest"],
    }
    order["phase"] = "delivered"
    order["status"] = "delivered"
    if order["mode"] == "sealed":
        machine["handover_mode"] = "sealed"
    add_event(
        store,
        state,
        "rental_handover",
        f"租用单 {order_id} 交机：回单写明「{item}」。",
        machine_id=order["machine"],
        rental_order_id=order_id,
        item=item,
    )
    store.save(state)
    return order


def record_signoff(
    store: Store,
    state: Dict[str, Any],
    order_id: str,
    *,
    signed_by: str,
    claimed_experiencer: Optional[str] = None,
    receipt_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Record the receiver's independent signoff, bound to one order + receipt."""
    rental = _rental(state)
    order = _order(rental, order_id)
    if order.get("signoff_id"):
        raise StateError(f"租用单 {order_id} 已有独立签收，不能对应两次签单")
    if order["status"] not in ("delivered",):
        raise StateError(f"租用单 {order_id} 尚未交机，不能签收")
    fb = order.get("first_boot") or {}
    if not fb.get("receipt_id"):
        raise StateError("尚无首次启动回执，接收人不能对首启签收")
    if fb.get("result") != "pass":
        raise StateError("首次实测未通过，不能作为合格签收")

    seal = _seal(rental, order["seal_id"])
    receipt = validate_receipt_for_seal(state, seal, receipt_id or fb["receipt_id"])

    # Invariant 2: a pass receipt cannot be back-filled into another person's
    # first boot.  Whatever the signer claims, the receipt's experiencer is
    # immutable and the claim must agree.
    actual_experiencer = receipt.get("experiencer")
    if claimed_experiencer is not None and claimed_experiencer != actual_experiencer:
        raise VerificationError(
            f"签收声称首启经历者为 {claimed_experiencer}，但回执记录的是 "
            f"{actual_experiencer}；不能把一次通过的回执补签成另一人亲历的首启"
        )
    if order["mode"] == "sealed":
        if signed_by != order.get("customer") or actual_experiencer != order.get("customer"):
            raise StateError("完整首启交机的签收人必须是本端实际首启的租客本人")
    else:  # witnessed
        if order.get("customer") and signed_by != order["customer"]:
            raise StateError("见证交机的签收人必须是客户本人")
        if order.get("customer") and actual_experiencer == order["customer"]:
            raise StateError("见证交机的首启由出租方经历，客户签收不能冒充亲历首启")

    seq = _next_id(rental, "next_signoff_seq")
    signoff = {
        "schema": SIGNOFF_SCHEMA,
        "signoff_id": f"SO-{seq:04d}",
        "rental_order_id": order_id,
        "machine": order["machine"],
        "seal_id": seal["seal_id"],
        "install_id": order["install_id"],
        "receipt_id": receipt["receipt_id"],
        "signed_by": signed_by,
        "experiencer": actual_experiencer,
        "claimed_experiencer": claimed_experiencer,
        "independent": True,
        "used_for_collection": False,
        "collection_id": None,
        "shift": state["clock"]["shift"],
        "at": utc_now(),
        "signature": None,
    }
    signoff["signature"] = _sign_desk(rental, {k: v for k, v in signoff.items() if k != "signature"})
    rental["signoffs"][signoff["signoff_id"]] = signoff
    order["signoff_id"] = signoff["signoff_id"]
    order["phase"] = "signed_off"
    add_event(
        store,
        state,
        "rental_signoff",
        f"租用单 {order_id} 取得接收人独立签收 {signoff['signoff_id']}（本端首启经历者={actual_experiencer}）。",
        machine_id=order["machine"],
        rental_order_id=order_id,
        signoff_id=signoff["signoff_id"],
        receipt_id=receipt["receipt_id"],
    )
    store.save(state)
    return signoff


def settle(
    store: Store,
    state: Dict[str, Any],
    order_id: str,
    *,
    by: str = "cashier",
) -> Dict[str, Any]:
    """Recognize revenue after all cross-record checks pass.

    * witnessed: the machine was handed over as a verified, usable machine.
    * sealed: the deposit is only now converted, after the tenant's own first
      receipt plus independent signoff.
    """
    rental = _rental(state)
    order = _order(rental, order_id)
    if order.get("collection_id"):
        raise StateError(f"租用单 {order_id} 已经实收过，不能对应两次实际收款")
    if order["status"] != "delivered":
        raise StateError(f"租用单 {order_id} 未处于可结算的交机状态")
    if order["phase"] not in ("signed_off",):
        raise StateError(f"租用单 {order_id} 尚无有效独立签收，不能收款")

    signoff_id = order.get("signoff_id")
    signoff = rental["signoffs"].get(signoff_id) if signoff_id else None
    if not signoff:
        raise StateError("找不到本单的独立签收")
    # Invariant 4: the signoff must still belong to *this* order and be unused.
    if signoff.get("rental_order_id") != order_id:
        raise StateError("签收已改挂到其他订单，租用台不能向原单划款")
    if signoff.get("used_for_collection") or signoff_id in rental.get("used_signoffs", []):
        raise StateError("该客户签单已经用于其它收款，一张签单不能对应两次实际收款")
    if signoff.get("machine") != order["machine"] or signoff.get("seal_id") != order["seal_id"]:
        raise StateError("签收的机器/封签与本单不一致")
    if not verify_signature(rental["desk_secret"], signoff):
        raise VerificationError("独立签收的租用台签名无效")

    fb = order.get("first_boot") or {}
    if fb.get("result") != "pass" or not fb.get("receipt_id"):
        raise StateError("没有本机合格首启，不能收款")
    seal = _seal(rental, order["seal_id"])
    receipt = validate_receipt_for_seal(state, seal, fb["receipt_id"])
    if receipt.get("result") != "pass":
        raise StateError("本机首启回执不是合格")
    if receipt["receipt_id"] in rental.get("used_receipts", []):
        raise StateError("该首次启动回执已经用于其它收款")

    if order["mode"] == "witnessed":
        if order["handover"]["item"] != "verified_machine":
            raise StateError("见证交机必须交出已验机")
        lot = "verified_machine_rent"
    else:
        if order["handover"]["item"] != "first_trial_boot_right":
            raise StateError("完整首启交机应交付原封机会")
        if receipt.get("experiencer") != order.get("customer"):
            raise StateError("完整首启交机的定金只能在租客本端首启回执后才转为租金")
        lot = "sealed_first_boot_rent"

    total = float(order["rent"]["amount"]) + (
        0.0 if order["deposit"]["status"] == "none" else float(order["deposit"]["amount"])
    )
    seq = _next_id(rental, "next_collection_seq")
    collection = {
        "schema": COLLECTION_SCHEMA,
        "collection_id": f"COL-{seq:04d}",
        "rental_order_id": order_id,
        "signoff_id": signoff_id,
        "receipt_id": receipt["receipt_id"],
        "machine": order["machine"],
        "seal_id": order["seal_id"],
        "mode": order["mode"],
        "revenue_lot": lot,
        "amount": total,
        "currency": order["rent"]["currency"],
        "deposit_component": 0.0
        if order["deposit"]["status"] == "none"
        else float(order["deposit"]["amount"]),
        "rent_component": float(order["rent"]["amount"]),
        "revenue_recognized": True,
        "shift": state["clock"]["shift"],
        "at": utc_now(),
        "by": by,
    }
    collection["signature"] = _sign_desk(
        rental, {k: v for k, v in collection.items() if k != "signature"}
    )
    rental.setdefault("collections", {})[collection["collection_id"]] = collection
    rental.setdefault("used_signoffs", []).append(signoff_id)
    rental.setdefault("used_receipts", []).append(receipt["receipt_id"])

    signoff["used_for_collection"] = True
    signoff["collection_id"] = collection["collection_id"]
    order["collection_id"] = collection["collection_id"]
    order["revenue_booked"] = True
    order["phase"] = "settled"
    order["status"] = "settled"
    order["rent"]["status"] = "collected"
    if order["deposit"]["status"] == "held":
        order["deposit"]["status"] = "converted"
    machine = _machine(state, order["machine"])
    machine["rental_settled_order"] = order_id
    add_event(
        store,
        state,
        "rental_settled",
        f"租用单 {order_id} 实收租金 {total:.2f} {order['rent']['currency']}（{lot}）。",
        machine_id=order["machine"],
        rental_order_id=order_id,
        collection_id=collection["collection_id"],
        signoff_id=signoff_id,
        revenue_lot=lot,
    )
    store.save(state)
    return collection


# ---------------------------------------------------------------------------
# customer change / machine swap  (invariant 3)
# ---------------------------------------------------------------------------
def change_customer(
    store: Store,
    state: Dict[str, Any],
    order_id: str,
    new_customer: str,
    *,
    by: str = "rental-desk",
) -> Dict[str, Any]:
    rental = _rental(state)
    order = _order(rental, order_id)
    if order["status"] in ("settled", "swapped_out"):
        raise StateError(f"租用单 {order_id} 已 {order['status']}，不能再换客户")
    if order["mode"] == "sealed" and order.get("first_boot"):
        # The named tenant already spent the first boot at their end.
        raise StateError("完整首启的机会已由原租客实际用掉，不能换名重置")
    old = order.get("customer")
    order.setdefault("customer_changes", []).append(
        {"shift": state["clock"]["shift"], "at": utc_now(), "from": old, "to": new_customer, "by": by}
    )
    order["customer"] = new_customer
    machine = _machine(state, order["machine"])
    add_event(
        store,
        state,
        "rental_customer_changed",
        f"租用单 {order_id} 更换客户 {old}→{new_customer}；已花掉的首次机会不重置。",
        machine_id=order["machine"],
        rental_order_id=order_id,
        first_boot_consumed=bool(machine.get("first_boot_consumed")),
    )
    store.save(state)
    return order


def swap_machine(
    store: Store,
    state: Dict[str, Any],
    order_id: str,
    to_machine: str,
    *,
    by: str = "rental-desk",
) -> Dict[str, Any]:
    """Open a *new* order on another machine; keep both original records intact."""
    rental = _rental(state)
    order = _order(rental, order_id)
    if order["status"] in ("settled", "swapped_out"):
        raise StateError(f"租用单 {order_id} 已 {order['status']}，不能再换机")
    if order.get("collection_id"):
        raise StateError("已实收的租用单不能换机")
    if to_machine == order["machine"]:
        raise StateError("换机目标必须与当前机器不同")

    target = _machine(state, to_machine)
    target_seal_id = target.get("seal_id")
    if not target_seal_id:
        raise StateError(f"目标机 {to_machine} 尚无试启封签，不能另开一笔")
    target_seal = _seal(rental, target_seal_id)
    verify_seal(rental, target_seal)
    if target_seal["state"] != "sealed" or target.get("first_boot_consumed"):
        raise StateError(f"目标机 {to_machine} 没有未开封的机会")

    new_order = create_order(
        store,
        state,
        machine_id=to_machine,
        mode=order["mode"],
        customer=order.get("customer"),
        deposit=order["deposit"]["amount"],
        rent=order["rent"]["amount"],
        currency=order["rent"]["currency"],
        by=by,
    )
    new_order["replaces"] = order_id
    order["superseded_by"] = new_order["rental_order_id"]
    order["status"] = "swapped_out"
    order["phase"] = "swapped_out"
    # The held deposit moves to the new order; it must not be counted twice.
    if order["deposit"]["status"] == "held":
        order["deposit"]["status"] = "carried_over"
    if order["rent"]["status"] == "uncollected":
        order["rent"]["status"] = "carried_over"
    # A still-sealed opportunity that the original order carried is returned to
    # the desk; the *machine's* first boot stays available, but this order's
    # deposit must not be counted again.
    if order["mode"] == "witnessed" and order.get("first_boot"):
        # A witnessed machine already spent its first boot; it cannot be
        # returned as unopened stock.
        order["return_disposition"] = "spent_first_boot_not_reopen"
    add_event(
        store,
        state,
        "rental_machine_swapped",
        f"租用单 {order_id} 换机另开 {new_order['rental_order_id']}（{to_machine}）；两笔原始记录均保留。",
        machine_id=order["machine"],
        rental_order_id=order_id,
        new_rental_order_id=new_order["rental_order_id"],
        new_machine=to_machine,
    )
    store.save(state)
    return {"original": order, "new": new_order}


# ---------------------------------------------------------------------------
# pre-commit as "verified" vs. delivering a sealed opportunity
# ---------------------------------------------------------------------------
def precommit_verified(
    store: Store,
    state: Dict[str, Any],
    order_id: str,
    *,
    by: str = "rental-desk",
    reason: str = "",
) -> Dict[str, Any]:
    """A witnessed operator promises "already verified" *only* off a real pass.

    The promise is grounded in this machine's own measured pass receipt; a
    verified-stock promise can never later be turned into a sealed handover.
    A sealed operator has no measured pass and therefore cannot call this.
    """
    rental = _rental(state)
    order = _order(rental, order_id)
    if order["mode"] != "witnessed":
        raise StateError("只有见证交机（验机营业）能提前承诺已验机；完整首启营业不出具实测证明")
    fb = order.get("first_boot") or {}
    if fb.get("result") != "pass":
        raise StateError("尚无本机合格实测回执，不能提前承诺已验机")
    seal = _seal(rental, order["seal_id"])
    validate_receipt_for_seal(state, seal, fb["receipt_id"])
    order["precommit"] = {
        "at": utc_now(),
        "shift": state["clock"]["shift"],
        "by": by,
        "reason": reason,
        "basis_receipt_id": fb["receipt_id"],
        "promise": "verified_machine",
    }
    add_event(
        store,
        state,
        "rental_precommit_verified",
        f"租用单 {order_id} 依据本机合格回执提前承诺已验机（仍不能改为交付原封首启）。",
        machine_id=order["machine"],
        rental_order_id=order_id,
        receipt_id=fb["receipt_id"],
    )
    store.save(state)
    return order["precommit"]


def reassign_signoff(
    store: Store,
    state: Dict[str, Any],
    signoff_id: str,
    to_order_id: str,
    *,
    by: str = "audit-correction",
) -> Dict[str, Any]:
    """Move a receiver's signoff to a different order (for audit scenarios).

    This deliberately leaves the original order's ``signoff_id`` pointing at a
    signoff that no longer belongs to it.  Settlement on the original order must
    then refuse to pay out -- one signoff cannot fund two collections.
    """
    rental = _rental(state)
    signoff = rental["signoffs"].get(signoff_id)
    if not signoff:
        raise StateError(f"未知签收: {signoff_id}")
    if signoff.get("used_for_collection"):
        raise StateError("已用于收款的签收不能再改挂")
    target = _order(rental, to_order_id)
    if target.get("signoff_id") and target["signoff_id"] != signoff_id:
        raise StateError(f"目标单 {to_order_id} 已有另一张签收")
    old = signoff.get("rental_order_id")
    signoff.setdefault("reassign_history", []).append(
        {"shift": state["clock"]["shift"], "at": utc_now(), "from": old, "to": to_order_id, "by": by}
    )
    signoff["rental_order_id"] = to_order_id
    target["signoff_id"] = signoff_id
    add_event(
        store,
        state,
        "rental_signoff_reassigned",
        f"独立签收 {signoff_id} 由 {old} 改挂到 {to_order_id}；原单不得再凭此划款。",
        rental_order_id=to_order_id,
        signoff_id=signoff_id,
        from_order=old,
    )
    store.save(state)
    return signoff


# ---------------------------------------------------------------------------
# read-only views used by reports / tests
# ---------------------------------------------------------------------------
def verified_stock(state: Dict[str, Any]) -> List[str]:
    """Machines that may leave the warehouse as an already-verified machine.

    Only a witnessed order whose *own* first boot returned a pass and that has
    not been superseded qualifies.  A failed trial never does.
    """
    rental = _rental(state)
    stock: List[str] = []
    for order in rental["orders"].values():
        if order["mode"] != "witnessed":
            continue
        if order["status"] == "swapped_out":
            continue
        fb = order.get("first_boot") or {}
        if fb.get("result") != "pass":
            continue
        machine = state["machines"][order["machine"]]
        if machine.get("state") in ("disabled_repair_required", "rolled_back_gen5", "retired_stopped"):
            continue
        if order["machine"] not in stock:
            stock.append(order["machine"])
    return stock


def revenue_summary(state: Dict[str, Any]) -> Dict[str, Any]:
    """Recognized revenue vs. held liabilities, split so deposits of a sealed
    customer can never be read as revenue of an already-delivered machine."""
    rental = _rental(state)
    recognized = 0.0
    by_lot: Dict[str, float] = {}
    for col in rental.get("collections", {}).values():
        if not col.get("revenue_recognized"):
            continue
        recognized += float(col["amount"])
        by_lot[col["revenue_lot"]] = by_lot.get(col["revenue_lot"], 0.0) + float(col["amount"])
    held = []
    for order in rental["orders"].values():
        if order["deposit"]["status"] == "held":
            held.append(
                {
                    "rental_order_id": order["rental_order_id"],
                    "amount": float(order["deposit"]["amount"]),
                    "mode": order["mode"],
                    "status": order["status"],
                    "revenue": False,
                }
            )
    return {
        "recognized_total": recognized,
        "recognized_by_lot": by_lot,
        "held_deposits": held,
        "held_total": sum(h["amount"] for h in held),
    }


def audit_order(state: Dict[str, Any], order_id: str) -> Dict[str, Any]:
    """End-to-end traceability: install -> first real boot -> taker signoff."""
    rental = _rental(state)
    order = _order(rental, order_id)
    machine = state["machines"][order["machine"]]
    seal = _seal(rental, order["seal_id"])
    install = machine.get("installs", {}).get(order["install_id"])
    receipt = None
    if order.get("first_boot"):
        receipt = _find_receipt(machine, order["first_boot"]["receipt_id"])
    signoff = rental["signoffs"].get(order.get("signoff_id")) if order.get("signoff_id") else None
    collection = rental.get("collections", {}).get(order.get("collection_id")) if order.get("collection_id") else None
    return {
        "rental_order": order,
        "seal": seal,
        "install": install,
        "first_boot_receipt": receipt,
        "signoff": signoff,
        "collection": collection,
        "machine_state": machine.get("state"),
        "first_boot_consumed": machine.get("first_boot_consumed"),
    }


def verify_swap_records(state: Dict[str, Any], original_id: str) -> None:
    rental = _rental(state)
    original = _order(rental, original_id)
    if original["status"] != "swapped_out" or not original.get("superseded_by"):
        raise StateError(f"{original_id} 不是已换机的原单")
    new = _order(rental, original["superseded_by"])
    if new.get("replaces") != original_id:
        raise StateError("换机新单没有记录 replaces，两处原始业务记录不一致")
    if new["machine"] == original["machine"]:
        raise StateError("换机新单仍指向同一台机器")
    if new["seal_id"] == original["seal_id"] or new["install_id"] == original["install_id"]:
        raise StateError("换机新单复用了原封签/安装，不能算独立的一笔")
    if new.get("collection_id") and original.get("collection_id") and new["collection_id"] == original["collection_id"]:
        raise StateError("换机两单共用同一收款记录")
    for o in (original, new):
        seal = _seal(rental, o["seal_id"])
        verify_seal(rental, seal)
        if seal["install_id"] != o["install_id"] or seal["machine"] != o["machine"]:
            raise StateError(f"{o['rental_order_id']} 的封签与安装/机器不一致")


# ---------------------------------------------------------------------------
# text output
# ---------------------------------------------------------------------------
def format_audit(audit: Dict[str, Any]) -> str:
    order = audit["rental_order"]
    seal = audit["seal"]
    install = audit["install"]
    receipt = audit["first_boot_receipt"]
    signoff = audit["signoff"]
    collection = audit["collection"]
    lines = [
        f"# 租用单 {order['rental_order_id']} 全链路",
        "",
        f"- 营业模式: {order['mode']}（创建时正式模式={order.get('official_mode_at_creation')}）",
        f"- 状态: {order['status']} / {order['phase']}",
        f"- 客户: {order.get('customer')}；定金 {order['deposit']['amount']:.2f}（{order['deposit']['status']}）；"
        f"租金 {order['rent']['amount']:.2f}（{order['rent']['status']}）",
        "",
        "## 1. 安装（写入）",
    ]
    if install:
        lines.append(
            f"- 安装 {install['install_id']}：{install['machine']} 第{install['generation']}代 "
            f"phase={install['phase']} 安装序号={install['install_seq']}"
        )
        lines.append(f"- 本套摘要: {install['package_set_digest']}")
    else:
        lines.append("- 没有可查的安装记录")
    lines += [
        "",
        "## 2. 试启封签（可移交）",
        f"- {seal['seal_id']} state={seal['state']} 本机={seal['machine']} 序列号={seal['device_serial']}",
        f"- 绑定安装={seal['install_id']} 本套摘要={seal['package_set_digest']} 代次={seal['generation']}",
        f"- 签发班={seal['issued_shift']} 由 {seal['issued_by']}；设备签名={seal['signature'][:16]}…",
    ]
    lines += ["", "## 3. 第一次真实开机"]
    if receipt:
        lines.append(
            f"- 回执 {receipt['receipt_id']}：{receipt['kind']} {receipt['result']} "
            f"班{receipt['shift']} 槽{receipt['slot']} 代次{receipt['generation']}"
        )
        lines.append(
            f"- 经历者(签名锁定)= {receipt.get('experiencer')}；本安装首启={receipt.get('first_boot_of_install')}"
        )
    else:
        lines.append("- 尚未发生首次真实开机")
    lines += ["", "## 4. 接手者签收"]
    if signoff:
        lines.append(
            f"- 签收 {signoff['signoff_id']}：{signoff['signed_by']} 针对回执 "
            f"{signoff['receipt_id']}（独立={signoff['independent']}）"
        )
    else:
        lines.append("- 尚无接收人独立签收")
    lines += ["", "## 5. 实际收款"]
    if collection:
        lines.append(
            f"- 收款 {collection['collection_id']}：{collection['amount']:.2f} "
            f"{collection['currency']}（{collection['revenue_lot']}）"
        )
    else:
        lines.append("- 尚未实收")
    return "\n".join(lines)


def format_rental_overview(state: Dict[str, Any]) -> str:
    rental = _rental(state)
    product = rental["product"]
    rev = revenue_summary(state)
    lines = [
        "租用台",
        f"正式营业模式: {product['official_mode']}（{product.get('decided_by')}，班{product.get('decided_shift')}）",
        f"已认列收入: {rev['recognized_total']:.2f}  在库定金负债: {rev['held_total']:.2f}",
        "",
        "封签  机器  安装  状态    绑定本套摘要",
        "----  ----  ----  ------  ------------",
    ]
    for s in rental["seals"].values():
        lines.append(
            f"{s['seal_id']}  {s['machine']}  {s['install_id']}  {s['state']}  "
            f"{str(s['package_set_digest'])[:20]}…"
        )
    lines += ["", "租用单  模式       状态       客户        定金/租金        首启  签收  收款"]
    lines.append("------  ---------  ---------  ----------  --------------  ----  ----  ----")
    for o in rental["orders"].values():
        fb = (o.get("first_boot") or {}).get("result", "-")
        lines.append(
            f"{o['rental_order_id']:<6}  {o['mode']:<9}  {o['status']:<9}  "
            f"{str(o.get('customer') or '-'):<10}  "
            f"{o['deposit']['amount']:.2f}/{o['rent']['amount']:.2f}  "
            f"{fb:<4}  {o.get('signoff_id') or '-':<4}  {o.get('collection_id') or '-'}"
        )
    return "\n".join(lines)
