"""盘点账本：持久化的观察记录、班次门禁、视图封套与交付回条。

设计与 :mod:`duty_tape.receiver` 保持一致：

- 观察记录走只追加哈希链（``prev_hash/event_hash``），每条再附受托封条器回执；
- 已登记见闻不随换牌、退班、清空终端而消失；
- 值班表是否能在本馆投入服务，完全交给 :class:`RecoveryTerminal` 的精确
  摘要依赖判定，本账本不接受“拿旧代查询顶替新班凭证”。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from ..canonical import canonical_bytes, sha256_bytes
from ..receiver import RecoveryTerminal, RecoveryError
from ..sealer import TestSealer
from .model import (
    EVT_ARRIVAL,
    EVT_HANDOFF,
    EVT_MIX,
    EVT_PICKUP,
    EVT_SCHEDULE,
    Badge,
    Bag,
    MixSecret,
    MixerCabinet,
    Mover,
    MoverView,
    OBSERVATION_EVENTS,
)

VIEW_SCHEMA = "inventory.view/v1"
DELIVERY_SCHEMA = "inventory.delivery/v1"
GENESIS = "sha256:GENESIS"


class InventoryError(RuntimeError):
    pass


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _atomic_write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


class InventoryLedger:
    """一个分馆的盘点账本（含自己的值班磁带恢复终端状态）。"""

    def __init__(
        self,
        root: str | os.PathLike,
        *,
        library: str,
        sealer: Optional[TestSealer] = None,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self.root = Path(root)
        self.library = library
        self.clock = clock
        self.sealer = sealer or TestSealer()
        self.terminal = RecoveryTerminal(self.root / "duty-terminal", sealer=self.sealer, clock=clock)

        self.chain_path = self.root / "observations.jsonl"
        self.movers_path = self.root / "movers.json"
        self.shifts_path = self.root / "shifts.json"
        self.locker_status_path = self.root / "locker_status.json"
        self.views_dir = self.root / "views"
        self.mix_dir = self.root / "mix-secrets"
        self.delivery_dir = self.root / "delivery"
        for directory in (self.root, self.views_dir, self.mix_dir, self.delivery_dir):
            directory.mkdir(parents=True, exist_ok=True)
        if not self.chain_path.exists():
            self.chain_path.touch()
        for path, default in (
            (self.movers_path, {"movers": {}}),
            (self.shifts_path, {"shifts": {}}),
            (self.locker_status_path, {"lockers": {}}),
        ):
            if not path.exists():
                _atomic_write_json(path, default)

    # ------------------------------------------------------------- 基础持久化

    def _append_event(self, event_type: str, fields: Dict[str, Any]) -> Dict[str, Any]:
        seq = 1
        prev_hash = GENESIS
        lines = [line for line in self.chain_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if lines:
            seq = len(lines) + 1
            prev_hash = json.loads(lines[-1]).get("event_hash", prev_hash)
        event: Dict[str, Any] = {
            "event_id": f"evt-{seq:06d}",
            "schema": "inventory.observation/v1",
            "library": self.library,
            "event": event_type,
            "time": self.clock(),
            "prev_hash": prev_hash,
        }
        event.update(fields)
        # 先对不含哈希/回执的正文封条，再算哈希链，保证两种校验相互独立。
        event["receipt"] = self.sealer.seal(
            {k: v for k, v in event.items() if k not in ("event_hash",)}
        )
        event["event_hash"] = sha256_bytes(
            canonical_bytes({k: v for k, v in event.items() if k != "receipt"})
        )
        with self.chain_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        self._refresh_view(event["subject"])
        return event

    def events(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        with self.chain_path.open("r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    out.append(json.loads(line))
        return out

    def verify_chain(self) -> Dict[str, Any]:
        """重算哈希链并逐条核验封条器回执。"""
        prev_hash = GENESIS
        count = 0
        for lineno, raw in enumerate(self.chain_path.read_text(encoding="utf-8").splitlines(), 1):
            if not raw.strip():
                continue
            event = json.loads(raw)
            if event.get("prev_hash") != prev_hash:
                raise InventoryError(f"观察链 prev_hash 不一致，第 {lineno} 行")
            receipt = event.pop("receipt", None)
            claimed = event.pop("event_hash", None)
            actual = sha256_bytes(canonical_bytes(event))
            event["receipt"] = receipt
            event["event_hash"] = claimed
            if claimed != actual:
                raise InventoryError(f"观察链 event_hash 不一致，第 {lineno} 行")
            payload = self.sealer.verify(receipt)
            if payload.get("event_id") != event["event_id"]:
                raise InventoryError(f"观察回执与事件不符，第 {lineno} 行")
            prev_hash = claimed
            count += 1
        return {"events": count, "tip": prev_hash, "valid": True}

    # ------------------------------------------------------------- 搬运主体

    def register_mover(self, subject: str, display_name: str, *, authenticated: bool = True) -> Mover:
        data = _load_json(self.movers_path, {"movers": {}})
        if subject in data["movers"]:
            raise InventoryError(f"搬运主体已登记: {subject}")
        data["movers"][subject] = {
            "subject": subject,
            "display_name": display_name,
            "authenticated": authenticated,
            "badges": [],
        }
        _atomic_write_json(self.movers_path, data)
        return Mover(subject=subject, display_name=display_name, authenticated=authenticated)

    def issue_badge(self, subject: str, shift_id: str) -> Badge:
        """在本馆为某自然人的某班次签发工牌；同一人可在两馆各持一张。"""
        data = _load_json(self.movers_path, {"movers": {}})
        mover = data["movers"].get(subject)
        if mover is None:
            raise InventoryError(f"未登记的搬运主体: {subject}")
        if not mover.get("authenticated"):
            raise InventoryError(f"搬运主体尚未核身，不能发工牌: {subject}")
        shifts = _load_json(self.shifts_path, {"shifts": {}})["shifts"]
        if shift_id not in shifts:
            raise InventoryError(f"班次未在本馆登记: {shift_id}")
        if not shifts[shift_id].get("open"):
            raise InventoryError(f"班次已关闭，不能再签工牌: {shift_id}")
        # 同一自然人退牌后再领，得到不同工牌号；序号按历史发放次数累计，
        # 不随退牌归零，保证换牌后的新工牌可与旧工牌区分、见闻仍按自然人归并。
        history = mover.get("badge_history", [])
        seq = 1 + sum(1 for badge_id in history if shift_id in badge_id)
        badge_id = f"badge-{self.library}-{shift_id}-{subject}-n{seq}"
        badge = Badge(badge_id=badge_id, subject=subject, library=self.library, shift_id=shift_id)
        if badge_id not in mover["badges"]:
            mover["badges"].append(badge_id)
        history.append(badge_id)
        mover["badge_history"] = history
        _atomic_write_json(self.movers_path, data)
        return badge

    def _mover(self, subject: str) -> Dict[str, Any]:
        return _load_json(self.movers_path, {"movers": {}})["movers"].get(subject) or {}

    def _gate(self, subject: str, badge_id: str, shift_id: str) -> Dict[str, Any]:
        """统一班次门禁：核身、工牌归属、班次开放、馆别一致。"""
        mover = self._mover(subject)
        if not mover.get("authenticated"):
            raise InventoryError(f"搬运主体未核身或不存在: {subject}")
        if badge_id not in mover.get("badges", []):
            raise InventoryError(f"工牌 {badge_id} 不属于 {subject}，换牌不能冒用")
        shifts = _load_json(self.shifts_path, {"shifts": {}})["shifts"]
        shift = shifts.get(shift_id)
        if shift is None:
            raise InventoryError(f"班次不存在: {shift_id}")
        if not shift.get("open"):
            raise InventoryError(f"班次 {shift_id} 已关闭，操作必须在班次内真正办理")
        return shift

    # ------------------------------------------------------------------ 班次

    def register_shift(self, shift_id: str, *, duty_digest: str, start: str, end: str) -> Dict[str, Any]:
        """把一班钉到一份已验签值班表及其精确 lockers 依赖上。

        依赖判定复用恢复终端：缺被钉住的柜号表、被旧代 pin 阻止时，班次登记
        失败，调用方不得再用旧代查询顶替这班的盘点凭证。
        """
        duty = self.terminal.get_artifact(duty_digest)
        if duty is None:
            raise InventoryError(f"本地没有已验签值班表 {duty_digest}")
        readiness = self.terminal.readiness_for(duty)
        shifts = _load_json(self.shifts_path, {"shifts": {}})["shifts"]
        record = {
            "shift_id": shift_id,
            "library": self.library,
            "duty_digest": duty_digest,
            "duty_artifact_id": duty["artifact_id"],
            "batch": duty["header"]["batch"],
            "readiness": readiness,
            "start": start,
            "end": end,
            "open": readiness["ready"],
        }
        shifts[shift_id] = record
        _atomic_write_json(self.shifts_path, {"shifts": shifts})
        return record

    def shift_blocked_reasons(self, shift_id: str) -> List[str]:
        shifts = _load_json(self.shifts_path, {"shifts": {}})["shifts"]
        if shift_id not in shifts:
            return [f"班次未登记: {shift_id}"]
        return list(shifts[shift_id]["readiness"].get("reasons", []))

    def close_shift(self, shift_id: str) -> None:
        shifts = _load_json(self.shifts_path, {"shifts": {}})["shifts"]
        if shift_id not in shifts:
            raise InventoryError(f"班次不存在: {shift_id}")
        shifts[shift_id]["open"] = False
        _atomic_write_json(self.shifts_path, {"shifts": shifts})

    # ------------------------------------------------------------- 柜位状态

    def set_locker_status(self, locker_id: str, active: bool) -> None:
        data = _load_json(self.locker_status_path, {"lockers": {}})
        data["lockers"][locker_id] = {
            "locker_id": locker_id,
            "active": active,
            "updated_at": self.clock(),
        }
        _atomic_write_json(self.locker_status_path, data)

    def locker_active(self, locker_id: str) -> bool:
        entry = _load_json(self.locker_status_path, {"lockers": {}})["lockers"].get(locker_id)
        # 未显式登记的柜位默认可用；只有实际停用才拦截到柜。
        return True if entry is None else bool(entry.get("active"))

    # ------------------------------------------------------------- 观察操作

    def schedule(
        self,
        shift_id: str,
        subject: str,
        badge_id: str,
        *,
        person_id: str,
        bag_id: str,
    ) -> Dict[str, Any]:
        self._gate(subject, badge_id, shift_id)
        return self._append_event(
            EVT_SCHEDULE,
            {
                "subject": subject,
                "badge_id": badge_id,
                "shift_id": shift_id,
                "person_id": person_id,
                "bag_id": bag_id,
            },
        )

    def pickup(
        self,
        shift_id: str,
        subject: str,
        badge_id: str,
        *,
        person_id: str,
        bag: Bag,
    ) -> Dict[str, Any]:
        """人员段领袋：该主体见到 person -> 中间封袋号。"""
        self._gate(subject, badge_id, shift_id)
        return self._append_event(
            EVT_PICKUP,
            {
                "subject": subject,
                "badge_id": badge_id,
                "shift_id": shift_id,
                "person_id": person_id,
                "bag_id": bag.bag_id,
                "attributes": bag.public_attributes(),
            },
        )

    def handoff(
        self,
        shift_id: str,
        *,
        from_subject: str,
        from_badge: str,
        to_subject: str,
        to_badge: str,
        bag: Bag,
    ) -> List[Dict[str, Any]]:
        """移交：两侧各只登记自己那一面的回执，互不共享对方的私簿。"""
        self._gate(from_subject, from_badge, shift_id)
        self._gate(to_subject, to_badge, shift_id)
        ref = f"handoff-{shift_id}-{bag.bag_id}"
        out = [
            self._append_event(
                EVT_HANDOFF,
                {
                    "subject": from_subject,
                    "badge_id": from_badge,
                    "shift_id": shift_id,
                    "bag_id": bag.bag_id,
                    "direction": "out",
                    "counter_badge": to_badge,
                    "handoff_ref": ref,
                },
            ),
            self._append_event(
                EVT_HANDOFF,
                {
                    "subject": to_subject,
                    "badge_id": to_badge,
                    "shift_id": shift_id,
                    "bag_id": bag.bag_id,
                    "direction": "in",
                    "counter_badge": from_badge,
                    "handoff_ref": ref,
                },
            ),
        ]
        return out

    def record_mix(
        self,
        shift_id: str,
        subject: str,
        badge_id: str,
        *,
        mixer: MixerCabinet,
        bags: List[Bag],
        batch_id: str,
        permutation: Optional[Dict[str, str]] = None,
    ) -> tuple[List[Bag], MixSecret]:
        """换袋柜重编号；搬运方只拿到出柜号与公开属性，密表单独落非公开目录。"""
        self._gate(subject, badge_id, shift_id)
        mix_id = f"mix-{shift_id}-{batch_id}"
        out_bags, secret, interchangeable = mixer.mix(
            bags,
            mix_id=mix_id,
            shift_id=shift_id,
            batch_id=batch_id,
            permutation=permutation,
        )
        # 密表不进观察链、不进任何搬运视图，只供非公开核对席/验证进程读取。
        _atomic_write_json(
            self.mix_dir / f"{mix_id}.json",
            {
                "schema": "inventory.mix-secret/v1",
                "confidential": True,
                "mix_id": mix_id,
                "shift_id": shift_id,
                "batch_id": batch_id,
                "interchangeable": interchangeable,
                "permutation": secret.permutation,
                "in_to_bag": secret.in_to_bag,
            },
        )
        self._append_event(
            EVT_MIX,
            {
                "subject": subject,
                "badge_id": badge_id,
                "shift_id": shift_id,
                "batch_id": batch_id,
                "mixer_id": mixer.mixer_id,
                "interchangeable": interchangeable,
                "public_in": [
                    {"transport": b.transport_in or b.bag_id, "attributes": b.public_attributes()}
                    for b in bags
                ],
                "public_out": [
                    {"transport": b.transport_out, "attributes": b.public_attributes()}
                    for b in out_bags
                ],
            },
        )
        return out_bags, secret

    def arrival(
        self,
        shift_id: str,
        subject: str,
        badge_id: str,
        *,
        bag: Bag,
        locker_id: str,
    ) -> Dict[str, Any]:
        """库房段到柜：停用柜位直接拒收，且不产生到柜回条。"""
        self._gate(subject, badge_id, shift_id)
        if not self.locker_active(locker_id):
            raise InventoryError(f"柜位 {locker_id} 已停用，对应袋 {bag.bag_id} 无法到柜")
        transport_out = bag.transport_out or bag.bag_id
        return self._append_event(
            EVT_ARRIVAL,
            {
                "subject": subject,
                "badge_id": badge_id,
                "shift_id": shift_id,
                "bag_id": bag.bag_id,
                "transport_out": transport_out,
                "locker_id": locker_id,
                "attributes": bag.public_attributes(),
            },
        )

    # ------------------------------------------------------------------ 视图

    def _refresh_view(self, subject: str) -> None:
        observations = [e for e in self.events() if e.get("subject") == subject]
        mover = self._mover(subject)
        envelope = {
            "schema": VIEW_SCHEMA,
            "library": self.library,
            "subject": subject,
            "display_name": mover.get("display_name", subject),
            "badge_ids": list(mover.get("badges", [])),
            "observation_count": len(observations),
            "observations": observations,
        }
        envelope["view_receipt"] = self.sealer.seal(
            {k: v for k, v in envelope.items() if k != "view_receipt"}
        )
        _atomic_write_json(self.views_dir / f"{subject}.json", envelope)

    def view_path(self, subject: str) -> Path:
        return self.views_dir / f"{subject}.json"

    def load_view(self, subject: str) -> MoverView:
        path = self.view_path(subject)
        if not path.exists():
            raise InventoryError(f"主体 {subject} 没有任何已登记视图（缺失不等于从未看到）")
        envelope = _load_json(path, None)
        receipt = envelope.get("view_receipt")
        if not isinstance(receipt, dict):
            raise InventoryError(f"主体 {subject} 视图缺少封套回执")
        # 先验 MAC，再确认回执覆盖的每个封套字段与当前封套逐字段一致（回执额外
        # 带 sealer_id/mac，不参与比对）。任何对观察记录的事后改写都会失配。
        payload = self.sealer.verify(receipt)
        expected_body = {k: v for k, v in envelope.items() if k != "view_receipt"}
        for key, value in expected_body.items():
            if payload.get(key) != value:
                raise InventoryError(f"主体 {subject} 视图封套内容与回执不符，疑似被改写")
        if payload.get("observation_count") != len(envelope["observations"]):
            raise InventoryError(f"主体 {subject} 视图封套计数被改动")
        view = MoverView(subject=subject, display_name=envelope["display_name"])
        for observation in envelope["observations"]:
            view.add(observation)
        return view

    def subjects(self) -> List[str]:
        return sorted(_load_json(self.movers_path, {"movers": {}})["movers"].keys())

    def public_facts(self) -> Dict[str, Any]:
        """验收可用的公开事实：班次依赖、柜位状态、换袋公开面。"""
        return {
            "library": self.library,
            "shifts": _load_json(self.shifts_path, {"shifts": {}})["shifts"],
            "locker_status": _load_json(self.locker_status_path, {"lockers": {}})["lockers"],
            "mix_public_events": [
                {k: v for k, v in e.items() if k in ("event_id", "shift_id", "batch_id", "interchangeable", "public_in", "public_out")}
                for e in self.events()
                if e.get("event") == EVT_MIX
            ],
        }

    # ------------------------------------------------------------- 交付回条

    def complete_delivery(
        self,
        batch_id: str,
        *,
        expected: Dict[str, str],
        out_bag_by_id: Dict[str, Bag],
    ) -> Dict[str, Any]:
        """按非公开核对席掌握的真实映射核验每件袋的到柜回条。

        ``expected``: bag_id -> locker_id（真实应达柜位）。
        """
        arrivals = [e for e in self.events() if e.get("event") == EVT_ARRIVAL]
        results: Dict[str, Any] = {}
        for bag_id, locker_id in sorted(expected.items()):
            bag = out_bag_by_id[bag_id]
            transport_out = bag.transport_out or bag.bag_id
            receipt = next(
                (
                    e
                    for e in arrivals
                    if e.get("transport_out") == transport_out and e.get("locker_id") == locker_id
                ),
                None,
            )
            results[bag_id] = {
                "expected_locker": locker_id,
                "delivered": receipt is not None,
                "arrival_event_id": receipt.get("event_id") if receipt else None,
                "locker_active": self.locker_active(locker_id),
            }
        record = {
            "schema": DELIVERY_SCHEMA,
            "library": self.library,
            "batch_id": batch_id,
            "all_delivered": all(r["delivered"] for r in results.values()),
            "results": results,
        }
        record["delivery_receipt"] = self.sealer.seal(
            {k: v for k, v in record.items() if k != "delivery_receipt"}
        )
        _atomic_write_json(self.delivery_dir / f"{batch_id}.json", record)
        return record

    def load_delivery(self, batch_id: str) -> Dict[str, Any]:
        """读回并核验交付回条：MAC 合法且回执覆盖字段与落盘内容逐字段一致。"""
        path = self.delivery_dir / f"{batch_id}.json"
        if not path.exists():
            raise InventoryError(f"批次 {batch_id} 没有交付回条")
        record = _load_json(path, None)
        receipt = record.get("delivery_receipt")
        if not isinstance(receipt, dict):
            raise InventoryError(f"批次 {batch_id} 交付回条缺失")
        payload = self.sealer.verify(receipt)
        for key, value in record.items():
            if key == "delivery_receipt":
                continue
            if payload.get(key) != value:
                raise InventoryError(f"批次 {batch_id} 交付回条内容与回执不符，疑似被改写")
        return record


__all__ = [
    "InventoryError",
    "InventoryLedger",
    "OBSERVATION_EVENTS",
    "RecoveryError",
]
