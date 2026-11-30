"""独立公告席。

公告席与发布处在物理与权限上完全分立：

* 自有地点、自有轮次钟（开放时段可与发布处不同）；
* 只信任“接收范围”内的发布处核验钥（带外分发，不能自己签发投放凭据）；
* 只凭**投放凭据信封 + 实见正文摘要**办理公告，不采信任何口头说明；
* 公告是公告席自己签发的新信封，标注本属本轮 / 另属后轮 / 无从确认；
* 取阅授权按地点逐条授予与撤销；撤销后原投放凭据仍验得真，
  但观察员取不到正文——凭据为真 ≠ 此刻有权取阅。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .clock import ManualClock, RoundSchedule
from .log import AppendLog, atomic_write_json, read_json
from .primitives import (
    EnvelopeError,
    decode_token,
    digest_text,
    encode_token,
    generate_secret,
    load_secret,
    sign_envelope,
    verify_envelope,
)
from .store import LocationRegistry, StoreError

DESK_CONFIG = "desk.json"
DESK_LOG = "desk-events.log"

LABEL_CURRENT = "本属本轮"
LABEL_LATER = "另属后轮"
LABEL_UNKNOWN = "无从确认"


class DeskError(Exception):
    pass


class DeskRejected(DeskError):
    def __init__(self, reason: str, *, label: str = LABEL_UNKNOWN):
        super().__init__(reason)
        self.reason = reason
        self.label = label


class AnnouncementDesk:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.config = read_json(self.root / DESK_CONFIG)
        self.location = self.config["location"]
        self.key_id = self.config["key_id"]
        self.clock = ManualClock(self.config.get("clock_now", 0))
        sched = self.config["schedule"]
        self.schedule = RoundSchedule(
            location=sched["location"],
            window_start=sched["window_start"],
            window_length=sched["window_length"],
        )
        self.trust: dict[str, str] = self.config["trusted_offices"]
        self.log = AppendLog(self.root / DESK_LOG)
        self.locations = LocationRegistry(self.root / "locations.json")
        self.inbox = self.root / "inbox"
        self.ann_dir = self.root / "announcements"
        self.grant_dir = self.root / "grants"
        for d in (self.inbox, self.ann_dir, self.grant_dir):
            d.mkdir(parents=True, exist_ok=True)
        self._secret = load_secret(self.root / "desk-secret.key")
        self._ingested: dict[str, dict[str, Any]] = {}
        self._announcements: dict[str, dict[str, Any]] = {}
        self._grants: dict[str, dict[str, Any]] = {}
        self._denials: list[dict[str, Any]] = []
        self._replay()

    # ------------------------------ 初始化 ------------------------------- #
    @classmethod
    def initialize(cls, root: str | Path, *, location: str, key_id: str,
                   window_start: int, window_length: int,
                   trusted_offices: dict[str, str],
                   now: int = 0) -> "AnnouncementDesk":
        """``trusted_offices``: {发布处 key_id: 核验钥路径}（带外复制）。"""
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        secret_path = generate_secret(root / "desk-secret.key")
        export_target = root / "desk-verify.key"
        export_target.write_bytes(secret_path.read_bytes())
        export_target.chmod(0o644)
        trust = {}
        for kid, key_path in trusted_offices.items():
            target = root / "trust" / f"{kid}.key"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(Path(key_path).read_bytes())
            target.chmod(0o644)
            trust[kid] = str(target.relative_to(root))
        config = {
            "location": location,
            "key_id": key_id,
            "clock_now": now,
            "schedule": {
                "location": location,
                "window_start": window_start,
                "window_length": window_length,
            },
            "trusted_offices": trust,
        }
        atomic_write_json(root / DESK_CONFIG, config)
        (root / DESK_LOG).touch()
        return cls(root)

    # --------------------------- 时间与轮次 ------------------------------ #
    def now(self) -> int:
        return self.clock.now

    def advance(self, seconds: int) -> int:
        value = self.clock.advance(seconds)
        self.config["clock_now"] = value
        atomic_write_json(self.root / DESK_CONFIG, self.config)
        return value

    def set_clock(self, unix_seconds: int) -> int:
        value = self.clock.set(unix_seconds)
        self.config["clock_now"] = value
        atomic_write_json(self.root / DESK_CONFIG, self.config)
        return value

    def current_round(self) -> tuple[str, str]:
        return self.schedule.classify(self.clock.now)

    # ------------------------------ 重放 -------------------------------- #
    def _replay(self) -> None:
        for event in self.log.replay():
            d, t = event.data, event.type
            if t == "material-ingested":
                self._ingested[d["ingest_id"]] = d
            elif t == "ingest-rejected":
                self._denials.append(d)
            elif t == "announcement-published":
                self._announcements[d["announcement_id"]] = d
            elif t == "grant-issued":
                self._grants[d["location"]] = {**d, "status": "active"}
            elif t == "grant-revoked":
                if d["location"] in self._grants:
                    self._grants[d["location"]]["status"] = "revoked"
            elif t == "observer-opened":
                # 开件留痕仅用于审计，不进入可变状态。
                continue
            elif t == "open-denied":
                self._denials.append(d)
            else:
                raise DeskError(f"重放遇到未知公告席事件: {t}")

    def verify_chain(self) -> None:
        self.log.replay()

    # ---------------------------- 凭据核验 ------------------------------- #
    def _verify_office_receipt(self, token: str) -> dict[str, Any]:
        try:
            envelope = decode_token(token)
        except EnvelopeError as exc:
            raise DeskRejected(exc.reason) from exc
        kid = envelope.get("kid")
        if kid not in self.trust:
            raise DeskRejected(
                f"凭据签发方 {kid!r} 不在本公告席接收范围内")
        verify_key = load_secret(self.root / self.trust[kid])
        try:
            return verify_envelope(envelope, key_id=kid, verify_key=verify_key)
        except EnvelopeError as exc:
            raise DeskRejected(exc.reason) from exc

    # ---------------------------- 受理投放 ------------------------------- #
    def ingest(self, token: str, observed_body: str) -> dict[str, Any]:
        """凭投放凭据与公告席实际收见的正文办理受理。"""
        current_round, verdict = self.current_round()
        try:
            payload = self._verify_office_receipt(token)
        except DeskRejected as exc:
            self._log_reject(current_round, exc.reason, token)
            raise
        if payload.get("receipt_type") != "rounddesk-delivery/1":
            reason = "凭据类型不是投放凭据"
            self._log_reject(current_round, reason, token)
            raise DeskRejected(reason)
        observed_hash = digest_text(observed_body)
        if observed_hash != payload["body_sha256"]:
            reason = ("实见正文摘要与凭据不符："
                      f"{observed_hash[:12]}… != {payload['body_sha256'][:12]}…")
            self._log_reject(current_round, reason, token)
            raise DeskRejected(reason)
        # 以公告席自己的本轮开窗/截止钟裁定凭据上的投放时间归属。
        delivered_ts = payload["delivered_ts"]
        open_ts = self.schedule.window_open(self.clock.now)
        cutoff_ts = self.schedule.cutoff(self.clock.now)
        claimed_round, claimed_verdict = self.schedule.classify(delivered_ts)
        if delivered_ts < open_ts:
            # 早于本轮开窗（含更早轮次的旧凭据）：本轮无从确认其归属。
            label = LABEL_UNKNOWN
        elif delivered_ts >= cutoff_ts:
            label = LABEL_LATER
        else:
            label = LABEL_CURRENT
        # 同位置另一篇（哪怕标题相同）不得抢占前一篇承诺的位置。
        try:
            self.locations.reserve(
                payload["desk_location"], payload["manuscript_id"],
                payload["version"])
        except StoreError as exc:
            self._log_reject(current_round, str(exc), token)
            raise DeskRejected(str(exc)) from exc
        ingest_id = (f"ing-{payload['manuscript_id']}-{payload['version']}"
                     f"-{payload['desk_location']}")
        # 同一凭据在更晚轮次再次送达时，作为一次新的受理留痕，
        # 但地点枚举的首个承诺者不变（先占先得）。
        prior = self._ingested.get(ingest_id)
        if prior is not None and prior["desk_round_at_ingest"] == \
                current_round:
            raise DeskRejected("同一轮内禁止重复受理同一地点/稿件")
        if prior is not None:
            ingest_id = (f"{ingest_id}@r{len(self._ingested) + 1}")
        record = {
            "ingest_id": ingest_id,
            "label": label,
            "desk_round_at_ingest": current_round,
            "desk_verdict_at_ingest": verdict,
            "claimed_round": claimed_round,
            "claimed_verdict": claimed_verdict,
            "payload": payload,
            "observed_body_sha256": observed_hash,
            "ingested_ts": self.clock.now,
        }
        event = self.log.append(
            self.clock.now, "desk", "material-ingested", record)
        record["event_seq"] = event.seq
        self._ingested[ingest_id] = record
        # 实际收见材料落盘到 0700 收件箱，授权后才向观察员开放。
        body_path = self.inbox / f"{ingest_id}.txt"
        body_path.write_text(observed_body, encoding="utf-8")
        body_path.chmod(0o600)
        return record

    def _log_reject(self, round_id: str, reason: str, token: str) -> None:
        event = self.log.append(self.clock.now, "desk", "ingest-rejected", {
            "desk_round": round_id,
            "reason": reason,
            "token_head": token[:24],
            "ts": self.clock.now,
        })
        self._denials.append(event.data)

    # ---------------------------- 公告签发 ------------------------------- #
    def publish_announcement(self, announcement_id: str) -> tuple[dict, str]:
        current_round, verdict = self.current_round()
        # 公告汇总所有已受理但尚未进入任何公告的材料；每条自带
        # 本属本轮 / 另属后轮 / 无从确认标注，不按受理时刻的轮次过滤。
        announced_ids = {
            item["ingest_id"]
            for body in self._announcements.values()
            for item in body["items"]
        }
        items = [d for d in self._ingested.values()
                 if d["ingest_id"] not in announced_ids]
        if not items:
            raise DeskError("没有任何待公告的已受理材料，不出公告")
        body = {
            "announcement_id": announcement_id,
            "desk_location": self.location,
            "round_id": current_round,
            "round_verdict": verdict,
            "published_ts": self.clock.now,
            "items": [{
                "ingest_id": d["ingest_id"],
                "label": d["label"],
                "claimed_round": d["claimed_round"],
                "manuscript_id": d["payload"]["manuscript_id"],
                "version": d["payload"]["version"],
                "desk_location": d["payload"]["desk_location"],
                "body_sha256": d["payload"]["body_sha256"],
                "office_round_id": d["payload"]["round_id"],
                "office_log_anchor": d["payload"]["log_anchor"],
            } for d in sorted(items, key=lambda x: x["ingest_id"])],
        }
        envelope = sign_envelope(
            {"receipt_type": "rounddesk-announcement/1", **body},
            key_id=self.key_id, secret=self._secret)
        event = self.log.append(
            self.clock.now, "desk", "announcement-published", body)
        body["event_seq"] = event.seq
        self._announcements[announcement_id] = body
        atomic_write_json(self.ann_dir / f"{announcement_id}.json", envelope)
        return body, encode_token(envelope)

    def get_announcement(self, announcement_id: str) -> dict[str, Any] | None:
        return self._announcements.get(announcement_id)

    # ---------------------------- 取阅授权 ------------------------------- #
    def issue_grant(self, location: str, observer: str) -> str:
        holder = self.locations.holder(location)
        if holder is None:
            raise DeskError(f"地点 {location} 尚无已承诺稿件，无可授权对象")
        payload = {
            "receipt_type": "rounddesk-grant/1",
            "desk_location": self.location,
            "location": location,
            "observer": observer,
            "manuscript_id": holder["manuscript_id"],
            "version": holder["version"],
            "issued_ts": self.clock.now,
        }
        envelope = sign_envelope(payload, key_id=self.key_id,
                                 secret=self._secret)
        event = self.log.append(
            self.clock.now, "desk", "grant-issued", payload)
        self._grants[location] = {**payload, "status": "active",
                                  "event_seq": event.seq}
        return encode_token(envelope)

    def revoke_location(self, location: str) -> None:
        """只让公告席失去该地点的查件权：授权失效，凭据本身不动。"""
        if location not in self._grants:
            raise DeskError(f"地点 {location} 从未授权，无可撤销项")
        event = self.log.append(
            self.clock.now, "desk", "grant-revoked", {
                "location": location,
                "revoked_ts": self.clock.now,
            })
        self._grants[location]["status"] = "revoked"
        self._grants[location]["revoked_ts"] = self.clock.now
        self._grants[location]["revoke_seq"] = event.seq

    def _check_grant(self, token: str) -> dict[str, Any]:
        try:
            payload = verify_envelope(
                decode_token(token), key_id=self.key_id,
                verify_key=load_secret(self.root / "desk-verify.key"))
        except EnvelopeError as exc:
            raise DeskRejected(exc.reason) from exc
        if payload.get("receipt_type") != "rounddesk-grant/1":
            raise DeskRejected("授权令牌类型不对")
        grant = self._grants.get(payload["location"])
        if grant is None:
            raise DeskRejected(
                f"地点 {payload['location']} 查件权不存在")
        if grant["status"] != "active":
            raise DeskRejected(
                f"地点 {payload['location']} 查件权已被撤销",
                label=LABEL_UNKNOWN)
        return payload

    def open_for_observer(self, grant_token: str) -> str:
        try:
            payload = self._check_grant(grant_token)
        except DeskRejected as exc:
            self.log.append(self.clock.now, "observer", "open-denied", {
                "reason": exc.reason, "ts": self.clock.now})
            self._denials.append({"reason": exc.reason})
            raise
        location = payload["location"]
        holder = self.locations.holder(location)
        ingest_id = (f"ing-{holder['manuscript_id']}-{holder['version']}"
                     f"-{location}")
        if ingest_id not in self._ingested:
            raise DeskRejected("该地点没有已受理材料")
        body_path = self.inbox / f"{ingest_id}.txt"
        body = body_path.read_text(encoding="utf-8")
        # 开件瞬间再核一次摘要，确保取出的就是公告绑定的那一份。
        if digest_text(body) != self._ingested[ingest_id]["observed_body_sha256"]:
            raise DeskRejected("收件箱正文与受理摘要不一致，拒绝出件")
        self.log.append(self.clock.now, payload["observer"],
                        "observer-opened", {
                            "location": location,
                            "observer": payload["observer"],
                            "manuscript_id": holder["manuscript_id"],
                            "ts": self.clock.now,
                        })
        return body

    # ------------------------------ 盘点 -------------------------------- #
    def snapshot(self) -> dict[str, Any]:
        return {
            "location": self.location,
            "now": self.clock.now,
            "current_round": self.current_round(),
            "events": self.log.size,
            "tail": self.log.tail_hash,
            "ingested": sorted(self._ingested),
            "announcements": sorted(self._announcements),
            "grants": {k: v["status"] for k, v in self._grants.items()},
            "denials": self._denials,
        }


__all__ = [
    "AnnouncementDesk",
    "DeskError",
    "DeskRejected",
    "LABEL_CURRENT",
    "LABEL_LATER",
    "LABEL_UNKNOWN",
]
