from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from duty_tape.excerpt import (
    build_excerpt_package,
    merkle_proof,
    merkle_root,
    merkle_verify,
    positions_for_shift,
    reverse_check_package,
    verify_excerpt_package,
)
from duty_tape.mediation import (
    DISPOSITION_MISMATCH,
    DISPOSITION_UNPROVEN,
    DISPOSITION_VERIFIED,
    MediationDesk,
    countersign,
)
from duty_tape.protocol import build_artifact, dependency_pin, seal_artifact, write_tape
from duty_tape.sealer import TestSealer

NOW = "2026-11-27T08:00:00+00:00"

LOCKERS_NEW = """locker_id,locker_number
L1,A-101
L2,B-207
"""

# Two shifts: the disputed night row is position 1; day is position 0.
DUTY_NEW = """date,shift,person_id,locker_id
2026-11-27,day,p2,L2
2026-11-27,night,p4,L1
"""

DUTY_OLD = """date,shift,person_id,locker_id
2026-11-27,day,p1,L1
2026-11-27,night,p3,L2
"""

NIGHT = {"date": "2026-11-27", "shift": "night"}
ALL_COLS = ["date", "shift", "person_id", "locker_id"]


class ExcerptFixture(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tempdir.name)
        self.sealer = TestSealer()

        self.lockers = build_artifact(
            batch="B-CASE", kind="lockers", generation=2, body=LOCKERS_NEW, issued_at=NOW
        )
        seal_artifact(self.lockers, self.sealer)
        self.duty = build_artifact(
            batch="B-CASE",
            kind="duty",
            generation=7,
            body=DUTY_NEW,
            issued_at=NOW,
            dependencies=[dependency_pin(self.lockers)],
        )
        seal_artifact(self.duty, self.sealer)

        self.night_pos = positions_for_shift(self.duty["body"], NIGHT)
        self.assertEqual(self.night_pos, [1])

    def tearDown(self) -> None:
        self._tempdir.cleanup()

    def package(self, *, columns=ALL_COLS, positions=None, approved=None, batch=None,
                case="CASE", body=None):
        if body is None and batch is None:
            artifact = self.duty
        else:
            artifact = build_artifact(
                batch=batch or "B-CASE", kind="duty", generation=7,
                body=body if body is not None else DUTY_NEW, issued_at=NOW,
            )
            seal_artifact(artifact, self.sealer)
        return build_excerpt_package(
            artifact,
            self.sealer,
            case_id=case,
            positions=positions if positions is not None else self.night_pos,
            columns=columns,
            approved_columns=approved if approved is not None else columns,
            issued_at=NOW,
        )

    def desk(self, *, approved=ALL_COLS, batch="B-CASE", source_digest=None,
             expected_positions=None, dependency_digests=None):
        desk = MediationDesk(self.sealer, clock=lambda: NOW)
        desk.accept(
            case_id="CASE",
            batch=batch,
            shift=dict(NIGHT),
            approved_columns=approved,
            intake_at=NOW,
            source_digest=source_digest if source_digest is not None else self.duty["digest"],
            expected_positions=expected_positions if expected_positions is not None
            else self.night_pos,
            dependency_digests=dependency_digests
            if dependency_digests is not None
            else {"lockers": self.lockers["digest"]},
        )
        return desk


class ReachabilityTests(ExcerptFixture):
    def test_baseline_both_routes_produce_certified_rulings(self):
        # Route 1: pre-issued offline package shipped with the volume.
        desk_a = self.desk()
        offline = self.package()
        a = desk_a.adjudicate("CASE", offline)
        self.assertEqual(a["verdict"], "verified_source")
        self.assertIsNotNone(a["certificate"])

        # Route 2: live countersign from the still-reachable issuing desk.
        desk_b = self.desk(approved=["shift", "locker_id"])
        signed = countersign(
            self.duty, self.sealer, case_id="CASE", positions=self.night_pos,
            columns=["locker_id", "shift"], issued_at=NOW, batch="B-CASE",
        )
        b = desk_b.adjudicate("CASE", signed)
        self.assertEqual(b["verdict"], "verified_source")
        self.assertIsNotNone(b["certificate"])

    def test_disconnected_but_offline_package_received_in_time_still_decides(self):
        # The mediation desk cannot reach the issuer any more, but the order
        # carried a compliant offline package that verifies with no network.
        desk = self.desk()
        desk.adjudicate("CASE", self.package())
        opened = desk.open_for_reader("CASE")
        self.assertEqual(opened["disposition"], DISPOSITION_VERIFIED)

    def test_disconnected_without_package_stays_unproven(self):
        # No countersign ever arrives; the bare page cannot be proved.
        desk = self.desk()
        result = desk.adjudicate("CASE", "date,shift\n2026-11-27,night\n")
        self.assertEqual(result["verdict"], "readable_unproven")
        self.assertIsNone(result["certificate"])


class MerkleTests(unittest.TestCase):
    def test_proofs_verify_and_tamper_fails(self):
        leaves = ["a", "b", "c", "d", "e"]
        root = merkle_root(leaves)
        for i, leaf in enumerate(leaves):
            self.assertTrue(merkle_verify(leaf, i, merkle_proof(leaves, i), root))
        self.assertFalse(merkle_verify("x", 1, merkle_proof(leaves, 1), root))


class VerifiedSourceTests(ExcerptFixture):
    def test_authorized_excerpt_is_proved_from_real_position(self):
        desk = self.desk()
        result = desk.adjudicate("CASE", self.package())
        self.assertEqual(result["verdict"], "verified_source")
        self.assertEqual(result["disposition"], DISPOSITION_VERIFIED)
        self.assertIsNotNone(result["certificate"])
        self.assertEqual(result["positions"], self.night_pos)
        self.assertEqual(result["rows"][0]["locker_id"], "L1")

    def test_reader_sees_only_approved_columns(self):
        desk = self.desk(approved=["shift", "locker_id"])
        desk.adjudicate("CASE", self.package(columns=["shift", "locker_id"], approved=["shift", "locker_id"]))
        opened = desk.open_for_reader("CASE")
        self.assertEqual(opened["reader_columns"], ["shift", "locker_id"])
        self.assertEqual(set(opened["rows"][0]), {"shift", "locker_id"})
        with self.assertRaises(Exception):
            desk.open_for_reader("CASE", ["date"])

    def test_offline_verification_needs_no_volume(self):
        pkg = self.package()
        v = verify_excerpt_package(pkg, self.sealer, expected_case_id="CASE")
        self.assertTrue(v.complete)
        self.assertEqual(v.rows[0]["locker_id"], "L1")


class SubstitutionTests(ExcerptFixture):
    def test_same_text_other_batch_is_mismatch(self):
        desk = self.desk()
        # Identical body text, different batch -> different signed witness.
        other = self.package(batch="B-OTHER")
        result = desk.adjudicate("CASE", other)
        self.assertEqual(result["verdict"], "mismatch")
        self.assertEqual(result["disposition"], DISPOSITION_MISMATCH)

    def test_other_position_same_shift_text_is_mismatch(self):
        desk = self.desk()
        # Point at the day row while claiming the night shift.
        wrong = self.package(positions=[0])
        result = desk.adjudicate("CASE", wrong)
        self.assertEqual(result["verdict"], "mismatch")

    def test_unauthorized_column_cannot_be_issued_or_verified(self):
        # Issuing desk refuses to sign beyond its mandate.
        with self.assertRaises(Exception):
            self.package(columns=ALL_COLS, approved=["date", "shift", "person_id"])
        # A package whose assertion exceeds its mandate is a mismatch.
        pkg = self.package(columns=ALL_COLS, approved=ALL_COLS)
        pkg["revealed_columns"] = ALL_COLS + ["locker_number"]
        v = verify_excerpt_package(pkg, self.sealer)
        self.assertEqual(v.verdict, "mismatch")

    def test_tampered_cell_breaks_commitment(self):
        pkg = self.package()
        pkg["positions"][0]["values"]["locker_id"] = "X-FORGED"
        v = verify_excerpt_package(pkg, self.sealer)
        self.assertEqual(v.verdict, "mismatch")

    def test_dependency_swap_is_mismatch(self):
        other_lockers = build_artifact(
            batch="B-CASE",
            kind="lockers",
            generation=2,
            body=LOCKERS_NEW.replace("A-101", "A-999"),
            issued_at=NOW,
        )
        seal_artifact(other_lockers, self.sealer)
        desk = self.desk()
        result = desk.adjudicate(
            "CASE",
            self.package(),
            expected_dependency_digests={"lockers": other_lockers["digest"]},
        )
        self.assertEqual(result["verdict"], "mismatch")


class UnprovenTests(ExcerptFixture):
    def test_raw_page_is_readable_but_unproven(self):
        desk = self.desk(approved=["date", "shift"])
        result = desk.adjudicate("CASE", "date,shift\n2026-11-27,night\n")
        self.assertEqual(result["verdict"], "readable_unproven")
        self.assertEqual(result["disposition"], DISPOSITION_UNPROVEN)
        self.assertIsNone(result["certificate"])

    def test_raw_page_cannot_leak_unapproved_columns(self):
        desk = self.desk(approved=["shift"])
        result = desk.adjudicate(
            "CASE", "date,shift,person_id,locker_id\n2026-11-27,night,p4,L1\n"
        )
        self.assertEqual(result["verdict"], "readable_unproven")
        for row in result["rows"]:
            self.assertEqual(set(row), {"shift"})


class ShrinkScopeTests(ExcerptFixture):
    def test_old_broad_package_still_proves_narrow_scope_without_leaking(self):
        desk = self.desk()
        desk.adjudicate("CASE", self.package())
        desk.shrink_scope("CASE", approved_columns=["date", "shift"])
        result = desk.adjudicate("CASE", self.package())  # old broad package
        self.assertEqual(result["verdict"], "verified_source")
        self.assertEqual(result["view_columns"], ["date", "shift"])
        self.assertEqual(set(result["rows"][0]), {"date", "shift"})
        opened = desk.open_for_reader("CASE")
        self.assertEqual(opened["reader_columns"], ["date", "shift"])

    def test_cannot_smuggle_old_locker_column_after_shrink(self):
        desk = self.desk()
        desk.adjudicate("CASE", self.package())
        desk.shrink_scope("CASE", approved_columns=["shift"])
        result = desk.adjudicate("CASE", self.package(), request_columns=["locker_id"])
        self.assertEqual(result["verdict"], "mismatch")

    def test_failed_attempt_preserves_prior_verified_ruling(self):
        desk = self.desk()
        desk.adjudicate("CASE", self.package())
        desk.adjudicate("CASE", "garbage,page\n")
        opened = desk.open_for_reader("CASE")
        self.assertEqual(opened["last_verified_disposition"], DISPOSITION_VERIFIED)
        self.assertIsNotNone(opened["last_verified_certificate"])


class CountersignTests(ExcerptFixture):
    def test_live_countersign_yields_verified_ruling(self):
        desk = self.desk(approved=["shift"])
        pkg = countersign(
            self.duty,
            self.sealer,
            case_id="CASE",
            positions=self.night_pos,
            columns=["shift"],
            issued_at=NOW,
            batch="B-CASE",
        )
        result = desk.adjudicate("CASE", pkg)
        self.assertEqual(result["verdict"], "verified_source")
        self.assertIsNotNone(result["certificate"])

    def test_countersign_wrong_batch_is_refused(self):
        with self.assertRaises(Exception):
            countersign(
                self.duty,
                self.sealer,
                case_id="CASE",
                positions=self.night_pos,
                columns=["shift"],
                issued_at=NOW,
                batch="B-OTHER",
            )

    def test_volume_can_only_be_countersigned_once_per_case(self):
        registry: dict = {}
        countersign(
            self.duty, self.sealer, case_id="CASE", positions=self.night_pos,
            columns=["shift"], issued_at=NOW, batch="B-CASE", registry=registry,
        )
        # A second, broader attempt after the signing window is refused, so a
        # narrowed authorization cannot be circumvented by re-signing.
        with self.assertRaises(Exception):
            countersign(
                self.duty, self.sealer, case_id="CASE", positions=self.night_pos,
                columns=["date", "shift", "person_id", "locker_id"],
                issued_at=NOW, batch="B-CASE", registry=registry,
            )


class ReverseCheckTests(ExcerptFixture):
    def test_real_volume_reverses_excerpt(self):
        pkg = self.package()
        result = reverse_check_package(pkg, self.duty, self.sealer)
        self.assertTrue(result["ok"], result["reasons"])

    def test_audit_only_lookalike_volume_does_not_reverse(self):
        # A fabricated "audit catalog" whose body merely looks similar must not
        # reverse a package signed against the real volume.
        fake = build_artifact(
            batch="B-CASE",
            kind="duty",
            generation=7,
            body=DUTY_NEW + "2026-11-27,day,p9,L9\n",
            issued_at=NOW,
        )
        seal_artifact(fake, self.sealer)
        pkg = self.package()
        result = reverse_check_package(pkg, fake, self.sealer)
        self.assertFalse(result["ok"])

    def test_old_per_table_volume_today_row_is_not_position_proof(self):
        old_lockers = build_artifact(
            batch="B-OLD", kind="lockers", generation=1,
            body="locker_id,locker_number\nL1,Z-901\nL2,Z-902\n", issued_at=NOW,
        )
        seal_artifact(old_lockers, self.sealer)
        old_duty = build_artifact(
            batch="B-OLD", kind="duty", generation=1, body=DUTY_OLD, issued_at=NOW,
            dependencies=[dependency_pin(old_lockers)],
        )
        seal_artifact(old_duty, self.sealer)

        # Someone builds a fresh package over a body with today's row appended
        # and signs it now; reverse-checking against the real old volume fails.
        extended = build_artifact(
            batch="B-OLD", kind="duty", generation=1,
            body=DUTY_OLD + "2026-11-27,day,p9,L9\n", issued_at=NOW,
        )
        seal_artifact(extended, self.sealer)
        pkg = build_excerpt_package(
            extended, self.sealer, case_id="OLD", positions=[0],
            columns=["locker_id"], issued_at=NOW,
        )
        self.assertFalse(reverse_check_package(pkg, old_duty, self.sealer)["ok"])


class DurableDeskTests(ExcerptFixture):
    def test_cases_survive_reopen(self):
        root = self.tmp / "med-desk"
        desk = MediationDesk(self.sealer, root=root, clock=lambda: NOW)
        desk.accept(
            case_id="CASE", batch="B-CASE", shift=dict(NIGHT),
            approved_columns=ALL_COLS, intake_at=NOW, source_digest=self.duty["digest"],
            expected_positions=self.night_pos, dependency_digests={"lockers": self.lockers["digest"]},
        )
        desk.adjudicate("CASE", self.package())

        reopened = MediationDesk(self.sealer, root=root, clock=lambda: NOW)
        opened = reopened.open_for_reader("CASE")
        self.assertEqual(opened["disposition"], DISPOSITION_VERIFIED)
        self.assertEqual(opened["original_order"]["shift"]["shift"], "night")


class CliMediationTest(unittest.TestCase):
    def test_self_authored_volume_through_everyday_entry(self):
        # An acceptance tester authors their own tables (no bundled examples)
        # and drives the ordinary CLI entry end to end.
        workspace = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            (tdp / "lockers.csv").write_text(
                "locker_id,locker_number\nK1,Q-700\nK2,Q-800\n", encoding="utf-8"
            )
            (tdp / "duty.csv").write_text(
                "date,shift,person_id,locker_id\n"
                "2026-12-01,early,p1,K1\n"
                "2026-12-01,late,p2,K2\n",
                encoding="utf-8",
            )
            base = [sys.executable, "-m", "duty_tape", "--root", str(tdp / "state")]

            def run(*a):
                proc = subprocess.run(
                    base + list(a), cwd=workspace, text=True, capture_output=True, check=False
                )
                self.assertIn(proc.returncode, (0, 2), proc.stderr + proc.stdout)
                return proc.returncode, json.loads(proc.stdout)

            run("issue", "--batch", "B-SELF", "--now", NOW,
                "--lockers", f"{tdp/'lockers.csv'}:1",
                "--duty", f"{tdp/'duty.csv'}:3", "--out", str(tdp / "vol.jsonl"))
            _, pre = run("excerpt", "--tape", str(tdp / "vol.jsonl"), "--batch", "B-SELF",
                         "--case", "S1", "--shift", "date=2026-12-01,shift=late",
                         "--columns", "shift", "--out", str(tdp / "pre.json"))
            _, accepted = run("med-accept", "--case", "S1", "--batch", "B-SELF",
                              "--shift", "date=2026-12-01,shift=late",
                              "--columns", "shift,locker_id", "--positions", "1",
                              "--source-digest", pre["source_digest"], "--now", NOW)
            self.assertEqual(accepted["accepted"]["expected_positions"], [1])
            run("excerpt", "--tape", str(tdp / "vol.jsonl"), "--batch", "B-SELF",
                "--case", "S1", "--shift", "date=2026-12-01,shift=late",
                "--columns", "shift,locker_id", "--out", str(tdp / "e.json"))
            code, decided = run("med-decide", "--case", "S1",
                                "--package", str(tdp / "e.json"), "--now", NOW)
            self.assertEqual(code, 0)
            self.assertEqual(decided["verdict"], "verified_source")
            self.assertEqual(decided["rows"][0]["locker_id"], "K2")
            _, opened = run("med-open", "--case", "S1", "--now", NOW)
            self.assertEqual(opened["reader_columns"], ["shift", "locker_id"])

    def test_issue_accept_decide_open_and_smuggle(self):
        workspace = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            tape = tdp / "vol.jsonl"
            excerpt = tdp / "excerpt.json"
            base = [sys.executable, "-m", "duty_tape", "--root", str(tdp / "state")]
            env_run = lambda *a: subprocess.run(
                base + list(a), cwd=workspace, text=True, capture_output=True, check=False
            )

            def run(*a):
                proc = env_run(*a)
                self.assertIn(proc.returncode, (0, 2), proc.stderr + proc.stdout)
                return proc.returncode, json.loads(proc.stdout)

            examples = workspace / "examples"
            run("issue", "--batch", "B-CLI", "--now", NOW,
                "--contacts", f"{examples/'new/contacts.csv'}:3",
                "--lockers", f"{examples/'new/lockers.csv'}:2",
                "--duty", f"{examples/'new/duty.csv'}:7", "--out", str(tape))
            _, pre = run("excerpt", "--tape", str(tape), "--batch", "B-CLI",
                         "--case", "PRE", "--shift", "date=2026-11-27,shift=night",
                         "--columns", "date", "--out", str(tdp / "pre.json"))
            digest = pre["source_digest"]

            run("med-accept", "--case", "CASE-4", "--batch", "B-CLI",
                "--shift", "date=2026-11-27,shift=night",
                "--columns", "date,shift,person_id,locker_id",
                "--source-digest", digest, "--positions", "1", "--now", NOW)
            run("excerpt", "--tape", str(tape), "--batch", "B-CLI", "--case", "CASE-4",
                "--shift", "date=2026-11-27,shift=night",
                "--columns", "date,shift,person_id,locker_id", "--out", str(excerpt))
            code, decided = run("med-decide", "--case", "CASE-4",
                                "--package", str(excerpt), "--now", NOW)
            self.assertEqual(decided["verdict"], "verified_source")
            self.assertIsNotNone(decided["certificate"])

            # Shrink and confirm the same package proves only the narrowed scope.
            run("med-shrink", "--case", "CASE-4", "--columns", "date,shift", "--now", NOW)
            _, narrowed = run("med-decide", "--case", "CASE-4",
                              "--package", str(excerpt), "--now", NOW)
            self.assertEqual(narrowed["verdict"], "verified_source")
            self.assertEqual(narrowed["view_columns"], ["date", "shift"])

            # Smuggling the withdrawn locker column is a delegation mismatch.
            code, smuggled = run("med-decide", "--case", "CASE-4",
                                 "--package", str(excerpt), "--columns", "locker_id",
                                 "--now", NOW)
            self.assertEqual(code, 2)
            self.assertEqual(smuggled["verdict"], "mismatch")

            _, opened = run("med-open", "--case", "CASE-4", "--now", NOW)
            self.assertEqual(opened["reader_columns"], ["date", "shift"])


if __name__ == "__main__":
    unittest.main()
