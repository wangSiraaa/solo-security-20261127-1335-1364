"""制单席：从当天真实挂载的目录查询，生成具体纸质班签卡面。

数据来源只认 QueryEndpoint（即通过受托回执核验、原子挂载的目录），
不接受手工传入的人员/缩写/柜号。卡面同时写入新申请指定的私有工作代码；
目录换代、姓名变长换行、地址保护与私码紧贴都会真实反映到字符格排版上。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List

from .grid import (
    ADDRESS,
    BLANK,
    HEADER,
    NOTE,
    SECRET,
    Card,
    CardRow,
    display_width,
    wrap_text,
)
from ..query import QueryEndpoint

# 字符格卡宽：姓名变长到超过此宽就会真实换行，进而改变后续行号与排版。
CARD_WIDTH = 12


@dataclass
class CardRequest:
    person: str
    date: str
    secret: str                       # 新申请指定的私有工作代码（密文号）
    duplicate_address: bool = False   # 窗口双行相同地址保护
    tight: bool = False               # 私码紧挨地址（危险卡面，无留白）


class CardmakerError(RuntimeError):
    pass


def _assignment(q: QueryEndpoint, person: str, date: str) -> Dict[str, Any]:
    try:
        info = q.person(person, date)
    except Exception as e:  # noqa: BLE001 - 统一转制单错误并保留原因
        raise CardmakerError(f"目录查询失败：{e}") from e
    assignment = info.get("assignment")
    if not info.get("duty_available") or not assignment:
        raise CardmakerError(
            f"{person} 在 {date} 无可核验值班记录：{info.get('duty_reason')}"
        )
    if not info.get("abbreviation_available") or not info.get("abbreviation"):
        raise CardmakerError(f"{person} 的联系人缩写表未挂载，不能制卡")
    return info


def layout_rows(req: CardRequest, info: Dict[str, Any]) -> List[CardRow]:
    """按真实印刷顺序排版；长姓名按 CARD_WIDTH 折行，影响所有后续行号。"""
    name = info["name"]
    abbr = info["abbreviation"]
    post = info["assignment"]["post"]
    locker = info["assignment"]["locker_number"]

    rows: List[CardRow] = []
    # 抬头姓名可能过长而换行（每个物理行都标 HEADER）。
    for part in wrap_text(f"NAME {name}", CARD_WIDTH) or [""]:
        rows.append(CardRow(HEADER, part))
    rows.append(CardRow(HEADER, f"ABBR {abbr}"))
    rows.append(CardRow(BLANK, ""))
    # 地址行；窗口方案可印两行完全相同的地址，保护一格折痕偏移。
    address = f"POST {post}"
    rows.append(CardRow(ADDRESS, address))
    if req.duplicate_address:
        rows.append(CardRow(ADDRESS, address))
    # 危险卡面：地址下紧挨私码，没有留白；正常卡面留一行空白再放私码。
    if not req.tight:
        rows.append(CardRow(BLANK, ""))
    rows.append(CardRow(SECRET, f"SECRET {req.secret}"))
    rows.append(CardRow(BLANK, ""))
    for part in wrap_text(f"LOCKER {locker}", CARD_WIDTH):
        rows.append(CardRow(NOTE, part))
    return rows


def make_card(q: QueryEndpoint, req: CardRequest, catalog_generation: int) -> Card:
    info = _assignment(q, req.person, req.date)
    assignment = info["assignment"]
    card = Card(
        person=info["name"],
        abbreviation=info["abbreviation"],
        post=assignment["post"],
        locker=assignment["locker_number"],
        secret=req.secret,
        rows=layout_rows(req, info),
        catalog_generation=catalog_generation,
        duplicate_address=req.duplicate_address,
        tight=req.tight,
        source={
            "date": req.date,
            "person_id": assignment.get("person_id"),
            "locker_id": assignment.get("locker_id"),
            "duty_artifact_id": assignment.get("duty_artifact_id"),
            "locker_artifact_id": assignment.get("locker_artifact_id"),
            "query": req.person,
        },
    )
    if display_width(card.address_text) > CARD_WIDTH:
        raise CardmakerError(
            f"地址 {card.address_text!r} 超出 {CARD_WIDTH} 格卡宽，无法保证窗口只露地址"
        )
    return card
