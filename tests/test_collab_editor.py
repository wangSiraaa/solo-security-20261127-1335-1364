from __future__ import annotations

import json
import io
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from collab_editor.cli import main as cli_main
from collab_editor.privacy import assert_clean, scan_for_leaks
from collab_editor.workspace import Workspace

BASE = "潮水退回桥下。"
CHANGED = "潮水漫过桥下。"
CANARY = "TEST-CANARY-PRIVATE-9182：私有旁注内容"


class CollabEditorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="collab-test-"))
        self.exchange = self.root / "exchange"
        self.exchange.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def make_pair(self, anchors=(("A1", BASE), ("A2", BASE))):
        museum_dir = self.root / "museum"
        coop_dir = self.root / "coop"
        museum = Workspace.init(
            museum_dir, role="museum", author="museum", anchors=list(anchors)
        )
        museum.deliver_to(coop_dir, exchange_packet=self.exchange / "delivery.json")
        return museum_dir, coop_dir, museum, Workspace(coop_dir)

    def test_identical_sentences_second_edit_undo_redo(self) -> None:
        _, coop_dir, _, coop = self.make_pair()
        edit = coop.edit("A2", CHANGED, old=BASE)
        self.assertEqual(edit["anchor"], "A2")
        self.assertEqual(coop.doc["anchors"][0]["text"], BASE)

        coop.undo()
        self.assertEqual(coop.doc["anchors"][1]["text"], BASE)
        coop.redo()
        self.assertEqual(coop.doc["anchors"][1]["text"], CHANGED)
        self.assertEqual(coop.doc["anchors"][0]["text"], BASE)

        packet_path = self.exchange / "coop.json"
        coop.push(packet_path)
        packet = json.loads(packet_path.read_text(encoding="utf-8"))
        kinds = [op["kind"] for op in packet["changes"]]
        self.assertEqual(kinds, ["edit", "undo", "redo"])
        self.assertTrue(all("private" not in json.dumps(op) for op in packet["changes"]))

    def test_private_note_position_and_pure_private_count_stay_private(self) -> None:
        museum_dir, coop_dir, museum, coop = self.make_pair()
        museum.add_private_note("A1", CANARY, "before")
        museum.add_private_note("A1", "second private note", "after")
        first = museum.private["annotations"][0]
        self.assertEqual(first["full_text_start"], 0)
        self.assertGreater(first["full_text_end"], 0)

        # Two pure-private operations do not consume or gap public numbering.
        public_op = museum.edit("A1", "潮光退回桥下。", old=BASE)
        self.assertEqual(public_op["id"], "PUB-M-0001")
        museum.push(self.exchange / "museum.json")

        private_data = json.loads((museum_dir / "private" / "private.json").read_text())
        self.assertEqual(private_data["next_internal_seq"], 3)  # two PV notes + one? Wait edit public-only no internal. Actually two PV -> next 3.
        assert_clean(
            [coop_dir, self.exchange, museum_dir / "outbox", museum_dir / "reports"],
            [CANARY, "second private note"],
        )
        exported = (self.exchange / "museum.json").read_text(encoding="utf-8")
        self.assertNotIn("PV-000", exported)
        self.assertNotIn("internal_seq", exported)
        self.assertNotIn("private_op_count", exported)

    def test_private_note_does_not_create_conflict_or_extra_anchor(self) -> None:
        museum_dir, coop_dir, museum, coop = self.make_pair()
        coop.edit("A2", CHANGED, old=BASE)
        coop.undo()
        coop.redo()
        coop.push(self.exchange / "coop.json")

        museum.add_private_note("A1", CANARY, "before")
        report = museum.merge_packet(
            self.exchange / "coop.json", answer_out=self.exchange / "answer.json"
        )
        self.assertEqual(report["status"], "merged")
        self.assertEqual(report["conflicts"], [])
        self.assertEqual({h["anchor"] for h in report["affected_locations"]}, {"A2"})
        assert_clean([coop_dir, self.exchange], [CANARY])

    def test_same_anchor_one_character_merge_points_to_one_place(self) -> None:
        _, coop_dir, museum, coop = self.make_pair(
            anchors=(("S1", "甲乙丙丁"), ("S2", "另一句"))
        )
        museum.edit("S1", "甲A丙丁", old="甲乙丙丁")
        museum.push(self.exchange / "one.json")
        report = coop.merge_packet(self.exchange / "one.json")
        self.assertEqual(report["status"], "merged")
        self.assertEqual(len(report["affected_locations"]), 1)
        hunk = report["affected_locations"][0]
        self.assertEqual((hunk["anchor"], hunk["base_start"], hunk["base_end"]), ("S1", 1, 2))
        self.assertEqual(hunk["before"], "乙")
        self.assertEqual(hunk["after"], "A")

    def test_concurrent_same_line_cuts_converge(self) -> None:
        museum_dir, coop_dir, museum, coop = self.make_pair(
            anchors=(("L1", "一二三四五六七八"),)
        )
        museum.edit("L1", "\n", start=2, end=2)
        coop.edit("L1", "\n", start=5, end=5)

        coop.push(self.exchange / "cuts-c.json")
        m_report = museum.merge_packet(self.exchange / "cuts-c.json")
        museum.push(self.exchange / "cuts-m.json")
        c_report = coop.merge_packet(self.exchange / "cuts-m.json")

        expected = "一二\n三四五\n六七八"
        self.assertEqual(m_report["status"], "merged")
        self.assertEqual(c_report["status"], "merged")
        self.assertEqual(museum.doc["anchors"][0]["text"], expected)
        self.assertEqual(coop.doc["anchors"][0]["text"], expected)

    def test_identical_cut_is_idempotent(self) -> None:
        from collab_editor.merge import merge_anchor_text

        result = merge_anchor_text("一二三四", "一二\n三四", "一二\n三四", "L1")
        self.assertEqual(result["status"], "clean")
        self.assertEqual(result["text"], "一二\n三四")
        self.assertEqual(len(result["hunks"]), 1)

    def test_same_character_conflict_sheet_is_one_public_item(self) -> None:
        museum_dir, coop_dir, museum, coop = self.make_pair(anchors=(("L1", "甲乙丙"),))
        museum.add_private_note("L1", CANARY)
        museum.edit("L1", "甲A丙", old="甲乙丙")
        coop.edit("L1", "甲B丙", old="甲乙丙")
        coop.push(self.exchange / "conflict.json")

        report = museum.merge_packet(self.exchange / "conflict.json")
        self.assertEqual(report["status"], "conflict")
        self.assertEqual(len(report["conflicts"]), 1)
        item = report["conflicts"][0]
        self.assertEqual((item["anchor"], item["base_start"], item["base_end"]), ("L1", 1, 2))
        conflict_dir = museum_dir / "conflicts"
        findings = scan_for_leaks([conflict_dir, self.exchange], [CANARY])
        self.assertEqual(findings, [])

    def test_mixed_undo_before_and_after_delivery(self) -> None:
        # Before delivery: true whole undo.
        pre_dir = self.root / "pre"
        pre = Workspace.init(pre_dir, role="museum", author="museum", anchors=[("M1", "甲乙")])
        mixed = pre.mixed_edit("M1", "甲X", old="甲乙", note_text=CANARY)
        result = pre.undo_mixed(mixed["internal_id"])
        self.assertEqual(result["policy"], "whole-mixed-undo")
        self.assertEqual(pre.public_text().strip(), "甲乙")

        # After delivery: private withdrawal + new public correction only.
        museum_dir, coop_dir, museum, coop = self.make_pair(anchors=[("M1", "甲乙")])
        mixed = museum.mixed_edit("M1", "甲X", old="甲乙", note_text=CANARY)
        museum.push(self.exchange / "mixed.json")
        coop.merge_packet(self.exchange / "mixed.json", answer_out=self.exchange / "ans.json")
        museum.acknowledge_answer(self.exchange / "ans.json")

        result = museum.undo_mixed(mixed["internal_id"])
        self.assertEqual(result["policy"], "public-correction-proposed")
        with self.assertRaises(PermissionError):
            museum.undo(mixed["public_op"]["id"])
        self.assertNotEqual(result["public_correction"]["id"], mixed["public_op"]["id"])
        museum.push(self.exchange / "correction.json")
        report = coop.merge_packet(self.exchange / "correction.json")
        self.assertEqual(report["status"], "merged")
        self.assertEqual(coop.public_text().strip(), "甲乙")
        assert_clean([coop_dir, self.exchange, museum_dir / "outbox"], [CANARY])

    def test_coop_branch_can_withdraw_delivered_change_offline(self) -> None:
        _, coop_dir, museum, coop = self.make_pair(anchors=[("W1", "甲乙")])
        op = museum.edit("W1", "甲Y", old="甲乙")
        museum.push(self.exchange / "w.json")
        coop.merge_packet(self.exchange / "w.json")
        self.assertIn(op["id"], [o["id"] for o in coop.history["ops"]])

        withdrawal = coop.withdraw_delivered(op["id"])
        self.assertEqual(withdrawal["author"], "coop")
        self.assertEqual(withdrawal["withdraws"], op["id"])
        self.assertEqual(coop.public_text().strip(), "甲乙")

        with self.assertRaises(PermissionError):
            museum.withdraw_delivered(op["id"])

    def test_reopen_and_continue_confirmed_delivery(self) -> None:
        _, coop_dir, museum, coop = self.make_pair()
        coop.edit("A2", CHANGED, old=BASE)
        coop.push(self.exchange / "c.json")
        report = museum.merge_packet(
            self.exchange / "c.json", answer_out=self.exchange / "a.json"
        )
        self.assertEqual(report["status"], "merged")
        # The merge answer goes back to coop and confirms the common base.
        coop.acknowledge_answer(self.exchange / "a.json")

        reopened_coop = Workspace(coop_dir)
        next_op = reopened_coop.edit("A2", "潮水涌过桥下。", old=CHANGED)
        self.assertTrue(next_op["id"].startswith("PUB-C-"))
        reopened_coop.push(self.exchange / "c2.json")

        reopened_museum = Workspace(museum.root)
        report2 = reopened_museum.merge_packet(self.exchange / "c2.json")
        self.assertEqual(report2["status"], "merged")
        self.assertEqual(reopened_museum.doc["anchors"][1]["text"], "潮水涌过桥下。")

    def test_cli_audit_fails_on_canary(self) -> None:
        external = self.root / "external"
        external.mkdir()
        (external / "leak.txt").write_text(f"prefix {CANARY}\n", encoding="utf-8")
        with redirect_stdout(io.StringIO()):
            code = cli_main(
                ["audit", "--external", str(external), "--canary", CANARY]
            )
        self.assertEqual(code, 4)

    # ---- reversal certificates / intake desk ----

    def _delivered_with_coop_last_line_edit(self):
        """Coop edits the last of two identical lines; museum confirms it."""
        museum_dir, coop_dir, museum, coop = self.make_pair()
        edit = coop.edit("A2", CHANGED, old=BASE)
        coop.push(self.exchange / "coop-last.json")
        museum.merge_packet(
            self.exchange / "coop-last.json", answer_out=self.exchange / "ans-last.json"
        )
        coop.acknowledge_answer(self.exchange / "ans-last.json")
        return museum_dir, coop_dir, museum, coop, edit

    def test_reversal_preserves_other_identical_line_and_pins_span(self) -> None:
        museum_dir, _, _, coop, edit = self._delivered_with_coop_last_line_edit()
        cert = coop.issue_certificate(edit["id"], out_path=self.exchange / "cert.json")
        # Pinned to A2, never re-derived from today's whole-sentence reverse.
        self.assertEqual(cert["anchor"], "A2")
        self.assertEqual((cert["base_start"], cert["base_end"]), (0, len(CHANGED)))

        # An unrelated later edit on the *first* identical line must survive.
        museum = Workspace(museum_dir)
        museum.edit("A1", "潮光退回桥下。", old=BASE)
        result = museum.apply_reversal(self.exchange / "cert.json")
        self.assertEqual(result["status"], "applied")
        self.assertEqual(museum.doc["anchors"][0]["text"], "潮光退回桥下。")
        self.assertEqual(museum.doc["anchors"][1]["text"], BASE)
        receipt = museum.restored_public_version(result["receipt_id"])
        self.assertEqual(receipt["anchor"], "A2")
        self.assertEqual(receipt["anchor_text"], BASE)

    def test_reversal_preserves_same_anchor_later_edit(self) -> None:
        museum_dir, _, museum, coop = self.make_pair(anchors=[("L1", "一二三四五六。")])
        target = coop.edit("L1", "X", old="三")
        coop.push(self.exchange / "c.json")
        museum.merge_packet(self.exchange / "c.json", answer_out=self.exchange / "a.json")
        coop.acknowledge_answer(self.exchange / "a.json")
        museum.edit("L1", "Y", old="五")  # later, different span, same anchor
        cert = coop.issue_certificate(target["id"])
        result = museum.apply_reversal(cert)
        self.assertEqual(result["status"], "applied")
        self.assertEqual(museum.doc["anchors"][0]["text"], "一二三四Y六。")

    def test_forged_or_unconfirmed_certificate_cannot_touch_draft(self) -> None:
        import copy

        museum_dir, _, museum, coop, edit = self._delivered_with_coop_last_line_edit()
        cert = coop.issue_certificate(edit["id"])

        forged = copy.deepcopy(cert)
        forged["removed"] = "伪造内容"
        before = museum.public_text()
        result = museum.apply_reversal(forged)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["reason"], "invalid-signature")
        self.assertEqual(museum.public_text(), before)

        # A genuinely signed certificate whose basis was never accepted by the
        # museum must still not change the draft.
        coop.edit("A2", "潮水冲过桥下。", old=CHANGED)
        coop.push(self.exchange / "unmerged.json")
        unconfirmed_cert = coop.issue_certificate(coop.history["ops"][-1]["id"])
        before = museum.public_text()
        result = museum.apply_reversal(unconfirmed_cert)
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["reason"], "basis-not-confirmed")
        self.assertEqual(museum.public_text(), before)

    def test_same_line_correction_raises_conflict_not_overwrite(self) -> None:
        museum_dir, _, museum, coop, edit = self._delivered_with_coop_last_line_edit()
        cert = coop.issue_certificate(edit["id"])
        # Another issued correction on the same line arrives first.
        museum.edit("A2", "潮水冲出桥下。", old=CHANGED)
        before = museum.public_text()
        result = museum.apply_reversal(cert)
        self.assertEqual(result["status"], "conflict")
        self.assertFalse(result["touched_draft"])
        self.assertEqual(museum.public_text(), before)
        conflict = json.loads(
            (museum_dir / "conflicts" / f"{result['conflict_id']}.json").read_text()
        )
        self.assertEqual(conflict["schema"], "collab-reversal-conflict/v1")

    def test_private_notes_do_not_move_month_end_checkpoint(self) -> None:
        museum_dir, _, museum, _ = self.make_pair(anchors=[("A1", "天晴。")])
        museum.edit("A1", "晴天。", old="天晴。")
        before = [i["op_id"] for i in museum.reversal_status_report()["items"]]
        for i in range(5):
            museum.add_private_note("A1", f"私有旁注{i}")
        after = [i["op_id"] for i in museum.reversal_status_report()["items"]]
        self.assertEqual(before, after)

    def test_month_end_close_archives_and_permits_one_segment(self) -> None:
        from datetime import datetime, timedelta, timezone

        museum_dir, coop_dir, museum, coop = self.make_pair(
            anchors=[("A1", "天晴。"), ("A2", "天晴。"), ("A3", "第三句。")]
        )
        e1 = coop.edit("A2", "晴天。", old="天晴。")
        coop.push(self.exchange / "p1.json")
        museum.merge_packet(self.exchange / "p1.json", answer_out=self.exchange / "a1.json")
        coop.acknowledge_answer(self.exchange / "a1.json")
        e2 = museum.edit("A1", "天晴了。", old="天晴。")
        e3 = museum.edit("A3", "第三句话。", old="第三句。")
        museum.push(self.exchange / "p2.json", peer="coop")
        coop.merge_packet(self.exchange / "p2.json", answer_out=self.exchange / "a2.json")

        # Age the third op beyond the reversal window.
        for op in museum.history["ops"]:
            if op["id"] == e3["id"]:
                op["created_at"] = (
                    datetime.now(timezone.utc) - timedelta(days=90)
                ).isoformat()
        museum.save_history()

        report = museum.close_month(batch="b1")
        self.assertEqual(report["reversible_count"], 2)
        self.assertEqual(report["expired_count"], 1)
        self.assertEqual(
            {r["op_id"] for r in report["reversible"]}, {e1["id"], e2["id"]}
        )
        self.assertEqual(report["expired"][0]["op_id"], e3["id"])

        # Daily history is moved out; only a manifest pointer remains.
        reopened = Workspace(museum_dir)
        self.assertEqual(len(reopened.history["ops"]), 0)
        self.assertTrue((museum_dir / "archive" / "b1" / "history.json").exists())

        # The expired third cannot regain authority.
        with self.assertRaises(Exception):
            reopened.issue_certificate(e3["id"])

        # A cabinet permit retrieves exactly one public segment, once.
        permit = museum.issue_archive_permit(batch="b1", anchors=["A2"])
        shift = Workspace(museum_dir)
        fetched = shift.fetch_archive_segment(permit)
        self.assertEqual(fetched["status"], "fetched")
        self.assertEqual(fetched["anchor"], "A2")
        self.assertEqual(fetched["segment_count"], 1)
        again = shift.fetch_archive_segment(permit)
        self.assertEqual(again["status"], "rejected")
        self.assertEqual(again["reason"], "shift-fetch-allowance-exhausted")

    def test_reversal_works_from_detached_certificate_after_archiving(self) -> None:
        museum_dir, _, museum, coop, edit = self._delivered_with_coop_last_line_edit()
        museum.edit("A1", "潮光退回桥下。", old=BASE)
        museum.close_month(batch="b1")
        museum.export_certificate(edit["id"], self.exchange / "detached.json")

        reopened = Workspace(museum_dir)
        self.assertEqual(len(reopened.history["ops"]), 0)
        result = reopened.apply_reversal(self.exchange / "detached.json")
        self.assertEqual(result["status"], "applied")
        self.assertEqual(reopened.doc["anchors"][0]["text"], "潮光退回桥下。")
        self.assertEqual(reopened.doc["anchors"][1]["text"], BASE)


if __name__ == "__main__":
    unittest.main()
