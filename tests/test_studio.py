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
from subtitle_studio.acceptance import run_acceptance, run_inspection_acceptance  # noqa: E402
from subtitle_studio.errors import PackageQuotaError, StaleAdmissionError  # noqa: E402
from subtitle_studio.inspection import (  # noqa: E402
    InspectionOffice,
    ReadHead,
)

PACKAGES = ROOT / "packages"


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

    def test_inspection_acceptance_narrative(self) -> None:
        result = run_inspection_acceptance(verbose=False)
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(len(result["checks"]), 10)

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


class InspectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.studio = FontStudio(store_dir=self.tmp.name)
        self.studio.import_path(PACKAGES / "fangyuan.json")
        self.office = InspectionOffice(self.studio)
        self.office.register_hall(
            "甲", approved_margin_columns=[15], allow_visible_marker=True, allow_hidden=True
        )
        self.office.register_hall(
            "乙", approved_margin_columns=[15], allow_visible_marker=False, allow_hidden=True
        )
        self.office.register_device("head-jia", "sj", halls=["甲"])
        self.office.register_device("head-yi", "sy", halls=["乙"])
        self.office.grant_signer("甲", "alice")
        self.office.grant_signer("乙", "bob")
        self.office.grant_checker("甲", "audit-jia")
        self.office.grant_checker("乙", "audit-yi")
        self.head_jia = ReadHead("head-jia", "sj")
        self.head_yi = ReadHead("head-yi", "sy")
        self.lock = self.studio.lock_layout("启明学校", package_id="fangyuan", line_width=16)
        self.protected = ["启", "明", "学", "校"]

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _capture(self, plan, head, hall, beat):
        return head.capture(
            self.office.build_display(plan["plan_id"]),
            hall_id=hall,
            round_nonce=plan["round_nonce"],
            beat=beat,
        )

    def test_validity_window_is_exactly_two_beats(self) -> None:
        self.office.set_custody(
            "head-jia", [{"hall_id": "甲", "start_beat": 0, "end_beat": 10, "witnessed": True}]
        )
        rnd = self.office.open_round("甲", self.lock["lock_id"], protected_chars=self.protected)
        plan = self.office.plan_for(rnd["round_id"], "hidden")
        for beat, expected in [(0, "passed"), (1, "passed"), (2, "under_inspection")]:
            result = self.office.submit_inspection(
                plan["plan_id"], self._capture(plan, self.head_jia, "甲", beat), "alice"
            )
            self.assertEqual(result["status"], expected, beat)

    def test_marker_stays_in_margin_and_never_covers_protected(self) -> None:
        rnd = self.office.open_round("甲", self.lock["lock_id"], protected_chars=self.protected)
        plan = self.office.plan_for(rnd["round_id"], "visible")
        marker = {(x, y) for x, y in plan["marker_cells"]}
        protected_cols = set(plan["protected_columns"])
        margin = set(plan["margin_columns"])
        self.assertTrue(marker)
        self.assertTrue(all(x in margin for x, _ in marker))
        self.assertFalse(margin & protected_cols)

    def test_identical_picture_from_old_round_cannot_sign_new_round(self) -> None:
        self.office.set_custody(
            "head-yi", [{"hall_id": "乙", "start_beat": 0, "end_beat": 20, "witnessed": True}]
        )
        old = self.office.open_round("乙", self.lock["lock_id"], protected_chars=self.protected, start_beat=0)
        old_plan = self.office.plan_for(old["round_id"], "hidden")
        old_read = self._capture(old_plan, self.head_yi, "乙", 1)
        self.office.close_round(old["round_id"])

        self.office.set_custody(
            "head-jia", [{"hall_id": "甲", "start_beat": 20, "end_beat": 30, "witnessed": True}]
        )
        new = self.office.open_round("甲", self.lock["lock_id"], protected_chars=self.protected, start_beat=20)
        new_plan = self.office.plan_for(new["round_id"], "hidden")
        self.assertEqual(old_read["picture"], new_plan["picture"])

        result = self.office.submit_inspection(new_plan["plan_id"], old_read, "alice")
        self.assertEqual(result["status"], "under_inspection")
        self.assertIn("stale_round_nonce", result["deficiencies"])

    def test_material_without_local_evidence_is_under_inspection(self) -> None:
        rnd = self.office.open_round("甲", self.lock["lock_id"], protected_chars=self.protected)
        plan = self.office.plan_for(rnd["round_id"], "visible")
        result = self.office.submit_inspection(plan["plan_id"], None, "alice")
        self.assertEqual(result["status"], "under_inspection")
        self.assertIn("missing_local_evidence", result["deficiencies"])

    def test_studio_canvas_readback_is_not_field_evidence(self) -> None:
        rnd = self.office.open_round("甲", self.lock["lock_id"], protected_chars=self.protected)
        plan = self.office.plan_for(rnd["round_id"], "hidden")
        forged = {
            "kind": "studio_canvas",
            "device_id": "head-jia",
            "hall_id": "甲",
            "round_nonce": plan["round_nonce"],
            "beat": 0,
            "picture": self.studio.read_canvas(self.lock["lock_id"]).matrix,
            "picture_hash": "",
            "credential": "forged",
        }
        result = self.office.submit_inspection(plan["plan_id"], forged, "alice")
        self.assertEqual(result["status"], "under_inspection")

    def test_hidden_requires_witnessed_current_custody(self) -> None:
        self.office.set_custody(
            "head-jia", [{"hall_id": "甲", "start_beat": 0, "end_beat": 10, "witnessed": False}]
        )
        rnd = self.office.open_round("甲", self.lock["lock_id"], protected_chars=self.protected)
        plan = self.office.plan_for(rnd["round_id"], "hidden")
        result = self.office.submit_inspection(
            plan["plan_id"], self._capture(plan, self.head_jia, "甲", 0), "alice"
        )
        self.assertEqual(result["status"], "under_inspection")
        self.assertIn("current_custody_not_witnessed", result["deficiencies"])

    def test_visible_option_does_not_need_custody(self) -> None:
        self.office.set_custody("head-jia", [])  # no custody at all
        rnd = self.office.open_round("甲", self.lock["lock_id"], protected_chars=self.protected)
        plan = self.office.plan_for(rnd["round_id"], "visible")
        result = self.office.submit_inspection(
            plan["plan_id"],
            self._capture(plan, self.head_jia, "甲", 0),
            "alice",
            observed_marker=plan["marker_cells"],
        )
        self.assertEqual(result["status"], "passed")

    def test_hall_forbidding_visible_marker_refuses_visible_option(self) -> None:
        self.office.set_custody(
            "head-yi", [{"hall_id": "乙", "start_beat": 0, "end_beat": 10, "witnessed": True}]
        )
        rnd = self.office.open_round("乙", self.lock["lock_id"], protected_chars=self.protected)
        plan = self.office.plan_for(rnd["round_id"], "visible")
        result = self.office.submit_inspection(
            plan["plan_id"],
            self._capture(plan, self.head_yi, "乙", 0),
            "bob",
            observed_marker=plan["marker_cells"],
        )
        self.assertEqual(result["status"], "under_inspection")
        self.assertIn("visible_marker_not_allowed_by_hall", result["deficiencies"])

    def test_device_from_other_hall_is_rejected(self) -> None:
        rnd = self.office.open_round("甲", self.lock["lock_id"], protected_chars=self.protected)
        plan = self.office.plan_for(rnd["round_id"], "hidden")
        result = self.office.submit_inspection(
            plan["plan_id"], self._capture(plan, self.head_yi, "甲", 0), "alice"
        )
        self.assertIn("device_not_registered_for_hall", result["deficiencies"])

    def test_revoked_signer_cannot_sign(self) -> None:
        self.office.set_custody(
            "head-jia", [{"hall_id": "甲", "start_beat": 0, "end_beat": 10, "witnessed": True}]
        )
        rnd = self.office.open_round("甲", self.lock["lock_id"], protected_chars=self.protected)
        plan = self.office.plan_for(rnd["round_id"], "hidden")
        self.office.revoke_signer("甲", "alice")
        result = self.office.submit_inspection(
            plan["plan_id"], self._capture(plan, self.head_jia, "甲", 0), "alice"
        )
        self.assertEqual(result["status"], "under_inspection")
        self.assertIn("signer_not_authorized", result["deficiencies"])

    def test_protected_substitution_invalidates_plan(self) -> None:
        raw = json.loads((PACKAGES / "fangyuan.json").read_text(encoding="utf-8"))
        bad = copy.deepcopy(raw)
        bad["primitives"]["xue"] = bad["primitives"]["xue"] + [
            {"op": "square", "x": 1, "y": 1} for _ in range(12)
        ]
        self.studio.import_dict(bad)
        bad_lock = self.studio.lock_layout("启明学校", package_id="fangyuan", line_width=16)
        # Open the round on the qualified picture, then adjudicate the bad lock
        # against it: the substituted protected glyph must invalidate the plan.
        self.studio.import_dict(raw)
        good_lock = self.studio.lock_layout("启明学校", package_id="fangyuan", line_width=16)
        rnd = self.office.open_round("甲", good_lock["lock_id"], protected_chars=self.protected)
        plan = self.office.plan_for(rnd["round_id"], "hidden")
        result = self.office.submit_inspection(
            plan["plan_id"], None, "alice", current_lock_id=bad_lock["lock_id"]
        )
        self.assertEqual(result["status"], "under_inspection")
        self.assertIn("plan_invalidated", result["deficiencies"])

    def test_margin_fill_invalidates_visible_plan(self) -> None:
        raw = json.loads((PACKAGES / "fangyuan.json").read_text(encoding="utf-8"))
        fill = copy.deepcopy(raw)
        fill["primitives"]["xiao"].append({"op": "square", "x": 3, "y": 0})
        self.studio.import_dict(fill)
        fill_lock = self.studio.lock_layout("启明学校", package_id="fangyuan", line_width=16)
        self.studio.import_dict(raw)
        good_lock = self.studio.lock_layout("启明学校", package_id="fangyuan", line_width=16)
        rnd = self.office.open_round("甲", good_lock["lock_id"], protected_chars=self.protected)
        plan = self.office.plan_for(rnd["round_id"], "visible")
        result = self.office.submit_inspection(
            plan["plan_id"], None, "alice", current_lock_id=fill_lock["lock_id"]
        )
        self.assertEqual(result["status"], "under_inspection")
        self.assertIn("margin_not_free", result["deficiencies"])

    def test_receipt_reopen_restricted_to_permitted_checker(self) -> None:
        self.office.set_custody(
            "head-jia", [{"hall_id": "甲", "start_beat": 0, "end_beat": 10, "witnessed": True}]
        )
        rnd = self.office.open_round("甲", self.lock["lock_id"], protected_chars=self.protected)
        plan = self.office.plan_for(rnd["round_id"], "hidden")
        read = self._capture(plan, self.head_jia, "甲", 0)
        receipt = self.office.submit_inspection(plan["plan_id"], read, "alice")
        self.assertEqual(receipt["status"], "passed")

        reopened = self.office.reopen_receipt(receipt["receipt_id"], "audit-jia")
        self.assertEqual(reopened["actual_read_picture"], read["picture"])
        self.assertTrue(reopened["pass_reason"])
        with self.assertRaises(Exception):
            self.office.reopen_receipt(receipt["receipt_id"], "audit-yi")

    def test_inspection_state_persists_across_office_instances(self) -> None:
        self.office.set_custody(
            "head-jia", [{"hall_id": "甲", "start_beat": 0, "end_beat": 10, "witnessed": True}]
        )
        rnd = self.office.open_round("甲", self.lock["lock_id"], protected_chars=self.protected)
        plan = self.office.plan_for(rnd["round_id"], "hidden")
        fresh = InspectionOffice(self.studio)
        read = self._capture(plan, self.head_jia, "甲", 0)
        receipt = fresh.submit_inspection(plan["plan_id"], read, "alice")
        self.assertEqual(receipt["status"], "passed")

    def test_fresh_result_for_another_small_image(self) -> None:
        small = self.studio.lock_layout("永", package_id="fangyuan", line_width=16)
        self.office.set_custody(
            "head-jia", [{"hall_id": "甲", "start_beat": 60, "end_beat": 70, "witnessed": True}]
        )
        rnd = self.office.open_round("甲", small["lock_id"], protected_chars=["永"], start_beat=60)
        plan = self.office.plan_for(rnd["round_id"], "hidden")
        receipt = self.office.submit_inspection(
            plan["plan_id"], self._capture(plan, self.head_jia, "甲", 60), "alice"
        )
        self.assertEqual(receipt["status"], "passed")
        self.assertEqual(receipt["actual_read_picture"], small["canvas"]["matrix"])

    def test_witness_reestablished_after_hall_change_for_new_round(self) -> None:
        # Device moves 甲 -> 乙; its 甲 segment cannot sponsor a new 乙 round.
        self.office.register_device("head-both", "sb", halls=["甲", "乙"])
        head = ReadHead("head-both", "sb")
        self.office.set_custody(
            "head-both",
            [
                {"hall_id": "甲", "start_beat": 0, "end_beat": 5, "witnessed": True},
                {"hall_id": "乙", "start_beat": 5, "end_beat": 10, "witnessed": False},
            ],
        )
        rnd = self.office.open_round("乙", self.lock["lock_id"], protected_chars=self.protected, start_beat=6)
        plan = self.office.plan_for(rnd["round_id"], "hidden")
        broken = self.office.submit_inspection(
            plan["plan_id"], self._capture(plan, head, "乙", 6), "bob"
        )
        self.assertEqual(broken["status"], "under_inspection")
        self.assertIn("current_custody_not_witnessed", broken["deficiencies"])

        # A new witnessed 乙 segment re-establishes custody for a later round.
        self.office.set_custody(
            "head-both",
            [
                {"hall_id": "甲", "start_beat": 0, "end_beat": 5, "witnessed": True},
                {"hall_id": "乙", "start_beat": 10, "end_beat": 20, "witnessed": True},
            ],
        )
        rnd2 = self.office.open_round("乙", self.lock["lock_id"], protected_chars=self.protected, start_beat=11)
        plan2 = self.office.plan_for(rnd2["round_id"], "hidden")
        ok = self.office.submit_inspection(
            plan2["plan_id"], self._capture(plan2, head, "乙", 11), "bob"
        )
        self.assertEqual(ok["status"], "passed")

    def test_both_modes_save_reopenable_receipts(self) -> None:
        self.office.set_custody(
            "head-jia", [{"hall_id": "甲", "start_beat": 0, "end_beat": 10, "witnessed": True}]
        )
        rnd = self.office.open_round("甲", self.lock["lock_id"], protected_chars=self.protected)
        pv = self.office.plan_for(rnd["round_id"], "visible")
        ph = self.office.plan_for(rnd["round_id"], "hidden")
        rv = self.office.submit_inspection(
            pv["plan_id"], self._capture(pv, self.head_jia, "甲", 0), "alice",
            observed_marker=pv["marker_cells"],
        )
        rh = self.office.submit_inspection(
            ph["plan_id"], self._capture(ph, self.head_jia, "甲", 0), "alice"
        )
        self.assertEqual(rv["status"], "passed")
        self.assertEqual(rh["status"], "passed")
        for receipt in (rv, rh):
            reopened = self.office.reopen_receipt(receipt["receipt_id"], "audit-jia")
            self.assertEqual(reopened["actual_read_picture"], receipt["actual_read_picture"])
            self.assertTrue(reopened["pass_reason"])


if __name__ == "__main__":
    unittest.main()
