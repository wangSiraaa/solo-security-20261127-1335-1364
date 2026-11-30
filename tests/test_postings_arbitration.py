from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from duty_tape.arbitration import ArbitrationDesk, Case, Reviewer
from duty_tape.postings import PostingsTable
from duty_tape.protocol import artifact_records, build_artifact, dependency_pin, seal_artifact
from duty_tape.query import PostingDataHeld, QueryEndpoint
from duty_tape.receiver import RecoveryTerminal
from duty_tape.sealer import TestSealer

SEALER = TestSealer()
LOCKERS = """locker_id,locker_number
L1,A-101
L2,B-207
L3,C-303
"""

# A 08:00-10:00, B from 10:00 onward, left-closed right-open.
BASE = """record_id,post_id,person_id,name,locker_id,start,end,action,target,note
r1,P1,A,甲,L1,2026-11-27T08:00:00+00:00,2026-11-27T10:00:00+00:00,,,
r2,P1,B,乙,L2,2026-11-27T10:00:00+00:00,,,,
"""


def feed_tape(term: RecoveryTerminal, artifacts) -> None:
    for art in artifacts:
        blob = "".join(
            json.dumps(r, sort_keys=True) + "\n" for r in artifact_records(art)
        ).encode()
        result = term.feed_bytes(blob)
        assert not result["rejected"], result["rejected"]


def issue_postings_terminal(root: Path, postings_body: str, *, feed_lockers: bool = True):
    lockers = build_artifact(
        batch="B-P", kind="lockers", generation=2, body=LOCKERS,
        issued_at="2026-11-27T08:00:00+00:00",
    )
    postings = build_artifact(
        batch="B-P", kind="postings", generation=1, body=postings_body,
        issued_at="2026-11-27T08:00:00+00:00",
        dependencies=[dependency_pin(lockers)],
    )
    seal_artifact(lockers, SEALER)
    seal_artifact(postings, SEALER)
    term = RecoveryTerminal(root, sealer=SEALER, clock=lambda: "2026-11-27T08:00:00+00:00")
    feed_tape(term, ([lockers] if feed_lockers else []) + [postings])
    return term, lockers, postings


class PostingsTimelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name) / "term"

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_left_closed_right_open_and_previous_holder(self):
        issue_postings_terminal(self.root, BASE)
        q = QueryEndpoint(self.root)
        # At 09:00 exactly A is still on duty (A interval is [08:00, 10:00)).
        at9 = q.handlers("P1", "2026-11-27T09:00:00+00:00")
        self.assertEqual(at9["person_ids"], ["A"])
        # At 10:00 exactly B has taken over.
        at10 = q.handlers("P1", "2026-11-27T10:00:00+00:00")
        self.assertEqual(at10["person_ids"], ["B"])
        # A dispute window spanning the handover lists both handlers.
        window = q.handlers(
            "P1", "2026-11-27T09:00:00+00:00", "2026-11-27T11:00:00+00:00"
        )
        self.assertEqual(window["person_ids"], ["A", "B"])
        # Locker numbers resolve through the very same mounted locker table.
        self.assertEqual(window["locker_numbers"], {"L1": "A-101", "L2": "B-207"})

    def test_same_person_can_change_name(self):
        body = (
            BASE
            + "r3,P1,A,甲(改),L1,2026-11-28T08:00:00+00:00,2026-11-28T10:00:00+00:00,,,\n"
        )
        table = PostingsTable(body)
        # Identity is the stable person_id, so both records collapse to A.
        handler = table.handlers_between("P1", "2026-11-28T09:00:00+00:00")
        self.assertEqual([h["person_id"] for h in handler], ["A"])
        self.assertEqual(handler[0]["names_seen"], ["甲(改)"])

    def test_one_post_changes_holder(self):
        body = (
            BASE
            + "r3,P1,C,丙,L3,2026-11-27T18:00:00+00:00,,,,\n"
        )
        table = PostingsTable(body)
        # r2 (B, open-ended) is truncated by r3 starting at 18:00.
        timeline = table.timeline("P1")
        self.assertEqual([iv.person_id for iv in timeline], ["A", "B", "C"])
        self.assertEqual(timeline[1].end.isoformat(), "2026-11-27T18:00:00+00:00")
        self.assertIsNone(timeline[2].end)
        self.assertEqual(
            [h["person_id"] for h in table.handlers_between("P1", "2026-11-27T19:00:00+00:00")],
            ["C"],
        )

    def test_valid_supplement_moves_handover(self):
        # Supplement corrects r2's start from 10:00 to 09:00.
        body = BASE + (
            "r3,P1,B,乙,L2,2026-11-27T09:00:00+00:00,,supplement,r2,handover corrected\n"
        )
        table = PostingsTable(body)
        self.assertEqual(table.diagnostics, [])
        # Now at 09:00 B has already taken over; A left at 09:00.
        self.assertEqual(
            [h["person_id"] for h in table.handlers_between("P1", "2026-11-27T09:00:00+00:00")],
            ["B"],
        )
        self.assertEqual(
            [h["person_id"] for h in table.handlers_between("P1", "2026-11-27T08:59:00+00:00")],
            ["A"],
        )

    def test_supplement_requires_existing_target(self):
        body = BASE + (
            "r3,P1,B,乙,L2,2026-11-27T09:00:00+00:00,,supplement,rMISSING,bad\n"
        )
        table = PostingsTable(body)
        # Invalid amendment has no effect: at 09:00 still A.
        self.assertEqual(
            [h["person_id"] for h in table.handlers_between("P1", "2026-11-27T09:00:00+00:00")],
            ["A"],
        )
        self.assertTrue(any("unknown record" in d for d in table.diagnostics))

    def test_transfer_and_revoke_target_original(self):
        # transfer reassigns r2 (B from 10:00) to D from 10:30, open-ended.
        transfer = BASE + (
            "r3,P1,D,丁,L3,2026-11-27T10:30:00+00:00,,transfer,r2,reassigned\n"
        )
        table = PostingsTable(transfer)
        self.assertEqual(
            [h["person_id"] for h in table.handlers_between("P1", "2026-11-27T11:00:00+00:00")],
            ["D"],
        )
        # revoke cancels the original r2 (B) entirely.
        revoke = BASE + "rX,P1,,,,,,revoke,r2,\n"
        table2 = PostingsTable(revoke)
        persons = [
            h["person_id"]
            for h in table2.handlers_between(
                "P1", "2026-11-27T09:00:00+00:00", "2026-11-27T12:00:00+00:00"
            )
        ]
        self.assertEqual(persons, ["A"])

    def test_transfer_person_only_keeps_original_interval(self):
        # A transfer that only names a new person keeps the original span.
        body = BASE + "rX,P1,D,丁,,,,transfer,r2,\n"
        # r2 is open-ended from 10:00, so D takes over from 10:00 onward.
        table = PostingsTable(body)
        self.assertEqual(table.diagnostics, [])
        self.assertEqual(
            [h["person_id"] for h in table.handlers_between("P1", "2026-11-27T11:00:00+00:00")],
            ["D"],
        )

    def test_amendments_must_target_and_revoke_cannot_hit_revoked(self):
        # Revoke base record r2, then attempt to amend that now-revoked record.
        body = BASE + "rX,P1,,,,,,revoke,r2,\n" + "rY,P1,,,,,,transfer,r2,\n"
        table = PostingsTable(body)
        self.assertTrue(any("already revoked" in d for d in table.diagnostics))
        # The revoked record stays gone even after the bogus transfer.
        persons = [
            h["person_id"]
            for h in table.handlers_between(
                "P1", "2026-11-27T09:00:00+00:00", "2026-11-27T12:00:00+00:00"
            )
        ]
        self.assertEqual(persons, ["A"])


class PostingsHoldTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name) / "term"

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_missing_locker_dependency_holds_not_empty(self):
        # Feed the postings but not the locker table it pins.
        issue_postings_terminal(self.root, BASE, feed_lockers=False)
        q = QueryEndpoint(self.root)
        with self.assertRaises(PostingDataHeld):
            q.handlers("P1", "2026-11-27T09:00:00+00:00")
        status = RecoveryTerminal(self.root, sealer=SEALER).status()
        self.assertTrue(status["postings_readiness"])
        self.assertFalse(status["postings_readiness"][0]["ready"])

    def test_unknown_post_is_a_query_error_not_a_hold(self):
        issue_postings_terminal(self.root, BASE)
        q = QueryEndpoint(self.root)
        from duty_tape.query import QueryError

        with self.assertRaises(QueryError) as ctx:
            q.handlers("NOPE", "2026-11-27T09:00:00+00:00")
        self.assertNotIsInstance(ctx.exception, PostingDataHeld)


class ArbitrationTests(unittest.TestCase):
    def test_self_recusal_leaves_only_other_reviewer(self):
        desk = ArbitrationDesk([Reviewer("A", "甲", 2), Reviewer("B", "乙", 2)])
        # Complaint at 09:00 handled by A; A must recuse, so B is the only seat.
        case = Case("C1", filed_at="t1", handlers=("A",))
        plan = desk.plan([case])
        self.assertEqual(plan.assignments, {"C1": "B"})

    def test_maximises_cases_before_filing_order(self):
        # Three cases all only B-eligible; B has capacity 1 -> serve exactly one.
        desk = ArbitrationDesk([Reviewer("A", "甲", 1), Reviewer("B", "乙", 1)])
        cases = [
            Case("C1", filed_at="2026-11-27T09:01:00", handlers=("A",)),
            Case("C2", filed_at="2026-11-27T09:02:00", handlers=("A",)),
        ]
        plan = desk.plan(cases)
        # One case served (max), and it is the earliest-filed C1.
        self.assertEqual(plan.assignments, {"C1": "B"})
        self.assertIn("C2", plan.sealed)

    def test_earliest_filed_preferred_on_tie(self):
        cases = [
            Case("late", filed_at="2026-11-27T09:09:00", handlers=("A",)),
            Case("early", filed_at="2026-11-27T09:00:00", handlers=("A",)),
        ]
        desk = ArbitrationDesk([Reviewer("A", "甲", 1), Reviewer("B", "乙", 1)])
        plan = desk.plan(cases)
        self.assertEqual(plan.assignments, {"early": "B"})

    def test_spreads_across_distinct_seats(self):
        # Two cases each recusing one different reviewer -> both served.
        desk = ArbitrationDesk([Reviewer("A", "甲", 1), Reviewer("B", "乙", 1)])
        cases = [
            Case("C1", filed_at="t1", handlers=("A",)),
            Case("C2", filed_at="t2", handlers=("B",)),
        ]
        plan = desk.plan(cases)
        self.assertEqual(plan.assignments, {"C1": "B", "C2": "A"})

    def test_open_consumes_one_slot_only_once(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = Path(td) / "ledger.jsonl"
            desk = ArbitrationDesk(
                [Reviewer("A", "甲", 1), Reviewer("B", "乙", 1)],
                ledger_path=ledger,
                clock=lambda: "T",
            )
            case = Case("C1", filed_at="t1", handlers=("A",))
            first = desk.open(case, [case])
            self.assertEqual(first["status"], "opened")
            self.assertEqual(first["reviewer"], "B")
            self.assertTrue(first["slot_consumed"])

            reopened = desk.open(case, [case])
            self.assertEqual(reopened["status"], "already_open")
            self.assertFalse(reopened["slot_consumed"])
            # Only one slot was actually consumed.
            reopened_desk = ArbitrationDesk(
                [Reviewer("A", "甲", 1), Reviewer("B", "乙", 1)], ledger_path=ledger
            )
            self.assertEqual(reopened_desk.opens_by("B"), 1)

    def test_exhausted_reviewer_keeps_case_sealed(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = Path(td) / "ledger.jsonl"
            desk = ArbitrationDesk(
                [Reviewer("A", "甲", 2), Reviewer("B", "乙", 1)], ledger_path=ledger
            )
            c0 = Case("C0", filed_at="t0", handlers=("A",))
            c1 = Case("C1", filed_at="t1", handlers=("A",))
            desk.open(c0, [c0, c1])  # consumes B's only slot
            result = desk.open(c1, [c0, c1])
            self.assertEqual(result["status"], "sealed")
            self.assertIsNone(result["reviewer"])

    def test_plan_under_old_conditions_seals_when_b_exhausted(self):
        # Simulate "old issuance conditions": at 09:00 handler is A, so only B
        # is eligible; B's daily quota is already used -> C1 remains sealed.
        with tempfile.TemporaryDirectory() as td:
            ledger = Path(td) / "ledger.jsonl"
            desk = ArbitrationDesk(
                [Reviewer("A", "甲", 2), Reviewer("B", "乙", 1)], ledger_path=ledger
            )
            prior = Case("P0", filed_at="t0", handlers=("A",))
            desk.open(prior, [prior])  # B now at capacity
            case = Case("C1", filed_at="t1", handlers=("A",))
            plan = desk.plan([prior, case])
            self.assertNotIn("C1", plan.assignments)
            self.assertIn("C1", plan.sealed)

    def test_public_receipt_hides_recusal_and_handlers(self):
        desk = ArbitrationDesk([Reviewer("A", "甲", 2), Reviewer("B", "乙", 2)])
        case = Case("C1", filed_at="t1", handlers=("A",))
        result = desk.open(case, [case])
        receipt = desk.public_receipt(result)
        for forbidden in ("handlers", "eligible_reviewers", "sealed_reason", "recusals"):
            self.assertNotIn(forbidden, receipt)
        self.assertEqual(receipt["review_seat"], "B")

    def test_explicit_recusal_relation(self):
        # A reviewer can additionally recuse a person they did not handle.
        desk = ArbitrationDesk(
            [Reviewer("A", "甲", 2), Reviewer("B", "乙", 2)],
            recusals=[("A", "X")],
        )
        case = Case("C1", filed_at="t1", handlers=("X",))
        plan = desk.plan([case])
        self.assertEqual(plan.assignments, {"C1": "B"})


class SealSnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name) / "term"

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_seal_freezes_active_versions(self):
        term, lockers, postings = issue_postings_terminal(self.root, BASE)
        dest = Path(self._td.name) / "sealed"
        result = term.seal_snapshot(dest, note="complaint window")
        self.assertEqual(result["sealed"]["postings"]["digest"], postings["digest"])
        self.assertEqual(result["sealed"]["lockers"]["digest"], lockers["digest"])
        self.assertIsNone(result["sealed"]["duty"])
        # The sealed file content matches the active mounted content.
        sealed_text = (dest / "postings.csv").read_text(encoding="utf-8")
        self.assertEqual(sealed_text, postings["body"])
        # Audit chain records the seal and stays valid.
        reopened = RecoveryTerminal(self.root, sealer=SEALER)
        self.assertTrue(reopened.history({"duty_snapshot_sealed"}))
        self.assertTrue(reopened.verify_history()["valid"])

    def test_seal_does_not_unmount_sources(self):
        term, lockers, postings = issue_postings_terminal(self.root, BASE)
        dest = Path(self._td.name) / "sealed"
        term.seal_snapshot(dest)
        q = QueryEndpoint(self.root)
        self.assertEqual(
            q.handlers("P1", "2026-11-27T09:00:00+00:00")["person_ids"], ["A"]
        )


class PostingsArbitrationCliTests(unittest.TestCase):
    def test_issue_query_and_arbitrate_via_cli(self):
        workspace = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "state"
            tape = Path(td) / "volume.jsonl"
            private = Path(td) / "private.json"
            private.write_text(
                json.dumps(
                    {
                        "reviewers": [
                            {"person_id": "A", "name": "甲", "daily_capacity": 2},
                            {"person_id": "B", "name": "乙", "daily_capacity": 2},
                        ],
                        "cases": [
                            {
                                "case_id": "C-001",
                                "filed_at": "2026-11-27T09:05:00+00:00",
                                "post_id": "REVIEW-A",
                                "start": "2026-11-27T09:00:00+00:00",
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            base = [sys.executable, "-m", "duty_tape", "--root", str(root)]

            def run(*args):
                proc = subprocess.run(
                    base + list(args),
                    cwd=workspace,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
                return json.loads(proc.stdout)

            examples = workspace / "examples"
            run(
                "issue",
                "--batch",
                "B-CLI-P",
                "--lockers",
                f"{examples/'new/lockers.csv'}:2",
                "--postings",
                f"{examples/'postings/postings.csv'}:1",
                "--out",
                str(tape),
            )
            fed = run("feed", "--tape", str(tape))
            self.assertEqual(len(fed["verified"]), 2)

            # After the valid supplement the 09:00 handler is B, so A is the
            # only non-recused review seat.
            h = run("query", "handlers", "REVIEW-A", "2026-11-27T09:00:00+00:00")
            self.assertEqual(h["person_ids"], ["B"])

            plan = run("arb-plan", "--private", str(private), "--resolve-handlers")
            self.assertEqual(plan["assignments"], {"C-001": "A"})

            receipt = run(
                "arb-open", "--private", str(private), "--case", "C-001",
                "--resolve-handlers", "--public",
            )
            self.assertEqual(receipt["review_seat"], "A")
            self.assertNotIn("handlers", receipt)


if __name__ == "__main__":
    unittest.main()
