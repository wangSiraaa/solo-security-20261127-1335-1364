"""信封库存与封装席。

两条路线（题目要求选定其一，本馆选定**通用窗口封**为正式路线，预印密封封
作为可解释的备选路线完整实现并受同等约束）：

1. 窗口封（选定）：通用、无岗号预印，可接临时换岗；地址由卡自身在窗口露出。
   签封凭据是“该机允许的每一种折线偏移都只露地址、不露私码”的全偏移报告。
2. 预印密封封（备选）：信封外预印与本票绑定的投递代号，内卡位置不影响外观；
   信封一旦预印给某岗即冻结给该岗，不能换给次日另一岗；未预印该岗的库存
   不能发本单。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .grid import (
    ADDRESS,
    FoldedWindow,
    read_window,
    render_exterior,
    safety_report,
)
from .store import MailStore

WINDOW = "window"
PREPRINTED = "preprinted"

# 信封库存状态
STOCK_FREE = "free"            # 通用窗口封：可用于任何岗
STOCK_BOUND = "bound"          # 预印封：已冻结绑定到某岗
STOCK_USED = "used"            # 已实际签封使用
STOCK_HELD = "held"            # 拒封后留住的未用信封

# 密封件状态
SEALED = "sealed"              # 已签封、待邮站登记
REFUSED = "refused"            # 封装席拒封（窗口不安全/库存不符）
REGISTERED = "registered"      # 邮站已登记投送
REJECTED = "rejected"          # 邮站拒收（代号在锁单上）
DELIVERED = "delivered"        # 收件岗已签收
RETURNED = "returned"          # 收件岗核对不符，退回


def intake_window_envelopes(store: MailStore, count: int) -> List[dict]:
    """通用窗口封入库：无岗号绑定，不按岗冻结。"""
    out = []
    for _ in range(count):
        env_id = store.next_seq("ENV-W-")
        env = {
            "envelope_id": env_id,
            "kind": WINDOW,
            "bound_post": None,
            "status": STOCK_FREE,
        }
        store.save_envelope(env)
        store.append_event("envelope_intake", envelope_id=env_id, kind=WINDOW)
        out.append(env)
    return out


def intake_preprinted_envelopes(store: MailStore, post: str, count: int) -> List[dict]:
    """预印密封封入库即按岗冻结：预印代号 = 岗号，绑定后不得改岗。"""
    out = []
    for _ in range(count):
        env_id = store.next_seq("ENV-P-")
        env = {
            "envelope_id": env_id,
            "kind": PREPRINTED,
            "bound_post": post,
            "preprinted_code": post,
            "status": STOCK_BOUND,
        }
        store.save_envelope(env)
        store.append_event(
            "envelope_intake",
            envelope_id=env_id,
            kind=PREPRINTED,
            bound_post=post,
            frozen=True,
        )
        out.append(env)
    return out


def available_envelopes(store: MailStore, post: str) -> Dict[str, List[dict]]:
    """开单前封装席清点：窗口封只看 free；预印封必须绑定本岗且仍 bound。"""
    envs = store.list_envelopes()
    return {
        WINDOW: [e for e in envs if e["kind"] == WINDOW and e["status"] == STOCK_FREE],
        PREPRINTED: [
            e
            for e in envs
            if e["kind"] == PREPRINTED
            and e["status"] == STOCK_BOUND
            and e["bound_post"] == post
        ],
    }


def card_document(card: Card) -> Dict[str, Any]:
    grid = card.grid()
    return {
        "card_id": None,  # 由调用方分配
        "person": card.person,
        "abbreviation": card.abbreviation,
        "post": card.post,
        "locker": card.locker,
        "secret": card.secret,
        "catalog_generation": card.catalog_generation,
        "duplicate_address": card.duplicate_address,
        "tight": card.tight,
        "source": card.source,
        "grid": [{"kind": k, "text": t} for k, t in grid],
        "inside_payload": card.inside_payload(),
    }


def seal_window(
    store: MailStore,
    card_doc: Dict[str, Any],
    *,
    active_post: str,
    envelope_id: Optional[str] = None,
) -> Dict[str, Any]:
    """窗口封路线：全偏移安全才签封，否则拒封并把未用信封留住。"""
    piece_id = store.next_seq("PC-")
    grid = [(r["kind"], r["text"]) for r in card_doc["grid"]]
    folded = FoldedWindow(
        fold_row=next(i for i, (k, _) in enumerate(grid) if k == ADDRESS)
    )
    report = safety_report(grid, folded)
    exterior_preview = {
        offset: render_exterior(grid, folded, offset)
        for offset in folded.machine_offsets
    }
    # 目录换代守卫：卡面地址必须仍是当前当班岗，旧 D7 卡不得在 D8 当班时签封。
    post_ok = card_doc["post"] == active_post

    stock = available_envelopes(store, active_post)[WINDOW]
    if envelope_id is not None:
        chosen = next((e for e in stock if e["envelope_id"] == envelope_id), None)
    else:
        chosen = stock[0] if stock else None

    base = {
        "piece_id": piece_id,
        "route": WINDOW,
        "card": card_doc,
        "fold": {"fold_row": folded.fold_row, "machine_offsets": list(folded.machine_offsets)},
        "safety": report,
        "exterior_preview": exterior_preview,
        "active_post_at_seal": active_post,
    }

    if not post_ok:
        piece = {**base, "status": REFUSED, "envelope_id": None,
                 "refusal": f"卡面地址 {card_doc['post']} 不是当班目录岗 {active_post}，旧地址不得继续投递"}
        store.save_piece(piece)
        store.append_event("seal_refused", piece_id=piece_id, reason=piece["refusal"])
        return piece

    if chosen is None:
        piece = {**base, "status": REFUSED, "envelope_id": None,
                 "refusal": "无可用通用窗口封库存"}
        store.save_piece(piece)
        store.append_event("seal_refused", piece_id=piece_id, reason=piece["refusal"])
        return piece

    if not report["sealable"]:
        # 拒封：信封不被消耗，留住为真实未用库存。
        piece = {**base, "status": REFUSED, "envelope_id": chosen["envelope_id"],
                 "refusal": "存在折线偏移使窗口露出私码或非地址内容",
                 "held_envelope": chosen["envelope_id"]}
        chosen["status"] = STOCK_HELD
        store.update_envelope(chosen)
        store.save_piece(piece)
        store.append_event(
            "seal_refused",
            piece_id=piece_id,
            envelope_id=chosen["envelope_id"],
            reason=piece["refusal"],
            failing_offsets=[c["offset"] for c in report["checks"] if not c["safe"]],
        )
        return piece

    # 合格签封：消耗一个通用窗口封，外观只含窗口内的地址行。
    chosen["status"] = STOCK_USED
    chosen["used_by_piece"] = piece_id
    store.update_envelope(chosen)
    nominal = read_window(grid, folded, 0)
    piece = {
        **base,
        "status": SEALED,
        "envelope_id": chosen["envelope_id"],
        "exterior_reads": [v["text"] for v in nominal],
        "exterior_kinds": [v["kind"] for v in nominal],
    }
    store.save_piece(piece)
    store.append_event(
        "piece_sealed",
        piece_id=piece_id,
        route=WINDOW,
        envelope_id=chosen["envelope_id"],
        exterior=piece["exterior_reads"],
    )
    return piece


def seal_preprinted(
    store: MailStore,
    card_doc: Dict[str, Any],
    *,
    active_post: str,
    envelope_id: Optional[str] = None,
) -> Dict[str, Any]:
    """预印密封封路线：只认绑定本岗的预印封；无窗，外观只有预印代号。"""
    piece_id = store.next_seq("PC-")
    base = {
        "piece_id": piece_id,
        "route": PREPRINTED,
        "card": card_doc,
        "active_post_at_seal": active_post,
    }
    if card_doc["post"] != active_post:
        piece = {**base, "status": REFUSED, "envelope_id": None,
                 "refusal": f"卡面地址 {card_doc['post']} 不是当班目录岗 {active_post}"}
        store.save_piece(piece)
        store.append_event("seal_refused", piece_id=piece_id, reason=piece["refusal"])
        return piece

    stock = available_envelopes(store, active_post)[PREPRINTED]
    if envelope_id is not None:
        chosen = next((e for e in stock if e["envelope_id"] == envelope_id), None)
    else:
        chosen = stock[0] if stock else None

    if chosen is None:
        piece = {**base, "status": REFUSED, "envelope_id": None,
                 "refusal": f"未预印 {active_post} 代号的库存不能发本单（预印封按岗冻结）"}
        store.save_piece(piece)
        store.append_event("seal_refused", piece_id=piece_id, reason=piece["refusal"])
        return piece

    chosen["status"] = STOCK_USED
    chosen["used_by_piece"] = piece_id
    store.update_envelope(chosen)
    piece = {
        **base,
        "status": SEALED,
        "envelope_id": chosen["envelope_id"],
        "exterior_reads": [f"POST {chosen['preprinted_code']}"],
        "exterior_kinds": [ADDRESS],
    }
    store.save_piece(piece)
    store.append_event(
        "piece_sealed",
        piece_id=piece_id,
        route=PREPRINTED,
        envelope_id=chosen["envelope_id"],
        exterior=piece["exterior_reads"],
        bound_post=chosen["bound_post"],
    )
    return piece
