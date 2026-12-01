from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from duty_tape.ballots import (
    UNREALISED_CYCLE,
    UNREALISED_DELEGATE_INELIGIBLE,
    UNREALISED_NO_CHOICE,
    UNREALISED_TRANSFER_FORBIDDEN,
    parse_records_csv,
    resolve_branches,
    tally_motion,
)
from duty_tape.casework import CaseError, CaseStore
from duty_tape.protocol import (
    build_artifact,
    dependency_pin,
    seal_artifact,
    write_tape,
)
from duty_tape.receiver import RecoveryTerminal
from duty_tape.sealer import TestSealer


NOW = "2026-12-01T08:00:00+00:00"

CONTACTS = """person_id,name,abbr
甲,Clerk Jia,JIA
乙,Clerk Yi,YI
丙,Clerk Bing,BING
丁,Clerk Ding,DING
"""

LOCKERS = """locker_id,locker_number,branch
L-E1,E-101,E
L-E2,E-102,E
L-W1,W-201,W
L-W2,W-202,W
"""

DUTY = """date,shift,person_id,locker_id
2026-12-01,day,甲,L-E1
2026-12-01,day,乙,L-E2
2026-12-01,day,丙,L-W1
2026-12-01,night,丁,L-W2
"""

# A second, freshly hung roster: same people, but a different generation.
DUTY2 = """date,shift,person_id,locker_id
2026-12-01,day,甲,L-E1
2026-12-01,day,乙,L-E2
2026-12-01,day,丙,L-W1
"""


def parse_rows(text: str):
    return parse_records_csv(text)


def build(sealer, *, batch="B1", contacts=CONTACTS, lockers=LOCKERS, duty=DUTY,
          gen_contacts=1, gen_lockers=1, gen_duty=1):
    c = build_artifact(batch=batch, kind="contacts", generation=gen_contacts,
                       body=contacts, issued_at=NOW)
    l = build_artifact(batch=batch, kind="lockers", generation=gen_lockers,
                       body=lockers, issued_at=NOW)
    d = build_artifact(batch=batch, kind="duty", generation=gen_duty, body=duty,
                       issued_at=NOW, dependencies=[dependency_pin(l)])
    for a in (c, l, d):
        seal_artifact(a, sealer)
    return c, l, d


class BallotUnitTests(unittest.TestCase):
    def resolver(self, *, duty=DUTY, lockers=LOCKERS, links=(), date="2026-12-01"):
        return resolve_branches(
            duty_rows=parse_rows(duty),
            locker_rows=parse_rows(lockers),
            branch_links=links,
            motion_id="M1",
            motion_date=date,
        )

    def tally(self, records, *, allow=True, links=(), duty=DUTY, lockers=LOCKERS):
        motion = {"motion_id": "M1", "date": "2026-12-01",
                  "allow_retransfer": "true" if allow else "false"}
        return tally_motion(
            motion=motion,
            records=records,
            resolver=self.resolver(duty=duty, lockers=lockers, links=links),
        )

    def test_base_chain_credits_home_branches_once(self):
        # 甲(E)→乙(E)→丙(W), 丙 direct approve.  Explicit retransfer allowed.
        records = [
            {"person_id": "甲", "option": "", "delegate": "乙"},
            {"person_id": "乙", "option": "", "delegate": "丙"},
            {"person_id": "丙", "option": "approve", "delegate": ""},
        ]
        result = self.tally(records)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.approve("E"), 2)
        self.assertEqual(result.approve("W"), 1)
        # 丁 has no record -> unrealised; 丙's two proxies do not double count.
        self.assertEqual(result.branch_counts("W")["unrealised"], 1)
        self.assertEqual(result.approve("W"), 1)

    def test_same_person_two_shifts_needs_unique_home_registration(self):
        duty = DUTY + "2026-12-01,night,甲,L-W2\n"
        # Without a per-case branch link the seat is unresolved -> suspended.
        result = self.tally([{"person_id": "甲", "option": "approve"}], duty=duty)
        self.assertEqual(result.status, "suspended")
        self.assertIn("甲", result.unresolved_seats)
        # An independent registration for THIS motion resolves the home branch.
        links = [{"motion_id": "M1", "person_id": "甲", "branch": "E"}]
        resolved = self.tally(
            [{"person_id": "甲", "option": "approve"}], duty=duty, links=links
        )
        self.assertEqual(resolved.status, "ok")
        self.assertEqual(resolved.approve("E"), 1)

    def test_same_person_two_shifts_in_one_branch_gets_one_vote(self):
        duty = (
            "date,shift,person_id,locker_id\n"
            "2026-12-01,day,甲,L-E1\n"
            "2026-12-01,night,甲,L-E2\n"
            "2026-12-01,day,乙,L-E2\n"
        )
        result = self.tally(
            [
                {"person_id": "甲", "option": "approve"},
                {"person_id": "乙", "option": "approve"},
            ],
            duty=duty,
        )
        self.assertEqual(result.status, "ok")
        # 甲 on two same-branch shifts is still a single seat/ballot.
        self.assertEqual(result.approve("E"), 2)
        self.assertEqual(len([b for b in result.ballots if b["origin"] == "甲"]), 1)

    def test_ineligible_delegate_is_unrealised(self):
        records = [{"person_id": "甲", "option": "", "delegate": "路人"}]
        result = self.tally(records)
        # The origin 甲 is itself eligible, so the motion is not suspended; only
        # this single ballot fails because it points at an ineligible seat.
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.unknown_people, [])
        unrealised = {u["origin"]: u["reason"] for u in result.unrealised}
        self.assertEqual(unrealised.get("甲"), UNREALISED_DELEGATE_INELIGIBLE)

    def test_contest_counts_as_neither(self):
        records = [
            {"person_id": "甲", "option": "approve"},
            {"person_id": "甲", "option": "oppose"},
            {"person_id": "乙", "option": "approve"},
        ]
        result = self.tally(records)
        self.assertIn("甲", result.contest)
        self.assertEqual(result.approve("E"), 1)  # only 乙
        reasons = {u["origin"]: u["reason"] for u in result.unrealised}
        self.assertIn("甲", reasons)

    def test_duplicate_identical_records_are_not_a_contest(self):
        rec = {"person_id": "甲", "option": "approve"}
        result = self.tally([rec, dict(rec)])
        self.assertEqual(result.contest, [])
        self.assertEqual(result.approve("E"), 1)

    def test_shared_destination_never_double_credits(self):
        # Two origins both delegate to 乙's direct approve, all in branch E.
        records = [
            {"person_id": "甲", "option": "", "delegate": "乙"},
            {"person_id": "乙", "option": "approve"},
            {"person_id": "丙", "option": "approve"},
        ]
        result = self.tally(records)
        # 甲 and 乙 both end at 乙's approve; each original ballot once.
        self.assertEqual(result.approve("E"), 2)
        self.assertEqual(result.approve("W"), 1)


class CaseStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.sealer = TestSealer()

    def tearDown(self):
        self._tmp.cleanup()

    def feed(self, artifacts):
        tape = self.root / "tape.jsonl"
        write_tape(tape, artifacts)
        term = RecoveryTerminal(self.state, sealer=self.sealer, clock=lambda: NOW)
        result = term.feed_file(tape)
        self.assertFalse(result["rejected"], result["rejected"])
        return term

    def store(self):
        term = RecoveryTerminal(self.state, sealer=self.sealer, clock=lambda: NOW)
        return CaseStore(self.state, terminal=term)

    def base_records(self):
        return (
            "person_id,delegate,option\n"
            "甲,乙,\n"
            "乙,丙,\n"
            "丙,,approve\n"
        )

    def test_open_requires_both_branches_and_actually_issues(self):
        self.feed(list(build(self.sealer)))
        store = self.store()
        store.register_case(
            motion_id="M1", date="2026-12-01", allow_retransfer=True,
            records=self.base_records(), volume="V1", applicant="Reader",
            thresholds="E=2,W=1",
        )
        view = store.window_view("M1")
        self.assertEqual(view["status"], "ok")
        self.assertEqual(view["branch_totals"]["E"]["approve"], 2)
        self.assertEqual(view["branch_totals"]["W"]["approve"], 1)
        self.assertNotIn("routes", view)  # individual routes stay internal

        opened = store.open("M1", "V1")
        self.assertTrue(opened["issued"])
        self.assertEqual(opened["ticket"]["volume"], "V1")
        self.assertEqual(opened["ticket"]["applicant"], "Reader")
        # Idempotent: opening again returns the same ticket, not a second book.
        again = store.open("M1", "V1")
        self.assertTrue(again["already_issued"])
        self.assertEqual(again["ticket"], opened["ticket"])

        routes = store.personal_routes("M1")
        self.assertEqual({r["origin"] for r in routes}, {"甲", "乙", "丙"})

    def test_no_exit_cycle_marks_all_three_unrealised(self):
        self.feed(list(build(self.sealer)))
        store = self.store()
        # 丙 changes their direct vote into a delegation back to 乙 -> cycle.
        records = (
            "person_id,delegate,option\n"
            "甲,乙,\n"
            "乙,丙,\n"
            "丙,乙,\n"
        )
        store.register_case(
            motion_id="M2", date="2026-12-01", allow_retransfer=True,
            records=records, volume="V1", applicant="Reader", thresholds="E=2,W=1",
        )
        result = store.tally("M2")
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.approve("E"), 0)
        self.assertEqual(result.approve("W"), 0)
        reasons = sorted(u["reason"] for u in result.unrealised)
        # The three-cycle seats plus 丁, who filed nothing at all.
        self.assertEqual(
            reasons,
            [UNREALISED_CYCLE, UNREALISED_CYCLE, UNREALISED_CYCLE, UNREALISED_NO_CHOICE],
        )
        self.assertFalse(store.open("M2", "V1")["issued"])

    def test_without_retransfer_proxy_stops_but_direct_step_walks(self):
        self.feed(list(build(self.sealer)))
        store = self.store()
        store.register_case(
            motion_id="M3", date="2026-12-01", allow_retransfer=False,
            records=self.base_records(), volume="V1", applicant="Reader",
            thresholds="E=2,W=1",
        )
        result = store.tally("M3")
        self.assertEqual(result.approve("E"), 1)  # 乙 still reaches 丙
        self.assertEqual(result.approve("W"), 1)  # 丙's own direct approve
        reasons = {u["origin"]: u["reason"] for u in result.unrealised}
        self.assertEqual(reasons.get("甲"), UNREALISED_TRANSFER_FORBIDDEN)
        self.assertFalse(store.open("M3", "V1")["issued"])

    def test_second_volume_with_higher_threshold_stays_sealed(self):
        self.feed(list(build(self.sealer)))
        store = self.store()
        store.register_case(
            motion_id="M4", date="2026-12-01", allow_retransfer=True,
            records=self.base_records(), volume="V1", applicant="A",
            thresholds="E=2,W=1",
        )
        self.assertTrue(store.open("M4", "V1")["issued"])
        store.add_volume("M4", volume="V2", thresholds="W=2", applicant="B")
        # W only has one approve among the same three valid ballots.
        sealed = store.open("M4", "V2")
        self.assertFalse(sealed["issued"])
        self.assertEqual(sealed["branches"][0]["branch"], "W")
        self.assertEqual(sealed["branches"][0]["approve"], 1)
        self.assertGreaterEqual(sealed["branches"][0]["required_approve"], 2)

    def test_opened_case_reconciles_by_original_settlement_after_authorisation(self):
        self.feed(list(build(self.sealer)))
        store = self.store()
        # 丁 starts with no record; E=1 (乙), W=1 (丙) is enough for V1.
        records = (
            "person_id,delegate,option\n"
            "乙,丙,\n"
            "丙,,approve\n"
        )
        store.register_case(
            motion_id="M5", date="2026-12-01", allow_retransfer=True,
            records=records, volume="V1", applicant="A", thresholds="E=1,W=1",
        )
        opened = store.open("M5", "V1")
        self.assertTrue(opened["issued"])
        settlement_id = store.load_case("M5")["settlement"]["settlement_id"]
        self.assertEqual(store.tally("M5").approve("E"), 1)

        # A later supplementary authorisation for 丁 (home W) lifts the LIVE W
        # tally through 乙→丙...
        store.add_records("M5", "person_id,delegate,option\n丁,乙,\n")
        self.assertEqual(store.tally("M5").approve("W"), 2)
        # ...but the opened case reconciles against its frozen settlement.
        frozen = store.tally("M5", frozen=True)
        self.assertEqual(frozen.approve("W"), 1)
        self.assertEqual(store.window_view("M5")["branch_totals"]["W"]["approve"], 1)
        self.assertEqual(
            store.load_case("M5")["settlement"]["settlement_id"], settlement_id
        )

    def test_unresolved_home_branch_suspends_the_motion(self):
        duty = DUTY + "2026-12-01,night,甲,L-W2\n"
        self.feed(list(build(self.sealer, duty=duty)))
        store = self.store()
        store.register_case(
            motion_id="M6", date="2026-12-01", allow_retransfer=True,
            records="person_id,delegate,option\n甲,,approve\n乙,,approve\n"
                    "丙,,approve\n丁,,approve\n",
            volume="V1", applicant="A", thresholds="E=1,W=1",
        )
        result = store.tally("M6")
        self.assertEqual(result.status, "suspended")
        self.assertIn("甲", result.unresolved_seats)
        self.assertFalse(store.open("M6", "V1")["issued"])
        # Independent registration for this motion lifts the suspension.
        store.add_branch_links("M6", "motion_id,person_id,branch\nM6,甲,E\n")
        self.assertEqual(store.tally("M6").status, "ok")

    def test_new_roster_does_not_move_an_already_bound_case(self):
        self.feed(list(build(self.sealer)))
        store = self.store()
        store.register_case(
            motion_id="M7", date="2026-12-01", allow_retransfer=True,
            records=self.base_records(), volume="V1", applicant="A",
            thresholds="E=2,W=1",
        )
        bound = store.load_case("M7")["duty_digest"]

        # A freshly hung roster (new generation) becomes active.
        self.feed(list(build(self.sealer, batch="B2", duty=DUTY2,
                             gen_contacts=2, gen_lockers=2, gen_duty=2)))
        active = RecoveryTerminal(self.state, sealer=self.sealer).current_manifest()
        self.assertNotEqual(active["artifacts"]["duty"]["digest"], bound)

        # The old case still tallies against its bound roster and still opens.
        self.assertEqual(store.load_case("M7")["duty_digest"], bound)
        self.assertTrue(store.open("M7", "V1")["issued"])

        # A brand-new case can be bound to the new roster explicitly.
        new_digest = active["artifacts"]["duty"]["digest"]
        case2 = store.register_case(
            motion_id="M8", date="2026-12-01", allow_retransfer=True,
            records="person_id,delegate,option\n甲,,approve\n乙,,approve\n丙,,approve\n",
            volume="V1", applicant="C", thresholds="E=1,W=1",
            duty_digest=new_digest,
        )
        self.assertEqual(case2["duty_digest"], new_digest)
        self.assertTrue(store.open("M8", "V1")["issued"])

    def test_locker_table_must_be_the_one_pinned_by_duty(self):
        _, lockers, _ = build(self.sealer)
        self.feed(list(build(self.sealer)))
        other_lockers = build(self.sealer, batch="B9", lockers=LOCKERS,
                              gen_lockers=5)[1]
        tape = self.root / "extra.jsonl"
        write_tape(tape, [other_lockers])
        RecoveryTerminal(self.state, sealer=self.sealer).feed_file(tape)
        store = self.store()
        with self.assertRaises(CaseError):
            store.register_case(
                motion_id="M9", date="2026-12-01", allow_retransfer=True,
                records=self.base_records(), volume="V1", applicant="A",
                thresholds="E=2,W=1", lockers_digest=other_lockers["digest"],
            )


if __name__ == "__main__":
    unittest.main()
