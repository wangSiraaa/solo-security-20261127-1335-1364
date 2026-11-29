from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from duty_tape.branch import BranchDesk, BranchError
from duty_tape.correction import (
    CorrectionError,
    build_correction,
    issue_correction,
)
from duty_tape.protocol import build_artifact, dependency_pin, seal_artifact, write_tape
from duty_tape.receiver import RecoveryTerminal
from duty_tape.sealer import TestSealer

NOW = "2026-11-27T08:00:00+00:00"
PERIOD = "2026-11-27"

LOCKERS = """locker_id,locker_number
L1,A-101
L2,B-207
"""

# The formal duty paper carries the amending-relevant fields explicitly.
PAPER = """date,shift,person_id,name,locker_id,time,contact_slot
2026-11-27,day,p2,Chen An,L1,08:00,
2026-11-27,night,p4,Zhou Ning,L2,20:00,
"""

# Substantively different same-name paper (same date/name/shift, year etc.).
PAPER_ALT = """date,shift,person_id,name,locker_id,time,contact_slot
2026-11-27,day,p2,Chen An,L1,07:30,
2026-11-27,night,p4,Zhou Ning,L2,19:30,
"""


class CorrectionBase(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.base = Path(self._td.name)
        self.sealer = TestSealer()

    def tearDown(self) -> None:
        self._td.cleanup()

    def make_paper(self, body: str = PAPER, *, batch: str = "B-DUTY", gen: int = 1):
        lockers = build_artifact(
            batch=batch, kind="lockers", generation=1, body=LOCKERS, issued_at=NOW
        )
        seal_artifact(lockers, self.sealer)
        duty = build_artifact(
            batch=batch, kind="duty", generation=gen, body=body, issued_at=NOW,
            dependencies=[dependency_pin(lockers)],
        )
        seal_artifact(duty, self.sealer)
        return lockers, duty

    def branch(self, *, name: str = "Branch-A") -> BranchDesk:
        return BranchDesk(
            self.base / f"branch-{name}", branch=name,
            sealer=self.sealer, clock=lambda: NOW,
        )

    def handoff(self, duty, *, change_id="CH1", field_values=None, **kw):
        lockers = kw.pop("lockers_artifact", None)
        return build_correction(
            self.sealer,
            original_artifact=duty,
            change_id=change_id,
            period=kw.pop("period", PERIOD),
            person_id=kw.pop("person_id", "p2"),
            field_values=field_values or {"time": "9"},
            evidence=kw.pop("evidence", "upstream clock fix"),
            issued_at=NOW,
            shift=kw.pop("shift", "day"),
            branch=kw.pop("branch", "Branch-A"),
            approved_external=kw.pop("approved_external", ()),
            lockers_artifact=lockers,
            **kw,
        )


class IssuanceTests(CorrectionBase):
    def test_handoff_carries_original_meaning_correction_and_target(self):
        _, duty = self.make_paper()
        handoff = self.handoff(duty, field_values={"time": "9"})
        self.assertEqual(handoff["original"]["digest"], duty["digest"])
        self.assertEqual(handoff["original_meaning"]["time"], "08:00")
        self.assertEqual(handoff["corrected"]["time"], "09:00")
        self.assertEqual(handoff["target"]["person_id"], "p2")
        self.assertEqual(handoff["target"]["period"], PERIOD)

    def test_issuer_cannot_correct_contact_slot(self):
        _, duty = self.make_paper()
        with self.assertRaises(CorrectionError):
            self.handoff(duty, field_values={"contact_slot": "L7"})

    def test_noop_correction_rejected(self):
        _, duty = self.make_paper()
        with self.assertRaises(CorrectionError):
            self.handoff(duty, field_values={"time": "8"})

    def test_locker_row_must_exist_in_pinned_table(self):
        _, duty = self.make_paper()
        bad_lockers = build_artifact(
            batch="B-DUTY", kind="lockers", generation=1,
            body="locker_id,locker_number\nL9,Z-999\n", issued_at=NOW,
        )
        seal_artifact(bad_lockers, self.sealer)
        with self.assertRaises(CorrectionError):
            self.handoff(duty, lockers_artifact=bad_lockers)

    def test_issue_correction_reads_effective_paper_from_terminal(self):
        lockers, duty = self.make_paper()
        term = RecoveryTerminal(self.base / "term", sealer=self.sealer, clock=lambda: NOW)
        for art in (lockers, duty):
            blob = "".join(
                json.dumps(r, sort_keys=True) + "\n"
                for r in __import__("duty_tape.protocol", fromlist=["artifact_records"]).artifact_records(art)
            ).encode()
            term.feed_bytes(blob)
        handoff = issue_correction(
            term, change_id="CH1", period=PERIOD, person_id="p2",
            field_values={"time": "9"}, evidence="fix", issued_at=NOW, shift="day",
            branch="Branch-A",
        )
        self.assertEqual(handoff["original"]["digest"], duty["digest"])


class InUsePaperTests(CorrectionBase):
    def test_issuer_time_correction_and_local_contact_both_show(self):
        _, duty = self.make_paper()
        b = self.branch()
        b.receive_paper(duty)
        b.set_local_contact(period=PERIOD, person_id="p2", value="L7",
                            authority="duty-officer", shift="day")
        res = b.intake_correction(self.handoff(duty, field_values={"time": "9"}))
        self.assertEqual(res["status"], "applied")
        s = b.in_use_summary(period=PERIOD, person_id="p2", shift="day")
        self.assertEqual(s["time"], "09:00")
        self.assertEqual(s["contact_slot"], "L7")

    def test_local_contact_survives_export_and_reopen(self):
        _, duty = self.make_paper()
        b = self.branch()
        b.receive_paper(duty)
        b.set_local_contact(period=PERIOD, person_id="p2", value="L7",
                            authority="duty-officer", shift="day")
        # Reopen the same branch root.
        reopened = BranchDesk(b.root, branch="Branch-A", sealer=self.sealer, clock=lambda: NOW)
        s = reopened.in_use_summary(period=PERIOD, person_id="p2", shift="day")
        self.assertEqual(s["contact_slot"], "L7")
        # A prepare/export that lacks approval must not include it, and its
        # presence in the in-use paper must be unchanged by the export.
        b.set_delivery("whole_page", period=PERIOD)
        prep = b.prepare_external(period=PERIOD, person_id="p2",
                                  approved_external=[], shift="day")
        ext = b.export_external(prep["prepared"])
        self.assertNotIn("contact_slot", ext["fields"])
        s2 = b.in_use_summary(period=PERIOD, person_id="p2", shift="day")
        self.assertEqual(s2["contact_slot"], "L7")

    def test_disallowed_adjustment_blocks_local_change(self):
        _, duty = self.make_paper()
        b = self.branch()
        b.receive_paper(duty)
        b.set_adjust_allowed(False)
        with self.assertRaises(BranchError):
            b.set_local_contact(period=PERIOD, person_id="p2", value="L7",
                                authority="officer", shift="day")


class ProvenanceTests(CorrectionBase):
    def test_substantively_different_same_name_paper_cannot_change_in_use(self):
        _, duty = self.make_paper()
        _, alt = self.make_paper(PAPER_ALT, batch="B-OTHER")
        b = self.branch()
        b.receive_paper(duty)
        b.set_local_contact(period=PERIOD, person_id="p2", value="L7",
                            authority="officer", shift="day")
        # Correction pins the alt paper, not the signed-for base.
        res = b.intake_correction(self.handoff(alt, field_values={"time": "9"}))
        self.assertEqual(res["status"], "not_applicable")
        self.assertEqual(res["reason"], "provenance_mismatch")
        s = b.in_use_summary(period=PERIOD, person_id="p2", shift="day")
        self.assertEqual(s["time"], "08:00")  # unchanged
        self.assertEqual(s["contact_slot"], "L7")

    def test_same_period_name_time_but_different_paper_is_still_rejected(self):
        # Same visible period/name/time as the signed paper, but a different
        # artifact (different batch => different digest).  Provenance still wins.
        _, duty = self.make_paper()
        lookalike = """date,shift,person_id,name,locker_id,time,contact_slot
2026-11-27,day,p2,Chen An,L2,08:00,
2026-11-27,night,p4,Zhou Ning,L2,20:00,
"""
        _, alt = self.make_paper(lookalike, batch="B-LOOKALIKE")
        self.assertNotEqual(duty["digest"], alt["digest"])
        b = self.branch()
        b.receive_paper(duty)
        res = b.intake_correction(self.handoff(alt, field_values={"time": "9"}))
        self.assertEqual(res["status"], "not_applicable")
        self.assertEqual(res["reason"], "provenance_mismatch")
        s = b.in_use_summary(period=PERIOD, person_id="p2", shift="day")
        self.assertEqual(s["time"], "08:00")

    def test_actual_in_use_csv_reflects_correction_not_stale_records(self):
        # Receiving must update the real outbound paper, not just an internal
        # ledger while still emitting the old sheet.
        _, duty = self.make_paper()
        b = self.branch()
        b.receive_paper(duty)
        b.set_local_contact(period=PERIOD, person_id="p2", value="L7",
                            authority="officer", shift="day")
        b.intake_correction(self.handoff(duty, field_values={"time": "9"}))
        csv_text = (b.root / "in_use.csv").read_text(encoding="utf-8")
        self.assertIn("09:00", csv_text)
        self.assertIn("L7", csv_text)
        self.assertNotIn("08:00", csv_text.splitlines()[1])

    def test_target_branch_mismatch_is_not_applicable(self):
        _, duty = self.make_paper()
        b = self.branch(name="Branch-A")
        b.receive_paper(duty)
        res = b.intake_correction(self.handoff(duty, branch="Branch-B"))
        self.assertEqual(res["status"], "not_applicable")
        self.assertEqual(res["reason"], "target_branch_mismatch")

    def test_contract_disallows_is_justified_not_applicable(self):
        _, duty = self.make_paper()
        b = self.branch()
        b.receive_paper(duty)
        res = b.intake_correction(self.handoff(duty), contract_allows=False)
        self.assertEqual(res["status"], "not_applicable")
        self.assertEqual(res["reason"], "contract_disallows")


class ConflictTests(CorrectionBase):
    def test_genuine_time_correction_then_local_time_needs_adjudication(self):
        _, duty = self.make_paper()
        b = self.branch()
        b.receive_paper(duty)
        b.intake_correction(self.handoff(duty, field_values={"time": "9"}))
        res = b.set_local_time(period=PERIOD, person_id="p2", value="10",
                               authority="site-supervisor", shift="day")
        self.assertEqual(res["status"], "conflict")
        self.assertEqual(res["needs_review"], ["time"])
        # In-use keeps the site's freshly committed 10, never reverting to 9.
        s = b.in_use_summary(period=PERIOD, person_id="p2", shift="day")
        self.assertEqual(s["time"], "10:00")
        self.assertEqual(s["conflicted_fields"], ["time"])
        # An authorised person picks 9.
        conflict_id = res["conflicts"][0]["id"]
        rc = b.resolve_conflict(conflict_id, value="9", authority="duty-manager")
        self.assertEqual(rc["status"], "resolved")
        s = b.in_use_summary(period=PERIOD, person_id="p2", shift="day")
        self.assertEqual(s["time"], "09:00")
        self.assertEqual(s["field_meta"]["time"]["source"], "resolution")

    def test_resolution_must_be_one_of_the_conflicting_values(self):
        _, duty = self.make_paper()
        b = self.branch()
        b.receive_paper(duty)
        b.intake_correction(self.handoff(duty, field_values={"time": "9"}))
        res = b.set_local_time(period=PERIOD, person_id="p2", value="10",
                               authority="site", shift="day")
        cid = res["conflicts"][0]["id"]
        with self.assertRaises(BranchError):
            b.resolve_conflict(cid, value="11", authority="manager")

    def test_correction_conflicting_with_existing_local_is_reviewable(self):
        _, duty = self.make_paper()
        b = self.branch()
        b.receive_paper(duty)
        # Site legally fills the time first (both parties own time).
        b.set_local_time(period=PERIOD, person_id="p2", value="10",
                         authority="site", shift="day")
        res = b.intake_correction(self.handoff(duty, field_values={"time": "9"}))
        self.assertEqual(res["status"], "conflict")
        self.assertEqual(res["needs_review"], ["time"])
        s = b.in_use_summary(period=PERIOD, person_id="p2", shift="day")
        self.assertEqual(s["time"], "10:00")  # site value not overwritten


class DeliveryTests(CorrectionBase):
    def test_unapproved_contact_never_leaves_and_cannot_be_smuggled(self):
        _, duty = self.make_paper()
        b = self.branch()
        b.receive_paper(duty)
        b.set_local_contact(period=PERIOD, person_id="p2", value="L7",
                            authority="officer", shift="day")
        b.set_delivery("whole_page", period=PERIOD)
        prep = b.prepare_external(period=PERIOD, person_id="p2",
                                  approved_external=[], shift="day")
        self.assertNotIn("contact_slot", prep["prepared"]["fields"])
        ext = b.export_external(prep["prepared"])
        self.assertNotIn("contact_slot", ext["fields"])
        with self.assertRaises(BranchError):
            b.sign_back(prep["prepared"], overrides={"contact_slot": "L7"})

    def test_one_period_one_delivery_style(self):
        _, duty = self.make_paper()
        b = self.branch()
        b.receive_paper(duty)
        b.set_delivery("field_signed", period=PERIOD)
        with self.assertRaises(BranchError):
            b.set_delivery("whole_page", period=PERIOD)
        # A field_signed period cannot accept a whole-page sign-back.
        b.intake_correction(self.handoff(duty))
        with self.assertRaises(BranchError):
            b.prepare_external(period=PERIOD, person_id="p2",
                               approved_external=["contact_slot"], shift="day")

    def test_normal_both_party_completion_shows_9_and_L7(self):
        _, duty = self.make_paper()
        b = self.branch()
        b.receive_paper(duty)
        b.set_local_contact(period=PERIOD, person_id="p2", value="L7",
                            authority="officer", shift="day")
        b.set_delivery("whole_page", period=PERIOD)
        b.intake_correction(self.handoff(duty, field_values={"time": "9"},
                                         approved_external=["contact_slot"]))
        prep = b.prepare_external(period=PERIOD, person_id="p2",
                                  approved_external=["contact_slot"], change_id="CH1",
                                  shift="day")
        signed = b.sign_back(prep["prepared"], overrides={"time": "9"})
        res = b.receive_signed_back(signed)
        self.assertEqual(res["status"], "applied")
        s = b.in_use_summary(period=PERIOD, person_id="p2", shift="day")
        self.assertEqual(s["time"], "09:00")
        self.assertEqual(s["contact_slot"], "L7")


class SignBackInterleavingTests(CorrectionBase):
    def _setup(self):
        _, duty = self.make_paper()
        b = self.branch()
        b.receive_paper(duty)
        b.set_local_contact(period=PERIOD, person_id="p2", value="L7",
                            authority="officer", shift="day")
        b.set_delivery("whole_page", period=PERIOD)
        b.intake_correction(self.handoff(duty, field_values={"time": "9"},
                                         approved_external=["contact_slot"]))
        prep = b.prepare_external(period=PERIOD, person_id="p2",
                                  approved_external=["contact_slot"], change_id="CH1",
                                  shift="day")
        return b, duty, prep

    def test_pause_signback_local_L8_survives_stale_signed_L7(self):
        b, _, prep = self._setup()
        # Sign-back pauses; the site legally changes the seat to L8.
        b.set_local_contact(period=PERIOD, person_id="p2", value="L8",
                            authority="officer-2", shift="day")
        signed = b.sign_back(prep["prepared"], overrides={"time": "9"})
        res = b.receive_signed_back(signed)
        self.assertEqual(res["status"], "partial_conflict")
        self.assertIn("contact_slot", res["stale_fields"])
        self.assertEqual(res["needs_resign"][0]["owner"], "issuing-desk")
        s = b.in_use_summary(period=PERIOD, person_id="p2", shift="day")
        self.assertEqual(s["contact_slot"], "L8")  # never reverted to L7
        self.assertEqual(s["time"], "09:00")  # the deliverable time correction landed
        # An authorised person can close the re-sign conflict on L8.
        cid = res["needs_resign"][0]["conflict_id"]
        rc = b.resolve_conflict(cid, value="L8", authority="duty-manager")
        self.assertEqual(rc["value"], "L8")
        self.assertFalse(b.open_conflicts())

    def test_signed_page_cannot_smuggle_new_value_registered_after_site(self):
        b, _, prep = self._setup()
        # The issuer signs an L7 page, then the site moves to L8.
        b.set_local_contact(period=PERIOD, person_id="p2", value="L8",
                            authority="officer-2", shift="day")
        signed = b.sign_back(prep["prepared"], overrides={"time": "9"})
        # Tamper-free but stale; must not clobber L8.
        res = b.receive_signed_back(signed)
        self.assertIn("contact_slot", res["stale_fields"])
        s = b.in_use_summary(period=PERIOD, person_id="p2", shift="day")
        self.assertEqual(s["contact_slot"], "L8")


class CliCorrectionTests(unittest.TestCase):
    def test_end_to_end_correction_and_L7(self):
        workspace = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "state"
            broot = Path(td) / "branch"
            tape = Path(td) / "v.jsonl"
            handoff_path = Path(td) / "handoff.json"
            lockers = Path(td) / "lockers.csv"
            duty = Path(td) / "duty.csv"
            lockers.write_text(LOCKERS, encoding="utf-8")
            duty.write_text(PAPER, encoding="utf-8")
            base = [sys.executable, "-m", "duty_tape", "--root", str(root)]

            def run(*args):
                proc = subprocess.run(base + list(args), cwd=workspace, text=True,
                                      capture_output=True, check=False)
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
                return json.loads(proc.stdout)

            run("issue", "--batch", "B-CLI", "--lockers", f"{lockers}:1",
                "--duty", f"{duty}:1", "--out", str(tape))
            run("feed", "--tape", str(tape))
            run("branch", "receive-paper", "--branch-root", str(broot), "--branch", "Branch-A")
            run("branch", "local-contact", "--branch-root", str(broot), "--branch",
                "Branch-A", "--period", PERIOD, "--person-id", "p2", "--shift", "day",
                "--value", "L7", "--authority", "officer")
            run("correct", "--change-id", "CH1", "--period", PERIOD, "--person-id",
                "p2", "--shift", "day", "--branch", "Branch-A", "--set", "time=9",
                "--evidence", "fix", "--approve-external", "contact_slot",
                "--out", str(handoff_path))
            intake = run("branch", "intake", "--branch-root", str(broot), "--branch",
                         "Branch-A", "--file", str(handoff_path))
            self.assertEqual(intake["status"], "applied")
            s = run("branch", "in-use", "--branch-root", str(broot), "--branch",
                    "Branch-A", "--period", PERIOD, "--person-id", "p2", "--shift", "day")
            self.assertEqual(s["time"], "09:00")
            self.assertEqual(s["contact_slot"], "L7")


if __name__ == "__main__":
    unittest.main()
