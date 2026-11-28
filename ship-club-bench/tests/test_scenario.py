import unittest
from fractions import Fraction

from club_bench.bench import ReceiptError, ReceiptJournal
from club_bench.fixture import verify_signature
from club_bench.loading import LoadingPlan, TrimBallast
from club_bench.loading_desk import CargoBrief
from club_bench.model import build_catalog
from club_bench.scenario import (
    attempt_old_receipt,
    build_fixture,
    capture_reference_library,
    equivalence_partition,
    filter_reference_library,
    identify_mounting,
    loading_scenario,
    make_challenge,
    splice_old_side,
)


class EndToEndScenarioTest(unittest.TestCase):
    def setUp(self):
        self.fixture = build_fixture()
        self.challenge = make_challenge("race-2026-11-28")
        self.library = capture_reference_library(
            self.fixture, self.challenge, sensor_direction="forward-key"
        )
        self.reverse_library = capture_reference_library(
            self.fixture, self.challenge, sensor_direction="reverse-key"
        )
        self.journal = ReceiptJournal(self.fixture.fixture_id, self.fixture.key)

    def test_exact_partition_allows_indistinguishable_b_pair(self):
        self.assertEqual(
            sorted(map(tuple, equivalence_partition(self.library, self.fixture.tolerance))),
            [("A1",), ("A2",), ("B1", "B2")],
        )
        a1, a2 = build_catalog()["A1"], build_catalog()["A2"]
        self.assertEqual(a1.shell_serial, a2.shell_serial)
        self.assertEqual(a1.model_name, a2.model_name)
        upright = self.library["A1"][0]["readings"]
        self.assertEqual(
            upright["left_draft"],
            self.library["A2"][0]["readings"]["left_draft"],
        )
        self.assertNotEqual(
            self.library["A1"][1]["readings"]["torque"],
            self.library["A2"][1]["readings"]["torque"],
        )

    def test_identifies_physical_mounting_and_rejects_name_or_shell_substitution(self):
        result, receipts, token = identify_mounting(
            self.fixture,
            self.journal,
            self.challenge,
            self.library,
            "race-session-a1",
            "clamp-7",
            "A1",
        )
        self.assertEqual(result.status, "identified")
        self.assertEqual(result.candidate_ids, ("A1",))
        self.assertTrue(
            all(verify_signature(self.fixture.key, r) for r in receipts)
        )
        # Opaque token does not reveal the assembly ID to the bench.
        self.assertNotIn("A1", token)

    def test_b_pair_remains_pending_without_fabricating_an_identity(self):
        result, _, _ = identify_mounting(
            self.fixture,
            self.journal,
            self.challenge,
            self.library,
            "race-session-b",
            "clamp-8",
            "B2",
        )
        self.assertEqual(result.status, "pending_distinction")
        self.assertEqual(result.candidate_ids, ("B1", "B2"))
        self.assertIsNone(result.decisive_nonce)

    def test_mount_identity_cannot_be_silently_reclamped(self):
        self.fixture.begin_session("remount-session", self.challenge)
        self.fixture.mount("remount-session", "one-clamp", "A1")
        with self.assertRaises(ValueError):
            self.fixture.mount("remount-session", "one-clamp", "A2")

    def test_sensor_direction_can_move_fact_between_pending_and_identified(self):
        forward_result, _, _ = identify_mounting(
            self.fixture,
            self.journal,
            self.challenge,
            self.library,
            "forward-b",
            "clamp-9",
            "B1",
            "forward-key",
        )
        self.assertEqual(forward_result.status, "pending_distinction")
        self.assertEqual(forward_result.candidate_ids, ("B1", "B2"))

        # Only B1 has a pre-captured reverse-key reference.  The observed B1
        # mounting is then identifiable in that direction; changing the
        # direction changes which fact the current signed suite can establish.
        partial_reverse = filter_reference_library(self.reverse_library, ("B1",))
        reverse_result, reverse_receipts, _ = identify_mounting(
            self.fixture,
            self.journal,
            self.challenge,
            partial_reverse,
            "reverse-b-partial",
            "clamp-10",
            "B1",
            "reverse-key",
        )
        self.assertEqual(reverse_result.status, "identified")
        self.assertEqual(reverse_result.candidate_ids, ("B1",))
        self.assertNotEqual(
            reverse_receipts[1]["readings"]["left_draft"],
            self.library["B1"][1]["readings"]["left_draft"],
        )

        # For the A pair the complete reverse library can identify the mount.
        complete_a_result, _, _ = identify_mounting(
            self.fixture,
            self.journal,
            self.challenge,
            self.reverse_library,
            "reverse-a-complete",
            "clamp-11",
            "A1",
            "reverse-key",
        )
        self.assertEqual(complete_a_result.status, "identified")
        self.assertEqual(complete_a_result.candidate_ids, ("A1",))

    def test_old_session_receipt_cannot_fill_current_left_gap(self):
        _, old_receipts, _ = identify_mounting(
            self.fixture,
            ReceiptJournal(self.fixture.fixture_id, self.fixture.key),
            self.challenge,
            self.library,
            "old-session",
            "old-clamp",
            "A2",
        )
        self.fixture.begin_session("new-session", self.challenge)
        token = self.fixture.mount("new-session", "new-clamp", "B1")
        current = self.fixture.observe("new-session", token, 1)
        # Use a genuinely different but valid old left ruler from A2.
        old_left = old_receipts[1]["readings"]["left_draft"]
        self.assertNotEqual(old_left, current["readings"]["left_draft"])
        spliced = splice_old_side(current, old_receipts[1])

        self.assertFalse(verify_signature(self.fixture.key, spliced))
        with self.assertRaises(ReceiptError):
            self.journal.record_identity(spliced, "new-session", "new-clamp")
        reason = attempt_old_receipt(
            self.journal, "new-clamp", "new-session", old_receipts[1]
        )
        self.assertIn("another session", reason)

        # A true receipt from a different clamp in the same current session is
        # also not evidence for the new clamp.
        other_token = self.fixture.mount("new-session", "other-clamp", "A2")
        other_receipt = self.fixture.observe("new-session", other_token, 0)
        other_reason = attempt_old_receipt(
            self.journal, "new-clamp", "new-session", other_receipt
        )
        self.assertIn("another mounting", other_reason)
        self.assertEqual(self.journal.rejected[0][1], "signature does not cover receipt payload")

    def test_robust_loading_count_changes_when_only_cargo_center_moves(self):
        self.fixture.begin_session("loading-session", self.challenge)
        first = CargoBrief(
            cargo_mass=Fraction(1),
            cargo_x=Fraction(0),
            cargo_z=Fraction(2),
            allowed_waterline=Fraction(3),
        )
        shifted = CargoBrief(
            cargo_mass=Fraction(1),
            cargo_x=Fraction(3),
            cargo_z=Fraction(2),
            allowed_waterline=Fraction(3),
        )
        first_commitments = loading_scenario(
            self.fixture, self.journal, "loading-session", ("B1", "B2"), first
        )
        shifted_commitments = loading_scenario(
            self.fixture, self.journal, "loading-session", ("B1", "B2"), shifted
        )
        self.assertEqual(
            [r["plan"]["plan_id"] for r in first_commitments],
            ["no-trim", "with-trim-1", "with-trim-2"],
        )
        self.assertEqual(
            [r["plan"]["plan_id"] for r in shifted_commitments],
            ["with-trim-2"],
        )
        for receipt in first_commitments + shifted_commitments:
            self.assertTrue(
                all(result["pass"] for result in receipt["results"].values())
            )

    def test_real_launch_uses_mounted_assembly_after_loading_commitment(self):
        _, _, mount_token = identify_mounting(
            self.fixture,
            self.journal,
            self.challenge,
            self.library,
            "launch-session",
            "launch-clamp",
            "B1",
        )
        plan = LoadingPlan(
            plan_id="with-trim-2",
            cargo_mass=Fraction(1),
            cargo_x=Fraction(2),
            cargo_z=Fraction(2),
            trim=TrimBallast("trim-2", Fraction(-1), Fraction(0), Fraction(2)),
        )
        receipt = self.fixture.verify_launch(
            "launch-session", mount_token, plan
        )
        self.assertEqual(receipt["receipt_type"], "launch_verification")
        self.assertEqual(receipt["mount_id"], "launch-clamp")
        self.journal.record_other(receipt, "launch-session")


if __name__ == "__main__":
    unittest.main()
