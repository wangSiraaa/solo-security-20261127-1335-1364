"""校准室侧核验：两路服务各自决定一条读数能否按人员具名交件。

共同前提（题面硬性规则）：

* 只有读数区间内**每分钟**都有资格，才允许具名；
* 回执机构必须与读数机构一致，本册号码不得跨机构复用；
* 适用仪器类必须一致。
"""

from __future__ import annotations

from dataclasses import dataclass

from .authority import ESCROW_KIND, READING_KIND, IssuerAuthority
from .intervals import Interval
from .models import (
    Attestation,
    BAD_RECEIPT,
    CLASS_MISMATCH,
    Measurement,
    NOT_QUALIFIED,
    ORG_MISMATCH,
    OUTSIDE_WINDOW,
    Pending,
    ServiceOrder,
    SUSPENDED,
)
from .receipts import Keyring, ReceiptError, open_receipt

ROUTE_ESCROW = "shift_offline"
ROUTE_CALLBACK = "checked_each_reading"


@dataclass(frozen=True)
class Verdict:
    attestation: Attestation | None
    pending: Pending | None

    @property
    def ok(self) -> bool:
        return self.attestation is not None


def _fail(reading_id: str, route: str, status: str, detail: str) -> Verdict:
    return Verdict(None, Pending(reading_id, status, detail, route))


def _full_coverage(span: Interval, covered_minutes: list[int]) -> list[int]:
    """返回读数区间内未被资格覆盖的分钟（空列表表示每分钟都有资格）。"""
    covered = set(covered_minutes)
    return [m for m in span.minutes() if m not in covered]


def _decode_issuer(token: str) -> str:
    import base64
    import json

    payload_blob = token.split(".")[1]
    pad = "=" * (-len(payload_blob) % 4)
    return json.loads(base64.urlsafe_b64decode(payload_blob + pad))["iss"]


class EscrowVerifier:
    """路别一：班前完整凭据方案（机房断线也能办，托管期限不得提前）。"""

    route = ROUTE_ESCROW

    def __init__(self, order: ServiceOrder, escrow_bundle: dict, keyring: Keyring):
        if order.window is None:
            raise ValueError("托管路别必须在工单中声明收件窗口 covers")
        self.order = order
        self.window = order.window
        self.keyring = keyring
        self.escrow_id = escrow_bundle.get("escrow_id", "escrow")
        self._entries: dict[tuple[str, str], dict] = {}
        self._tokens: dict[tuple[str, str], str] = {}
        for token in escrow_bundle["sealed_holders"]:
            issuer = _decode_issuer(token)
            payload = open_receipt(token, issuer, keyring)
            if payload.get("kind") != ESCROW_KIND:
                raise ReceiptError("托管信封类型不正确")
            key = (issuer, str(payload["licence_id"]))
            self._entries[key] = payload
            self._tokens[key] = token

    def verify(self, m: Measurement) -> Verdict:
        # 1) 收件窗口：读数区间必须整体落在工单闭窗口内。
        if not self.window.contains(m.span):
            return _fail(
                m.reading_id, self.route, OUTSIDE_WINDOW,
                f"读数区间 {m.span.as_pair()} 超出收件窗口 {self.window.as_pair()}",
            )
        # 2) 机构 + 本册号码：托管条目按 (机构, 号码) 索引，跨册复用查不到。
        key = (m.issuer, m.licence_id)
        entry = self._entries.get(key)
        if entry is None:
            return _fail(
                m.reading_id, self.route, ORG_MISMATCH,
                f"托管名册中没有 {m.issuer}/{m.licence_id}，号码不得跨机构复用",
            )
        # 3) 验封：任何对机构、人员、分钟表的篡改都会在这里暴露。
        try:
            open_receipt(self._tokens[key], m.issuer, self.keyring)
        except ReceiptError as exc:
            return _fail(m.reading_id, self.route, BAD_RECEIPT, str(exc))
        # 4) 仪器类一致。
        if entry["class"] != m.instrument_class:
            return _fail(
                m.reading_id, self.route, CLASS_MISMATCH,
                f"持证仪器类 {entry['class']!r} 与读数仪器类 {m.instrument_class!r} 不一致",
            )
        # 5) 逐分钟资格：原证不覆盖的分钟不在托管表内，本班不能提前托管期限。
        missing = _full_coverage(m.span, entry["covered_minutes"])
        if missing:
            return _fail(
                m.reading_id, self.route, NOT_QUALIFIED,
                f"第 {missing} 分钟不在托管资格内（原证不覆盖，不得提前托管期限）",
            )
        return Verdict(
            Attestation(
                reading_id=m.reading_id,
                issuer=m.issuer,
                licence_id=m.licence_id,
                person=entry["person"],
                instrument_class=entry["class"],
                covered_minutes=list(m.span.minutes()),
                route=self.route,
                receipt_id=self.escrow_id,
            ),
            None,
        )


class CallbackVerifier:
    """路别二：逐单回查方案（不留长期名册，机构失联即挂起）。"""

    route = ROUTE_CALLBACK

    def __init__(self, order: ServiceOrder, authority: IssuerAuthority, keyring: Keyring):
        if order.keep_roster:
            raise ValueError("逐单回查方案不得保留人员长期名册（keep_roster 必须为 false）")
        self.order = order
        self.authority = authority
        self.keyring = keyring
        self.route = ROUTE_CALLBACK

    def verify(self, m: Measurement) -> Verdict:
        # 机构失联：新读数挂起，等恢复后回查；不拒签也不具名。
        if not self.order.issuer_online:
            return _fail(
                m.reading_id, self.route, SUSPENDED,
                f"机构 {m.issuer} 失联，读数挂起待恢复后回查",
            )
        try:
            bundle = self.authority.issue_reading_receipt(
                issuer=m.issuer,
                licence_id=m.licence_id,
                reading_id=m.reading_id,
                requested=m.span,
                # 读数在其区间末端交件；此时（含）之前到达的离岗消息都可采纳。
                now_minute=m.span.hi,
            )
        except Exception as exc:  # 册中无号码等发证侧拒绝
            return _fail(m.reading_id, self.route, NOT_QUALIFIED, str(exc))
        try:
            payload = open_receipt(bundle["token"], m.issuer, self.keyring)
        except ReceiptError as exc:
            return _fail(m.reading_id, self.route, BAD_RECEIPT, str(exc))
        if payload.get("kind") != READING_KIND:
            return _fail(m.reading_id, self.route, BAD_RECEIPT, "回执类型不正确")
        if str(payload.get("reading_id")) != m.reading_id:
            return _fail(
                m.reading_id, self.route, BAD_RECEIPT,
                "回执绑定的是另一条读数，短期回执不得转借",
            )
        if str(payload.get("licence_id")) != m.licence_id:
            return _fail(m.reading_id, self.route, ORG_MISMATCH, "回执号码与读数号码不一致")
        if payload.get("class") != m.instrument_class:
            return _fail(
                m.reading_id, self.route, CLASS_MISMATCH,
                f"持证仪器类 {payload.get('class')!r} 与读数仪器类 "
                f"{m.instrument_class!r} 不一致",
            )
        missing = _full_coverage(m.span, payload["covered_minutes"])
        if missing:
            return _fail(
                m.reading_id, self.route, NOT_QUALIFIED,
                f"第 {missing} 分钟无有效资格（可能已被提前离岗消息截断）",
            )
        return Verdict(
            Attestation(
                reading_id=m.reading_id,
                issuer=m.issuer,
                licence_id=m.licence_id,
                person=payload["person"],
                instrument_class=payload["class"],
                covered_minutes=list(m.span.minutes()),
                route=self.route,
                receipt_id=bundle["receipt_id"],
            ),
            None,
        )
