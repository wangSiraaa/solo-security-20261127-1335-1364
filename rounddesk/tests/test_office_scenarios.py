"""发布处核心场景：两种策略共用同一套输入，验证承诺时点与清单依据。"""
from __future__ import annotations

import json
from pathlib import Path

from rdlib.office import OfficeRejected, PublishingOffice
from tests.helpers import (
    DESK_LEN,
    DESK_START,
    OFFICE_LEN,
    OFFICE_START,
    RoundDeskTestCase,
    T_AFTER_CUTOFF,
    T_MID,
)


class OfficeScenarioTests(RoundDeskTestCase):
    """公共行为；子类只切换 strategy。"""

    strategy = "item"

    # ----------------------- 历史存在 ≠ 本次发布 ------------------------ #
    def test_sealed_and_preview_never_become_shelf_records(self) -> None:
        self.seal_three()
        snapshot = self.office.snapshot()
        self.assertEqual(snapshot["readable"], [])
        # 正式账里不存在任何“可读”事件；预览只在独立的预览账。
        formal_types = [e.type for e in self.office.formal.replay()]
        self.assertNotIn("item-delivered", formal_types)
        self.assertNotIn("group-switched", formal_types)
        self.assertEqual(self.office.preview.size, 1)
        with self.assertRaises(OfficeRejected):
            self.office.open_for_reader("MS-3", "reader-1")
        # 被拒也只产生 read-denied，不会把 MS-3 推上在架。
        self.assertNotIn("MS-3", self.office.state.readable)

    def test_reader_cannot_open_unapproved_even_if_order_prepared(self) -> None:
        self.seal_three()
        self._publish_first_two()
        self.assertFalse(self.office.is_readable("MS-3"))
        with self.assertRaises(OfficeRejected):
            self.office.open_for_reader("MS-3", "reader-1")

    # ----------------------------- 截止钟 ------------------------------- #
    def test_delivery_after_cutoff_is_rejected_and_audit_logged(self) -> None:
        self.seal_three()
        self._publish_first_two()
        self.office.set_clock(T_AFTER_CUTOFF)
        rid, verdict = self.office.current_round()
        self.assertEqual(verdict, "after-cutoff")
        next_round = rid
        # 第三件即使此刻补批，也因越过截止钟只能进下一轮。
        self.office.grant_approval("MS-3")
        with self.assertRaises(OfficeRejected) as ctx:
            self._deliver("ORD-MS-3")
        self.assertEqual(ctx.exception.classified_round, next_round)
        rejection = self.office.state.rejections[-1]
        self.assertEqual(rejection["manuscript_id"], "MS-3")
        self.assertNotIn("MS-3", self.office.state.readable)

    def test_same_version_released_after_cutoff_keeps_history_but_new_round(
            self) -> None:
        """版号与封存时间都不变，实际出柜移过截点也必须降到下一轮。"""
        self.seal_three()
        sealed = self.office.state.manuscripts["MS-1"]
        self.office.set_clock(T_MID)
        token_round0 = self._deliver("ORD-MS-1")
        self.assertTrue(token_round0)
        self.office.set_clock(T_AFTER_CUTOFF)
        # 次日开窗后重新投放另一处位置的新出单（同稿同版同封存时间）。
        # 次日窗：90400 开窗，100400 截止。
        self.office.set_clock(90400 + 500)
        self.office.prepare_order("ORD-MS-1-R2", "MS-1", "loc-ms1-r2",
                                  "ready")
        token_round1 = self._deliver("ORD-MS-1-R2")
        payload = self.office.verify_receipt_token(token_round1)
        self.assertNotEqual(payload["round_id"],
                            self.office.verify_receipt_token(token_round0)[
                                "round_id"])
        self.assertEqual(payload["body_sha256"], sealed["body_sha256"])
        self.assertEqual(payload["version"], sealed["version"])

    # ------------------------- 两次停机再起 ----------------------------- #
    def test_two_restarts_preserve_opened_and_final_round_list(self) -> None:
        self.seal_three()
        self._publish_first_two()
        # 读者确实打开过早两件 -> 第一次中断。
        self.office.open_for_reader("MS-1", "reader-A")
        self.office.open_for_reader("MS-2", "reader-B")
        reads_before = list(self.office.state.reads)
        self.assertEqual(len(reads_before), 2)

        restarted = self.reopen_office()  # 第一次停机再起
        restarted.verify_chain()
        self.assertTrue(restarted.is_readable("MS-1"))
        self.assertTrue(restarted.is_readable("MS-2"))
        self.assertFalse(restarted.is_readable("MS-3"))
        self.assertEqual(len(restarted.state.reads), 2)

        # 闭轮公示前第二次中断，再起后闭轮清单仍只含早两件。
        again = self.reopen_office()
        manifest, closure_token = again.close_round(
            again.current_round()[0])
        self.assertEqual(
            sorted(e["manuscript_id"] for e in manifest["entries"]),
            ["MS-1", "MS-2"])
        self.assertEqual(manifest["basis"], self._expected_basis())
        # 闭轮凭据可被独立验真。
        from rdlib.primitives import load_secret, decode_token, \
            verify_envelope
        closure = verify_envelope(
            decode_token(closure_token), key_id="office-key-1",
            verify_key=load_secret(self.office_root / "verify.key"))
        self.assertEqual(closure["entry_count"], 2)

    def test_closed_round_cannot_be_rewritten_after_restart(self) -> None:
        self.seal_three()
        self._publish_first_two()
        rid = self.office.current_round()[0]
        self.office.close_round(rid)
        restarted = self.reopen_office()
        # 闭轮后任何再投放都被拒绝；组策略下先冻结一个新组再试切换。
        if self.strategy == "group":
            restarted.freeze_group("g-late", ["ORD-MS-3"])
            with self.assertRaises(OfficeRejected):
                restarted.switch_group("g-late")
        else:
            with self.assertRaises(OfficeRejected):
                restarted.deliver("ORD-MS-3")
        self.assertIn(rid, restarted.state.closed_rounds)
        self.assertNotIn("MS-3", restarted.state.readable)

    # ----------------------------- 凭据 --------------------------------- #
    def test_delivery_receipt_anchors_to_formal_log_entry(self) -> None:
        self.seal_three()
        token = self._deliver("ORD-MS-1")
        payload = self.office.verify_receipt_token(token)
        anchor = payload["log_anchor"]
        event = next(e for e in self.office.formal.replay()
                     if e.seq == anchor["seq"])
        self.assertEqual(event.entry_hash, anchor["entry_hash"])
        self.assertEqual(payload["body_sha256"],
                         self.office.state.manuscripts["MS-1"]["body_sha256"])

    def test_tampered_token_fails_verification(self) -> None:
        from rdlib.primitives import EnvelopeError, decode_token
        self.seal_three()
        token = self._deliver("ORD-MS-1")
        envelope = decode_token(token)
        envelope["payload"]["desk_location"] = "loc-forged"
        from rdlib.primitives import encode_token
        forged = encode_token(envelope)
        with self.assertRaises(EnvelopeError):
            self.office.verify_receipt_token(forged)

    # --------------------------- 子类钩子 ------------------------------- #
    def _publish_first_two(self) -> None:
        raise NotImplementedError

    def _deliver(self, order_id: str) -> str:
        raise NotImplementedError

    def _expected_basis(self) -> str:
        raise NotImplementedError


class ItemStrategyTests(OfficeScenarioTests):
    strategy = "item"

    def _publish_first_two(self) -> None:
        # 逐稿开架：两件各自投放、各自立即可读，无需凑组。
        self.t1 = self.office.deliver("ORD-MS-1")
        self.office.set_clock(T_MID + 50)
        self.t2 = self.office.deliver("ORD-MS-2")
        self.assertTrue(self.office.is_readable("MS-1"))
        self.assertTrue(self.office.is_readable("MS-2"))

    def _deliver(self, order_id: str) -> str:
        return self.office.deliver(order_id)

    def _expected_basis(self) -> str:
        return "item-event"

    def test_multiple_batches_within_round_are_allowed(self) -> None:
        self.seal_three()
        self.office.deliver("ORD-MS-1")
        self.office.set_clock(T_MID)
        self.office.deliver("ORD-MS-2")
        entries = self.office.round_entries(
            self.office.current_round()[0])
        self.assertEqual(len(entries), 2)
        self.assertTrue(all(e["basis"] == "item-event" for e in entries))

    def test_crash_after_one_delivery_keeps_only_that_one_readable(self) -> None:
        self.seal_three()
        self.office.deliver("ORD-MS-1")
        restarted = self.reopen_office()
        self.assertTrue(restarted.is_readable("MS-1"))
        self.assertFalse(restarted.is_readable("MS-2"))


class GroupStrategyTests(OfficeScenarioTests):
    strategy = "group"

    def _publish_first_two(self) -> None:
        self.office.freeze_group("g-early", ["ORD-MS-1", "ORD-MS-2"])
        # 冻结之后、切换之前：读者仍打不开任何一件（专属用例另测）。
        self.assertFalse(self.office.is_readable("MS-1"))
        self.office.set_clock(T_MID)
        self.tokens = self.office.switch_group("g-early")
        self.assertEqual(len(self.tokens), 2)
        self.assertTrue(self.office.is_readable("MS-1"))
        self.assertTrue(self.office.is_readable("MS-2"))

    def _deliver(self, order_id: str) -> str:
        gid = f"g-{order_id.lower()}"
        self.office.freeze_group(gid, [order_id])
        return self.office.switch_group(gid)[0]

    def _expected_basis(self) -> str:
        return "group-boundary"

    def test_freeze_alone_never_makes_anything_readable(self) -> None:
        self.seal_three()
        self.office.freeze_group("g-early", ["ORD-MS-1", "ORD-MS-2"])
        with self.assertRaises(OfficeRejected):
            self.office.open_for_reader("MS-1", "reader-A")
        restarted = self.reopen_office()  # 模拟切换前崩溃
        self.assertEqual(restarted.state.groups["g-early"]["status"],
                         "frozen")
        self.assertFalse(restarted.is_readable("MS-1"))
        # 重启后仍可完成切换，切换才是承诺时点。
        restarted.switch_group("g-early")
        self.assertTrue(restarted.is_readable("MS-1"))

    def test_round_list_uses_group_boundary_not_individual_facts(self) -> None:
        self.seal_three()
        self._publish_first_two()
        entries = self.office.round_entries(
            self.office.current_round()[0])
        self.assertEqual(
            sorted(e["manuscript_id"] for e in entries),
            ["MS-1", "MS-2"])
        self.assertTrue(all(e["basis"] == "group-boundary" for e in entries))
        # 两件共享同一次切换的事件序号（组边界）。
        self.assertEqual(len({e["event_seq"] for e in entries}), 1)

    def test_second_batch_group_switched_later_joins_same_round(self) -> None:
        """馆方允许轮内多次分批开架：第二组切换后同轮可读。"""
        self.seal_three()
        self.office.freeze_group("g1", ["ORD-MS-1"])
        self.office.switch_group("g1")
        self.office.set_clock(T_MID)
        self.office.freeze_group("g2", ["ORD-MS-2"])
        self.office.switch_group("g2")
        entries = self.office.round_entries(
            self.office.current_round()[0])
        self.assertEqual(len(entries), 2)
        self.assertEqual(len({e["group_id"] for e in entries}), 2)


del OfficeScenarioTests  # 基类只承载公共用例，不直接运行
