"""纸质班签投送子系统（邮务三席：制单/封装/邮站+收件岗）。

选定路线：**通用窗口封**。库存不按岗冻结，封装席凭“该机全部允许折线偏移下
窗口只露地址、不露私码”的全偏移报告签封；预印密封封作为备选路线保留同等约束。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

from ..query import QueryEndpoint
from ..receiver import RecoveryTerminal
from .cardmaker import CARD_WIDTH, CardRequest, CardmakerError, make_card
from .catalog import PostCatalog, active_post
from .envelopes import (
    PREPRINTED,
    WINDOW,
    card_document,
    intake_preprinted_envelopes,
    intake_window_envelopes,
    seal_preprinted,
    seal_window,
)
from .grid import FoldedWindow, render_exterior
from .stations import receive, register, record_exposure, reseal_after_exposure
from .store import MailStore

__all__ = [
    "Mailroom",
    "CardRequest",
    "CardmakerError",
    "CARD_WIDTH",
]


class Mailroom:
    """门面类：把磁带查询端、当班目录、邮务库存与三席流程绑在一起。"""

    def __init__(self, mail_root: str | Path, tape_root: str | Path):
        self.store = MailStore(mail_root)
        self.terminal = RecoveryTerminal(tape_root)
        self.query = QueryEndpoint(tape_root, self.terminal)
        self.catalog = PostCatalog(self.store.root)

    # ---- 当班目录换代 -------------------------------------------------
    def activate_post(self, post: str, reason: str) -> Dict[str, Any]:
        record = self.catalog.activate(post, reason=reason)
        self.store.append_event(
            "post_catalog_activated",
            generation=record["generation"],
            post=post,
            reason=reason,
        )
        return record

    def current_post(self) -> str:
        return active_post(self.catalog)

    # ---- 制单席 -------------------------------------------------------
    def make_and_save_card(self, req: CardRequest) -> Dict[str, Any]:
        post = self.current_post()
        gen = self.catalog.current()["generation"]
        card = make_card(self.query, req, gen)
        if card.post != post:
            raise CardmakerError(
                f"目录查询到的当班岗是 {card.post}，与启用目录岗 {post} 不一致，拒绝制卡"
            )
        doc = card_document(card)
        card_id = self.store.next_seq("CARD-")
        doc["card_id"] = card_id
        self.store.save_card(card_id, doc)
        self.store.append_event(
            "card_made",
            card_id=card_id,
            person=doc["person"],
            post=doc["post"],
            locker=doc["locker"],
            secret=doc["secret"],
            catalog_generation=gen,
            duplicate_address=doc["duplicate_address"],
            tight=doc["tight"],
        )
        return doc

    def preview_card(self, card_id: str) -> str:
        doc = self.store.load_card(card_id)
        grid = [(r["kind"], r["text"]) for r in doc["grid"]]
        first_address = next(i for i, (k, _) in enumerate(grid) if k == "address")
        folded = FoldedWindow(fold_row=first_address)
        return render_exterior(grid, folded, 0)

    # ---- 信封库存 -----------------------------------------------------
    def intake_window(self, count: int) -> list:
        return intake_window_envelopes(self.store, count)

    def intake_preprinted(self, post: str, count: int) -> list:
        return intake_preprinted_envelopes(self.store, post, count)

    def stock(self) -> Dict[str, list]:
        envs = self.store.list_envelopes()
        return {
            "window_free": [e["envelope_id"] for e in envs
                            if e["kind"] == WINDOW and e["status"] == "free"],
            "preprinted_bound": [
                {"envelope_id": e["envelope_id"], "post": e["bound_post"], "status": e["status"]}
                for e in envs if e["kind"] == PREPRINTED
            ],
            "held_unused": [e["envelope_id"] for e in envs if e["status"] == "held"],
            "used": [e["envelope_id"] for e in envs if e["status"] == "used"],
        }

    # ---- 封装席 -------------------------------------------------------
    def seal(self, card_id: str, route: str = WINDOW, envelope_id: Optional[str] = None) -> Dict[str, Any]:
        doc = self.store.load_card(card_id)
        post = self.current_post()
        if route == WINDOW:
            return seal_window(self.store, doc, active_post=post, envelope_id=envelope_id)
        if route == PREPRINTED:
            return seal_preprinted(self.store, doc, active_post=post, envelope_id=envelope_id)
        raise ValueError(f"未知封装路线 {route!r}")

    # ---- 邮站 / 收件岗 ------------------------------------------------
    def register(self, piece_id: str) -> Dict[str, Any]:
        return register(self.store, piece_id)

    def receive(self, piece_id: str) -> Dict[str, Any]:
        return receive(self.store, piece_id)

    def lock_post(self, post: str, reason: str) -> list:
        locks = self.store.add_lock(post, reason)
        self.store.append_event("post_locked", post=post, reason=reason)
        return locks

    def expose_and_reseal(self, piece_id: str, exposed: list, note: str) -> Dict[str, Any]:
        record_exposure(self.store, piece_id, exposed, note)
        reseal_after_exposure(self.store, piece_id)
        history = self.store.history({"secret_exposed", "resealed_after_exposure"})
        return {"piece_id": piece_id, "exposure_kept": True, "events": history}
