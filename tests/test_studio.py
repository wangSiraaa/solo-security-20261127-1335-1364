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
from subtitle_studio.acceptance import run_acceptance  # noqa: E402
from subtitle_studio.errors import PackageQuotaError, ProofError, StaleAdmissionError, StudioError  # noqa: E402
from subtitle_studio.proofs import ProofRegistry, match_positions  # noqa: E402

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


class ProofTracingTests(unittest.TestCase):
    ADM = "adm_test"

    def _registry(self, jia: str = "1001", yi: str = "0011") -> ProofRegistry:
        registry = ProofRegistry()
        registry.add_item("item_jia", "甲", "lock_jia", self.ADM, jia)
        registry.add_item("item_yi", "乙", "lock_yi", self.ADM, yi)
        return registry

    def test_single_translation_only(self) -> None:
        # "11" cannot sit on "101" at one shared translation.
        self.assertEqual(match_positions(["101"], ["11"], starts=[0, 1]), [])
        # But it fits at x=0 on "110".
        self.assertEqual(len(match_positions(["110"], ["11"], starts=[0])), 1)

    def test_question_marks_are_unmeasurable(self) -> None:
        positions = match_positions(["1001"], ["1?0"], starts=[0])
        self.assertEqual(positions, [{"x": 0, "y": 0, "direction": "ltr"}])

    def test_rtl_uses_trailing_leading_cell(self) -> None:
        positions = match_positions(["1001"], ["10"], direction="rtl", starts=[3])
        self.assertEqual(positions, [{"x": 3, "y": 0, "direction": "rtl"}])

    def test_example_scan_names_jia(self) -> None:
        trace = self._registry().trace("10", direction="ltr", starts=[0])
        self.assertEqual(trace["inquiry"]["status"], "named")
        self.assertEqual(trace["inquiry"]["target"], "甲")
        self.assertEqual(trace["compatible_recipients"], ["甲"])
        self.assertEqual(trace["inquiry"]["public_recipients"], ["甲"])

    def test_ambiguous_pages_hold_pending(self) -> None:
        trace = self._registry(yi="1011").trace("10", direction="ltr", starts=[0])
        self.assertEqual(trace["inquiry"]["status"], "pending")
        self.assertIsNone(trace["inquiry"]["target"])
        self.assertIsNone(trace["inquiry"]["public_recipients"])
        self.assertEqual(set(trace["compatible_recipients"]), {"甲", "乙"})

    def test_transfer_moves_target_to_actual_holder(self) -> None:
        registry = self._registry()
        registry.add_transfer("item_jia", "乙", "2026-01-01T10:00:00", seq=1, from_person="甲")
        trace = registry.trace("10", direction="ltr", starts=[0], at="2026-01-01T12:00:00")
        self.assertEqual(trace["inquiry"]["status"], "named")
        self.assertEqual(trace["inquiry"]["target"], "乙")
        # The matching page is still 甲's own delivered sheet.
        self.assertEqual(trace["compatible_recipients"], ["甲"])

    def test_transfer_after_dispute_does_not_move_target(self) -> None:
        registry = self._registry()
        registry.add_transfer("item_jia", "乙", "2026-01-02T10:00:00", seq=1)
        trace = registry.trace("10", direction="ltr", starts=[0], at="2026-01-01T12:00:00")
        self.assertEqual(trace["inquiry"]["target"], "甲")

    def test_same_day_order_is_respected(self) -> None:
        registry = self._registry()
        # Two hand-offs on the same day; only the one with earlier seq counts.
        registry.add_transfer("item_jia", "乙", "2026-01-01T10:00:00", seq=5)
        registry.add_transfer("item_jia", "丙", "2026-01-01T10:00:00", seq=2)
        trace = registry.trace("10", direction="ltr", starts=[0], at="2026-01-01T10:00:00", at_seq=3)
        # seq 2 (->丙) happened; seq 5 (->乙) did not yet.
        self.assertEqual(trace["custody"]["item_jia"], "丙")

    def test_incoherent_transfer_path_is_pending(self) -> None:
        registry = self._registry()
        # Claim the sheet was handed off by someone who never held it.
        registry.add_transfer("item_jia", "丙", "2026-01-01T10:00:00", seq=1, from_person="丁")
        trace = registry.trace("10", direction="ltr", starts=[0], at="2026-01-02T00:00:00")
        self.assertEqual(trace["inquiry"]["status"], "pending")
        self.assertIsNone(trace["inquiry"]["target"])

    def test_no_compatible_pages(self) -> None:
        trace = self._registry().trace("1111", direction="ltr", starts=[0])
        self.assertEqual(trace['inquiry']['status'], "none")
        self.assertEqual(trace["compatible_recipients"], [])
        self.assertIsNone(trace["inquiry"]["public_recipients"])

    def test_claim_recall_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            registry = ProofRegistry(d)
            registry.add_item("item_jia", "甲", "lock_jia", self.ADM, "1001")
            trace = registry.trace("10", direction="ltr", starts=[0], note="fragment-1")
            self.assertIsNotNone(trace["claim_id"])

            reopened = ProofRegistry(d)
            claim = reopened.recall_claim(trace["claim_id"])
            self.assertEqual(claim["target"], "甲")
            self.assertEqual(claim["pages"][0]["lock_id"], "lock_jia")
            self.assertEqual(claim["pages"][0]["admission_id"], self.ADM)
            self.assertEqual(claim["note"], "fragment-1")
            self.assertEqual(reopened.pending_traces(), [])

    def test_pending_trace_is_not_claimable(self) -> None:
        trace = self._registry(yi="1011").trace("10", direction="ltr", starts=[0])
        self.assertIsNone(trace["claim_id"])
        self.assertEqual(len(self._registry().pending_traces()), 0)

    def test_invalid_scan_rejected(self) -> None:
        with self.assertRaises(ProofError):
            self._registry().trace("1x0", direction="ltr")

    def test_unknown_transfer_item_rejected(self) -> None:
        registry = ProofRegistry()
        with self.assertRaises(ProofError):
            registry.add_transfer("missing", "乙", "2026-01-01T00:00:00")


class StudioProofIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.studio = FontStudio(store_dir=self.tmp.name)
        self.receipt = self.studio.import_path(PACKAGES / "fangyuan.json")
        self.lock = self.studio.lock_layout("启明学校", package_id="fangyuan", line_width=16)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_register_binds_real_page_and_batch(self) -> None:
        item = self.studio.register_proof_sheet(
            "item_a",
            "甲",
            lock_id=self.lock["lock_id"],
            region=[0, 0, 4, 2],
        )
        self.assertEqual(item["admission_id"], self.lock["admission_id"])
        self.assertEqual(item["package_hash"], self.lock["package_hash"])
        # The delivered pattern equals the real locked cells, not a template.
        matrix = self.lock["canvas"]["matrix"]
        expected = ["".join(str(matrix[r][c]) for c in range(4)) for r in range(2)]
        self.assertEqual(item["pattern"], expected)

    def test_ideal_template_mismatch_is_flagged_not_substituted(self) -> None:
        item = self.studio.register_proof_sheet(
            "item_a",
            "甲",
            lock_id=self.lock["lock_id"],
            region=[0, 0, 4, 2],
            expected_pattern=["0000", "0000"],
        )
        self.assertTrue(item["template_mismatch"])
        # Delivered page retained; the ideal template did not overwrite it.
        matrix = self.lock["canvas"]["matrix"]
        real = ["".join(str(matrix[r][c]) for c in range(4)) for r in range(2)]
        self.assertEqual(item["pattern"], real)

    def test_wrong_batch_binding_rejected(self) -> None:
        with self.assertRaises(StudioError):
            self.studio.register_proof_sheet(
                "item_a",
                "甲",
                lock_id=self.lock["lock_id"],
                admission_id="adm_not_real",
                pattern="11",
            )

    def test_region_outside_page_rejected(self) -> None:
        with self.assertRaises(StudioError):
            self.studio.register_proof_sheet(
                "item_a",
                "甲",
                lock_id=self.lock["lock_id"],
                region=[0, 0, 999, 2],
            )

    def test_end_to_end_trace_and_recall(self) -> None:
        self.studio.register_proof_sheet(
            "item_a", "甲", lock_id=self.lock["lock_id"], region=[0, 0, 4, 2]
        )
        trace = self.studio.trace_scan(["11"], direction="ltr", starts=[0])
        self.assertEqual(trace["inquiry"]["status"], "named")
        self.assertEqual(trace["inquiry"]["target"], "甲")
        claim = self.studio.proofs.recall_claim(trace["claim_id"])
        self.assertEqual(claim["pages"][0]["lock_id"], self.lock["lock_id"])


if __name__ == "__main__":
    unittest.main()
