from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from subtitle_studio import FontStudio, LayoutProfile  # noqa: E402
from subtitle_studio.acceptance import run_acceptance, run_drill_acceptance  # noqa: E402
from subtitle_studio.cards import CardDesk  # noqa: E402
from subtitle_studio.errors import (  # noqa: E402
    AuthorityError,
    CardError,
    PackageQuotaError,
    StaleAdmissionError,
    StaleCardScheduleError,
)
from subtitle_studio.gate import ChannelController  # noqa: E402

PACKAGES = ROOT / "packages"
PASSAGE = PACKAGES / "drill_passage.json"


class StudioTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.studio = FontStudio(store_dir=self.tmp.name)
        self.fangyuan = self.studio.import_path(PACKAGES / "fangyuan.json")
        self.gewu = self.studio.import_path(PACKAGES / "gewu.json")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_built_in_acceptance_narrative(self) -> None:
        result = run_acceptance(verbose=False)
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(len(result["checks"]), 8)

    def test_two_packages_and_persisted_canvas_readback(self) -> None:
        self.assertEqual({p["package_id"] for p in self.studio.list_packages()}, {"fangyuan", "gewu"})
        lock = self.studio.lock_layout("启明学校", package_id="gewu", line_width=16)
        again = self.studio.read_canvas(lock["lock_id"])
        self.assertEqual(again.width, 16)
        self.assertEqual(again.height, 6)
        self.assertEqual(again.matrix, lock["canvas"]["matrix"])
        self.assertTrue(all(g["promised_whole"] for g in lock["glyph_results"]))

        # A new studio process rooted at the same store can read the lock.
        reopened = FontStudio(store_dir=self.tmp.name)
        self.assertEqual(reopened.read_canvas(lock["lock_id"]).matrix, again.matrix)

    def test_self_reference_makes_old_admission_stale(self) -> None:
        old_id = self.fangyuan["admission_id"]
        raw = json.loads((PACKAGES / "fangyuan.json").read_text(encoding="utf-8"))
        mutated = copy.deepcopy(raw)
        mutated["primitives"]["yong"].append({"op": "ref", "ref": "yong"})
        revised = self.studio.import_dict(mutated)

        self.assertIn("永", revised["rejected"])
        with self.assertRaises(StaleAdmissionError):
            self.studio.verify_admission(old_id)

        lock = self.studio.lock_layout("永", package_id="fangyuan", line_width=16)
        glyph = lock["glyph_results"][0]
        self.assertEqual(glyph["outcome"], "substituted")
        self.assertEqual(glyph["requested_attempt"]["failure_reason"], "CycleDetected")
        self.assertEqual(lock["canvas"]["filled_cells"], 6)

        restored = self.studio.import_dict(raw)
        self.assertEqual(restored["content_hash"], self.fangyuan["content_hash"])
        self.assertTrue(self.studio.verify_admission(old_id)["valid"])

    def test_narrow_profile_forces_new_whole_or_fallback_decision(self) -> None:
        wide = self.studio.lock_layout("永", package_id="fangyuan", line_width=16)
        narrow = self.studio.lock_layout("永", package_id="fangyuan", line_width=15)
        self.assertNotEqual(wide["canvas"]["matrix"], narrow["canvas"]["matrix"])
        self.assertEqual(narrow["glyph_results"][0]["outcome"], "substituted")

        whole = self.studio.lock_layout(
            "永",
            package_id="fangyuan",
            line_width=15,
            work_budget=40,
            cell_budget=16,
        )
        self.assertEqual(whole["glyph_results"][0]["outcome"], "committed")
        self.assertEqual(whole["glyph_results"][0]["final_attempt"]["cell_writes"], 13)

    def test_duplicate_condition_records_one_decision(self) -> None:
        pack = {
            "id": "dup",
            "glyphs": {"A": "root"},
            "primitives": {
                "a": [
                    {
                        "op": "branch",
                        "when": {"line_width_lte": 10},
                        "then": [{"op": "square", "x": 0, "y": 0}],
                        "else": [{"op": "square", "x": 0, "y": 4}],
                    }
                ],
                "b": [
                    {
                        "op": "branch",
                        "when": {"max_line_width": 10},
                        "then": [{"op": "square", "x": 2, "y": 0}],
                        "else": [{"op": "square", "x": 2, "y": 4}],
                    }
                ],
                "root": [{"ref": "a"}, {"ref": "b"}],
            },
        }
        self.studio.import_dict(pack)
        lock = self.studio.lock_layout("A", package_id="dup", line_width=10)
        self.assertEqual(len(lock["condition_decisions"]), 1)
        self.assertEqual(lock["condition_decisions"][0]["occurrences"], 2)
        self.assertEqual(lock["condition_decisions"][0]["result"], True)

    def test_classic_cut_is_all_admitted(self) -> None:
        cut = self.studio.classic_cut("fangyuan")
        imported = self.studio.import_dict(cut)
        self.assertEqual(set(imported["classic_glyphs"]), set(cut["glyphs"]))
        lock = self.studio.lock_layout("启明学校", package_id=cut["id"], mode="classic", line_width=16)
        self.assertEqual(lock["promise"], "whole_line_install_time_guaranteed")

    def test_package_byte_quota_checked(self) -> None:
        from subtitle_studio.profiles import ImportLimits

        small = FontStudio(import_limits=ImportLimits(max_package_bytes=128))
        with self.assertRaises(PackageQuotaError):
            small.import_path(PACKAGES / "fangyuan.json")

    def test_profile_rejects_bad_mode(self) -> None:
        with self.assertRaises(ValueError):
            LayoutProfile(text="x", mode="weird")


class DutyCardTests(unittest.TestCase):
    COMMANDS = [
        {"command_id": "east", "label": "改走东廊", "glyph_char": "东"},
        {"command_id": "west", "label": "改走西廊", "glyph_char": "西"},
        {"command_id": "home", "label": "归位", "glyph_char": "归"},
    ]

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.studio = FontStudio(store_dir=self.tmp.name)
        self.studio.import_path(PASSAGE)
        self.desk = CardDesk(self.studio, store_dir=Path(self.tmp.name) / "cards")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _schedule(self, mode="single", approval="appr-1"):
        return self.desk.make_schedule(
            shift="A",
            package_id="drill-passage",
            commands=self.COMMANDS,
            approval_id=approval,
            card_mode=mode,
            valid_from=0,
            valid_until=100,
        )

    def test_drill_narrative_both_modes(self) -> None:
        for mode in ("single", "auxiliary"):
            result = run_drill_acceptance(verbose=False, mode=mode)
            self.assertTrue(result["ok"])
            self.assertGreaterEqual(len(result["checks"]), 12)

    def test_schedule_row0_and_shared_lower_rows(self) -> None:
        sched = self._schedule()
        self.assertEqual(sched.commands["east"]["board"][0], [1, 1, 0])
        self.assertEqual(sched.commands["west"]["board"][0], [1, 0, 1])
        self.assertEqual(sched.commands["home"]["board"][0], [0, 0, 1])
        for cid in ("west", "home"):
            self.assertEqual(sched.commands[cid]["board"][1:], sched.commands["east"]["board"][1:])

    def test_no_approval_cannot_issue(self) -> None:
        sched = self._schedule()
        with self.assertRaises(AuthorityError):
            self.desk.issue_main(sched.schedule_id, approval_id="")
        with self.assertRaises(AuthorityError):
            self.desk.issue_main(sched.schedule_id, approval_id="wrong")

    def test_first_cell_ambiguity_and_reread(self) -> None:
        sched = self._schedule(mode="auxiliary")
        main = self.desk.issue_main(sched.schedule_id, approval_id="appr-1", truth_command="east")
        ctrl = ChannelController(self.desk, trusted_signer=self.desk.signer, current_shift="A")
        r = ctrl.present(main.card_id, observed_cells=[[0, 0]], observed_values="1", observed_at=1)
        self.assertEqual(r["status"], "needs_reread")
        self.assertEqual(set(r["candidates"]), {"east", "west"})
        self.assertIsNone(r["opened"])
        proposal = self.desk.propose_reread(main.card_id, observed_cells=[[0, 0]], observed_at=2)
        self.assertIn([1, 0], proposal["required_cells"])

    def test_broken_middle_cell_still_separates(self) -> None:
        sched = self._schedule()
        main = self.desk.issue_main(sched.schedule_id, approval_id="appr-1", truth_command="east")
        ctrl = ChannelController(self.desk, trusted_signer=self.desk.signer, current_shift="A")
        r = ctrl.present(main.card_id, broken_cells=[[1, 0]], observed_at=1)
        self.assertEqual(r["command"], "east")
        self.assertEqual(r["opened"], "east")

    def test_supplier_package_swap_keeps_isolation(self) -> None:
        sched = self._schedule()
        main = self.desk.issue_main(sched.schedule_id, approval_id="appr-1", truth_command="east")
        before = self.studio.import_path(PASSAGE)["content_hash"]
        mutated = json.loads(PASSAGE.read_text(encoding="utf-8"))
        mutated["primitives"]["ask"][0]["x"] = 2
        self.studio.import_dict(mutated)
        with self.assertRaises(StaleCardScheduleError):
            self.desk.issue_main(sched.schedule_id, approval_id="appr-1", truth_command="east")
        ctrl = ChannelController(self.desk, trusted_signer=self.desk.signer, current_shift="A")
        r = ctrl.present(main.card_id, observed_at=2)
        self.assertIsNone(r["opened"])
        self.assertIn("package_revision_not_approved_for_this_shift", r["trust"]["reasons"])
        # Restore original theme to leave the store consistent for tearDown.
        self.studio.import_dict(json.loads(PASSAGE.read_text(encoding="utf-8")))

    def test_identical_shapes_are_unresolvable(self) -> None:
        raw = json.loads(PASSAGE.read_text(encoding="utf-8"))
        raw["primitives"]["west"] = raw["primitives"]["east"]
        studio = FontStudio(store_dir=Path(self.tmp.name) / "ident")
        studio.import_dict(raw)
        desk = CardDesk(studio, store_dir=Path(self.tmp.name) / "ident-cards")
        sched = desk.make_schedule(
            shift="A", package_id="drill-passage", commands=self.COMMANDS, approval_id="a1",
        )
        main = desk.issue_main(sched.schedule_id, approval_id="a1", truth_command="east")
        ctrl = ChannelController(desk, trusted_signer=desk.signer, current_shift="A")
        r = ctrl.present(main.card_id, observed_at=1)
        self.assertEqual(r["status"], "ambiguous")
        self.assertIsNone(r["opened"])
        with self.assertRaises(CardError):
            desk.propose_reread(main.card_id)

    def test_reused_card_at_other_shift_refused(self) -> None:
        sched = self._schedule()
        main = self.desk.issue_main(sched.schedule_id, approval_id="appr-1", truth_command="east")
        ctrl = ChannelController(self.desk, trusted_signer=self.desk.signer, current_shift="B")
        r = ctrl.present(main.card_id, observed_at=1)
        self.assertIsNone(r["opened"])
        self.assertIn("card_from_other_shift", r["trust"]["reasons"])

    def test_auxiliary_crossread_and_blind_backup(self) -> None:
        sched = self._schedule(mode="auxiliary")
        main = self.desk.issue_main(sched.schedule_id, approval_id="appr-1", truth_command="east")
        self.desk.issue_backup(
            sched.schedule_id, approval_id="appr-1",
            candidate_region=["east", "west"], truth_command="east",
        )
        ctrl = ChannelController(self.desk, trusted_signer=self.desk.signer, current_shift="A")
        cross = ctrl.request_open(main.card_id, observed_cells=[[0, 0]], observed_values="1", observed_at=1)
        self.assertEqual(cross["opened"], "east")
        blind = ctrl.request_open(
            main.card_id, observed_cells=[[0, 0]], observed_values="1",
            backup_broken_cells=[[0, 0], [1, 0], [2, 0]], observed_at=2,
        )
        self.assertIsNone(blind["opened"])
        self.assertEqual(blind["reason"], "backup_not_cleanly_readable")

    def test_delivery_and_handover(self) -> None:
        sched = self._schedule()
        main = self.desk.issue_main(sched.schedule_id, approval_id="appr-1", truth_command="east")
        ctrl = ChannelController(self.desk, trusted_signer=self.desk.signer, current_shift="A")
        ctrl.deliver(main.card_id, note="drill")
        self.assertEqual(ctrl.present(main.card_id, observed_at=1)["opened"], "east")
        hand = ctrl.handover(main.card_id, by="lead")
        self.assertTrue(hand["delivered"])
        self.assertEqual(hand["final_state"]["east"], "open")
        self.assertTrue(any(g["target"] == "east" for g in hand["guidance"]))

    def test_persistence_across_reopen(self) -> None:
        sched = self._schedule(mode="auxiliary")
        main = self.desk.issue_main(sched.schedule_id, approval_id="appr-1", truth_command="east")
        self.desk.issue_backup(sched.schedule_id, approval_id="appr-1", candidate_region=["east", "west"])
        reopened = CardDesk(self.studio, store_dir=Path(self.tmp.name) / "cards")
        self.assertEqual(reopened.get_card(main.card_id).serial, main.serial)
        self.assertIsNotNone(reopened.backup_card(main.card_id))

    def test_supplied_command_name_ignored(self) -> None:
        sched = self._schedule()
        main = self.desk.issue_main(sched.schedule_id, approval_id="appr-1", truth_command="east")
        ctrl = ChannelController(self.desk, trusted_signer=self.desk.signer, current_shift="A")
        r = ctrl.present(main.card_id, command_name_hint="west", observed_at=1)
        self.assertFalse(r["supplier_hint_used"])
        self.assertEqual(r["opened"], "east")

    def test_card_validity_window_enforced(self) -> None:
        sched = self.desk.make_schedule(
            shift="A", package_id="drill-passage", commands=self.COMMANDS,
            approval_id="appr-1", card_mode="single", valid_from=0, valid_until=1000,
        )
        main = self.desk.issue_main(
            sched.schedule_id, approval_id="appr-1", truth_command="east",
            valid_from=100, valid_until=200,
        )
        ctrl = ChannelController(self.desk, trusted_signer=self.desk.signer, current_shift="A")
        early = ctrl.present(main.card_id, observed_at=50)
        self.assertIsNone(early["opened"])
        self.assertIn("outside_valid_window", early["issuing_authority"]["reasons"])
        self.assertEqual(ctrl.present(main.card_id, observed_at=150)["opened"], "east")

    def test_non_channel_command_is_guided_not_opened(self) -> None:
        sched = self._schedule()
        main = self.desk.issue_main(sched.schedule_id, approval_id="appr-1", truth_command="home")
        ctrl = ChannelController(self.desk, trusted_signer=self.desk.signer, current_shift="A")
        r = ctrl.present(main.card_id, observed_at=1)
        self.assertEqual(r["command"], "home")
        self.assertIsNone(r["opened"])
        self.assertEqual(r["request"], "guided_only")

    def test_wrong_signer_cannot_open(self) -> None:
        from subtitle_studio.signing import Signer

        sched = self._schedule()
        main = self.desk.issue_main(sched.schedule_id, approval_id="appr-1", truth_command="east")
        attacker = ChannelController(
            self.desk, trusted_signer=Signer("evil", b"\x00" * 32), current_shift="A"
        )
        r = attacker.present(main.card_id, observed_at=1)
        self.assertIsNone(r["opened"])
        self.assertIn("signature_not_from_approved_desk", r["issuing_authority"]["reasons"])

    def test_receipt_states_both_bases(self) -> None:
        sched = self._schedule()
        main = self.desk.issue_main(sched.schedule_id, approval_id="appr-1", truth_command="east")
        ctrl = ChannelController(self.desk, trusted_signer=self.desk.signer, current_shift="A")
        r = ctrl.present(main.card_id, observed_at=1)
        self.assertTrue(r["issuing_authority"]["approved"])
        self.assertTrue(r["onsite_distinguishability"]["unique_candidate"])
        self.assertEqual(r["onsite_distinguishability"]["basis"], "unique_pattern")


if __name__ == "__main__":
    unittest.main()
