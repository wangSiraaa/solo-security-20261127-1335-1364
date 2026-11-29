"""Tests for delegated reading-room access built on the sealed duty tape.

Each scenario maps to a paragraph of the task:

* a warrant is only issued from sealed duty data that really shows the
  original person at the post (editing the on-duty person to 陶 kills it);
* post binding — two rows both reading "night" are not one post;
* the reading room has independent case numbers / posts / item classes /
  entry log; a bare case number or a same-named post is not enough;
* open vs case-specific delegation for C5 (fresh) vs C9 (per-case approval);
* the superseded-page / reassignment round: a promised historical page is
  redeemable in the outer room, new content at the new post is not.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from duty_tape.delegation import (
    DelegationError,
    desk_verdict_for_warrant,
    issue_delegation,
    verify_delegation_against_duty,
)
from duty_tape.protocol import artifact_records, build_artifact, dependency_pin, seal_artifact
from duty_tape.reading_room import CaseDesk, ReadingRoom
from duty_tape.receiver import RecoveryTerminal
from duty_tape.sealer import TestSealer
from duty_tape.warrant import WarrantError, verify_warrant

NOW = "2026-11-29T20:00:00+00:00"

CONTACTS = """person_id,name,abbr
p-guan,Guan Yu,GY
p-lin,Lin Zhao,LZ
p-tao,Tao Ming,TM
p-zhou,Zhou Ning,ZN
"""

LOCKERS = """locker_id,locker_number
L1,JIA-01
L2,YI-02
"""

# 甲库 is L1.  The night shift at L1 is held by Guan; Tao holds the night
# shift of the *other* post L2 — same shift word, different post.  There is
# also a daytime L1 row.
DUTY = """date,shift,person_id,locker_id
2026-11-29,day,p-lin,L1
2026-11-29,night,p-guan,L1
2026-11-29,night,p-tao,L2
2026-11-30,night,p-guan,L1
"""


class Harness:
    """Build a terminal with one sealed duty batch and a reading room."""

    def __init__(self, tmp: Path, duty_body: str = DUTY, batch: str = "B-DELEGATE"):
        self.tmp = tmp
        self.sealer = TestSealer()
        self.clock = lambda: NOW
        self.root = tmp / "terminal"
        contacts = build_artifact(batch=batch, kind="contacts", generation=1, body=CONTACTS, issued_at=NOW)
        lockers = build_artifact(batch=batch, kind="lockers", generation=1, body=LOCKERS, issued_at=NOW)
        duty = build_artifact(
            batch=batch, kind="duty", generation=1, body=duty_body, issued_at=NOW,
            dependencies=[dependency_pin(lockers)],
        )
        for art in (contacts, lockers, duty):
            seal_artifact(art, self.sealer)
        self.artifacts = (contacts, lockers, duty)
        self.duty = duty
        self.terminal = self.reopen()
        for art in self.artifacts:
            blob = "".join(
                json.dumps(r, sort_keys=True) + "\n" for r in artifact_records(art)
            ).encode()
            assert not self.terminal.feed_bytes(blob)["rejected"]

    def reopen(self) -> RecoveryTerminal:
        return RecoveryTerminal(self.root, sealer=self.sealer, clock=self.clock)

    def reading_room(self, room_id: str, *, desk: CaseDesk | None = None) -> ReadingRoom:
        room_dir = self.tmp / f"room-{room_id}"
        if desk is None:
            desk = CaseDesk(room_dir / "cases.json", clock=self.clock)
        return ReadingRoom(
            room_id=room_id,
            desk=desk,
            access_log_path=room_dir / "access.jsonl",
            sealer=self.sealer,
            clock=self.clock,
        )

    def make_desk(self, room_id: str, cases) -> CaseDesk:
        desk = CaseDesk(self.tmp / f"room-{room_id}" / "cases.json", clock=self.clock)
        for spec in cases:
            desk.register_case(
                spec["case_id"],
                post=spec["post"],
                item_class=spec["item_class"],
                registered_by=spec.get("by", "clerk"),
            )
            if "text" in spec:
                desk.add_page(spec["case_id"], text=spec["text"], added_by=spec.get("by", "clerk"))
        return desk


def open_warrant(h: Harness, **overrides):
    kwargs = dict(
        post="L1",
        shift="night",
        original_person_id="p-guan",
        delegate_person_id="p-lin",
        mode="open",
        item_classes=["count_page", "approval_required"],
        allow_custodian_approval=True,
        max_items=1,
        valid_from="2026-11-29T18:00:00+00:00",
        valid_until="2026-11-30T06:00:00+00:00",
        issued_at=NOW,
    )
    kwargs.update(overrides)
    return issue_delegation(h.terminal, h.sealer, h.duty, **kwargs)


def case_warrant(h: Harness, *, cases, **overrides):
    kwargs = dict(
        post="L1",
        shift="night",
        original_person_id="p-guan",
        delegate_person_id="p-lin",
        mode="case_specific",
        item_classes=["count_page", "approval_required"],
        case_whitelist=list(cases),
        allow_custodian_approval=True,
        max_items=1,
        valid_from="2026-11-29T18:00:00+00:00",
        valid_until="2026-11-30T06:00:00+00:00",
        issued_at=NOW,
    )
    kwargs.update(overrides)
    return issue_delegation(h.terminal, h.sealer, h.duty, **kwargs)


class DelegationBasisTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.h = Harness(Path(self._td.name))

    def tearDown(self):
        self._td.cleanup()

    def test_sealed_duty_confirms_real_original_holder(self):
        verdict = verify_delegation_against_duty(
            self.h.terminal, self.h.duty,
            original_person_id="p-guan", post="L1", shift="night",
        )
        self.assertTrue(verdict["verified"])
        self.assertEqual(verdict["original_post"], "L1")
        self.assertEqual(verdict["on_duty_person_id"], "p-guan")

    def test_same_shift_word_at_other_post_is_not_the_same_post(self):
        # Tao is on a "night" row, but at L2, not 甲库 L1.
        verdict = verify_delegation_against_duty(
            self.h.terminal, self.h.duty,
            original_person_id="p-tao", post="L1", shift="night",
        )
        self.assertFalse(verdict["verified"])
        self.assertIn("not the claimed original", verdict["reason"])

    def test_editing_on_duty_person_to_tao_voids_the_delegation_reason(self):
        # Change the night L1 holder from Guan to Tao in the issuance source.
        edited = DUTY.replace("2026-11-29,night,p-guan,L1", "2026-11-29,night,p-tao,L1")
        h2 = Harness(Path(self._td.name) / "edited", duty_body=edited, batch="B-EDITED")
        with self.assertRaises(DelegationError):
            issue_delegation(
                h2.terminal, h2.sealer, h2.duty,
                post="L1", shift="night",
                original_person_id="p-guan", delegate_person_id="p-lin",
                mode="open", item_classes=["count_page"],
                issued_at=NOW,
            )
        # And a desk re-check of an already-issued warrant refuses.
        verdict = verify_delegation_against_duty(
            h2.terminal, h2.duty,
            original_person_id="p-guan", post="L1", shift="night",
        )
        self.assertFalse(verdict["verified"])
        self.assertEqual(verdict["on_duty_person_id"], "p-tao")

    def test_warrant_seal_and_digest_are_verifiable(self):
        result = open_warrant(self.h)
        payload = verify_warrant(self.h.sealer, result["warrant"])
        self.assertEqual(payload["post"], "L1")
        self.assertEqual(payload["mode"], "open")
        self.assertTrue(payload["warrant_digest"].startswith("sha256:"))

    def test_open_warrant_refuses_named_case_or_page(self):
        with self.assertRaises(WarrantError):
            open_warrant(self.h, case_whitelist=["C4"])
        with self.assertRaises(WarrantError):
            open_warrant(self.h, page_pins=[{"case_id": "C4", "version": 1, "digest": "sha256:x"}])

    def test_case_specific_warrant_requires_a_case(self):
        with self.assertRaises(WarrantError):
            case_warrant(self.h, cases=[])


class OpenDelegationTests(unittest.TestCase):
    """Open delegation: reader chooses a count case after arriving."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.h = Harness(Path(self._td.name))
        self.desk = self.h.make_desk(
            "L1",
            [
                {"case_id": "C4", "post": "L1", "item_class": "count_page",
                 "text": "C4 v1: Jia depot night inventory count page\n"},
                {"case_id": "C5", "post": "L1", "item_class": "count_page",
                 "text": "C5 v1: freshly registered count page\n"},
                {"case_id": "C9", "post": "L1", "item_class": "approval_required",
                 "text": "C9 v1: restricted accident dossier count (two-case)\n"},
            ],
        )
        self.room = self.h.reading_room("L1", desk=self.desk)
        self.warrant = open_warrant(self.h)["warrant"]
        self.verdict = desk_verdict_for_warrant(self.h.terminal, self.warrant)

    def tearDown(self):
        self._td.cleanup()

    def test_reader_not_yet_entered_is_pending_then_delivered(self):
        r = self.room.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-lin",
            case_id="C5", want_current=True, recorded_at=NOW,
        )
        self.assertEqual(r["decision"], "pending")
        self.assertEqual(r["code"], "awaiting_entry")

        self.room.log_entry(person_id="p-lin", at=NOW)
        r = self.room.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-lin",
            case_id="C5", want_current=True, recorded_at=NOW,
        )
        self.assertEqual(r["decision"], "accepted")
        self.assertIn("C5", r["page_text"])

    def test_freshly_registered_c5_is_covered_without_knowing_case_at_signing(self):
        # The warrant was signed with no case number at all.
        self.assertEqual(self.warrant["payload"]["case_whitelist"], [])
        self.room.log_entry(person_id="p-lin", at=NOW)
        r = self.room.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-lin",
            case_id="C5", want_current=True, recorded_at=NOW,
        )
        self.assertEqual(r["decision"], "accepted")

    def test_c9_cannot_be_read_under_open_delegation(self):
        self.room.log_entry(person_id="p-lin", at=NOW)
        r = self.room.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-lin",
            case_id="C9", want_current=True, recorded_at=NOW,
        )
        self.assertEqual(r["decision"], "pending")
        self.assertEqual(r["code"], "needs_custodian_approval")

    def test_open_warrant_delivers_at_most_one_item(self):
        self.room.log_entry(person_id="p-lin", at=NOW)
        first = self.room.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-lin",
            case_id="C4", want_current=True, recorded_at=NOW,
        )
        self.assertEqual(first["decision"], "accepted")
        second = self.room.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-lin",
            case_id="C5", want_current=True, recorded_at=NOW,
        )
        self.assertEqual(second["decision"], "rejected")
        self.assertEqual(second["code"], "item_cap_reached")

    def test_wrong_delegate_rejected_and_expired_window_rejected(self):
        self.room.log_entry(person_id="p-zhou", at=NOW)
        r = self.room.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-zhou",
            case_id="C5", want_current=True, recorded_at=NOW,
        )
        self.assertEqual(r["code"], "wrong_delegate")
        r = self.room.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-lin",
            case_id="C5", want_current=True, recorded_at="2026-12-01T00:00:00+00:00",
        )
        self.assertEqual(r["code"], "warrant_expired")

    def test_desk_verdict_failure_is_a_hard_reject(self):
        # Pretend the issuing desk could not confirm the original holder.
        bad = dict(self.verdict)
        bad["verified"] = False
        self.room.log_entry(person_id="p-lin", at=NOW)
        r = self.room.intake(
            warrant=self.warrant, desk_verdict=bad, person_id="p-lin",
            case_id="C5", want_current=True, recorded_at=NOW,
        )
        self.assertEqual(r["decision"], "rejected")
        self.assertEqual(r["code"], "duty_not_verified")

    def test_restart_recomputes_same_judgement_and_keeps_pending_lookup(self):
        self.room.log_entry(person_id="p-lin", at=NOW)
        self.room.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-lin",
            case_id="C9", want_current=True, recorded_at=NOW,
        )
        # Reopen everything from disk.
        room = self.h.reading_room("L1", desk=self.desk)
        pending = room.pending_items()
        self.assertEqual([p["case_id"] for p in pending], ["C9"])
        self.assertEqual(pending[0]["code"], "needs_custodian_approval")
        wd = self.warrant["payload"]["warrant_digest"]
        judgement = room.latest_judgement(warrant_digest=wd, case_id="C9", version=1)
        self.assertEqual(judgement["code"], "needs_custodian_approval")
        self.assertTrue(room.ledger.verify()["valid"])


class CaseSpecificDelegationTests(unittest.TestCase):
    """Case-specific delegation: supervisor names the C9 case in advance."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.h = Harness(Path(self._td.name))
        self.desk = self.h.make_desk(
            "L1",
            [
                {"case_id": "C5", "post": "L1", "item_class": "count_page",
                 "text": "C5 v1: fresh count page\n"},
                {"case_id": "C9", "post": "L1", "item_class": "approval_required",
                 "text": "C9 v1: supervisor-approved dossier count\n"},
            ],
        )
        self.room = self.h.reading_room("L1", desk=self.desk)
        self.room.log_entry(person_id="p-lin", at=NOW)

    def tearDown(self):
        self._td.cleanup()

    def test_named_c9_delivered_when_supervisor_filed_approval(self):
        warrant = case_warrant(self.h, cases=["C9"])["warrant"]
        verdict = desk_verdict_for_warrant(self.h.terminal, warrant)
        verdict["approved_case"] = "C9"  # supervisor pre-filed approval
        r = self.room.intake(
            warrant=warrant, desk_verdict=verdict, person_id="p-lin",
            case_id="C9", want_current=True, recorded_at=NOW,
        )
        self.assertEqual(r["decision"], "accepted")
        self.assertIn("dossier", r["page_text"])

    def test_named_c9_without_filed_approval_is_pending(self):
        warrant = case_warrant(self.h, cases=["C9"])["warrant"]
        verdict = desk_verdict_for_warrant(self.h.terminal, warrant)
        r = self.room.intake(
            warrant=warrant, desk_verdict=verdict, person_id="p-lin",
            case_id="C9", want_current=True, recorded_at=NOW,
        )
        self.assertEqual(r["decision"], "pending")
        self.assertEqual(r["code"], "needs_custodian_approval")

    def test_unnamed_c5_is_left_pending_not_delivered(self):
        warrant = case_warrant(self.h, cases=["C9"])["warrant"]
        verdict = desk_verdict_for_warrant(self.h.terminal, warrant)
        r = self.room.intake(
            warrant=warrant, desk_verdict=verdict, person_id="p-lin",
            case_id="C5", want_current=True, recorded_at=NOW,
        )
        self.assertEqual(r["decision"], "pending")
        self.assertEqual(r["code"], "needs_warrant_amendment")

    def test_case_specific_delivers_only_the_named_single_case(self):
        warrant = case_warrant(self.h, cases=["C9"], item_classes=["approval_required"])["warrant"]
        verdict = desk_verdict_for_warrant(self.h.terminal, warrant)
        verdict["approved_case"] = "C9"
        r = self.room.intake(
            warrant=warrant, desk_verdict=verdict, person_id="p-lin",
            case_id="C9", want_current=True, recorded_at=NOW,
        )
        self.assertEqual(r["decision"], "accepted")
        # A second C9-like case is not whitelisted -> pending.
        self.desk.register_case("C9b", post="L1", item_class="approval_required", registered_by="clerk")
        self.desk.add_page("C9b", text="C9b v1\n", added_by="clerk")
        verdict["approved_case"] = "C9b"
        r = self.room.intake(
            warrant=warrant, desk_verdict=verdict, person_id="p-lin",
            case_id="C9b", want_current=True, recorded_at=NOW,
        )
        self.assertEqual(r["code"], "needs_warrant_amendment")


class ReassignmentPageTests(unittest.TestCase):
    """The superseded-page / second-room round.

    First supervisor signs a warrant for Lin to read exactly C4 v1 (甲库 / L1)
    on the night shift.  Then the case is reassigned to another post and a new
    page version is generated; the outer room keeps the old page bytes.
    """

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.base = Path(self._td.name)
        self.h = Harness(self.base)

        # 甲库 / L1 room keeps C4 and later gets C5.
        self.desk_m = self.h.make_desk(
            "L1",
            [
                {"case_id": "C4", "post": "L1", "item_class": "count_page",
                 "text": "C4 v1: night inventory count, 甲库 L1\n"},
                {"case_id": "C5", "post": "L1", "item_class": "count_page",
                 "text": "C5 v1: freshly registered count\n"},
            ],
        )
        # 乙库 / L2 room.
        self.desk_o = self.h.make_desk(
            "L2",
            [
                {"case_id": "C4o", "post": "L2", "item_class": "count_page",
                 "text": "C4o v1: another post's inventory count\n"},
            ],
        )
        self.v1 = self.desk_m.version("C4", 1)
        self.room_m = self.h.reading_room("L1", desk=self.desk_m)
        self.room_o = self.h.reading_room("L2", desk=self.desk_o)

        # Early warrant pins exactly C4 v1 for Lin.
        self.warrant = case_warrant(
            self.h, cases=["C4"], item_classes=["count_page"], max_items=1,
            page_pins=[{"case_id": "C4", "version": 1, "digest": self.v1["digest"]}],
        )["warrant"]
        self.verdict = desk_verdict_for_warrant(self.h.terminal, self.warrant)
        self.room_m.log_entry(person_id="p-lin", at=NOW)

    def tearDown(self):
        self._td.cleanup()

    def _reassign_to_l2_and_add_new_page(self):
        self.room_m.reassign_case("C4", to_post="L2", by="supervisor", note="case moved to 乙库")
        # A brand-new page version belongs to the new post.
        v2 = self.desk_m.add_page("C4", text="C4 v2: reattributed inventory count, now 乙库 L2\n", added_by="clerk")
        self.assertEqual(v2["post_at_creation"], "L2")
        return v2

    def test_promised_historical_page_still_redeemable_in_outer_room(self):
        foldered = self.room_m.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-lin",
            case_id="C4", version=1, recorded_at=NOW,
        )
        self.assertEqual(foldered["decision"], "accepted")
        self.assertEqual(foldered["page_digest"], self.v1["digest"])

        v2 = self._reassign_to_l2_and_add_new_page()

        # The old version is still there and still redeemable with the same
        # signed warrant, even though the case now lives at L2.
        again = self.room_m.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-lin",
            case_id="C4", version=1, recorded_at=NOW,
        )
        self.assertEqual(again["decision"], "accepted")
        self.assertEqual(again["page_digest"], self.v1["digest"])

        # The new page at the new post is NOT disclosed under the old warrant.
        newer = self.room_m.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-lin",
            case_id="C4", version=v2["version"], recorded_at=NOW,
        )
        self.assertEqual(newer["decision"], "rejected")
        self.assertIn(newer["code"], {"version_not_pinned", "former_post_page_no_grant"})

    def test_old_page_without_prior_grant_is_not_obtained_by_number(self):
        # No early grant was taken.  Reassign + new page.
        old_room_grant = self.room_o.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-lin",
            case_id="C4", version=1, recorded_at=NOW,
        )
        # Wrong room: C4 is not registered there.
        self.assertEqual(old_room_grant["code"], "unknown_case")

        self._reassign_to_l2_and_add_new_page()
        # Same case number, same-named room, no prior grant: refused.
        r = self.room_m.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-lin",
            case_id="C4", version=1, recorded_at=NOW,
        )
        self.assertEqual(r["decision"], "rejected")
        self.assertIn(r["code"], {"former_post_page_no_grant", "version_not_pinned"})

    def test_page_digest_pin_blocks_silent_old_page_swap(self):
        # Reassign, then a room tries to re-label v1 under the new post.
        self._reassign_to_l2_and_add_new_page()
        r = self.room_m.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-lin",
            case_id="C4", version=1, recorded_at=NOW,
        )
        self.assertEqual(r["decision"], "rejected")

    def test_late_entry_receipt_after_grant_is_a_return_visit(self):
        # Lin may have already taken the old page, then entered late.
        self.room_m.log_entry(person_id="p-lin", at="2026-11-29T21:00:00+00:00")
        # Same warrant again, same page -> still the promised page.
        r = self.room_m.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-lin",
            case_id="C4", version=1, recorded_at="2026-11-29T21:05:00+00:00",
        )
        self.assertEqual(r["decision"], "accepted")

    def test_never_opened_still_leaves_pending_trace(self):
        # A fresh room ledger with no entry for Lin: she never showed up and
        # never opened the page, but a pending trace is still left behind.
        fresh = self.h.reading_room("L1-fresh", desk=self.desk_m)
        r = fresh.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-lin",
            case_id="C4", version=1, recorded_at=NOW,
        )
        self.assertEqual(r["decision"], "pending")
        self.assertEqual(r["code"], "awaiting_entry")
        self.assertEqual([p["case_id"] for p in fresh.pending_items()], ["C4"])

    def test_other_room_cannot_disclose_new_post_page(self):
        # After reassignment, the case lives at L2.  A warrant for L1 must not
        # disclose the L2 content.
        self._reassign_to_l2_and_add_new_page()
        r = self.room_m.intake(
            warrant=self.warrant, desk_verdict=self.verdict, person_id="p-lin",
            case_id="C4", want_current=True, recorded_at=NOW,
        )
        self.assertEqual(r["decision"], "rejected")


class VolumeSwapTests(unittest.TestCase):
    """After a volume swap, a same-named post is still distinguishable."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.base = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def test_warrant_survives_volume_swap_by_exact_digest(self):
        h = Harness(self.base / "a")
        warrant = open_warrant(h, item_classes=["count_page"], allow_custodian_approval=False)["warrant"]
        orig_digest = warrant["payload"]["shift_digest"]

        # A second generation with the *same* post "L1" night but a new holder.
        duty_gen2 = DUTY.replace("2026-11-29,night,p-guan,L1", "2026-11-29,night,p-tao,L1")
        h2 = Harness(self.base / "a", duty_body=duty_gen2, batch="B-DELEGATE-2")
        # Force generation 2 for the duty artifact so activation prefers it.
        # (Harness builds gen 1; rebuild the duty at gen 2 and feed.)
        from duty_tape.protocol import build_artifact, dependency_pin, seal_artifact
        lockers_art = h2.artifacts[1]
        duty2 = build_artifact(
            batch="B-DELEGATE-2", kind="duty", generation=2, body=duty_gen2,
            issued_at=NOW, dependencies=[dependency_pin(lockers_art)],
        )
        seal_artifact(duty2, h2.sealer)
        blob = "".join(
            json.dumps(r, sort_keys=True) + "\n" for r in artifact_records(duty2)
        ).encode()
        assert not h2.terminal.feed_bytes(blob)["rejected"]

        # The warrant still resolves against the volume it named, not the
        # same-named new one.
        verdict = desk_verdict_for_warrant(h2.terminal, warrant)
        self.assertTrue(verdict["verified"])
        self.assertEqual(verdict["original_post"], "L1")
        self.assertEqual(verdict["on_duty_person_id"], "p-guan")
        self.assertEqual(verdict["duty_digest"], orig_digest)
        # And the new volume's same-named post is a different artifact.
        self.assertNotEqual(duty2["digest"], orig_digest)


class TrialOrderTests(unittest.TestCase):
    """The trial order that must actually deliver: Lin takes C4."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.h = Harness(Path(self._td.name))

    def tearDown(self):
        self._td.cleanup()

    def test_lin_really_gets_c4(self):
        desk = self.h.make_desk(
            "L1",
            [{"case_id": "C4", "post": "L1", "item_class": "count_page",
              "text": "C4 v1: 甲库 night inventory count\n"}],
        )
        room = self.h.reading_room("L1", desk=desk)
        warrant = open_warrant(self.h, item_classes=["count_page"],
                               allow_custodian_approval=False)["warrant"]
        verdict = desk_verdict_for_warrant(self.h.terminal, warrant)
        # Real roster confirms Lin already entered, and C4 is exactly the
        # count page for this shift/post.
        room.log_entry(person_id="p-lin", at=NOW)
        r = room.intake(warrant=warrant, desk_verdict=verdict, person_id="p-lin",
                        case_id="C4", want_current=True, recorded_at=NOW)
        self.assertEqual(r["decision"], "accepted")
        self.assertEqual(r["case_id"], "C4")
        self.assertIn("inventory count", r["page_text"])

    def test_c4_registered_at_another_post_blocks_reading(self):
        # "恢复原卷和原凭单，仅在阅卷室登记 C4 为另一岗位的清点页，须挡住阅卷"
        # Same room (L1), original warrant (L1 night), but the clerk files C4
        # under a *different* post.  Reading must be blocked.
        desk = self.h.make_desk(
            "L1",
            [{"case_id": "C4", "post": "L2", "item_class": "count_page",
              "text": "C4 v1: count page filed under 乙库 L2\n"}],
        )
        room = self.h.reading_room("L1", desk=desk)
        room.log_entry(person_id="p-lin", at=NOW)
        warrant = open_warrant(self.h, item_classes=["count_page"],
                               allow_custodian_approval=False)["warrant"]
        verdict = desk_verdict_for_warrant(self.h.terminal, warrant)
        r = room.intake(warrant=warrant, desk_verdict=verdict, person_id="p-lin",
                        case_id="C4", want_current=True, recorded_at=NOW)
        self.assertEqual(r["decision"], "rejected")
        self.assertIn(r["code"], {"post_mismatch", "current_post_mismatch", "item_class_out_of_scope"})

    def test_count_page_warrant_does_not_open_whole_dossier_class(self):
        # "凭单写能代办危品清点不能变成能读整套危品事故卷"
        desk = self.h.make_desk(
            "L1",
            [
                {"case_id": "C5", "post": "L1", "item_class": "count_page",
                 "text": "C5 v1: hazardous-goods count page\n"},
                {"case_id": "C9", "post": "L1", "item_class": "full_dossier",
                 "text": "C9 v1: whole hazardous-goods accident dossier\n"},
            ],
        )
        room = self.h.reading_room("L1", desk=desk)
        room.log_entry(person_id="p-lin", at=NOW)
        warrant = open_warrant(self.h, item_classes=["count_page"],
                               allow_custodian_approval=False)["warrant"]
        verdict = desk_verdict_for_warrant(self.h.terminal, warrant)
        count = room.intake(warrant=warrant, desk_verdict=verdict, person_id="p-lin",
                            case_id="C5", want_current=True, recorded_at=NOW)
        self.assertEqual(count["decision"], "accepted")
        dossier = room.intake(warrant=warrant, desk_verdict=verdict, person_id="p-lin",
                              case_id="C9", want_current=True, recorded_at=NOW)
        self.assertEqual(dossier["decision"], "rejected")
        self.assertEqual(dossier["code"], "item_class_out_of_scope")


class CliServiceTest(unittest.TestCase):
    """The chosen open-delegation business runs as a real service via the CLI."""

    def test_issue_intake_pending_and_ledger_over_cli(self):
        import subprocess
        import sys

        workspace = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            def run(*args):
                proc = subprocess.run(
                    [sys.executable, "-m", "duty_tape.service", "--root", str(root)]
                    + list(args),
                    cwd=workspace, text=True, capture_output=True, check=False,
                )
                return proc

            examples = workspace / "examples" / "delegation"
            issued = run(
                "issue-batch", "--batch", "B-CLI",
                "--contacts", str(examples / "contacts.csv"),
                "--lockers", str(examples / "lockers.csv"),
                "--duty", str(examples / "duty.csv"),
            )
            self.assertEqual(issued.returncode, 0, issued.stderr + issued.stdout)
            duty_digest = json.loads(issued.stdout)["duty_digest"]

            war = run(
                "issue-warrant", "--duty-digest", duty_digest, "--post", "L1",
                "--shift", "night", "--original", "p-guan", "--delegate", "p-lin",
                "--item-class", "count_page", "--item-class", "approval_required",
                "--allow-custodian-approval", "--warrant-id", "W-CLI",
                "--valid-from", "2026-11-29T18:00:00+00:00",
                "--valid-until", "2026-11-30T06:00:00+00:00",
            )
            self.assertEqual(war.returncode, 0, war.stderr + war.stdout)
            self.assertTrue(json.loads(war.stdout)["verdict"]["verified"])

            for case, klass, text in [
                ("C5", "count_page", "C5 v1 fresh count"),
                ("C9", "approval_required", "C9 v1 dossier"),
            ]:
                r = run("register-case", "--room", "L1", "--case", case,
                        "--post", "L1", "--item-class", klass, "--page-text", text)
                self.assertEqual(r.returncode, 0, r.stderr + r.stdout)

            # No entry yet -> pending.
            pre = run("intake", "--room", "L1", "--warrant", "W-CLI",
                      "--person-id", "p-lin", "--case", "C5", "--current")
            self.assertEqual(json.loads(pre.stdout)["decision"], "pending")

            run("entry", "--room", "L1", "--person-id", "p-lin")
            c5 = run("intake", "--room", "L1", "--warrant", "W-CLI",
                     "--person-id", "p-lin", "--case", "C5", "--current")
            self.assertEqual(json.loads(c5.stdout)["decision"], "accepted")
            c9 = run("intake", "--room", "L1", "--warrant", "W-CLI",
                     "--person-id", "p-lin", "--case", "C9", "--current")
            self.assertEqual(json.loads(c9.stdout)["code"], "needs_custodian_approval")

            pend = run("pending", "--room", "L1")
            body = json.loads(pend.stdout)
            self.assertEqual([p["case_id"] for p in body["pending"]], ["C9"])
            self.assertTrue(body["ledger"]["valid"])
            self.assertGreater(body["ledger"]["events"], 3)


if __name__ == "__main__":
    unittest.main()