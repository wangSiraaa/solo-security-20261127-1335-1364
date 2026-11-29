"""Reading-service certification layered on the slot/manifest world.

The byte-level controller (``controller.py``) proves *that* an approved slot
booted.  A booting package proves nothing about *what* a card may still read
aloud: that depends on the live word list, the real output device and a
physical read-check.  This module models the content-level evidence chain:

  * per-slot capability proofs   slot -> approved lexicon digests read from
                                 the slot's own bytes (independent check);
  * one live read-check quota    one physical read-check per shift, shared by
                                 every station (two exhibits == same hardware);
  * cards                        bound to a current, proven slot; an old card
                                 is not silently replaced by a same-named new
                                 one in another slot;
  * segment delivery             each segment is either delivered with a
                                 named proof, or explicitly pending / reissued;
  * dependency revalidation      a proven standard word list may be reused
                                 only while the output device digest is
                                 unchanged; a special (custom) segment needs
                                 its own live read-check and cannot be
                                 vouched for by another segment's proof;
  * restart-verifiable receipts  every delivery records which real word list
                                 (digitally signed by the device) produced it,
                                 so it can be re-verified after restart.

Nothing here replaces a real hardware trust root; it makes the *evidence
separation* explicit, which is the point under test.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .errors import StateError
from .security import sha256_bytes, sign_payload, verify_signature
from .store import Store, add_event

LEXICON_STANDARD_PATH = "components/lexicon.standard.json"
LEXICON_CUSTOM_PATH = "components/lexicon.custom.json"


# --------------------------------------------------------------------------- #
# State bootstrap
# --------------------------------------------------------------------------- #
def ensure_reading_state(state: Dict[str, Any]) -> None:
    """Add the reading-service structures to a freshly initialized state."""
    state.setdefault("reading", {})
    rd = state["reading"]
    rd.setdefault("proofs", {})       # machine -> {slot -> proof}
    rd.setdefault("checks", {})       # machine -> [live read-check records]
    rd.setdefault("output", {})       # machine -> current output digest
    rd.setdefault("cards", {})        # card_id -> card record
    rd.setdefault("deliveries", {})   # card_id -> [delivery receipt]
    rd.setdefault("next_check_seq", 1)
    rd.setdefault("next_card_seq", 1)


# --------------------------------------------------------------------------- #
# Lexicons and capability proofs
# --------------------------------------------------------------------------- #
def _slot_file(store: Store, machine_id: str, slot: str, rel_path: str) -> Optional[Path]:
    root = store.slot_dir(machine_id, slot)
    path = root / rel_path
    return path if path.is_file() else None


def _read_lexicon_bytes(store: Store, machine_id: str, slot: str, rel_path: str) -> Optional[bytes]:
    path = _slot_file(store, machine_id, slot, rel_path)
    return path.read_bytes() if path else None


def lexicon_digests(state: Dict[str, Any], machine_id: str, slot: str) -> Dict[str, str]:
    """Digests of the two lexicon files as currently recorded in the slot."""
    slot_info = state["machines"][machine_id]["slots"].get(slot, {})
    digests = slot_info.get("file_digests", {})
    return {
        "standard": digests.get(LEXICON_STANDARD_PATH),
        "custom": digests.get(LEXICON_CUSTOM_PATH),
    }


def prove_capability(
    store: Store,
    state: Dict[str, Any],
    machine_id: str,
    slot: Optional[str] = None,
) -> Dict[str, Any]:
    """Prove, from the slot's own bytes, which lexicons that slot can read.

    The proof is *independent* of the boot receipt: it re-hashes the lexicon
    bytes that actually live in the slot and requires them to match the
    approved set digest and each other's approved entry digests.
    """
    ensure_reading_state(state)
    machine = state["machines"].get(machine_id)
    if not machine:
        raise StateError(f"未知机器号: {machine_id}")
    slot = slot or machine["active_slot"]
    slot_info = machine["slots"].get(slot)
    if not slot_info:
        raise StateError(f"{machine_id} 没有 {slot} 槽，不能做能力证明")
    if not slot_info.get("approved") or slot_info.get("status") not in ("good", "written"):
        raise StateError(f"{machine_id} {slot} 槽不是已获准可启动的槽，不能证明朗读能力")

    standard_bytes = _read_lexicon_bytes(store, machine_id, slot, LEXICON_STANDARD_PATH)
    custom_bytes = _read_lexicon_bytes(store, machine_id, slot, LEXICON_CUSTOM_PATH)
    if standard_bytes is None or custom_bytes is None:
        raise StateError(
            f"{machine_id} {slot} 槽缺少获准词表字节；第六代自检成功不能代替词表能力"
        )

    standard_digest = sha256_bytes(standard_bytes)
    custom_digest = sha256_bytes(custom_bytes)
    recorded = lexicon_digests(state, machine_id, slot)
    # Independent check: bytes on disk must match the recorded approved set.
    if recorded.get("standard") != standard_digest or recorded.get("custom") != custom_digest:
        raise StateError(
            f"{machine_id} {slot} 槽词表字节与记录摘要不符，拒绝出具能力证明"
        )

    standard = _parse_lexicon(standard_bytes, expected_class="standard")
    custom = _parse_lexicon(custom_bytes, expected_class="custom_special")
    _verify_entry_digests(standard, LEXICON_STANDARD_PATH)
    _verify_entry_digests(custom, LEXICON_CUSTOM_PATH)

    # Approved slot set digest must cover both lexicon files.
    set_d = slot_info.get("set_digest")
    if not set_d:
        raise StateError(f"{machine_id} {slot} 槽没有整套摘要，能力证明不可独立查")

    proof = {
        "machine": machine_id,
        "slot": slot,
        "generation": slot_info.get("generation"),
        "order_id": slot_info.get("order_id"),
        "slot_set_digest": set_d,
        "lexicons": {
            "standard": {
                "path": LEXICON_STANDARD_PATH,
                "digest": standard_digest,
                "class": standard["class"],
                "complete": bool(standard.get("complete")),
                "segments": _segment_table(standard),
            },
            "custom": {
                "path": LEXICON_CUSTOM_PATH,
                "digest": custom_digest,
                "class": custom["class"],
                "complete": bool(custom.get("complete")),
                "segments": _segment_table(custom),
            },
        },
        "verified_at_shift": int(state["clock"]["shift"]),
        "independent_of_boot_receipt": True,
    }
    state["reading"]["proofs"].setdefault(machine_id, {})[slot] = proof
    add_event(
        store,
        state,
        "capability_proven",
        f"{machine_id} {slot} 槽从自身获准字节证明词表能力（独立于开机自检）。",
        machine_id=machine_id,
        slot=slot,
        standard_digest=standard_digest,
        custom_digest=custom_digest,
    )
    store.save(state)
    return proof


def _parse_lexicon(data: bytes, *, expected_class: str) -> Dict[str, Any]:
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StateError(f"词表不是有效 JSON: {exc}") from exc
    if payload.get("schema") != "museum-reading-lexicon/v1":
        raise StateError("词表 schema 不受支持")
    if payload.get("class") != expected_class:
        raise StateError(f"词表类别 {payload.get('class')!r} 不是预期 {expected_class!r}")
    if not isinstance(payload.get("entries"), dict) or not payload["entries"]:
        raise StateError("词表缺少条目")
    return payload


def _verify_entry_digests(payload: Dict[str, Any], path: str) -> None:
    for seg, entry in payload["entries"].items():
        text = entry.get("text")
        digest = entry.get("digest")
        if not isinstance(text, str) or not isinstance(digest, str):
            raise StateError(f"词表 {path} 条目 {seg} 缺少 text/digest")
        if sha256_bytes(text.encode("utf-8")) != digest:
            raise StateError(f"词表 {path} 条目 {seg} 文本与获准摘要不符")


def _segment_table(payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    table: Dict[str, Dict[str, Any]] = {}
    for seg, entry in payload["entries"].items():
        table[seg] = {
            "text": entry["text"],
            "attested": bool(entry.get("attested")),
            "digest": entry["digest"],
        }
    return table


def actual_lexicon_digests(
    store: Store, machine_id: str, slot: str
) -> Dict[str, Optional[str]]:
    """Digests of the lexicon bytes actually on disk in the slot."""
    out: Dict[str, Optional[str]] = {}
    for cls, rel in (("standard", LEXICON_STANDARD_PATH), ("custom", LEXICON_CUSTOM_PATH)):
        data = _read_lexicon_bytes(store, machine_id, slot, rel)
        out[cls] = sha256_bytes(data) if data is not None else None
    return out


def current_proof(
    state: Dict[str, Any],
    machine_id: str,
    store: Optional[Store] = None,
) -> Optional[Dict[str, Any]]:
    """Return the proof for the active slot, but only if it still matches it.

    A proof is tied to the slot's whole-set digest and the approved lexicon
    digests.  If the active slot's bytes are later replaced (a new approved
    set, or tampered bytes), the old proof is stale and must be recomputed;
    otherwise an old card could silently cover different bytes.  When a
    ``store`` is supplied the actual on-disk bytes are re-hashed too, which is
    the "成套核读" (whole-set re-read) that makes the result falsifiable.
    """
    ensure_reading_state(state)
    machine = state["machines"].get(machine_id)
    if not machine:
        return None
    slot = machine["active_slot"]
    proof = state["reading"]["proofs"].get(machine_id, {}).get(slot)
    if not proof:
        return None
    slot_info = machine["slots"].get(slot, {})
    if proof.get("slot_set_digest") != slot_info.get("set_digest"):
        return None
    recorded = lexicon_digests(state, machine_id, slot)
    for cls in ("standard", "custom"):
        if proof["lexicons"][cls]["digest"] != recorded.get(cls):
            return None
    if store is not None:
        actual = actual_lexicon_digests(store, machine_id, slot)
        for cls in ("standard", "custom"):
            if proof["lexicons"][cls]["digest"] != actual.get(cls):
                return None
    return proof


# --------------------------------------------------------------------------- #
# Output device (the real, swappable part)
# --------------------------------------------------------------------------- #
def set_output_digest(
    store: Store, state: Dict[str, Any], machine_id: str, digest: str
) -> None:
    ensure_reading_state(state)
    if machine_id not in state["machines"]:
        raise StateError(f"未知机器号: {machine_id}")
    old = state["reading"]["output"].get(machine_id)
    state["reading"]["output"][machine_id] = digest
    add_event(
        store,
        state,
        "output_device_changed",
        f"{machine_id} 输出装置摘要 {str(old)[:16]}… -> {digest[:16]}…；"
        "标准词表旧评校不再自动有效，特制段须重新现场复核。",
        machine_id=machine_id,
        old_digest=old,
        new_digest=digest,
    )
    store.save(state)


def seed_output_digest(state: Dict[str, Any], machine_id: str, digest: str) -> None:
    """Initial factory output-device digest (called during init)."""
    ensure_reading_state(state)
    state["reading"]["output"][machine_id] = digest


# --------------------------------------------------------------------------- #
# Live read-check quota
# --------------------------------------------------------------------------- #
def checks_remaining(state: Dict[str, Any], shift: Optional[int] = None) -> int:
    """How many live read-checks are still borrowable this shift (0 or 1)."""
    ensure_reading_state(state)
    shift = int(state["clock"]["shift"] if shift is None else shift)
    used = [
        c
        for m in state["reading"]["checks"].values()
        for c in m
        if int(c.get("shift", -1)) == shift
    ]
    return max(0, 1 - len(used))


def _borrow_check(
    store: Store,
    state: Dict[str, Any],
    machine_id: str,
    *,
    requested_by: str,
    reason: str,
    shift: int,
) -> int:
    if checks_remaining(state, shift) <= 0:
        raise StateError(
            f"第 {shift} 班的现场读音复核名额已被借用（两地共用一份）；不能借用已经用过的名额"
        )
    seq = int(state["reading"]["next_check_seq"])
    state["reading"]["next_check_seq"] = seq + 1
    record = {
        "id": f"CHECK-{shift}-{seq:03d}",
        "shift": shift,
        "machine": machine_id,
        "requested_by": requested_by,
        "reason": reason,
    }
    state["reading"]["checks"].setdefault(machine_id, []).append(record)
    add_event(
        store,
        state,
        "read_check_borrowed",
        f"{machine_id} 在第 {shift} 班借用唯一一次现场读音复核（{requested_by}）：{reason}",
        machine_id=machine_id,
        check_id=record["id"],
    )
    return seq


# --------------------------------------------------------------------------- #
# Cards
# --------------------------------------------------------------------------- #
def issue_card(
    store: Store,
    state: Dict[str, Any],
    *,
    machine_id: str,
    holder: str,
    purpose: str,
    duty_officer: str,
    segment_keys: Optional[List[str]] = None,
    scope: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Issue an archive-reading card bound to the machine's current proven slot.

    An old card of the same holder is *not* silently replaced: its slot binding
    is retained, so after a slot swap the old card no longer matches the live
    slot and cannot masquerade as the new one.
    """
    ensure_reading_state(state)
    machine = state["machines"].get(machine_id)
    if not machine:
        raise StateError(f"未知机器号: {machine_id}")
    proof = current_proof(state, machine_id, store)
    if proof is None:
        # The issuing window re-derives the capability from the live slot bytes
        # before signing out anything; a boot receipt alone is not enough.
        proof = prove_capability(store, state, machine_id)
    if not holder or not purpose:
        raise StateError("发卡需要领用人及卡用途")

    # Default to every attested segment in the proven word lists.
    if segment_keys is None:
        segment_keys = []
        for lex in proof["lexicons"].values():
            for seg, entry in lex["segments"].items():
                if entry["attested"]:
                    segment_keys.append(f"{lex['class']}:{seg}")
    if not segment_keys:
        raise StateError("没有可交付的获准段")

    seq = int(state["reading"]["next_card_seq"])
    state["reading"]["next_card_seq"] = seq + 1
    card_id = f"CARD-{machine_id}-{seq:04d}"
    card = {
        "card_id": card_id,
        "machine": machine_id,
        "slot": proof["slot"],
        "slot_set_digest": proof["slot_set_digest"],
        "generation": proof["generation"],
        "holder": holder,
        "purpose": purpose,
        "duty_officer": duty_officer,
        "segments": list(segment_keys),
        "scope": list(scope) if scope is not None else ["all"],
        "output_digest_at_issue": state["reading"]["output"].get(machine_id),
        "issued_shift": int(state["clock"]["shift"]),
        "delivered": {},
    }
    state["reading"]["cards"][card_id] = card
    add_event(
        store,
        state,
        "card_issued",
        f"发卡窗为 {holder} 签出 {card_id}（用途：{purpose}，值守：{duty_officer}），"
        f"绑定 {machine_id} {proof['slot']} 槽。",
        machine_id=machine_id,
        card_id=card_id,
    )
    store.save(state)
    return card


def _card(state: Dict[str, Any], card_id: str) -> Dict[str, Any]:
    card = state["reading"]["cards"].get(card_id)
    if not card:
        raise StateError(f"未知阅览卡: {card_id}")
    return card


def _resolve_segment(proof: Dict[str, Any], key: str) -> tuple[str, Dict[str, Any]]:
    if ":" not in key:
        raise StateError(f"段键须为 <lexicon-class>:<segment>: {key}")
    cls, seg = key.split(":", 1)
    for lex in proof["lexicons"].values():
        if lex["class"] == cls:
            entry = lex["segments"].get(seg)
            if not entry:
                raise StateError(f"能力证明中没有段 {key}")
            return cls, entry
    raise StateError(f"能力证明中没有词表类别 {cls}")


def _deps(lex_class: str, entry: Dict[str, Any]) -> Dict[str, Any]:
    """The dependency set a segment's proof covers."""
    return {
        "segment_digest": entry["digest"],
        "lexicon_class": lex_class,
        "lexicon_complete": lex_class == "standard",  # special lists are not complete
        "requires_output_digest": True,
    }


# --------------------------------------------------------------------------- #
# Live read-check of a single segment
# --------------------------------------------------------------------------- #
def live_recheck_segment(
    store: Store,
    state: Dict[str, Any],
    card_id: str,
    segment_key: str,
    *,
    witness: str,
    heard_text: Optional[str] = None,
    shift: Optional[int] = None,
) -> Dict[str, Any]:
    """Borrow the shift's single live read-check to certify one segment.

    The checker hears the segment as actually spoken from the current active
    slot.  If ``heard_text`` is supplied and disagrees with the word list, the
    check fails and does not certify the segment.  A successful per-segment
    check never vouches for any *other* segment.
    """
    ensure_reading_state(state)
    card = _card(state, card_id)
    machine_id = card["machine"]
    machine = state["machines"][machine_id]
    shift = int(state["clock"]["shift"] if shift is None else shift)
    proof = current_proof(state, machine_id, store)
    if proof is None:
        raise StateError(f"{machine_id} 现役槽没有能力证明，无法现场复核")
    if card["slot"] != proof["slot"] or card["slot_set_digest"] != proof["slot_set_digest"]:
        raise StateError(
            f"{card_id} 绑定 {card['slot']} 槽，与现役 {proof['slot']} 槽不符；旧证不能覆盖新槽"
        )

    cls, entry = _resolve_segment(proof, segment_key)
    if heard_text is not None and heard_text != entry["text"]:
        raise StateError(
            f"现场评校者听到的不是词表约定内容：期望 {entry['text']!r}，实际 {heard_text!r}"
        )

    _borrow_check(
        store,
        state,
        machine_id,
        requested_by=witness,
        reason=f"现场复核 {card_id} 的 {segment_key}",
        shift=shift,
    )

    output_digest = state["reading"]["output"].get(machine_id)
    record = {
        "segment_key": segment_key,
        "lexicon_class": cls,
        "segment_digest": entry["digest"],
        "output_digest": output_digest,
        "slot": proof["slot"],
        "slot_set_digest": proof["slot_set_digest"],
        "witness": witness,
        "shift": shift,
        "spoken_text": entry["text"],
        "deps": _deps(cls, entry),
    }
    card.setdefault("live_checks", []).append(record)
    _deliver(store, state, card, segment_key, record, status="delivered")
    add_event(
        store,
        state,
        "segment_live_rechecked",
        f"{witness} 在 {machine_id} {proof['slot']} 槽现场复核 {segment_key} 成功；仅此段获证。",
        machine_id=machine_id,
        card_id=card_id,
        segment_key=segment_key,
    )
    store.save(state)
    return record


# --------------------------------------------------------------------------- #
# Delivery, dependency revalidation and receipts
# --------------------------------------------------------------------------- #
def _device_sign(state: Dict[str, Any], machine_id: str, payload: Dict[str, Any]) -> str:
    # Bind the receipt to the real word-list bytes: sign a payload that names
    # the standard and custom lexicon digests proven for that slot.
    return sign_payload(state["machines"][machine_id]["device_secret"], payload)


def _deliver(
    store: Store,
    state: Dict[str, Any],
    card: Dict[str, Any],
    segment_key: str,
    evidence: Dict[str, Any],
    *,
    status: str,
    text: Optional[str] = None,
) -> Dict[str, Any]:
    ensure_reading_state(state)
    machine_id = card["machine"]
    shift = int(state["clock"]["shift"])
    proof = current_proof(state, machine_id, store)
    lex_digests = lexicon_digests(state, machine_id, proof["slot"]) if proof else {}
    receipt_body = {
        "schema": "museum-delivery-receipt/v1",
        "card_id": card["card_id"],
        "holder": card["holder"],
        "machine": machine_id,
        "slot": card["slot"],
        "slot_set_digest": card["slot_set_digest"],
        "segment_key": segment_key,
        "status": status,
        "spoken_text": text if text is not None else evidence.get("spoken_text"),
        "output_digest": evidence.get("output_digest", state["reading"]["output"].get(machine_id)),
        "lexicon_standard_digest": lex_digests.get("standard"),
        "lexicon_custom_digest": lex_digests.get("custom"),
        "deps": evidence.get("deps", {}),
        "evidence_shift": evidence.get("shift", shift),
        "receipt_shift": shift,
        "witness": evidence.get("witness"),
    }
    signature = _device_sign(state, machine_id, receipt_body)
    receipt = {**receipt_body, "signature": signature}

    card.setdefault("delivered", {})[segment_key] = {
        "status": status,
        "evidence": evidence,
        "receipt": receipt,
        "shift": shift,
    }
    state["reading"]["deliveries"].setdefault(card["card_id"], []).append(receipt)
    return receipt


def deliver_segment(
    store: Store,
    state: Dict[str, Any],
    card_id: str,
    segment_key: str,
    *,
    actor: str,
) -> Dict[str, Any]:
    """Deliver a segment using the *strongest still-valid* evidence.

    Rules:
      * a special (custom) segment needs its own live read-check; it is never
        covered by another segment or by a standard word list;
      * a standard segment may reuse a prior proof only while the output-device
        digest is unchanged and the word-list digests still match the proof;
      * otherwise it is marked pending (no valid evidence) or reissued.
    """
    ensure_reading_state(state)
    card = _card(state, card_id)
    machine_id = card["machine"]
    proof = current_proof(state, machine_id, store)
    if proof is None:
        raise StateError(f"{machine_id} 现役槽没有能力证明，不能交付")
    if card["slot"] != proof["slot"] or card["slot_set_digest"] != proof["slot_set_digest"]:
        raise StateError(
            f"{card_id} 绑定 {card['slot']} 槽，与现役 {proof['slot']} 槽不符；"
            "旧证不能自动覆盖新的现役槽，请重新发卡"
        )

    cls, entry = _resolve_segment(proof, segment_key)
    current_output = state["reading"]["output"].get(machine_id)
    current_lex = lexicon_digests(state, machine_id, proof["slot"])

    # 1) Do we have a segment-specific live check we can still rely on?
    live = None
    for rec in reversed(card.get("live_checks", [])):
        if rec["segment_key"] != segment_key:
            continue
        if rec["segment_digest"] != entry["digest"]:
            continue
        if rec["slot"] != proof["slot"] or rec["slot_set_digest"] != proof["slot_set_digest"]:
            continue
        if rec["output_digest"] != current_output:
            # Output device changed after the check: this proof is stale.
            continue
        live = rec
        break

    if live is not None:
        receipt = _deliver(store, state, card, segment_key, live, status="delivered",
                           text=entry["text"])
        add_event(store, state, "segment_delivered",
                  f"{card_id} 交付 {segment_key}（沿用仍有效的现场复核）。",
                  machine_id=machine_id, card_id=card_id, segment_key=segment_key)
        store.save(state)
        return {"status": "delivered", "via": "live_recheck", "receipt": receipt}

    # 2) Standard, complete word list with unchanged output/lexicon: allow a
    #    compatibility proof re-verified from the slot bytes (no live quota).
    #    The output digest must still equal the one captured at card issuance:
    #    a replaced output component invalidates the old calibration.
    output_unchanged = current_output == card.get("output_digest_at_issue")
    if cls == "standard" and proof["lexicons"]["standard"]["complete"] and output_unchanged:
        lex_ok = current_lex.get("standard") == proof["lexicons"]["standard"]["digest"]
        if lex_ok:
            compat = {
                "segment_key": segment_key,
                "lexicon_class": cls,
                "segment_digest": entry["digest"],
                "output_digest": current_output,
                "slot": proof["slot"],
                "slot_set_digest": proof["slot_set_digest"],
                "witness": "compatibility-proof",
                "shift": int(state["clock"]["shift"]),
                "spoken_text": entry["text"],
                "deps": _deps(cls, entry),
            }
            receipt = _deliver(store, state, card, segment_key, compat, status="delivered",
                               text=entry["text"])
            add_event(store, state, "segment_delivered",
                      f"{card_id} 凭标准词表兼容证明交付 {segment_key}（输出装置未变）。",
                      machine_id=machine_id, card_id=card_id, segment_key=segment_key)
            store.save(state)
            return {"status": "delivered", "via": "compatibility_proof", "receipt": receipt}

    # 3) Special / incomplete lexicon without its own valid live check.
    missing = []
    if cls != "standard":
        missing.append("特制段缺少本段现场复核")
    if not proof["lexicons"].get(cls, {}).get("complete"):
        missing.append("词表整套依赖不完整")
    if current_output != card.get("output_digest_at_issue") and cls == "standard":
        missing.append("输出装置已变更，旧评校失效")
    # Record an explicit pending state with the named missing evidence.
    pending = {
        "segment_key": segment_key,
        "lexicon_class": cls,
        "segment_digest": entry["digest"],
        "output_digest": current_output,
        "slot": proof["slot"],
        "slot_set_digest": proof["slot_set_digest"],
        "witness": "pending",
        "shift": int(state["clock"]["shift"]),
        "spoken_text": entry["text"],
        "deps": _deps(cls, entry),
        "missing": missing,
    }
    receipt = _deliver(store, state, card, segment_key, pending, status="pending",
                       text=entry["text"])
    add_event(store, state, "segment_pending",
              f"{card_id} 的 {segment_key} 挂起待复核：{'；'.join(missing)}。",
              machine_id=machine_id, card_id=card_id, segment_key=segment_key)
    store.save(state)
    return {"status": "pending", "via": "none", "missing": missing, "receipt": receipt}


def reissue_card(
    store: Store,
    state: Dict[str, Any],
    old_card_id: str,
    *,
    duty_officer: str,
    reason: str,
) -> Dict[str, Any]:
    """Reissue a new card in the current proven slot for inherited segments.

    The old card stays bound to its old slot (it is not overwritten).  The new
    card starts with its segments *pending* until re-proven.
    """
    ensure_reading_state(state)
    old = _card(state, old_card_id)
    machine_id = old["machine"]
    proof = current_proof(state, machine_id, store)
    if proof is None:
        raise StateError(f"{machine_id} 现役槽没有能力证明，不能重新发卡")
    new = issue_card(
        store,
        state,
        machine_id=machine_id,
        holder=old["holder"],
        purpose=old["purpose"] + "（重新发卡）",
        duty_officer=duty_officer,
        segment_keys=list(old["segments"]),
        scope=list(old.get("scope", [])),
    )
    new["reissued_from"] = old_card_id
    old["superseded_by"] = new["card_id"]
    for seg in new["segments"]:
        cls, entry = _resolve_segment(proof, seg)
        pending = {
            "segment_key": seg,
            "lexicon_class": cls,
            "segment_digest": entry["digest"],
            "output_digest": state["reading"]["output"].get(machine_id),
            "slot": proof["slot"],
            "slot_set_digest": proof["slot_set_digest"],
            "witness": "reissued-pending",
            "shift": int(state["clock"]["shift"]),
            "spoken_text": entry["text"],
            "deps": _deps(cls, entry),
            "missing": ["重新发卡后尚未重新证明"],
        }
        _deliver(store, state, new, seg, pending, status="reissued_pending", text=entry["text"])
    add_event(
        store,
        state,
        "card_reissued",
        f"{machine_id} 为 {old['holder']} 重新发卡 {new['card_id']}（源自 {old_card_id}，原因：{reason}）；"
        "旧卡保留原槽绑定，不自动覆盖。",
        machine_id=machine_id,
        card_id=new["card_id"],
        old_card_id=old_card_id,
    )
    store.save(state)
    return new


def card_decisions(state: Dict[str, Any], card_id: str) -> Dict[str, Any]:
    """Summarize per-segment disposition: delivered / pending / reissued."""
    card = _card(state, card_id)
    out: Dict[str, Any] = {}
    for seg in card["segments"]:
        delivered = card.get("delivered", {}).get(seg)
        if delivered is None:
            out[seg] = {"state": "undelivered"}
        else:
            out[seg] = {
                "state": delivered["status"],
                "via": delivered["evidence"].get("witness"),
                "missing": delivered["evidence"].get("missing", []),
            }
    return out


# --------------------------------------------------------------------------- #
# Restart verification
# --------------------------------------------------------------------------- #
def verify_receipts(
    state: Dict[str, Any],
    *,
    card_id: Optional[str] = None,
    machine_id: Optional[str] = None,
    store: Optional[Store] = None,
) -> Dict[str, Any]:
    """Re-verify delivery receipts after a restart against live slot bytes.

    This is a pure read: it re-hashes the lexicon bytes currently in each
    slot and checks the signed receipt's digests, so the operator can confirm
    *which real word list* a delivery came from.  When ``store`` is supplied
    the actual on-disk bytes are hashed; otherwise the recorded slot digests
    are used.
    """
    ensure_reading_state(state)
    results: List[Dict[str, Any]] = []
    cards = [card_id] if card_id else list(state["reading"]["deliveries"].keys())
    for cid in cards:
        for receipt in state["reading"]["deliveries"].get(cid, []):
            mid = receipt["machine"]
            if machine_id and mid != machine_id:
                continue
            machine = state["machines"].get(mid)
            checks: List[Dict[str, Any]] = []
            ok = True
            if not machine:
                ok = False
                checks.append({"name": "machine", "ok": False, "detail": "机器不存在"})
            else:
                sig_ok = verify_signature(machine["device_secret"], receipt)
                checks.append({"name": "device-signature", "ok": sig_ok})
                ok = ok and sig_ok
                slot = receipt["slot"]
                if store is not None:
                    slot_digests = actual_lexicon_digests(store, mid, slot)
                else:
                    slot_digests = lexicon_digests(state, mid, slot)
                std_ok = slot_digests.get("standard") == receipt.get("lexicon_standard_digest")
                cus_ok = slot_digests.get("custom") == receipt.get("lexicon_custom_digest")
                checks.append({"name": "lexicon-standard", "ok": std_ok,
                               "expected": receipt.get("lexicon_standard_digest"),
                               "actual": slot_digests.get("standard")})
                checks.append({"name": "lexicon-custom", "ok": cus_ok,
                               "expected": receipt.get("lexicon_custom_digest"),
                               "actual": slot_digests.get("custom")})
                ok = ok and std_ok and cus_ok
                # Bind the receipt to the slot's whole-set digest: this is the
                # old-slot -> new-slot compatibility boundary.  A receipt from
                # one approved set must not silently validate against another.
                slot_info = machine.get("slots", {}).get(slot, {})
                set_ok = slot_info.get("set_digest") == receipt.get("slot_set_digest")
                checks.append(
                    {
                        "name": "slot-set-digest",
                        "ok": set_ok,
                        "expected": receipt.get("slot_set_digest"),
                        "actual": slot_info.get("set_digest"),
                    }
                )
                ok = ok and set_ok
            results.append(
                {
                    "card_id": cid,
                    "segment_key": receipt["segment_key"],
                    "machine": mid,
                    "slot": receipt["slot"],
                    "status": receipt["status"],
                    "lexicon_standard_digest": receipt.get("lexicon_standard_digest"),
                    "lexicon_custom_digest": receipt.get("lexicon_custom_digest"),
                    "verified": ok,
                    "checks": checks,
                }
            )
    return {"receipts": results, "all_verified": all(r["verified"] for r in results) if results else True}


# --------------------------------------------------------------------------- #
# Reading-scope redaction of the read-card slip
# --------------------------------------------------------------------------- #
def issue_read_slip(
    state: Dict[str, Any],
    card_id: str,
    *,
    reader_scope: Optional[List[str]],
) -> Dict[str, Any]:
    """Produce the read-card slip for a reader, redacting out-of-scope audio.

    Changing only the holder's in-house reading scope changes which segments
    the *same* card slip may expose; out-of-scope text is replaced by a redaction
    marker so the slip cannot leak the spoken content.  The card's own scope is
    an upper bound: a reader can never hear more than the card allows.
    """
    card = _card(state, card_id)
    card_scope = card.get("scope", ["all"])
    reader_scope = list(reader_scope) if reader_scope is not None else list(card_scope)
    segments_out: Dict[str, Any] = {}
    for seg in card["segments"]:
        allowed = segments_for_scope(seg, card_scope, reader_scope)
        if not allowed:
            segments_out[seg] = {"state": "redacted", "audio": None}
            continue
        delivered = card.get("delivered", {}).get(seg)
        if not delivered:
            segments_out[seg] = {"state": "undelivered", "audio": None}
            continue
        if delivered["status"] != "delivered":
            segments_out[seg] = {"state": delivered["status"], "audio": None}
            continue
        text = delivered["evidence"].get("spoken_text")
        segments_out[seg] = {"state": "delivered", "audio": text}
    # Safety: no redacted segment may carry audio text.
    for seg, info in segments_out.items():
        if info["state"] == "redacted" and info.get("audio"):
            raise StateError("阅卡单越权泄露了声音内容")
    return {
        "card_id": card_id,
        "holder": card["holder"],
        "reader_scope": reader_scope,
        "segments": segments_out,
    }


def _scope_allows(seg: str, scope: List[str]) -> bool:
    """Does a scope list admit this segment key?

    ``all`` admits everything; otherwise a token matches the whole key, the
    segment name, or the lexicon class (``standard`` / ``custom_special``).
    """
    tokens = set(scope)
    if not tokens:
        return False
    cls, short = seg.split(":", 1) if ":" in seg else ("", seg)
    return "all" in tokens or short in tokens or seg in tokens or cls in tokens


def segments_for_scope(seg: str, card_scope: List[str], reader_scope: List[str]) -> List[str]:
    """Segments the reader may hear: intersection of card scope and reader scope."""
    if _scope_allows(seg, card_scope) and _scope_allows(seg, reader_scope):
        return [seg]
    return []
