"""Cross-library transit-pass rights recognition.

Three fictional branches (甲 M1 / 乙 M2 / 丙 M3) run the *same* approved
component set, but they may be on different generations and may interpret the
phrase "use at a partner library" through different permission vocabularies
("词表").  This module:

* derives every leg's recognised uses from the controller's real running
  generation and the branch's current vocabulary (never from a claim alone);
* offers a pre-flight ``path_scope`` so 甲/乙 can inspect what a route can
  delegate *without creating an order*;
* signs a rights-recognition artefact that a neighbouring institution can
  verify independently from a shared registry of verification keys;
* freezes a narrowest-common joint ticket for offline transit counters,
  supports per-leg restricted declarations for online routes, and enforces a
  ticket version condition that breaks when a branch's vocabulary changes;
* holds a single audio copy at the last stop in escrow and only issues it when
  the final leg's evidence, the customer delegation and the copy state agree;
  otherwise it issues a refusal receipt;
* resolves one physical copy against competing services that share the same
  round-trip messages and rollback.

The module is a simulation, like the rest of the repository.  It uses HMAC
signatures with verification keys shared to counterparties; a real deployment
would use a public-key signature chain.
"""
from __future__ import annotations

import secrets
from typing import Any, Dict, List, Optional, Sequence, Set
from .security import canonical_json, sha256_bytes, sign_payload, verify_signature
from .store import utc_now

# ---------------------------------------------------------------------------
# Uses and vocabularies
# ---------------------------------------------------------------------------

READ_IN_PERSON = "read-in-person"
HAND_APPROVED_COPY = "hand-approved-copy"
PLAY_ON_SITE = "play-on-site"

ALL_USES: tuple[str, ...] = (READ_IN_PERSON, HAND_APPROVED_COPY, PLAY_ON_SITE)
USE_LABELS = {
    READ_IN_PERSON: "当面读档",
    HAND_APPROVED_COPY: "把获准副本交给指定客户",
    PLAY_ON_SITE: "现场播放",
}

# A vocabulary is a named permission word list.  The same phrase "use at a
# partner library" can mean only in-person reading in one old list and also
# handing an approved copy to a designated customer in another.
VOCABULARIES: Dict[str, Dict[str, Any]] = {
    "old-read-only": {
        "label": "旧词表：只许当面读档",
        "uses": [READ_IN_PERSON],
    },
    "old-read-hand": {
        "label": "旧词表：当面读档 + 交获准副本给指定客户",
        "uses": [READ_IN_PERSON, HAND_APPROVED_COPY],
    },
    "new-read-play": {
        "label": "新词表：当面读档 + 现场播放",
        "uses": [READ_IN_PERSON, PLAY_ON_SITE],
    },
    "old-play-only": {
        "label": "回退旧词表：仅准现场播放",
        "uses": [PLAY_ON_SITE],
    },
    "new-read-hand": {
        "label": "新词表：当面读档 + 交获准副本",
        "uses": [READ_IN_PERSON, HAND_APPROVED_COPY],
    },
}

# Initial per-branch vocabulary, matching the narrative: 甲's old list only
# allows in-person reading; 乙's old list also allows handing an approved copy;
# 丙's newer list allows in-person reading and on-site play.
INITIAL_VOCABULARY = {
    "M1": "old-read-only",
    "M2": "old-read-hand",
    "M3": "new-read-play",
}

BRANCHES = {
    "M1": {"order": "甲", "name": "甲馆", "role": "出借馆"},
    "M2": {"order": "乙", "name": "乙馆", "role": "中转馆"},
    "M3": {"order": "丙", "name": "丙馆", "role": "最后一站"},
}
BRANCH_TO_MACHINE = {v["order"]: k for k, v in BRANCHES.items()}
MACHINE_TO_BRANCH = {k: v["order"] for k, v in BRANCHES.items()}


def machine_of(branch: str) -> str:
    try:
        return BRANCH_TO_MACHINE[branch]
    except KeyError as exc:
        raise ValueError(f"未知分馆: {branch}") from exc


def _now() -> str:
    return utc_now()


def _new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(3).upper()}"


# ---------------------------------------------------------------------------
# Transit sub-state
# ---------------------------------------------------------------------------


def ensure_transit(state: Dict[str, Any]) -> Dict[str, Any]:
    """Create the transit sub-state on first use, keeping it JSON-safe."""
    transit = state.setdefault("transit", {})
    transit.setdefault("schema", "museum-transit-state/v1")
    transit.setdefault("registry", {})
    transit.setdefault("vocabularies", {})
    transit.setdefault("machine_keys", {})
    transit.setdefault("tickets", {})
    transit.setdefault("recognitions", {})
    transit.setdefault("leg_declarations", {})
    transit.setdefault("deliveries", {})
    transit.setdefault("escrow", {})
    transit.setdefault("delegations", {})
    transit.setdefault("contested_copies", {})
    transit.setdefault("audit", [])
    transit.setdefault("next_seq", 1)
    for mid in BRANCHES:
        if mid not in transit["vocabularies"]:
            transit["vocabularies"][mid] = {"name": INITIAL_VOCABULARY[mid], "epoch": 0}
        transit["machine_keys"].setdefault(mid, secrets.token_hex(32))
    return transit


def _audit(state: Dict[str, Any], kind: str, message: str, **details: Any) -> Dict[str, Any]:
    transit = ensure_transit(state)
    seq = int(transit.get("next_seq", 1))
    transit["next_seq"] = seq + 1
    record = {"seq": seq, "at": _now(), "kind": kind, "message": message, "details": details}
    transit["audit"].append(record)
    return record


# ---------------------------------------------------------------------------
# Vocabulary management
# ---------------------------------------------------------------------------


def set_machine_vocabulary(state: Dict[str, Any], machine_id: str, name: str) -> Dict[str, Any]:
    """Install a new vocabulary on a branch, bumping its epoch.

    Bumping the epoch changes the path scope digest, which is exactly what
    invalidates an earlier joint ticket's version condition.
    """
    if name not in VOCABULARIES:
        raise ValueError(f"未知词表 {name}")
    transit = ensure_transit(state)
    rec = transit["vocabularies"][machine_id]
    rec["name"] = name
    rec["epoch"] = int(rec.get("epoch", 0)) + 1
    _audit(
        state,
        "vocabulary_changed",
        f"{BRANCHES[machine_id]['name']} 词表改为 {name}（epoch {rec['epoch']}）。",
        machine=machine_id,
        vocabulary=name,
        epoch=rec["epoch"],
        uses=VOCABULARIES[name]["uses"],
    )
    return rec


def machine_vocabulary(state: Dict[str, Any], machine_id: str) -> Dict[str, Any]:
    transit = ensure_transit(state)
    return transit["vocabularies"][machine_id]


# ---------------------------------------------------------------------------
# Leg derivation from real controller state
# ---------------------------------------------------------------------------


def machine_vision(state: Dict[str, Any], machine_id: str) -> Dict[str, Any]:
    """Describe what a terminal actually runs and can recognise.

    The generation is taken from the real ``last_boot`` (not from any claim).
    A terminal that is not running (disabled/retired or last boot failed or was
    blocked) recognises nothing, so it cannot cover a route leg on its own.
    """
    machine = state["machines"][machine_id]
    last = machine.get("last_boot") or {}
    generation = int(last.get("generation", machine["slots"][machine["active_slot"]]["generation"]))
    boot_result = last.get("result")
    running = machine.get("state") not in ("disabled_repair_required", "retired_stopped") and boot_result not in (
        "fail",
        "blocked",
    )
    voc = machine_vocabulary(state, machine_id)
    uses = VOCABULARIES[voc["name"]]["uses"]
    effective = set(uses) if running else set()
    return {
        "machine": machine_id,
        "branch": MACHINE_TO_BRANCH[machine_id],
        "zone": BRANCHES[machine_id]["role"],
        "generation": generation,
        "state": machine.get("state"),
        "running": running,
        "vocabulary": voc["name"],
        "vocabulary_epoch": int(voc.get("epoch", 0)),
        "vocabulary_label": VOCABULARIES[voc["name"]]["label"],
        "vocabulary_uses": sorted(uses),
        "effective_uses": sorted(effective),
    }


def leg_scope(state: Dict[str, Any], branch: str) -> Dict[str, Any]:
    mid = machine_of(branch)
    vision = machine_vision(state, mid)
    if vision["running"]:
        obs = f"运行第 {vision['generation']} 代，词表 {vision['vocabulary']}（epoch {vision['vocabulary_epoch']}）"
    else:
        obs = "未实际运行，无法核明可承认用途"
    return {
        "branch": branch,
        "machine": mid,
        "name": BRANCHES[mid]["name"],
        "role": BRANCHES[mid]["role"],
        "observation": obs,
        "generation": vision["generation"],
        "running": vision["running"],
        "vocabulary": vision["vocabulary"],
        "vocabulary_epoch": vision["vocabulary_epoch"],
        "recognizable_uses": vision["effective_uses"],
        "recognizable_labels": [USE_LABELS[u] for u in vision["effective_uses"]],
    }


def path_scope(state: Dict[str, Any], order: Sequence[str] = ("甲", "乙", "丙")) -> Dict[str, Any]:
    """Pre-flight: per-leg scope and the route's delegable intersection."""
    legs = [leg_scope(state, b) for b in order]
    union: Set[str] = set()
    for leg in legs:
        union |= set(leg["recognizable_uses"])
    common = set(ALL_USES)
    for leg in legs:
        common &= set(leg["recognizable_uses"])
    return {
        "schema": "museum-path-scope/v1",
        "order": list(order),
        "legs": legs,
        "per_leg_union": sorted(union),
        "delegable_scope": sorted(common),
        "delegable_labels": [USE_LABELS[u] for u in sorted(common, key=ALL_USES.index)],
        "scope_digest": scope_digest(state, order),
        "note": "不建单、不留订单；仅报告各段可承认用途和路径可委托的交集。",
    }


def scope_digest(state: Dict[str, Any], order: Sequence[str] = ("甲", "乙", "丙")) -> str:
    """Digest of the route's leg vocabularies, epochs and real generation."""
    rows = []
    for branch in order:
        mid = machine_of(branch)
        v = machine_vocabulary(state, mid)
        vision = machine_vision(state, mid)
        rows.append(
            {
                "machine": mid,
                "vocabulary": v["name"],
                "epoch": int(v.get("epoch", 0)),
                "generation": vision["generation"],
                "running": vision["running"],
                "uses": vision["effective_uses"],
            }
        )
    return sha256_bytes(canonical_json(rows))


# ---------------------------------------------------------------------------
# Registry + recognition artefacts
# ---------------------------------------------------------------------------


def _registry_digest(entry: Dict[str, Any]) -> str:
    return sha256_bytes(canonical_json({k: v for k, v in entry.items() if k != "fingerprint"}))


def publish_registry(state: Dict[str, Any]) -> Dict[str, Any]:
    """Publish every branch's current vocabulary/uses and verification key."""
    transit = ensure_transit(state)
    for mid in BRANCHES:
        vision = machine_vision(state, mid)
        voc = machine_vocabulary(state, mid)
        entry = {
            "machine": mid,
            "branch": MACHINE_TO_BRANCH[mid],
            "label": BRANCHES[mid]["name"],
            "vocabulary": voc["name"],
            "vocabulary_label": VOCABULARIES[voc["name"]]["label"],
            "epoch": int(voc.get("epoch", 0)),
            "uses": vision["vocabulary_uses"],
            "generation": vision["generation"],
            "running": vision["running"],
            "verification_key": transit["machine_keys"][mid],
            "published_at": _now(),
        }
        entry["fingerprint"] = _registry_digest(entry)
        transit["registry"][mid] = entry
    _audit(state, "registry_published", "已发布各馆词表与验证密钥登记簿。")
    return transit["registry"]


def _sign(state: Dict[str, Any], machine_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    transit = ensure_transit(state)
    signed = dict(payload)
    signed["signer"] = machine_id
    signed["signature"] = sign_payload(transit["machine_keys"][machine_id], signed)
    return signed


def make_recognition(
    state: Dict[str, Any],
    *,
    request_id: str,
    route: Sequence[str],
    purpose: str,
    refuse_reason: str = "",
    signer: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a signed rights-recognition artefact for one real request.

    Every leg's recognition entry is derived from the real running generation
    and current vocabulary; the asserted delegable scope is recomputable by a
    verifier from the shared registry alone.  The whole artefact is signed by
    the last stop (or a chosen signer).
    """
    transit = ensure_transit(state)
    scope = path_scope(state, route)
    recognitions = []
    for idx, leg in enumerate(scope["legs"]):
        entries = [
            {
                "leg_index": idx,
                "branch": leg["branch"],
                "machine": leg["machine"],
                "generation": leg["generation"],
                "running": leg["running"],
                "vocabulary": leg["vocabulary"],
                "vocabulary_epoch": leg["vocabulary_epoch"],
                "recognized_uses": leg["recognizable_uses"],
                "recognized_labels": leg["recognizable_labels"],
                "recognized_purpose": purpose in leg["recognizable_uses"],
            }
        ]
        recognitions.append(_sign(state, leg["machine"], {"kind": "leg-recognition", "entries": entries}))
    artefact = {
        "schema": "museum-rights-recognition/v1",
        "request_id": request_id,
        "route": list(route),
        "purpose": purpose,
        "purpose_label": USE_LABELS.get(purpose, purpose),
        "path_scope": scope,
        "recognitions": recognitions,
        "delegable_scope": scope["delegable_scope"],
        "scope_digest": scope["scope_digest"],
        "purpose_supported": purpose in scope["delegable_scope"],
        "refusal_reason": refuse_reason,
        "created_at": _now(),
        "signer": signer or machine_of(route[-1]),
        "kind": "recognition",
    }
    artefact["signature"] = sign_payload(transit["machine_keys"][artefact["signer"]], artefact)
    transit["recognitions"][request_id] = artefact
    _audit(
        state,
        "recognition_signed",
        f"请求 {request_id} 的权限承认件已按真实开机状态签出。",
        request_id=request_id,
        purpose=purpose,
        delegable_scope=scope["delegable_scope"],
        purpose_supported=artefact["purpose_supported"],
    )
    return artefact


def verify_recognition(
    state: Optional[Dict[str, Any]],
    artefact: Dict[str, Any],
    registry: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Verify a recognition offline using only a registry and signatures.

    Pass ``registry`` (an exported copy from :func:`publish_registry`) to verify
    truly independently of the issuing controller's live state; otherwise the
    in-state registry is used.
    """
    if registry is None:
        registry = ensure_transit(state)["registry"] if state is not None else {}
    problems: List[str] = []
    signer = artefact.get("signer")
    if signer not in registry:
        problems.append(f"签名方 {signer} 不在登记簿")
    elif not verify_signature(registry[signer]["verification_key"], artefact):
        problems.append("承认件整体签名无效")
    for rec in artefact.get("recognitions", []):
        mid = rec.get("signer")
        if mid not in registry:
            problems.append(f"分段签名方 {mid} 不在登记簿")
            continue
        if not verify_signature(registry[mid]["verification_key"], rec):
            problems.append(f"{mid} 的分段承认签名无效")
        reg = registry.get(mid)
        for entry in rec.get("entries", []):
            if reg and set(entry.get("recognized_uses", [])) - set(reg["uses"]):
                problems.append(f"{mid} 承认了登记簿之外的用途")
    # Re-derive the asserted scope from the registry instead of trusting it.
    recomputed = set(ALL_USES)
    for branch in artefact.get("route", []):
        reg = registry.get(machine_of(branch))
        if not reg:
            recomputed = set()
            break
        recomputed &= set(reg["uses"])
    asserted = set(artefact.get("delegable_scope", []))
    if recomputed != asserted:
        problems.append("承认件声明的可委托范围与登记簿重算不一致")
    purpose = artefact.get("purpose")
    if artefact.get("purpose_supported") and purpose not in recomputed:
        problems.append("承认件声称支持的目的不在重算范围内")
    return {
        "ok": not problems,
        "problems": problems,
        "recomputed_delegable_scope": sorted(recomputed),
        "purpose": purpose,
        "purpose_supported": purpose in recomputed,
    }


# ---------------------------------------------------------------------------
# Joint tickets (narrowest common pass)
# ---------------------------------------------------------------------------


def joint_ticket_purpose(route: Sequence[str]) -> str:
    """The narrowest common use, usable on an offline counter.

    The offline transit counter can only read an archive on the spot, so the
    frozen purpose defaults to in-person reading when every leg recognises it.
    """
    return READ_IN_PERSON


def create_joint_ticket(
    state: Dict[str, Any],
    *,
    ticket_id: str,
    route: Sequence[str],
    signers: Sequence[str],
    purpose: Optional[str] = None,
    version: Optional[str] = None,
    parent_version: Optional[str] = None,
    supersedes: Optional[str] = None,
) -> Dict[str, Any]:
    transit = ensure_transit(state)
    purpose = purpose or joint_ticket_purpose(route)
    version = version or _new_id("V")
    scope = path_scope(state, route)
    if purpose not in scope["delegable_scope"]:
        raise ValueError(
            f"用途 {purpose} 不在路径可委托范围 {scope['delegable_scope']}；不能冻结为共同票"
        )
    required = [machine_of(b) for b in route]
    missing = [m for m in required if m not in signers]
    if missing:
        raise ValueError(f"共同票需要全部三方签核；缺少 {missing}")
    body = {
        "schema": "museum-joint-ticket/v1",
        "ticket_id": ticket_id,
        "route": list(route),
        "purpose": purpose,
        "purpose_label": USE_LABELS[purpose],
        "frozen": True,
        "version": version,
        "leg_machines": required,
        "signers": list(signers),
        "signed_versions": {m: f"{ticket_id}@{version}" for m in required},
        "scope_digest_at_signing": scope["scope_digest"],
        "delegable_scope_at_signing": scope["delegable_scope"],
        "created_at": _now(),
    }
    if supersedes:
        body["supersedes"] = supersedes
        body["parent_version"] = parent_version
    signatures = {m: sign_payload(transit["machine_keys"][m], body) for m in required}
    ticket = dict(body)
    ticket["signatures"] = signatures
    transit["tickets"][ticket_id] = ticket
    _audit(
        state,
        "joint_ticket_signed",
        f"三方共同签核共同票 {ticket_id}，冻结用途 {purpose}，版本 {version}。",
        ticket_id=ticket_id,
        purpose=purpose,
        version=version,
        signers=list(signers),
    )
    return ticket


def add_joint_purpose(
    state: Dict[str, Any],
    *,
    ticket_id: str,
    purpose: str,
    signers: Sequence[str],
    new_version: Optional[str] = None,
) -> Dict[str, Any]:
    """Add a same-day purpose; this *requires* a fresh three-party signature."""
    transit = ensure_transit(state)
    ticket = transit["tickets"].get(ticket_id)
    if not ticket:
        raise ValueError(f"未知共同票 {ticket_id}")
    route = ticket["route"]
    scope = path_scope(state, route)
    if purpose not in scope["delegable_scope"]:
        raise ValueError(f"用途 {purpose} 不在路径可委托范围 {scope['delegable_scope']}")
    required = [machine_of(b) for b in route]
    missing = [m for m in required if m not in signers]
    if missing:
        raise ValueError(f"当日补进新用途须重新取得三方共同签票；缺少 {missing}")
    return create_joint_ticket(
        state,
        ticket_id=ticket_id,
        route=route,
        signers=signers,
        purpose=purpose,
        version=new_version or _new_id("V"),
        parent_version=ticket["version"],
        supersedes=ticket_id,
    )


def verify_joint_ticket(
    state: Dict[str, Any],
    ticket: Dict[str, Any],
    *,
    require_current_scope: bool = True,
) -> Dict[str, Any]:
    """Verify a joint ticket: signatures, version, and scope version condition.

    The version condition has two parts.  First the presented ticket must still
    be the branch's current version (an older, superseded version fails).
    Second, if ``require_current_scope`` is set, the route's current scope
    digest must equal the digest frozen when the ticket was signed.  A branch
    that changed vocabulary or rolled generation since signing breaks this,
    so the ticket can no longer carry the original delivery right.
    """
    transit = ensure_transit(state)
    problems: List[str] = []
    ticket_id = ticket.get("ticket_id")
    current = transit["tickets"].get(ticket_id)
    if not current:
        problems.append(f"共同票 {ticket_id} 不在本馆记录中")
    elif current.get("version") != ticket.get("version"):
        problems.append(
            f"票据版本 {ticket.get('version')} 已被 {current.get('version')} 取代，版本条件不成立"
        )
    body = {k: v for k, v in ticket.items() if k != "signatures"}
    sigs = ticket.get("signatures", {})
    required = ticket.get("leg_machines", [])
    for mid in required:
        if not sigs.get(mid):
            problems.append(f"{mid} 缺少签名")
        elif not verify_signature(transit["machine_keys"][mid], {**body, "signature": sigs[mid]}):
            problems.append(f"{mid} 的签名无效")
        if ticket.get("signed_versions", {}).get(mid) != f"{ticket_id}@{ticket.get('version')}":
            problems.append(f"{mid} 签名版本与票面版本不符")
    if require_current_scope:
        now_digest = scope_digest(state, ticket.get("route", []))
        if now_digest != ticket.get("scope_digest_at_signing"):
            problems.append("路径词表/代次已变，票面冻结的适用范围不再成立（版本条件失效）")
    return {"ok": not problems, "problems": problems, "version": ticket.get("version")}


# ---------------------------------------------------------------------------
# Per-leg restricted declarations (online alternative)
# ---------------------------------------------------------------------------


def declare_leg(
    state: Dict[str, Any],
    *,
    request_id: str,
    branch: str,
    purpose: str,
    leg_index: int,
    desk_online: bool = True,
) -> Dict[str, Any]:
    """A leg checks its own current vocabulary and emits a restricted claim.

    An offline transit counter cannot emit a fresh claim for that segment; it
    can only re-present an earlier signed one (handled by recompose).
    """
    transit = ensure_transit(state)
    mid = machine_of(branch)
    if not desk_online:
        raise ValueError(f"{branch} 中转现场席离线，不能临时出该段声明")
    vision = machine_vision(state, mid)
    supported = purpose in vision["effective_uses"]
    declaration = {
        "schema": "museum-leg-declaration/v1",
        "request_id": request_id,
        "leg_index": leg_index,
        "branch": branch,
        "machine": mid,
        "purpose": purpose,
        "generation": vision["generation"],
        "vocabulary": vision["vocabulary"],
        "vocabulary_epoch": vision["vocabulary_epoch"],
        "supported": supported,
        "restricted_uses": vision["effective_uses"],
        "issued_at": _now(),
    }
    declaration = _sign(state, mid, declaration)
    key = f"{request_id}:{leg_index}:{branch}"
    transit["leg_declarations"][key] = declaration
    _audit(
        state,
        "leg_declared",
        f"{branch} 按现行词表为请求 {request_id} 出具受限声明（支持={supported}）。",
        request_id=request_id,
        branch=branch,
        purpose=purpose,
        supported=supported,
    )
    return declaration


def recompose_leg_chain(
    state: Dict[str, Any],
    *,
    request_id: str,
    route: Sequence[str],
    purpose: str,
    require_current: bool = True,
) -> Dict[str, Any]:
    """Recompose the route from per-leg declarations.

    With ``require_current`` a stored declaration whose generation or
    vocabulary no longer matches the leg's real running state cannot be reused
    — the chain must be re-issued under the current vocabulary.
    """
    transit = ensure_transit(state)
    problems: List[str] = []
    declarations = []
    for idx, branch in enumerate(route):
        key = f"{request_id}:{idx}:{branch}"
        decl = transit["leg_declarations"].get(key)
        if not decl:
            problems.append(f"{branch} 缺少该段声明")
            continue
        mid = machine_of(branch)
        if not verify_signature(transit["machine_keys"][mid], decl):
            problems.append(f"{branch} 的声明签名无效")
        if require_current:
            vision = machine_vision(state, mid)
            if (
                decl.get("generation") != vision["generation"]
                or decl.get("vocabulary") != vision["vocabulary"]
                or decl.get("vocabulary_epoch") != vision["vocabulary_epoch"]
            ):
                problems.append(f"{branch} 的声明基于旧词表/旧代次，不能沿用")
        if not decl.get("supported"):
            problems.append(f"{branch} 当前词表不支持用途 {purpose}")
        declarations.append(decl)
    return {
        "ok": not problems,
        "problems": problems,
        "request_id": request_id,
        "route": list(route),
        "purpose": purpose,
        "declarations": declarations,
    }


# ---------------------------------------------------------------------------
# Delegations (customer mandates held at the last stop)
# ---------------------------------------------------------------------------


def set_delegation(
    state: Dict[str, Any],
    *,
    branch: str,
    customer: str,
    active: bool,
    scope: Sequence[str] = (HAND_APPROVED_COPY,),
) -> Dict[str, Any]:
    transit = ensure_transit(state)
    mid = machine_of(branch)
    record = {
        "branch": branch,
        "machine": mid,
        "customer": customer,
        "active": bool(active),
        "scope": list(scope),
        "updated_at": _now(),
    }
    transit["delegations"][f"{branch}:{customer}"] = record
    _audit(
        state,
        "delegation_updated",
        f"{branch} 对客户 {customer} 的委托已设 active={active}。",
        branch=branch,
        customer=customer,
        active=bool(active),
    )
    return record


def get_delegations(state: Dict[str, Any], customer: str) -> Dict[str, Dict[str, Any]]:
    transit = ensure_transit(state)
    out = {}
    for branch in BRANCH_TO_MACHINE:
        r = transit["delegations"].get(f"{branch}:{customer}")
        if r:
            out[branch] = r
    return out


# ---------------------------------------------------------------------------
# Escrow + final delivery
# ---------------------------------------------------------------------------


def stock_escrow_copy(
    state: Dict[str, Any], *, delivery_id: str, request_id: str, copy_serial: str
) -> Dict[str, Any]:
    transit = ensure_transit(state)
    escrow = transit["escrow"]
    escrow[delivery_id] = {
        "delivery_id": delivery_id,
        "request_id": request_id,
        "copy_serial": copy_serial,
        "deposited_at": _now(),
        "released_to": None,
        "released_purpose": None,
    }
    _audit(state, "escrow_stocked", f"丙地托管唯一副本 {copy_serial}（交付槽 {delivery_id}）。", delivery_id=delivery_id)
    return escrow[delivery_id]


def _new_delivery(
    state: Dict[str, Any],
    *,
    delivery_id: str,
    request_id: str,
    purpose: str,
    status: str,
    evidence: Dict[str, Any],
    problems: Sequence[str],
) -> Dict[str, Any]:
    transit = ensure_transit(state)
    record = {
        "schema": "museum-delivery/v1",
        "delivery_id": delivery_id,
        "request_id": request_id,
        "purpose": purpose,
        "purpose_label": USE_LABELS.get(purpose, purpose),
        "status": status,
        "evidence": evidence,
        "problems": list(problems),
        "created_at": _now(),
    }
    record["signature"] = sign_payload(transit["machine_keys"]["M3"], record)
    transit["deliveries"][delivery_id] = record
    return record


def final_chain_check(
    state: Dict[str, Any],
    *,
    delivery_id: str,
    request_id: str,
    route: Sequence[str],
    purpose: str,
    evidence: Dict[str, Any],
    customer: Optional[str] = None,
) -> Dict[str, Any]:
    """丙 checks the real chain, then issues the audio file or a refusal receipt.

    Requires: the purpose is in the current delegable scope, every leg still
    recognises it, any cited joint ticket still satisfies its version
    condition (or the per-leg declarations are still current), an unreleased
    escrow copy exists, and for copy-handover uses an active customer
    delegation held at the last stop.
    """
    transit = ensure_transit(state)
    problems: List[str] = []
    scope = path_scope(state, route)
    if purpose not in scope["delegable_scope"]:
        problems.append(f"用途 {purpose} 不在当前路径可委托范围 {scope['delegable_scope']}")
    for leg in scope["legs"]:
        if purpose not in leg["recognizable_uses"]:
            problems.append(f"{leg['branch']} 当前不能承认用途 {purpose}")

    via = evidence.get("via")
    if via == "joint-ticket":
        ticket_id = evidence.get("ticket_id")
        ticket = transit["tickets"].get(ticket_id)
        if not ticket:
            problems.append(f"依据的共同票 {ticket_id} 不存在")
        else:
            tcheck = verify_joint_ticket(state, ticket)
            if not tcheck["ok"]:
                problems.extend(tcheck["problems"])
            if ticket.get("version") != evidence.get("ticket_version"):
                problems.append("交付依据的票据版本与当前版本不一致")
            if ticket.get("purpose") != purpose:
                problems.append(f"交付用途 {purpose} 与共同票冻结用途 {ticket.get('purpose')} 不一致")
    elif via == "leg-declarations":
        chain = recompose_leg_chain(state, request_id=request_id, route=route, purpose=purpose)
        if not chain["ok"]:
            problems.extend(chain["problems"])
    else:
        problems.append(f"未知交付依据 {via}")

    # The single audio copy is the physical object that can be *handed over*.
    # In-person reading and on-site play render the work without transferring
    # the copy, so they do not consume it.  Only a copy handover releases it,
    # and a released copy cannot be handed over again.
    if purpose == HAND_APPROVED_COPY:
        escrow = transit["escrow"].get(delivery_id)
        if escrow is None:
            problems.append("丙地没有该交付的托管有声副本")
        elif escrow.get("released_to") is not None:
            problems.append(f"该唯一副本已交付给 {escrow.get('released_to')}，不能重复交付")
        if not customer:
            problems.append("交获准副本缺失指定客户")
        else:
            delegations = get_delegations(state, customer)
            if not delegations:
                problems.append("缺少持件人（客户）委托记录")
            for branch in route:
                d = delegations.get(branch)
                if not d:
                    problems.append(f"缺少 {branch} 的客户委托")
                elif not d.get("active", False):
                    problems.append(f"{branch} 的客户委托不在有效状态")
                elif purpose not in d.get("scope", []):
                    problems.append(f"{branch} 的委托未涵盖用途 {purpose}")
    elif purpose == PLAY_ON_SITE:
        escrow = transit["escrow"].get(delivery_id)
        if escrow is None:
            problems.append("丙地没有可现场播放的托管副本")

    if problems:
        record = _new_delivery(
            state,
            delivery_id=delivery_id,
            request_id=request_id,
            purpose=purpose,
            status="refused",
            evidence=evidence,
            problems=problems,
        )
        _audit(
            state,
            "delivery_refused",
            f"丙重核未通过，为请求 {request_id} 出拒领回单。",
            delivery_id=delivery_id,
            request_id=request_id,
            problems=problems,
        )
        return {"status": "refused", "record": record}

    released = {
        "released_to": customer or "designated-customer",
        "purpose": purpose,
        "released_at": _now(),
    }
    escrow = transit["escrow"].get(delivery_id)
    if purpose == HAND_APPROVED_COPY and escrow is not None:
        # Handing the approved copy over consumes the single physical object.
        escrow.update(released)
    record = _new_delivery(
        state,
        delivery_id=delivery_id,
        request_id=request_id,
        purpose=purpose,
        status="delivered",
        evidence=evidence,
        problems=[],
    )
    _audit(
        state,
        "delivery_released",
        f"丙核完真实链，交付有声副本给 {released['released_to']}（用途 {purpose}）。",
        delivery_id=delivery_id,
        purpose=purpose,
    )
    return {"status": "delivered", "record": record, "released": released}


# ---------------------------------------------------------------------------
# Full-route helper
# ---------------------------------------------------------------------------


def run_route(
    state: Dict[str, Any],
    *,
    request_id: str,
    purpose: str,
    route: Sequence[str] = ("甲", "乙", "丙"),
    mode: str = "joint-ticket",
    ticket_id: Optional[str] = None,
    signers: Optional[Sequence[str]] = None,
    delivery_id: Optional[str] = None,
    evidence: Optional[Dict[str, Any]] = None,
    customer: Optional[str] = None,
    copy_serial: Optional[str] = None,
    ticket_version: Optional[str] = None,
) -> Dict[str, Any]:
    """From 甲 boot to 丙 issuing a file (or refusal), with an escrow copy."""
    route = tuple(route)
    delivery_id = delivery_id or f"DL-{request_id}"
    evidence = dict(evidence or {})
    if copy_serial:
        stock_escrow_copy(state, delivery_id=delivery_id, request_id=request_id, copy_serial=copy_serial)
    if mode == "joint-ticket":
        signers = signers or [machine_of(b) for b in route]
        ticket = create_joint_ticket(
            state,
            ticket_id=ticket_id or f"JT-{request_id}",
            route=route,
            signers=signers,
            purpose=purpose,
            version=ticket_version,
        )
        evidence.setdefault("via", "joint-ticket")
        evidence.setdefault("ticket_id", ticket["ticket_id"])
        evidence.setdefault("ticket_version", ticket["version"])
    elif mode == "leg-declarations":
        for idx, branch in enumerate(route):
            declare_leg(state, request_id=request_id, branch=branch, purpose=purpose, leg_index=idx)
        evidence.setdefault("via", "leg-declarations")
    else:
        raise ValueError(f"未知模式 {mode}")
    return final_chain_check(
        state,
        delivery_id=delivery_id,
        request_id=request_id,
        route=route,
        purpose=purpose,
        evidence=evidence,
        customer=customer,
    )


# ---------------------------------------------------------------------------
# Contested single copy
# ---------------------------------------------------------------------------

CLAIM_PENDING = "pending"
CLAIM_EVIDENCE = "evidence-received"
CLAIM_SIGNED = "committed-signed"
CLAIM_EXPIRED = "permission-expired"

CLAIM_COPY = "copy-handover"
CLAIM_PLAY = "on-site-play"


def contest_copy(
    state: Dict[str, Any],
    *,
    copy_label: str,
    claims: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """Resolve one physical audio copy against competing services.

    Each claim is a dict:
      * ``service``           - label of the competing service
      * ``purpose``           - ``copy-handover`` or ``on-site-play``
      * ``arrived``           - ``pending`` | ``evidence-received`` |
                                 ``committed-signed`` | ``permission-expired``
      * ``signed_at``         - ordering for signed facts (higher = later)
      * ``has_on_site_order`` - unambiguous on-site play order exists

    Precedence:
      1. Evidence that arrived in time, or a fact already signed off, beats a
         mere pending claim.
      2. A pending claim is not deliverable — it is frozen and waits for the
         check ("尚不可兑现").
      3. A claim whose permission expired through rollback is not deliverable
         ("许可已失效").
      4. Among eligible claims, signed facts win; otherwise earliest signed time.
      5. Only one copy is released.  A walk-up in-person play order is
         explicitly settled when the copy goes elsewhere (never silently
         dropped) and honoured when the copy is still available.
    """
    transit = ensure_transit(state)
    log: List[Dict[str, Any]] = []

    def note(msg: str, **kw: Any) -> None:
        log.append({"at": _now(), "message": msg, **kw})

    note("收到两份服务对同一副本的往返消息。", claims=[c.get("service") for c in claims])

    eligible: List[Dict[str, Any]] = []
    frozen: List[Dict[str, Any]] = []
    for c in claims:
        arrived = c.get("arrived", CLAIM_PENDING)
        if arrived == CLAIM_EXPIRED:
            frozen.append({"service": c.get("service"), "reason": "许可已失效"})
        elif arrived in (CLAIM_EVIDENCE, CLAIM_SIGNED):
            eligible.append(c)
        elif c.get("has_on_site_order"):
            # An unambiguous on-site play order is itself valid evidence.
            eligible.append({**c, "arrived": CLAIM_EVIDENCE})
        else:
            frozen.append({"service": c.get("service"), "reason": "尚不可兑现（确认回单仍在途中）"})

    winner = None
    if eligible:
        def rank(c: Dict[str, Any]) -> tuple:
            is_signed = 1 if c.get("arrived") == CLAIM_SIGNED else 0
            return (is_signed, int(c.get("signed_at", 0)))

        winner = sorted(eligible, key=rank, reverse=True)[0]

    onsite_settled = None
    if winner is None:
        result = {
            "schema": "museum-copy-contest/v1",
            "copy_label": copy_label,
            "status": "frozen-pending",
            "released_to": None,
            "frozen": frozen,
            "onsite_settled": None,
            "log": log,
        }
        _audit(state, "contest_frozen", f"唯一副本 {copy_label} 暂冻结待核。", frozen=frozen)
        transit.setdefault("contested_copies", {})[copy_label] = result
        return result

    released_to = winner.get("service")
    note(f"确认证据足以留住原承诺：交付给 {released_to}。", winner=released_to, purpose=winner.get("purpose"))

    for c in claims:
        if c.get("purpose") != CLAIM_PLAY and not c.get("has_on_site_order"):
            continue
        if c.get("service") == released_to:
            onsite_settled = {"service": c.get("service"), "outcome": "delivered"}
        else:
            onsite_settled = {
                "service": c.get("service"),
                "outcome": "settled-play-without-copy",
                "note": "无争议现场播放单：唯一副本已交他方，按现场播放结算，不重复交出同一件。",
            }
            note("明确无争议现场播放单：副本已不可再交，按现场播放结算。", service=c.get("service"))

    result = {
        "schema": "museum-copy-contest/v1",
        "copy_label": copy_label,
        "status": "released",
        "released_to": released_to,
        "released_purpose": winner.get("purpose"),
        "frozen": frozen,
        "onsite_settled": onsite_settled,
        "log": log,
    }
    _audit(
        state,
        "contest_released",
        f"唯一副本 {copy_label} 交付给 {released_to}；其余请求进入待核或现场播放结算。",
        released_to=released_to,
        frozen=frozen,
    )
    transit.setdefault("contested_copies", {})[copy_label] = result
    return result


def classify_claim(
    state: Dict[str, Any],
    *,
    service: str,
    arrived: str,
    generation: int,
    purpose: str,
    machine_branch: str = "乙",
) -> Dict[str, Any]:
    """Label a claim using the same monotonic anti-rollback floor.

    A claim relying on a generation below the branch's current minimum boot
    generation has expired through rollback and cannot be delivered.
    """
    if arrived == CLAIM_SIGNED:
        return {"service": service, "arrived": CLAIM_SIGNED, "purpose": purpose, "generation": generation}
    machine = state["machines"].get(machine_of(machine_branch), {})
    floor = int(machine.get("min_boot_generation", 5))
    if generation < floor:
        return {"service": service, "arrived": CLAIM_EXPIRED, "purpose": purpose, "generation": generation}
    return {"service": service, "arrived": arrived, "purpose": purpose, "generation": generation}


__all__ = [
    "READ_IN_PERSON",
    "HAND_APPROVED_COPY",
    "PLAY_ON_SITE",
    "ALL_USES",
    "USE_LABELS",
    "VOCABULARIES",
    "BRANCHES",
    "machine_of",
    "ensure_transit",
    "set_machine_vocabulary",
    "machine_vision",
    "leg_scope",
    "path_scope",
    "scope_digest",
    "publish_registry",
    "make_recognition",
    "verify_recognition",
    "create_joint_ticket",
    "add_joint_purpose",
    "verify_joint_ticket",
    "declare_leg",
    "recompose_leg_chain",
    "set_delegation",
    "get_delegations",
    "stock_escrow_copy",
    "final_chain_check",
    "run_route",
    "contest_copy",
    "classify_claim",
    "CLAIM_PENDING",
    "CLAIM_EVIDENCE",
    "CLAIM_SIGNED",
    "CLAIM_EXPIRED",
]
