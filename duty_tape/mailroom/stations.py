"""邮站：只读真实封好的外观，识别登记投送号；收件岗拆封核对内里。

邮站没有制单进程内存，也不拆封：它从落盘密封件里的 exterior 字段读取站外
可见内容（窗口方案就是字符格窗口模拟的真实露出）。代号一旦进入邮站锁单，
哪怕密封完全合格也只能拒收，并且绝不能登记成“已投”。
"""

from __future__ import annotations

from typing import Any, Dict

from .envelopes import DELIVERED, REGISTERED, REJECTED, RETURNED, SEALED
from .store import MailStore


class MailStationError(RuntimeError):
    pass


def exterior_address(piece: Dict[str, Any]) -> str:
    """邮站从外观读出的投递代号（如 'POST D7' -> 'D7'）。"""
    reads = piece.get("exterior_reads") or []
    if not reads:
        raise MailStationError(f"{piece['piece_id']} 外观无任何可读地址")
    # 窗口双行保护时两行相同；取第一行并剥掉 POST 前缀。
    token = reads[0].split()
    if len(token) != 2 or token[0] != "POST":
        raise MailStationError(f"{piece['piece_id']} 外观地址无法解释：{reads[0]!r}")
    if any(r != reads[0] for r in reads):
        raise MailStationError(f"{piece['piece_id']} 窗口各行地址不一致：{reads}")
    return token[1]


def register(store: MailStore, piece_id: str) -> Dict[str, Any]:
    piece = store.load_piece(piece_id)
    if piece["status"] != SEALED:
        raise MailStationError(f"{piece_id} 当前状态 {piece['status']}，不是待投密封件")

    post = exterior_address(piece)
    locked = {x["post"] for x in store.locklist()}
    if post in locked:
        # 合格密封件被锁单拒收：状态转 rejected，且不得产生任何登记/已投记录。
        piece["status"] = REJECTED
        piece["rejection"] = f"投递代号 {post} 已被邮站锁定拒收"
        store.save_piece(piece)
        store.append_event(
            "mail_rejected",
            piece_id=piece_id,
            post=post,
            reason=piece["rejection"],
            registered=False,
        )
        return piece

    registration = store.next_seq("RG-")
    piece["status"] = REGISTERED
    piece["registration"] = registration
    piece["registered_post"] = post
    store.save_piece(piece)
    store.append_event(
        "mail_registered",
        piece_id=piece_id,
        registration=registration,
        post=post,
        registered=True,
    )
    return piece


def receive(store: MailStore, piece_id: str) -> Dict[str, Any]:
    """收件岗拆封：核对内里的人、缩写、柜号与私码，和制单查询留底一致。"""
    piece = store.load_piece(piece_id)
    if piece["status"] not in (REGISTERED,):
        raise MailStationError(f"{piece_id} 未完成邮站登记，收件岗不得拆封（{piece['status']}）")

    card = piece["card"]
    payload = card["inside_payload"]
    problems = []
    if not payload.get("person") or payload["person"] != card.get("person"):
        problems.append("内里人员与卡面不符")
    if not payload.get("locker"):
        problems.append("内里缺少原查询柜号")
    if not payload.get("secret"):
        problems.append("内里缺少密文号（私有工作代码）")
    if payload.get("post") != card.get("post"):
        problems.append("内里岗号与卡面地址不符")

    receipt_id = store.next_seq("RC-")
    if problems:
        piece["status"] = RETURNED
        piece["receive_problems"] = problems
        store.save_piece(piece)
        store.append_event("receive_returned", piece_id=piece_id, problems=problems)
        return piece

    piece["status"] = DELIVERED
    piece["receipt_id"] = receipt_id
    piece["received_payload"] = payload
    store.save_piece(piece)
    store.append_event(
        "received_signed",
        piece_id=piece_id,
        receipt_id=receipt_id,
        person=payload["person"],
        locker=payload["locker"],
        secret=payload["secret"],
        post=payload["post"],
    )
    return piece


def record_exposure(store: MailStore, piece_id: str, exposed: list, note: str) -> Dict[str, Any]:
    """登记一起“私码已经露给邮站”的既成事故事实。"""
    return store.append_event(
        "secret_exposed",
        piece_id=piece_id,
        exposed=exposed,
        note=note,
        erased=False,
    )


def reseal_after_exposure(store: MailStore, piece_id: str) -> Dict[str, Any]:
    """事后重封：只追加 resealed 事件；原 exposed 事件留在链上，不能抹去。"""
    return store.append_event(
        "resealed_after_exposure",
        piece_id=piece_id,
        note="重封只对后续读取生效，已暴露事实不回滚",
    )
