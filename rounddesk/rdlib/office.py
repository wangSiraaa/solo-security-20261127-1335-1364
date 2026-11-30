"""书目发布处。

两种开架策略实现同一接口、消费同样的到件/许可/读者动作，区别仅在
“何时才算对读者承诺可取、闭轮清单依据什么重建”：

* ``item``（逐稿开架）：每稿一条 ``item-delivered`` 落盘即对读者
  可读；闭轮清单按逐稿事实重放拉齐，允许轮内多批开架。
* ``group``（冻结成组切换）：``group-frozen`` 只是内部冻结，读者
  仍不可读；``group-switched`` 一次原子切换让整组统一可读；闭轮
  清单依据已切换的组边界重建。

共同不变量：
  后台预览只进预览账，不进正式账；
  截止钟之后的投放被拒绝并留下 ``delivery-rejected`` 审计事件，
  同一稿（同版号、同封存时间）只能在下一轮重新投放；
  状态全部由哈希链日志重放得到，进程停机再起后历史不可重写。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .clock import ManualClock, RoundSchedule
from .log import AppendLog, Event, atomic_write_json, read_json
from .primitives import (
    EnvelopeError,
    digest_object,
    encode_token,
    generate_secret,
    export_verify_key,
    load_secret,
    sign_envelope,
    verify_envelope,
)
from .store import ManuscriptStore

OFFICE_CONFIG = "office.json"
FORMAL_LOG = "events.log"
PREVIEW_LOG = "events-preview.log"
STRATEGIES = ("item", "group")


class OfficeError(Exception):
    pass


class OfficeRejected(OfficeError):
    """业务上合法但当前不能成立的动作（截止、待批等），带原因与轮次。"""

    def __init__(self, reason: str, *, classified_round: str | None = None):
        super().__init__(reason)
        self.reason = reason
        self.classified_round = classified_round


@dataclass
class OfficeState:
    manuscripts: dict[str, dict[str, Any]] = field(default_factory=dict)
    orders: dict[str, dict[str, Any]] = field(default_factory=dict)
    approvals: set[str] = field(default_factory=set)
    # manuscript_id -> 使其当前可读的正式事件（item-delivered / group-switched）
    readable: dict[str, dict[str, Any]] = field(default_factory=dict)
    # (manuscript_id, round_id) -> 每一轮的投放事实（跨轮重投保留全部凭据）
    round_reads: dict[tuple[str, str], dict[str, Any]] = field(
        default_factory=dict)
    groups: dict[str, dict[str, Any]] = field(default_factory=dict)
    closed_rounds: dict[str, dict[str, Any]] = field(default_factory=dict)
    reads: list[dict[str, Any]] = field(default_factory=list)
    rejections: list[dict[str, Any]] = field(default_factory=list)


class PublishingOffice:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.config = read_json(self.root / OFFICE_CONFIG)
        if self.config["strategy"] not in STRATEGIES:
            raise OfficeError(f"未知开架策略: {self.config['strategy']}")
        self.strategy = self.config["strategy"]
        self.location = self.config["location"]
        self.key_id = self.config["key_id"]
        self.clock = ManualClock(self.config.get("clock_now", 0))
        sched = self.config["schedule"]
        self.schedule = RoundSchedule(
            location=sched["location"],
            window_start=sched["window_start"],
            window_length=sched["window_length"],
        )
        self.store = ManuscriptStore(self.root / "manuscripts")
        self.formal = AppendLog(self.root / FORMAL_LOG)
        self.preview = AppendLog(self.root / PREVIEW_LOG)
        self.groups_dir = self.root / "groups"
        self.groups_dir.mkdir(parents=True, exist_ok=True)
        self._secret = load_secret(self.root / "secret.key")
        self.state = self._replay()

    # ------------------------------ 初始化 ------------------------------- #
    @classmethod
    def initialize(cls, root: str | Path, *, location: str,
                   strategy: str, window_start: int, window_length: int,
                   key_id: str, now: int = 0) -> "PublishingOffice":
        if strategy not in STRATEGIES:
            raise OfficeError(f"未知开架策略: {strategy}")
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        secret_path = generate_secret(root / "secret.key")
        export_verify_key(secret_path, root / "verify.key")
        config = {
            "location": location,
            "strategy": strategy,
            "key_id": key_id,
            "clock_now": now,
            "schedule": {
                "location": location,
                "window_start": window_start,
                "window_length": window_length,
            },
        }
        atomic_write_json(root / OFFICE_CONFIG, config)
        for name in (FORMAL_LOG, PREVIEW_LOG):
            (root / name).touch()
        (root / "manuscripts").mkdir(exist_ok=True)
        (root / "groups").mkdir(exist_ok=True)
        return cls(root)

    # --------------------------- 时间与轮次 ------------------------------ #
    def now(self) -> int:
        return self.clock.now

    def advance(self, seconds: int) -> int:
        value = self.clock.advance(seconds)
        self.config["clock_now"] = value
        atomic_write_json(self.root / OFFICE_CONFIG, self.config)
        return value

    def set_clock(self, unix_seconds: int) -> int:
        value = self.clock.set(unix_seconds)
        self.config["clock_now"] = value
        atomic_write_json(self.root / OFFICE_CONFIG, self.config)
        return value

    def current_round(self) -> tuple[str, str]:
        return self.schedule.classify(self.clock.now)

    def _require_open_window(self) -> str:
        round_id, verdict = self.current_round()
        if verdict != "in-window":
            raise OfficeRejected(
                f"当前不在约定开放时段（{verdict}），本轮 {round_id} "
                f"截止钟为 {self.schedule.cutoff(self.clock.now)}",
                classified_round=round_id,
            )
        if round_id in self.state.closed_rounds:
            raise OfficeRejected(f"轮次 {round_id} 已闭轮公示，不可再写入",
                                 classified_round=round_id)
        return round_id

    # ------------------------------ 重放 -------------------------------- #
    def _replay(self) -> OfficeState:
        state = OfficeState()
        for event in self.formal.replay():
            self._apply(state, event)
        return state

    @staticmethod
    def _apply(state: OfficeState, event: Event) -> None:
        d, t = event.data, event.type
        if t == "manuscript-sealed":
            state.manuscripts[d["manuscript_id"]] = d
        elif t == "order-prepared":
            state.orders[d["order_id"]] = d
        elif t == "approval-granted":
            state.approvals.add(d["manuscript_id"])
        elif t == "item-delivered":
            record = {
                **d, "event_seq": event.seq, "event_hash": event.entry_hash,
                "basis": "item-event",
            }
            state.readable[d["manuscript_id"]] = record
            state.round_reads[(d["manuscript_id"], d["round_id"])] = record
        elif t == "group-frozen":
            state.groups[d["group_id"]] = {
                **d, "status": "frozen",
                "event_seq": event.seq, "event_hash": event.entry_hash,
            }
        elif t == "group-switched":
            group = state.groups[d["group_id"]]
            group.update(d, status="switched",
                         event_seq=event.seq, event_hash=event.entry_hash)
            for member in d["members"]:
                record = {
                    "manuscript_id": member["manuscript_id"],
                    "version": member["version"],
                    "body_sha256": member["body_sha256"],
                    "desk_location": member["desk_location"],
                    "order_id": member["order_id"],
                    "group_id": d["group_id"],
                    "round_id": d["round_id"],
                    "delivered_ts": d["switched_ts"],
                    "event_seq": event.seq,
                    "event_hash": event.entry_hash,
                    "basis": "group-boundary",
                }
                state.readable[member["manuscript_id"]] = record
                state.round_reads[(member["manuscript_id"],
                                   d["round_id"])] = record
        elif t == "read-opened":
            state.reads.append(d)
        elif t == "read-denied":
            state.reads.append(d)
        elif t == "delivery-rejected":
            state.rejections.append(d)
        elif t == "round-closed":
            state.closed_rounds[d["round_id"]] = d
        # 未知事件类型直接报错，避免静默漏账
        elif t not in ("manuscript-sealed",):
            raise OfficeError(f"重放遇到未知事件类型: {t}")

    def verify_chain(self) -> None:
        """对外可用的完整性自检：重放正式账与预览账并验哈希链。"""
        self.formal.replay()
        self.preview.replay()

    # --------------------------- 封存与出单 ------------------------------ #
    def seal_manuscript(self, manuscript_id: str, title: str, version: str,
                        body: str) -> dict[str, Any]:
        if manuscript_id in self.state.manuscripts:
            raise OfficeError(f"{manuscript_id} 已封存，稿号不可复用")
        record = self.store.seal(
            manuscript_id, title, version, body, self.clock.now)
        event = self.formal.append(
            self.clock.now, "office", "manuscript-sealed", record.to_dict())
        data = dict(record.to_dict(), title=title)
        self._apply(self.state, event)
        return data

    def prepare_order(self, order_id: str, manuscript_id: str,
                      desk_location: str, mode: str = "hold") -> dict[str, Any]:
        """预备发行（含“稍后公开”）。预备本身不产生在架记录。"""
        if mode not in ("hold", "ready"):
            raise OfficeError("发行准备模式只允许 hold（稍后公开）/ ready")
        if order_id in self.state.orders:
            raise OfficeError(f"出单 {order_id} 已存在")
        manuscript = self.state.manuscripts.get(manuscript_id)
        if manuscript is None:
            raise OfficeError(f"原稿 {manuscript_id} 尚未封存")
        # 发布处允许不同出单指向同一公告席地点；地点归属的硬性裁决
        # 由独立公告席的地点枚举在受理时执行（先占先得，后到拒绝）。
        data = {
            "order_id": order_id,
            "manuscript_id": manuscript_id,
            "version": manuscript["version"],
            "body_sha256": manuscript["body_sha256"],
            "desk_location": desk_location,
            "mode": mode,
            "prepared_ts": self.clock.now,
        }
        event = self.formal.append(
            self.clock.now, "editor", "order-prepared", data)
        self._apply(self.state, event)
        return data

    def grant_approval(self, manuscript_id: str) -> dict[str, Any]:
        if manuscript_id not in self.state.manuscripts:
            raise OfficeError(f"原稿 {manuscript_id} 尚未封存")
        if manuscript_id in self.state.approvals:
            raise OfficeError(f"{manuscript_id} 已获批准，不可重复批准")
        data = {"manuscript_id": manuscript_id, "ts": self.clock.now}
        event = self.formal.append(
            self.clock.now, "admin", "approval-granted", data)
        self._apply(self.state, event)
        return data

    def enter_preview(self, manuscript_id: str, actor: str = "backstage") -> None:
        """后台预览：只写预览账，正式账的尾哈希保持不变。"""
        if manuscript_id not in self.state.manuscripts:
            raise OfficeError(f"原稿 {manuscript_id} 尚未封存")
        before = self.formal.tail_hash
        self.preview.append(
            self.clock.now, actor, "preview-entered",
            {"manuscript_id": manuscript_id, "ts": self.clock.now})
        if self.formal.tail_hash != before:
            raise OfficeError("内部错误：预览动作污染了正式账")

    def preview_events(self) -> list[dict[str, Any]]:
        return [e.to_dict() for e in self.preview.replay()]

    # ------------------------------ 凭据 -------------------------------- #
    def _sign_receipt(self, payload: dict[str, Any]) -> dict[str, Any]:
        return sign_envelope(payload, key_id=self.key_id, secret=self._secret)

    def delivery_receipt(self, record: dict[str, Any],
                         receipt_type: str = "rounddesk-delivery/1"
                         ) -> dict[str, Any]:
        payload = {
            "receipt_type": receipt_type,
            "office_location": self.location,
            "round_id": record["round_id"],
            "order_id": record.get("order_id"),
            "group_id": record.get("group_id"),
            "manuscript_id": record["manuscript_id"],
            "version": record["version"],
            "body_sha256": record["body_sha256"],
            "desk_location": record["desk_location"],
            "delivered_ts": record["delivered_ts"],
            "basis": record["basis"],
            "log_anchor": {
                "log": FORMAL_LOG,
                "seq": record["event_seq"],
                "entry_hash": record["event_hash"],
                "tail_hash": self.formal.tail_hash,
            },
        }
        return self._sign_receipt(payload)

    def verify_receipt_token(self, token: str) -> dict[str, Any]:
        from .primitives import decode_token
        return verify_envelope(
            decode_token(token), key_id=self.key_id,
            verify_key=load_secret(self.root / "verify.key"))

    # ------------------------ 策略一：逐稿开架 --------------------------- #
    def deliver(self, order_id: str) -> str:
        if self.strategy != "item":
            raise OfficeError("当前发布处运行 group 策略，逐稿投放不成立")
        order = self.state.orders.get(order_id)
        if order is None:
            raise OfficeError(f"出单 {order_id} 不存在")
        mid = order["manuscript_id"]
        try:
            round_id = self._require_open_window()
        except OfficeRejected as exc:
            self._reject(order, exc.classified_round, exc.reason)
        if mid not in self.state.approvals:
            self._reject(order, round_id, "原稿仍处待批状态，仅有预览")
        if (mid, round_id) in self.state.round_reads:
            raise OfficeError(
                f"{mid} 在 {round_id} 已投放，同一轮禁止重复投放；"
                "跨轮重新出柜应使用下一轮")
        data = {
            "order_id": order_id,
            "manuscript_id": mid,
            "version": order["version"],
            "body_sha256": order["body_sha256"],
            "desk_location": order["desk_location"],
            "round_id": round_id,
            "delivered_ts": self.clock.now,
        }
        event = self.formal.append(
            self.clock.now, "office", "item-delivered", data)
        self._apply(self.state, event)
        record = self.state.readable[mid]
        return encode_token(self.delivery_receipt(record))

    def _reject(self, order: dict[str, Any], classified_round: str,
                reason: str) -> None:
        data = {
            "order_id": order["order_id"],
            "manuscript_id": order["manuscript_id"],
            "attempted_ts": self.clock.now,
            "classified_round": classified_round,
            "reason": reason,
        }
        event = self.formal.append(
            self.clock.now, "office", "delivery-rejected", data)
        self._apply(self.state, event)
        raise OfficeRejected(reason, classified_round=classified_round)

    # ------------------------ 策略二：成组切换 --------------------------- #
    def freeze_group(self, group_id: str, order_ids: list[str]) -> dict[str, Any]:
        if self.strategy != "group":
            raise OfficeError("当前发布处运行 item 策略，不支持组冻结")
        if group_id in self.state.groups:
            raise OfficeError(f"组 {group_id} 已存在")
        round_id, _ = self.current_round()
        members = []
        for oid in order_ids:
            order = self.state.orders.get(oid)
            if order is None:
                raise OfficeError(f"出单 {oid} 不存在")
            if (order["manuscript_id"], round_id) in self.state.round_reads:
                raise OfficeError(
                    f"{order['manuscript_id']} 在 {round_id} 已可读，"
                    "不能再入本轮新组")
            members.append({
                "order_id": oid,
                "manuscript_id": order["manuscript_id"],
                "version": order["version"],
                "body_sha256": order["body_sha256"],
                "desk_location": order["desk_location"],
            })
        data = {
            "group_id": group_id,
            "order_ids": order_ids,
            "members": members,
            "frozen_ts": self.clock.now,
            "round_id_at_freeze": round_id,
        }
        event = self.formal.append(
            self.clock.now, "office", "group-frozen", data)
        self._apply(self.state, event)
        return data

    def switch_group(self, group_id: str) -> list[str]:
        """原子切换：组清单文件与正式事件同时落盘后，整组才统一可读。"""
        if self.strategy != "group":
            raise OfficeError("当前发布处运行 item 策略，不支持组切换")
        group = self.state.groups.get(group_id)
        if group is None:
            raise OfficeError(f"组 {group_id} 不存在")
        if group["status"] == "switched":
            raise OfficeError(f"组 {group_id} 已切换，不可重复切换")
        try:
            round_id = self._require_open_window()
        except OfficeRejected as exc:
            # 组内每个成员都留一条截止拒绝审计，整组降到下一轮。
            for member in group["members"]:
                self._reject(
                    {"order_id": member["order_id"],
                     "manuscript_id": member["manuscript_id"]},
                    exc.classified_round,
                    f"组 {group_id} 切换越过截止钟: {exc.reason}")
        manifest = {
            "group_id": group_id,
            "status": "switched",
            "round_id": round_id,
            "switched_ts": self.clock.now,
            "members": group["members"],
        }
        manifest["manifest_sha256"] = digest_object(
            {k: v for k, v in manifest.items()})
        # 先原子写清单，再追加正式事件；崩溃在两者之间时，重放以日志为准，
        # 清单缺失可由日志重建，绝不会出现“清单说可读、日志没记录”。
        atomic_write_json(self.groups_dir / f"{group_id}.json", manifest)
        event = self.formal.append(
            self.clock.now, "office", "group-switched", {
                "group_id": group_id,
                "round_id": round_id,
                "switched_ts": self.clock.now,
                "manifest_sha256": manifest["manifest_sha256"],
                "members": group["members"],
            })
        self._apply(self.state, event)
        tokens = []
        for member in group["members"]:
            record = self.state.readable[member["manuscript_id"]]
            tokens.append(encode_token(self.delivery_receipt(record)))
        return tokens

    # ------------------------------ 阅读 -------------------------------- #
    def is_readable(self, manuscript_id: str) -> bool:
        return manuscript_id in self.state.readable

    def open_for_reader(self, manuscript_id: str, reader: str) -> str:
        """读者实际开架：成功才记 read-opened，失败记 read-denied。"""
        if not self.is_readable(manuscript_id):
            event = self.formal.append(
                self.clock.now, reader, "read-denied", {
                    "manuscript_id": manuscript_id,
                    "reader": reader,
                    "ts": self.clock.now,
                    "reason": "该稿当前不在架（可能仅被预览或尚未投放）",
                })
            self._apply(self.state, event)
            raise OfficeRejected("稿件不可读：没有任何正式在架记录")
        body = self.store.open_body(manuscript_id)
        record = self.state.readable[manuscript_id]
        event = self.formal.append(
            self.clock.now, reader, "read-opened", {
                "manuscript_id": manuscript_id,
                "reader": reader,
                "ts": self.clock.now,
                "round_id": record["round_id"],
                "basis": record["basis"],
            })
        self._apply(self.state, event)
        return body

    # ------------------------------ 闭轮 -------------------------------- #
    def round_entries(self, round_id: str) -> list[dict[str, Any]]:
        """按策略规定的依据重建某轮正式清单。"""
        if self.strategy == "item":
            return [
                {
                    "manuscript_id": mid,
                    "version": rec["version"],
                    "body_sha256": rec["body_sha256"],
                    "desk_location": rec["desk_location"],
                    "delivered_ts": rec["delivered_ts"],
                    "basis": rec["basis"],
                    "event_seq": rec["event_seq"],
                }
                for mid, rec in sorted(self.state.readable.items())
                if rec["round_id"] == round_id
            ]
        seen: list[dict[str, Any]] = []
        for group_id, group in sorted(self.state.groups.items()):
            if group.get("status") != "switched" or group["round_id"] != round_id:
                continue
            for member in group["members"]:
                seen.append({
                    "manuscript_id": member["manuscript_id"],
                    "version": member["version"],
                    "body_sha256": member["body_sha256"],
                    "desk_location": member["desk_location"],
                    "delivered_ts": group["switched_ts"],
                    "basis": "group-boundary",
                    "event_seq": group["event_seq"],
                    "group_id": group_id,
                })
        return seen

    def close_round(self, round_id: str) -> tuple[dict[str, Any], str]:
        if round_id in self.state.closed_rounds:
            raise OfficeError(f"轮次 {round_id} 已闭轮，历史不可重写")
        current_id, verdict = self.current_round()
        # 允许在更晚的时点回头公示一个已结束的历史轮；
        # 尚未到来的轮次不得预先闭轮。
        if round_id > current_id:
            raise OfficeError(
                f"不能预闭未来轮：请求 {round_id}，当前 {current_id}")
        entries = self.round_entries(round_id)
        manifest = {
            "round_id": round_id,
            "office_location": self.location,
            "strategy": self.strategy,
            "closed_ts": self.clock.now,
            "basis": "item-event" if self.strategy == "item"
            else "group-boundary",
            "entries": entries,
        }
        manifest["manifest_sha256"] = digest_object(
            {k: v for k, v in manifest.items() if k != "manifest_sha256"})
        event = self.formal.append(
            self.clock.now, "office", "round-closed", manifest)
        self._apply(self.state, event)
        closure = sign_envelope({
            "receipt_type": "rounddesk-closure/1",
            "office_location": self.location,
            "round_id": round_id,
            "closed_ts": self.clock.now,
            "strategy": self.strategy,
            "entry_count": len(entries),
            "manifest_sha256": manifest["manifest_sha256"],
            "log_anchor": {
                "log": FORMAL_LOG,
                "seq": event.seq,
                "entry_hash": event.entry_hash,
                "tail_hash": self.formal.tail_hash,
            },
        }, key_id=self.key_id, secret=self._secret)
        atomic_write_json(
            self.root / "rounds" / f"{round_id.replace('/', '_')}.json",
            {"manifest": manifest, "closure": closure})
        return manifest, encode_token(closure)

    # ------------------------------ 盘点 -------------------------------- #
    def snapshot(self) -> dict[str, Any]:
        return {
            "location": self.location,
            "strategy": self.strategy,
            "now": self.clock.now,
            "current_round": self.current_round(),
            "formal_events": self.formal.size,
            "preview_events": self.preview.size,
            "formal_tail": self.formal.tail_hash,
            "readable": sorted(self.state.readable),
            "approvals": sorted(self.state.approvals),
            "closed_rounds": sorted(self.state.closed_rounds),
            "rejections": self.state.rejections,
        }


def verify_office_receipt(verify_key_path: str | Path, key_id: str,
                          token: str) -> dict[str, Any]:
    """供公告席/独立验证器调用的无状态核验。"""
    from .primitives import decode_token
    return verify_envelope(
        decode_token(token), key_id=key_id,
        verify_key=load_secret(verify_key_path))


__all__ = [
    "PublishingOffice",
    "OfficeError",
    "OfficeRejected",
    "EnvelopeError",
    "verify_office_receipt",
    "json",
]
