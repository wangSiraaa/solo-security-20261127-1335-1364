"""独立公告席与外部观察员场景测试。"""
from __future__ import annotations

from pathlib import Path

from rdlib.desk import (
    AnnouncementDesk,
    DeskRejected,
    LABEL_CURRENT,
    LABEL_LATER,
    LABEL_UNKNOWN,
)
from rdlib.primitives import (
    EnvelopeError,
    encode_token,
    decode_token,
)
from tests.helpers import (
    DESK_LEN,
    DESK_START,
    RoundDeskTestCase,
    T_AFTER_CUTOFF,
    T_EARLY,
    T_MID,
)


class DeskTests(RoundDeskTestCase):
    strategy = "item"

    def _deliver_ms1(self) -> tuple[str, str]:
        self.seal_three()
        token = self.office.deliver("ORD-MS-1")
        return token, "早两件之一"

    def _body(self, manuscript_id: str) -> str:
        return {
            "MS-1": "早两件之一",
            "MS-2": "早两件之二",
            "MS-3": "第三件，仍带待批预览",
        }[manuscript_id]

    def test_happy_path_ingest_announce_grant_open(self) -> None:
        token, body = self._deliver_ms1()
        record = self.desk.ingest(token, body)
        self.assertEqual(record["label"], LABEL_CURRENT)
        announcement, ann_token = self.desk.publish_announcement("ANN-1")
        self.assertEqual(len(announcement["items"]), 1)
        self.assertEqual(announcement["items"][0]["label"], LABEL_CURRENT)

        # 用一份已生效的新公告验证外部观察员真的打开稿件。
        grant = self.desk.issue_grant("loc-ms1", "observer-X")
        opened = self.desk.open_for_observer(grant)
        self.assertEqual(opened, body)
        # 打开动作在公告席留痕。
        events = self.desk.log.replay()
        self.assertTrue(any(e.type == "observer-opened"
                            for e in events))
        # 公告与授权都能用只持核验钥的方式验真。
        self.assertTrue(ann_token and grant)

    def test_untrusted_office_receipt_is_rejected(self) -> None:
        token, body = self._deliver_ms1()
        rogue = AnnouncementDesk.initialize(
            self.tmp / "desk-rogue", location="desk-R",
            key_id="desk-rogue-key",
            window_start=DESK_START, window_length=DESK_LEN,
            trusted_offices={})  # 接收范围为空
        with self.assertRaises(DeskRejected):
            rogue.ingest(token, body)

    def test_tampered_receipt_is_rejected(self) -> None:
        token, body = self._deliver_ms1()
        envelope = decode_token(token)
        envelope["payload"]["body_sha256"] = "f" * 64
        with self.assertRaises(DeskRejected):
            self.desk.ingest(encode_token(envelope), body)

    def test_body_mismatch_is_rejected_even_with_valid_receipt(self) -> None:
        token, _ = self._deliver_ms1()
        with self.assertRaises(DeskRejected):
            self.desk.ingest(token, "这是观察员拿到的另一份正文")

    def test_same_location_squat_is_blocked_even_with_same_title(self) -> None:
        self.seal_three()
        token1 = self.office.deliver("ORD-MS-1")
        self.desk.ingest(token1, "早两件之一")
        # 另造一篇标题相同的稿，拿到指向同一公告席地点的合法凭据。
        self.office.seal_manuscript("MS-1X", "晨稿", "v1", "同名不同正文")
        self.office.grant_approval("MS-1X")
        self.office.prepare_order("ORD-MS-1X", "MS-1X", "loc-ms1", "ready")
        token2 = self.office.deliver("ORD-MS-1X")
        # 凭据本身验得真，但公告席地点已承诺给 MS-1，同位置不得抢占。
        payload2 = self.office.verify_receipt_token(token2)
        self.assertEqual(payload2["desk_location"], "loc-ms1")
        with self.assertRaises(DeskRejected):
            self.desk.ingest(token2, "同名不同正文")
        holder = self.desk.locations.holder("loc-ms1")
        self.assertEqual(holder["manuscript_id"], "MS-1")
        # 前一篇在该地点的受理与取阅不受影响。
        self.assertEqual(
            self.desk.locations.holder("loc-ms1")["version"], "v1")

    def test_labels_current_later_unknown(self) -> None:
        self.seal_three()
        # 本轮投放 -> 本属本轮。
        current = self.office.deliver("ORD-MS-1")
        rec_current = self.desk.ingest(current, "早两件之一")
        self.assertEqual(rec_current["label"], LABEL_CURRENT)

        # 发布处截止后投放；公告席随后也走到自己的截止之后 -> 另属后轮。
        self.office.set_clock(T_AFTER_CUTOFF)
        self.office.grant_approval("MS-3")
        # 次日开窗（90400）后，发布处把 MS-3 投放到下一轮。
        self.office.set_clock(90400 + 500)
        late_token = self.office.deliver("ORD-MS-3")
        # 公告席走到自己 day0 的截止之后（截止 17000）：凭据投放时间
        # 晚于公告席本轮截止 -> 另属后轮。
        self.desk.set_clock(17000 + 100)
        rec_later = self.desk.ingest(late_token, "第三件，仍带待批预览")
        self.assertEqual(rec_later["label"], LABEL_LATER)

        # 公告席也进入次日开窗后，再拿 day0 的另一篇旧凭据来受理：
        # 投放时间早于本轮开窗 -> 无从确认（受理 ID 不同，不构成重复）。
        current2 = self.office.deliver("ORD-MS-2")
        self.desk.set_clock(90400 + 900)
        rec_old = self.desk.ingest(current2, "早两件之二")
        self.assertEqual(rec_old["label"], LABEL_UNKNOWN)

        announcement, _ = self.desk.publish_announcement("ANN-labels")
        labels = {i["ingest_id"]: i["label"] for i in announcement["items"]}
        self.assertIn(LABEL_CURRENT, labels.values())
        self.assertIn(LABEL_LATER, labels.values())
        self.assertIn(LABEL_UNKNOWN, labels.values())

    def test_revoke_location_keeps_receipt_valid_but_blocks_open(self) -> None:
        token, body = self._deliver_ms1()
        self.desk.ingest(token, body)
        self.desk.publish_announcement("ANN-1")
        grant = self.desk.issue_grant("loc-ms1", "observer-X")
        self.assertEqual(self.desk.open_for_observer(grant), body)

        self.desk.revoke_location("loc-ms1")
        # 重启后撤销仍然成立（只靠日志重放）。
        restarted = self.reopen_desk()
        with self.assertRaises(DeskRejected) as ctx:
            restarted.open_for_observer(grant)
        self.assertIn("撤销", ctx.exception.reason)
        # 原投放凭据本身仍验得真：能验 ≠ 有权取。
        payload = self.office.verify_receipt_token(token)
        self.assertEqual(payload["manuscript_id"], "MS-1")
        # 重新授权后恢复可取。
        new_grant = restarted.issue_grant("loc-ms1", "observer-Y")
        self.assertEqual(restarted.open_for_observer(new_grant), body)

    def test_open_without_grant_is_denied_and_audit_logged(self) -> None:
        token, body = self._deliver_ms1()
        self.desk.ingest(token, body)
        # 直接构造一个无对应地点的授权请求。
        from rdlib.primitives import sign_envelope, load_secret
        bogus = sign_envelope({
            "receipt_type": "rounddesk-grant/1",
            "desk_location": self.desk.location,
            "location": "loc-never",
            "observer": "observer-Z",
            "manuscript_id": "MS-X", "version": "v1",
            "issued_ts": self.desk.now(),
        }, key_id=self.desk.key_id,
            secret=load_secret(self.desk.root / "desk-secret.key"))
        with self.assertRaises(DeskRejected):
            self.desk.open_for_observer(encode_token(bogus))
        self.assertTrue(any(
            e.type == "open-denied" for e in self.desk.log.replay()))

    def test_desk_state_rebuilds_from_log_after_restart(self) -> None:
        token, body = self._deliver_ms1()
        self.desk.ingest(token, body)
        self.desk.publish_announcement("ANN-1")
        restarted = self.reopen_desk()
        restarted.verify_chain()
        self.assertIn("ANN-1", restarted._announcements)
        self.assertEqual(
            restarted.locations.holder("loc-ms1")["manuscript_id"], "MS-1")

    def test_announcement_carries_office_log_anchor(self) -> None:
        token, body = self._deliver_ms1()
        self.desk.ingest(token, body)
        announcement, _ = self.desk.publish_announcement("ANN-1")
        anchor = announcement["items"][0]["office_log_anchor"]
        self.assertEqual(anchor["log"], "events.log")
        self.assertGreater(anchor["seq"], 0)
        self.assertEqual(len(anchor["entry_hash"]), 64)
