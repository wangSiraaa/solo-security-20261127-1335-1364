"""报废库：依实际收到的送验介质和有效的捐赠保管条件签凭据或暂存。

报废库独立于核库席，只相信两类本地事实：

1. 送验介质在自己库位上**实际可访问**且摘要与登记一致（少件即不签）；
2. 捐赠保管条件仍然有效且全部受托关系已结束、外派设备待核理由已闭环。

凭据带申请号和单调编号，进入只增的凭据登记册；任何已结束申请号上的旧
保留凭据重新出现，都会因登记册/epoch 核对被拒，不能再领材料。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .errors import StateError, VerificationError
from .reading import ReadingStore, reading_event
from .store import new_device_secret, utc_now

CERT_FULL = "full_destruction"          # 全销：所有真实复制均已清除
CERT_PARTIAL = "partial_destruction"    # 部分销：仅对已实际收到并清除的介质
CERT_HOLD = "custody_hold"              # 暂存：保管条件未满足或设备待核


def initialize_depot(rstore: ReadingStore, state: Dict[str, Any]) -> Dict[str, Any]:
    depot = state.setdefault(
        "depot",
        {
            "secret": new_device_secret(),
            "received": {},   # media_id -> 接收记录
            "certificates": [],
            "certificate_index": {},  # application_id -> [cert_id]
            "holds": [],
            "next_cert_seq": 1,
        },
    )
    reading_event(rstore, state, "depot_initialized", "报废库库位与凭据登记册建立。")
    rstore.save(state)
    return depot


def _depot(state: Dict[str, Any]) -> Dict[str, Any]:
    depot = state.get("depot")
    if not depot:
        raise StateError("报废库尚未初始化，请先运行 depot-init")
    return depot


def receive_media(
    rstore: ReadingStore,
    state: Dict[str, Any],
    *,
    media_ids: List[str],
    application_id: str,
) -> Dict[str, Any]:
    """报废库清点实际送到的登记介质；只对库位上真实可读的件出接收记录。"""
    depot = _depot(state)
    received_now = []
    not_delivered = []
    all_media_ids = sorted(state["media"])
    delivered = set(media_ids)
    for media_id in all_media_ids:
        media = state["media"][media_id]
        if media_id not in delivered:
            # 未随本单送达：登记为少件（仍在资料室/设备槽均算未送达报废库）。
            not_delivered.append(media_id)
            if media["status"] not in ("missing", "destroyed"):
                media["status"] = "missing"
                media["history"].append(
                    {"at": utc_now(), "status": "missing",
                     "application_id": application_id, "note": "本单未送达报废库"}
                )
            continue
        already = depot["received"].get(media_id)
        if already:
            received_now.append(media_id)
            continue
        if media.get("loaded_machine"):
            not_delivered.append(media_id)
            media["status"] = "missing"
            media["history"].append(
                {"at": utc_now(), "status": "missing", "application_id": application_id,
                 "note": "仍在设备槽内，未送达报废库"}
            )
            continue
        if not rstore.media_is_accessible(media_id, media["digest"]):
            not_delivered.append(media_id)
            media["status"] = "missing"
            media["history"].append(
                {"at": utc_now(), "status": "missing", "application_id": application_id}
            )
            continue
        record = {
            "media_id": media_id,
            "application_id": application_id,
            "digest": media["digest"],
            "received_at": utc_now(),
        }
        depot["received"][media_id] = record
        media["status"] = "returned"
        media["holder"] = "depot"
        media["history"].append(
            {"at": utc_now(), "status": "returned", "application_id": application_id, "to": "depot"}
        )
        received_now.append(media_id)

    result = {
        "application_id": application_id,
        "received": sorted(received_now),
        "missing": sorted(not_delivered),
    }
    reading_event(
        rstore,
        state,
        "depot_media_received",
        f"报废库清点申请 {application_id}：实收 {sorted(received_now)}，少件 {sorted(not_delivered) or '无'}。",
        **result,
    )
    rstore.save(state)
    return result


def _entrusted_libraries(state: Dict[str, Any]) -> List[str]:
    """实际就该捐赠持有过许可的阅览室（未受托者不承担退出义务）。"""
    entrusted = set()
    for lic in state.get("licenses", {}).values():
        entrusted.add(lic["library"])
    return sorted(entrusted)


def _custody_blockers(state: Dict[str, Any], audit_summary: Optional[Dict[str, Any]]) -> List[str]:
    blockers: List[str] = []
    active = [
        lib_id
        for lib_id in _entrusted_libraries(state)
        if state["libraries"][lib_id]["status"] == "active"
    ]
    if active:
        blockers.append(f"仍有受托阅览室未退出: {active}")
    # 只有实际承接过安装的设备才纳入归库义务。
    dispatched = [
        mid
        for mid, m in state["machines"].items()
        if m["location"] == "dispatched" and m.get("reading_slots")
    ]
    if dispatched:
        blockers.append(f"外派设备未全部归库: {dispatched}")
    if audit_summary is not None:
        blockers.extend(audit_summary.get("dispatched_open_reasons", []))
        if audit_summary.get("still_readable_copies"):
            blockers.append(
                f"仍存在可读副本: {audit_summary['still_readable_copies']}"
            )
    if not state["donation"].get("custody_active", True):
        blockers.append("捐赠保管条件已关闭，不能再据此签新凭据")
    return blockers


def request_certification(
    rstore: ReadingStore,
    state: Dict[str, Any],
    *,
    application_id: str,
    audit_summary: Optional[Dict[str, Any]] = None,
    note: str = "",
) -> Dict[str, Any]:
    """报废库按送验介质与保管条件决定：全销凭据、部分凭据或暂存。

    同一申请号先部分销、后补送的，可在条件齐备时**换发**全销凭据；
    一旦全销凭据入册，再凭旧保留凭据重领即被登记册拒绝。
    """
    depot = _depot(state)

    # 防重领：全销是终态。已全销的申请号不得再签任何凭据。
    prior = depot["certificate_index"].get(application_id, [])
    for cert_id in prior:
        cert = next(c for c in depot["certificates"] if c["cert_id"] == cert_id)
        if cert["kind"] == CERT_FULL:
            raise StateError(
                f"申请 {application_id} 已有全销凭据 {cert_id} 入登记册；"
                "旧保留凭据不得重新领取材料"
            )

    media_ids = sorted(state["media"])
    # 已接收 = 报废库登记册里实际收到过（含先前部分凭据已销毁）的件；
    # 已销毁的件库位上虽不再可读，仍是本库已实际受理并处置过的件。
    received = [
        mid for mid in media_ids
        if mid in depot["received"]
        and depot["received"][mid]["application_id"] == application_id
    ]
    not_received = [mid for mid in media_ids if mid not in received]

    blockers = _custody_blockers(state, audit_summary)
    supersedes: List[str] = []

    if not received:
        kind = CERT_HOLD
        hold_seq = len(depot["holds"]) + 1
        cert_id = f"DEST-HOLD-{hold_seq:04d}"  # 暂存编号独立，不占用凭据号
        decision = (
            f"申请 {application_id} 没有一件实际送验介质可在报废库库位读到，"
            "本库不能签证，材料暂存待补送"
        )
    elif blockers or not_received:
        kind = CERT_PARTIAL
        seq = int(depot["next_cert_seq"])
        cert_id = f"DEST-CERT-{seq:04d}"
        decision = (
            f"申请 {application_id} 仅对实际收到并清除的 {len(received)} 件签部分凭据；"
            f"未送验={not_received or '无'}；保管/归库阻断={blockers or '无'}"
        )
    else:
        kind = CERT_FULL
        seq = int(depot["next_cert_seq"])
        cert_id = f"DEST-CERT-{seq:04d}"
        supersedes = [c for c in prior]
        decision = (
            f"申请 {application_id} 全部 {len(received)} 件登记介质实际送验、"
            "所有受托凭据结束且设备全部归库，准予全销"
            + (f"；换发并作废旧部分凭据 {supersedes}" if supersedes else "")
        )

    cert = {
        "cert_id": cert_id,
        "schema": "museum-destruction-certificate/v1",
        "application_id": application_id,
        "donation_id": state["donation"]["id"],
        "kind": kind,
        "decision": decision,
        "media_ids": received,
        "missing_media_ids": not_received if kind != CERT_HOLD else media_ids,
        "blockers": blockers,
        "supersedes": supersedes if kind == CERT_FULL else [],
        "note": note,
        "issued_at": utc_now(),
    }
    # 报废库用自己的库密钥签名，凭据可独立复核。
    from .security import sign_payload

    cert["signature"] = sign_payload(depot["secret"], cert)

    if kind == CERT_HOLD:
        depot["holds"].append(
            {
                "application_id": application_id,
                "media_ids": media_ids,
                "reason": decision,
                "at": utc_now(),
            }
        )
        reading_event(
            rstore,
            state,
            "depot_hold",
            decision,
            application_id=application_id,
            cert_id=cert_id,
        )
        rstore.save(state)
        return cert

    # 实际销毁：对已接收且仍可读的介质逐件清零并复核。
    for media_id in received:
        if not rstore.media_is_accessible(media_id):
            continue  # 先前部分凭据已销毁，不重复处理。
        rstore.remove_media_bytes(media_id)
        if rstore.media_is_accessible(media_id):
            raise StateError(f"介质 {media_id} 销毁后仍可访问，中止签凭据")
        media = state["media"][media_id]
        media["status"] = "destroyed"
        media["holder"] = "depot"
        media["history"].append(
            {"at": utc_now(), "status": "destroyed", "cert_id": cert_id}
        )

    if kind == CERT_FULL and cert["supersedes"]:
        for old_id in cert["supersedes"]:
            old_cert = next(c for c in depot["certificates"] if c["cert_id"] == old_id)
            old_cert["superseded_by"] = cert_id

    depot["next_cert_seq"] = seq + 1
    depot["certificates"].append(cert)
    depot["certificate_index"].setdefault(application_id, []).append(cert_id)
    reading_event(
        rstore,
        state,
        "depot_certificate_issued",
        f"报废库签发 {cert_id}（{kind}）：{decision}",
        application_id=application_id,
        cert_id=cert_id,
        cert_kind=kind,
        media_count=len(received),
    )
    rstore.save(state)
    return cert


def verify_certificate(state: Dict[str, Any], cert: Dict[str, Any]) -> bool:
    from .security import verify_signature

    depot = _depot(state)
    if cert.get("schema") != "museum-destruction-certificate/v1":
        raise VerificationError("凭据 schema 不受支持")
    return verify_signature(depot["secret"], cert)


def reopen_application(
    rstore: ReadingStore,
    state: Dict[str, Any],
    *,
    application_id: str,
) -> Dict[str, Any]:
    """按原申请号追到每件介质已处理或留存的理由。"""
    depot = _depot(state)
    trace = []
    for media_id, media in sorted(state["media"].items()):
        cert_ids = [
            c["cert_id"]
            for c in depot.get("certificates", [])
            if media_id in c.get("media_ids", [])
        ]
        trace.append(
            {
                "media_id": media_id,
                "rel_path": media["rel_path"],
                "status": media["status"],
                "holder": media["holder"],
                "certificates": cert_ids,
                "last_history": media["history"][-1] if media["history"] else None,
                "accessible_now": rstore.media_is_accessible(media_id, media["digest"]),
            }
        )
    holds = [h for h in depot.get("holds", []) if h["application_id"] == application_id]
    certs = depot["certificate_index"].get(application_id, [])
    result = {
        "application_id": application_id,
        "certificates": certs,
        "holds": holds,
        "media_trace": trace,
        "at": utc_now(),
    }
    reading_event(
        rstore,
        state,
        "application_reopened",
        f"按原申请号 {application_id} 追查 {len(trace)} 件介质："
        f"已签凭据={certs or '无'}，暂存记录={len(holds)} 条。",
        application_id=application_id,
    )
    rstore.save(state)
    return result


def close_custody(
    rstore: ReadingStore,
    state: Dict[str, Any],
    *,
    application_id: str,
) -> Dict[str, Any]:
    """正常单闭环：独享一笔且所有受托凭据结束、设备全部归库后关闭保管义务。"""
    blockers = _custody_blockers(state, None)
    if blockers:
        raise StateError(f"保管义务尚不能关闭：{blockers}")
    state["donation"]["custody_active"] = False
    state["donation"]["closed_application"] = application_id
    reading_event(
        rstore,
        state,
        "custody_closed",
        f"申请 {application_id} 闭环：捐赠保管义务正式关闭，源底片后续处置均有凭据覆盖。",
        application_id=application_id,
    )
    rstore.save(state)
    return state["donation"]
