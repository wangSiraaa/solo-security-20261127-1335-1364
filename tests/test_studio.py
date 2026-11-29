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
from subtitle_studio import Archive, Verifier, Region, APPROVED, PRIVATE, find_crossings, partition_page  # noqa: E402
from subtitle_studio.plate import validate_plate  # noqa: E402
from subtitle_studio.acceptance import run_acceptance  # noqa: E402
from subtitle_studio.errors import (  # noqa: E402
    DisclosureError,
    ExpiredCredentialError,
    PackageQuotaError,
    ReopenNotAvailableError,
    StaleAdmissionError,
    UnqualifiedPressError,
    WrongPlateError,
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

    # ---------- plate credentials ----------

    def test_plate_credential_is_integrity_checked(self) -> None:
        lock = self.studio.lock_layout("王", package_id="fangyuan", line_width=16)
        cred = self.studio.issue_plate_credential(lock["lock_id"])
        self.assertEqual(cred["version"], 1)
        self.assertTrue(cred["all_whole"])
        self.assertTrue(self.studio.verify_plate_credential(cred["credential_id"])["valid"])

        tampered = copy.deepcopy(cred)
        tampered["matrix"][0][0] ^= 1
        with self.assertRaises(Exception):
            validate_plate(tampered)

    def test_plate_credential_records_substitutions(self) -> None:
        narrow = self.studio.lock_layout("永", package_id="fangyuan", line_width=15)
        cred = self.studio.issue_plate_credential(narrow["lock_id"])
        self.assertEqual(cred["substituted_count"], 1)
        self.assertEqual(cred["glyphs"][0]["outcome"], "substituted")
        self.assertFalse(cred["all_whole"])

    def test_identical_pixels_different_revision_get_new_version(self) -> None:
        lock = self.studio.lock_layout("王", package_id="fangyuan", line_width=16)
        cred_a = self.studio.issue_plate_credential(lock["lock_id"])

        raw = json.loads((PACKAGES / "fangyuan.json").read_text(encoding="utf-8"))
        revised = copy.deepcopy(raw)
        revised["version"] = "9.9.9"
        self.studio.import_dict(revised)
        lock_b = self.studio.lock_layout("王", package_id="fangyuan", line_width=16)
        self.assertEqual(lock_b["canvas"]["matrix"], lock["canvas"]["matrix"])

        cred_b = self.studio.issue_plate_credential(lock_b["lock_id"])
        self.assertEqual(cred_b["version"], cred_a["version"] + 1)
        self.assertNotEqual(cred_b["credential_id"], cred_a["credential_id"])
        self.assertEqual(cred_b["supersedes"], cred_a["credential_id"])

    # ---------- archive ----------

    def _archive_with_page(self) -> tuple[Archive, dict[str, object], dict[str, object], dict[str, object]]:
        tmp = self.tmp.name
        archive = Archive(Path(tmp) / "archive")
        machine = {"canvas_width": 16, "canvas_height": 6, "work_budget": 32, "cell_budget": 12}
        archive.register_press("press_a", machine=machine)
        archive.register_press("press_b", machine=dict(machine))
        archive.open_shift("shift_1", qualified_presses=["press_a"])
        lock = self.studio.lock_layout("王", package_id="fangyuan", line_width=16)
        cred = self.studio.issue_plate_credential(lock["lock_id"])
        order = archive.open_plate_order(credential_id=cred["credential_id"], shift_id="shift_1")
        delivery = archive.record_delivery(
            credential_id=cred["credential_id"],
            press_id="press_a",
            delivery_no="A-1",
            actual_matrix=lock["canvas"]["matrix"],
            shift_id="shift_1",
        )
        return archive, lock, cred, order, delivery

    def test_ordinary_enrollment(self) -> None:
        archive, _lock, cred, order, delivery = self._archive_with_page()
        enrollment = archive.enroll(order["order_id"], delivery["delivery_id"], plates=self.studio.plates)
        self.assertEqual(enrollment["version"], cred["version"])
        self.assertEqual(enrollment["substituted_count"], 0)
        self.assertEqual(len(archive.list_enrollments()), 1)

    def test_wrong_plate_pixels_equal_revision_differs(self) -> None:
        archive, _lock, cred_a, _order, delivery = self._archive_with_page()

        raw = json.loads((PACKAGES / "fangyuan.json").read_text(encoding="utf-8"))
        revised = copy.deepcopy(raw)
        revised["version"] = "revised"
        self.studio.import_dict(revised)
        lock_b = self.studio.lock_layout("王", package_id="fangyuan", line_width=16)
        cred_b = self.studio.issue_plate_credential(lock_b["lock_id"])
        order_b = archive.open_plate_order(credential_id=cred_b["credential_id"], shift_id="shift_1")

        with self.assertRaises(WrongPlateError):
            archive.enroll(order_b["order_id"], delivery["delivery_id"], plates=self.studio.plates)

    def test_unqualified_press_refused(self) -> None:
        archive, lock, cred, _order, _delivery = self._archive_with_page()
        order = archive.open_plate_order(credential_id=cred["credential_id"], shift_id="shift_1")
        bad = archive.record_delivery(
            credential_id=cred["credential_id"],
            press_id="press_b",
            delivery_no="B-1",
            actual_matrix=lock["canvas"]["matrix"],
            shift_id="shift_1",
        )
        with self.assertRaises(UnqualifiedPressError):
            archive.enroll(order["order_id"], bad["delivery_id"], plates=self.studio.plates)

    def test_expired_allows_history_not_new_print(self) -> None:
        archive, lock, cred, order, delivery = self._archive_with_page()
        enrollment = archive.enroll(order["order_id"], delivery["delivery_id"], plates=self.studio.plates)
        self.studio.expire_plate_credential(cred["credential_id"])

        history = archive.verify_enrollment(enrollment["enrollment_id"], plates=self.studio.plates)
        self.assertTrue(history["valid"])
        self.assertTrue(history["historical_only"])

        order2 = archive.open_plate_order(credential_id=cred["credential_id"], shift_id="shift_1")
        delivery2 = archive.record_delivery(
            credential_id=cred["credential_id"],
            press_id="press_a",
            delivery_no="A-2",
            actual_matrix=lock["canvas"]["matrix"],
            shift_id="shift_1",
        )
        with self.assertRaises(ExpiredCredentialError):
            archive.enroll(order2["order_id"], delivery2["delivery_id"], plates=self.studio.plates)

    # ---------- verification service ----------

    def _crossing_page(self) -> tuple[list[list[int]], list[Region]]:
        lock = self.studio.lock_layout("王", package_id="fangyuan", line_width=16)
        regions = [
            Region("public_col", APPROVED, 0, 1),
            Region("private_seal", PRIVATE, 1, 16),
        ]
        return lock["canvas"]["matrix"], regions

    def test_find_crossings_identifies_seam_without_private_values(self) -> None:
        matrix, regions = self._crossing_page()
        crossings = find_crossings(matrix, regions)
        self.assertTrue(crossings)
        self.assertTrue(all(c["axis"] == "vertical" and c["seam"] == 1 for c in crossings))
        # No value field that could reconstruct the private region.
        for c in crossings:
            self.assertNotIn("v", c)

    def test_public_attestation_is_boundary_contained(self) -> None:
        matrix, regions = self._crossing_page()
        verifier = Verifier(verifier_id="v")
        session = verifier.intake_witness(matrix, regions)
        att = verifier.serve_approved(session["handoff_id"])["attestations"]["public_col"]
        checked = verifier.verify_approved_attestation(att)
        self.assertTrue(checked["boundary_contained"])
        self.assertEqual(checked["bounds"]["x0"], 0)

    def test_private_region_never_served_as_readback(self) -> None:
        matrix, regions = self._crossing_page()
        verifier = Verifier(verifier_id="v")
        session = verifier.intake_witness(matrix, regions)
        with self.assertRaises(DisclosureError):
            verifier.serve_approved(session["handoff_id"], ["private_seal"])

    def test_late_linkage_provable_while_source_retained(self) -> None:
        matrix, regions = self._crossing_page()
        verifier = Verifier(verifier_id="v")
        session = verifier.intake_witness(matrix, regions)
        answer = verifier.challenge_linkage(session["handoff_id"])
        self.assertTrue(answer["proven"])
        self.assertFalse(answer["private_cells_exposed"])
        self.assertTrue(verifier.verify_minimal_proof(session["handoff_id"], answer["minimal_proof"]))

    def test_revoked_reopen_cannot_prove_nor_witness_page(self) -> None:
        matrix, regions = self._crossing_page()
        verifier = Verifier(verifier_id="v")
        session = verifier.intake_witness(matrix, regions)
        verifier.revoke_reopen(session["handoff_id"])
        answer = verifier.challenge_linkage(session["handoff_id"])
        self.assertFalse(answer["proven"])
        self.assertTrue(answer["linkage_unprovable"])
        self.assertFalse(answer["whole_page_witness"])
        # Public, already-signed part still available.
        served = verifier.serve_approved(session["handoff_id"])
        self.assertEqual(served["served"], ["public_col"])
        self.assertFalse(served["whole_page_witness"])

    def test_no_retained_source_means_unprovable(self) -> None:
        matrix, regions = self._crossing_page()
        verifier = Verifier(verifier_id="v")
        session = verifier.intake_witness(matrix, regions, retain_full_source=False)
        answer = verifier.challenge_linkage(session["handoff_id"])
        self.assertFalse(answer["proven"])
        self.assertTrue(answer["linkage_unprovable"])

    def test_partition_rejects_overlap_and_gap(self) -> None:
        with self.assertRaises(Exception):
            partition_page([Region("a", APPROVED, 0, 8), Region("b", PRIVATE, 4, 16)], 16, 6)
        with self.assertRaises(Exception):
            partition_page([Region("a", APPROVED, 0, 8)], 16, 6)

    def test_local_proofs_design_survives_but_never_resolves_crossing(self) -> None:
        matrix, regions = self._crossing_page()
        verifier = Verifier(verifier_id="v")
        session = verifier.intake_witness(matrix, regions, design="local_proofs")
        self.assertTrue(session["full_source_retained"] is False)
        # Public part is still served.
        served = verifier.serve_approved(session["handoff_id"])
        self.assertEqual(served["served"], ["public_col"])
        # Crossing cannot be proven by local proofs alone, and it never escalates.
        answer = verifier.challenge_linkage(session["handoff_id"])
        self.assertFalse(answer["proven"])
        self.assertTrue(answer["linkage_unprovable"])
        self.assertFalse(answer["whole_page_witness"])

    def test_authorization_evidence_auditable(self) -> None:
        matrix, regions = self._crossing_page()
        verifier = Verifier(verifier_id="v")
        session = verifier.intake_witness(matrix, regions)
        evidence = verifier.authorization_evidence(session["handoff_id"])
        self.assertTrue(verifier.verify_authorization_evidence(session["handoff_id"], evidence)["valid"])
        verifier.revoke_reopen(session["handoff_id"])
        evidence2 = verifier.authorization_evidence(session["handoff_id"])
        checked = verifier.verify_authorization_evidence(session["handoff_id"], evidence2)
        self.assertFalse(checked["reopen_allowed"])
        self.assertEqual(checked["revocation_count"], 1)


if __name__ == "__main__":
    unittest.main()
