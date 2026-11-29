"""保全链事件与追加式台账。

一条链对应一只内瓶，从采样岗的起点凭证（genesis）开始，之后每次移架、
换外套、分装、复核入库都追加一条事件。每条事件 :class:`CustodyEvent` 分
两层：

* ``body`` —— 业务载荷（事件类型、内瓶身份、位置、测量等）；
* 链元数据 —— 链内序号 ``seq``、前一条事件的 ``event_id``（``prev_hash``）
  与本条自身的 ``event_id``。``event_id`` 是对 ``body`` 的 SHA256，放在
  ``body`` 之外，因此没有自指问题；对 ``body`` 任一字段的事后篡改都会让
  复算哈希与落账 ``event_id`` 不符。

参与方签名覆盖 **body + 链元数据** 的整体，由实际执行动作的一方（移架为
出/入双方、换外套为保管点、入库为复核室）用各自密钥签名。全程携带内瓶的
``bottle_id`` 与 ``content_fp``；外套标签 ``jacket_label`` 只是被记录的显
示字段，从不参与身份判定。

台账只负责“如实记账 + 哈希链完整”，**是否构成可接收的保全依据**由
:mod:`custodychain.verify` 的两条证据路线独立判断。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import List, Optional

from .crypto import canon, mac


def event_hash(body: dict) -> str:
    """事件自身哈希：对业务载荷 body 的规范化形式求 SHA256。"""
    return hashlib.sha256(canon(body)).hexdigest()


# 事件类型常量
GENESIS = "genesis"                 # 采样岗起点凭证
TRANSFER = "transfer"               # 保管点之间移架（出库->实收）
RELABEL = "relabel"                 # 普通班次更换外套（内瓶不换）
SUBDIVIDE = "subdivide"             # 已声明分装：派生子样件
INTAKE = "intake"                   # 复核室见证入库


@dataclass
class CustodyEvent:
    """一条已签名的保全事件。

    ``body`` 是业务载荷；``seq/prev_hash/event_id`` 是链元数据；签名覆盖
    body 与链元数据的整体（见 :meth:`signed_obj`）。
    """

    body: dict
    seq: int
    prev_hash: Optional[str]
    event_id: str
    tag: str                                  # 主责方签名
    signer: str
    counter_tag: Optional[str] = None         # 移架接收站副签
    counter_signer: Optional[str] = None

    def signed_obj(self) -> dict:
        """签名/验签覆盖的完整对象（body + 链元数据，不含签名本身）。"""
        return {
            "body": self.body,
            "seq": self.seq,
            "prev_hash": self.prev_hash,
            "event_id": self.event_id,
        }

    @property
    def payload(self) -> dict:
        """兼容旧调用：以扁平 dict 形式访问业务字段。"""
        return self.body

    @property
    def kind(self) -> str:
        return self.body["kind"]

    def as_dict(self) -> dict:
        d = self.signed_obj()
        d["tag"] = self.tag
        d["signer"] = self.signer
        if self.counter_tag is not None:
            d["counter_tag"] = self.counter_tag
            d["counter_signer"] = self.counter_signer
        return d


class CustodyLedger:
    """一只内瓶的追加式保全台账。"""

    def __init__(self, bottle_id: str) -> None:
        self.bottle_id = bottle_id
        self.events: List[CustodyEvent] = []

    # ---- 链内助手 --------------------------------------------------------
    def _head_id(self) -> Optional[str]:
        return self.events[-1].event_id if self.events else None

    def _next_seq(self) -> int:
        return len(self.events)

    def _append(self, body: dict, signer: str, key: bytes,
                counter_signer: Optional[str] = None, counter_key: Optional[bytes] = None) -> CustodyEvent:
        seq = self._next_seq()
        prev_hash = self._head_id()
        eid = event_hash(body)
        proto = CustodyEvent(body, seq, prev_hash, eid, tag="", signer=signer)
        tag = mac(key, proto.signed_obj())
        counter_tag = (
            mac(counter_key, proto.signed_obj()) if counter_signer is not None else None
        )
        ev = CustodyEvent(body, seq, prev_hash, eid, tag, signer, counter_tag, counter_signer)
        self.events.append(ev)
        return ev

    # ---- 1. 采样岗起点凭证 ----------------------------------------------
    def log_genesis(self, *, station: str, key: bytes, nonce: str,
                    bottle_id: str, content_fp: str, jacket_label: str,
                    physical_home: str, calibration_path: str,
                    measurement: dict) -> CustodyEvent:
        """登记“某个测量对应首次交存实体”的起点凭证。

        仓库实有点名（physical_home）、物理归属（bottle_id/content_fp）、
        标定路径（calibration_path）三者齐全；测量记录原样封进凭证，避免
        之后被无声替换成同一探头对别的瓶的另一份测量。
        """
        body = {
            "kind": GENESIS,
            "nonce": nonce,
            "bottle_id": bottle_id,
            "content_fp": content_fp,
            "jacket_label": jacket_label,
            "physical_home": physical_home,
            "calibration_path": calibration_path,
            "measurement": dict(measurement),
        }
        return self._append(body, station, key)

    # ---- 2. 移架：出库站 -> 下一站实收 -----------------------------------
    def log_transfer(self, *, nonce: str, bottle_id: str, content_fp: str,
                     jacket_label: str, sender: str, sender_key: bytes,
                     receiver: str, receiver_key: bytes,
                     from_location: str, to_location: str,
                     seal_id: Optional[str] = None) -> CustodyEvent:
        """一次移架交接。出库与实收由两方在同一条事件上分别签名关联。"""
        body = {
            "kind": TRANSFER,
            "nonce": nonce,
            "bottle_id": bottle_id,
            "content_fp": content_fp,
            "jacket_label": jacket_label,
            "sender": sender,
            "receiver": receiver,
            "from_location": from_location,
            "to_location": to_location,
            "seal_id": seal_id,
        }
        return self._append(body, sender, sender_key, receiver, receiver_key)

    # ---- 3. 普通班次更换外套（内瓶不换）---------------------------------
    def log_relabel(self, *, nonce: str, custodian: str, custodian_key: bytes,
                    bottle_id: str, content_fp: str,
                    old_label: str, new_label: str,
                    seal_id: Optional[str] = None) -> CustodyEvent:
        """换外套：明确写下内容指纹不变，作为“没有更换内瓶”的自证。"""
        body = {
            "kind": RELABEL,
            "nonce": nonce,
            "custodian": custodian,
            "bottle_id": bottle_id,
            "content_fp": content_fp,
            "old_label": old_label,
            "new_label": new_label,
            "seal_id": seal_id,
        }
        return self._append(body, custodian, custodian_key)

    # ---- 4. 已声明分装：派生子样件（不得静默指向另一件）------------------
    def log_subdivide(self, *, nonce: str, custodian: str, custodian_key: bytes,
                      parent_bottle_id: str, parent_fp: str,
                      child_bottle_id: str, child_fp: str,
                      child_jacket_label: str) -> CustodyEvent:
        """分装声明：子单的起点显式引用父实体，链可追溯。"""
        body = {
            "kind": SUBDIVIDE,
            "nonce": nonce,
            "custodian": custodian,
            "parent_bottle_id": parent_bottle_id,
            "parent_fp": parent_fp,
            "child_bottle_id": child_bottle_id,
            "child_fp": child_fp,
            "child_jacket_label": child_jacket_label,
        }
        return self._append(body, custodian, custodian_key)

    # ---- 5. 复核室见证入库 -----------------------------------------------
    def log_intake(self, *, nonce: str, room: str, room_key: bytes,
                   bottle_id: str, content_fp: str, cabinet: str,
                   holder: str, retention_until: str,
                   from_location: str) -> CustodyEvent:
        """复核室拿真正的凭证办理限制访问的见证入库。

        ``from_location`` 记录入库前最后一站的真实位置，复核室据此把“实
        收”同前一站的“出库”关联。
        """
        body = {
            "kind": INTAKE,
            "nonce": nonce,
            "room": room,
            "bottle_id": bottle_id,
            "content_fp": content_fp,
            "cabinet": cabinet,
            "holder": holder,
            "retention_until": retention_until,
            "from_location": from_location,
        }
        return self._append(body, room, room_key)

    # ---- 只读视图 --------------------------------------------------------
    def labels_seen(self) -> List[str]:
        """链上出现过的全部外套标签（说明标签可变，身份不变）。"""
        out: List[str] = []
        for ev in self.events:
            p = ev.body
            if "jacket_label" in p:
                out.append(p["jacket_label"])
            elif p["kind"] == SUBDIVIDE:
                out.append(p["child_jacket_label"])
        return out

    def verify_hash_chain(self) -> Optional[str]:
        """检查序号连续、前向链接，并复算每条事件自身的 ``event_id``。

        任一事件 body（含链首）被事后篡改，其复算哈希就与落账 ``event_id``
        不符；改非首事件还会同时使下一条的 ``prev_hash`` 断链。返回
        ``None`` 表示完整，否则给出原因。
        """
        prev: Optional[str] = None
        for i, ev in enumerate(self.events):
            if ev.seq != i:
                return f"seq 不连续: 期望 {i} 实得 {ev.seq}"
            if ev.prev_hash != prev:
                return f"事件 {i} 的 prev_hash 断链"
            if event_hash(ev.body) != ev.event_id:
                return f"事件 {i} 的 event_id 与 body 不符（body 被篡改）"
            prev = ev.event_id
        return None
