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
from subtitle_studio.errors import PackageQuotaError, StaleAdmissionError  # noqa: E402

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


class BlindReviewTests(unittest.TestCase):
    """Focused unit tests for the source-blind production flow."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.studio = FontStudio(store_dir=self.tmp.name)
        from subtitle_studio.acceptance import _same_drawing_packages

        self.jia_raw, self.yi_raw = _same_drawing_packages()
        self.jia = self.studio.import_dict(self.jia_raw)
        self.yi = self.studio.import_dict(self.yi_raw)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _desk(self):
        from subtitle_studio import BlindPolicy, BlindReviewDesk

        policy = BlindPolicy(
            reviewer_shift={"r1": "A", "r2": "A"},
            seat_tokens={"r1": "t1", "r2": "t2"},
            leader_token="L",
            source_officer_token="O",
            scheduling_token="S",
            conflicts={"jia": {"r1"}},
        )
        return BlindReviewDesk(self.studio, policy)

    def test_same_drawing_is_byte_identical_in_public_ticket(self) -> None:
        desk = self._desk()
        a = desk.produce_work_order(package_id="jia", text="口", batch_id="b")
        b = desk.produce_work_order(package_id="yi", text="口", batch_id="b")
        # Distinct tickets, but identical public proof (no source tell).
        self.assertNotEqual(a["work_order_id"], b["work_order_id"])
        self.assertEqual(a["presentable_proof"], b["presentable_proof"])

    def test_public_ticket_carries_no_source_material(self) -> None:
        desk = self._desk()
        ticket = desk.produce_work_order(package_id="jia", text="口")
        blob = json.dumps(ticket, ensure_ascii=False)
        for token in ("jia", "yi", "甲社", "乙社",
                      self.jia["content_hash"], self.jia["admission_id"]):
            self.assertNotIn(token, blob)

    def test_avoidance_and_rotation_decide_taker(self) -> None:
        desk = self._desk()
        tk = desk.produce_work_order(package_id="jia", text="口")
        desk.seal_work_order(tk["work_order_id"], active_shift="A",
                             sealed_selection={"sealed_candidate_ids": ["r1", "r2"]})
        self.assertFalse(desk.can_take(tk["work_order_id"], "r1", active_shift="A"))
        self.assertTrue(desk.can_take(tk["work_order_id"], "r2", active_shift="A"))
        self.assertFalse(desk.can_take(tk["work_order_id"], "r2", active_shift="B"))

    def test_leader_needs_real_return(self) -> None:
        desk = self._desk()
        tk = desk.produce_work_order(package_id="jia", text="口")
        self.assertFalse(desk.deliver_to_leader(tk["ticket_id"], "r2")["delivered"])
        seal = desk.seal_work_order(tk["work_order_id"], active_shift="A",
                                    sealed_selection={"sealed_candidate_ids": ["r2"]})
        desk.submit_return(tk["ticket_id"], "r2",
                           seal_fingerprint=seal["seal_fingerprint"], token="t2",
                           active_shift="A")
        out = desk.deliver_to_leader(tk["ticket_id"], "r2", active_shift="A")
        self.assertTrue(out["delivered"])

    def test_unauthenticated_probing_is_opaque(self) -> None:
        desk = self._desk()
        a = desk.produce_work_order(package_id="jia", text="口")
        b = desk.produce_work_order(package_id="yi", text="口")
        probes = {
            json.dumps(desk.public_eligibility_query(tid, name, token=tok), sort_keys=True)
            for tid in (a["ticket_id"], b["ticket_id"])
            for name in ("r1", "r2", "nobody")
            for tok in (None, "", "wrong")
        }
        self.assertEqual(len(probes), 1)  # single opaque envelope
        r1 = desk.submit_return(a["ticket_id"], "outsider", seal_fingerprint="x")
        r2 = desk.submit_return(b["ticket_id"], "outsider", seal_fingerprint="x")
        self.assertEqual(r1, r2)

    def test_reseal_and_rotation_gates(self) -> None:
        desk = self._desk()
        tk = desk.produce_work_order(package_id="jia", text="口")
        seal = desk.seal_work_order(tk["work_order_id"], active_shift="A",
                                    sealed_selection={"sealed_candidate_ids": ["r2"]})
        with self.assertRaises(Exception):
            desk.reseal_work_order(tk["work_order_id"], source_officer_token="bad",
                                   added_candidates=["r3"])
        resealed = desk.reseal_work_order(tk["work_order_id"],
                                          source_officer_token="O",
                                          added_candidates=["r3"], active_shift="A")
        self.assertNotEqual(resealed["seal_fingerprint"], seal["seal_fingerprint"])
        # Old-fingerprint return is refused.
        out = desk.submit_return(tk["ticket_id"], "r3",
                                 seal_fingerprint=seal["seal_fingerprint"], token="t3")
        self.assertEqual(out, desk._OPAQUE_RETURN)

    def test_stale_locked_page_blocks_archive(self) -> None:
        desk = self._desk()
        tk = desk.produce_work_order(package_id="jia", text="口")
        seal = desk.seal_work_order(tk["work_order_id"], active_shift="A",
                                    sealed_selection={"sealed_candidate_ids": ["r2"]})
        desk.submit_return(tk["ticket_id"], "r2",
                           seal_fingerprint=seal["seal_fingerprint"], token="t2",
                           active_shift="A")
        changed = desk.current_production_of(
            desk.produce_work_order(package_id="yi", text="口")["work_order_id"]
        )
        out = desk.deliver_to_leader(tk["ticket_id"], "r2", active_shift="A",
                                     current_production=changed)
        self.assertFalse(out["delivered"])
        self.assertEqual(out["reason_class"], "stale_locked_page")

    def test_delegated_officer_witness_not_transferable(self) -> None:
        desk = self._desk()
        tk = desk.produce_work_order(package_id="jia", text="口")
        w = desk.delegate_officer_check(tk["work_order_id"], officer_token="O",
                                        candidate_ids=["r1", "r2"], active_shift="A")
        self.assertEqual(w["cleared"], ["r2"])
        self.assertEqual(w["withheld"], {"r1": "avoidance_conflict"})
        from subtitle_studio import BlindReviewError

        with self.assertRaises(BlindReviewError):
            desk.verify_officer_witness(w, scheduling_token="not-S")
        self.assertTrue(desk.verify_officer_witness(w, scheduling_token="S"))
        self.assertFalse(desk.can_take(tk["work_order_id"], "r1", active_shift="A"))
        self.assertTrue(desk.can_take(tk["work_order_id"], "r2", active_shift="A"))


if __name__ == "__main__":
    unittest.main()
