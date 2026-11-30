from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from collab_editor.delegation import DelegateSide, DelegationDesk, DelegationError
from collab_editor.privacy import scan_for_leaks
from collab_editor.workspace import Workspace

# "开灯" appears on both anchors.  Jiang is only commissioned to touch the
# second "开灯" (on A2), never the first.
PAGE = "开灯关灯"
NOTE = "PRIVATE-CANARY-DELEGATION：馆内私有旁注，绝不能随页出门。"


class DelegationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="collab-del-"))
        self.exchange = self.root / "exchange"
        self.exchange.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    # ---- fixtures ----

    def museum(self):
        return Workspace.init(
            self.root / "museum",
            role="museum",
            author="museum",
            anchors=[("A1", PAGE), ("A2", PAGE)],
        )

    def open_shift(self, desk, delegate="jiang", until="2099-01-01T12:00:00+00:00"):
        return desk.open_shift(
            opened_page="page-001",
            schedule=[{"author": delegate, "until": until}],
            shift_end="2099-01-01T18:00:00+00:00",
        )

    def deliver_and_permit(self, museum, desk, *, anchor="A2", start=0, end=2):
        museum.deliver_to(self.root / "coop", exchange_packet=self.exchange / "00.json")
        permit = desk.issue_permit(
            delegate="jiang",
            anchor=anchor,
            start=start,
            end=end,
            base_sample_path=self.exchange / "00.json",
        )
        coop = Workspace(self.root / "coop")
        side = DelegateSide(coop)
        side.rename_delegate("jiang")
        side.accept_permit(permit)
        return coop, side, permit

    # ---- core: only the permitted half, only the right occurrence ----

    def test_delegate_may_only_change_the_permitted_half(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        self.open_shift(desk)
        _, side, permit = self.deliver_and_permit(museum, desk, anchor="A2", start=0, end=2)
        # legal: "开灯" -> "亮灯" inside [0:2] of A2
        side.delegated_edit(permit["permit_id"], "亮灯", old="开灯", occurrence=0)
        with self.assertRaises(DelegationError):
            side.delegated_edit(permit["permit_id"], "灭", old="关", occurrence=0)

    def test_second_occurrence_is_identified_even_when_phrase_repeats(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        self.open_shift(desk)
        coop, side, permit = self.deliver_and_permit(museum, desk, anchor="A2", start=0, end=2)
        side.delegated_edit(permit["permit_id"], "亮灯", old="开灯", occurrence=0)
        side.push_with_permit(permit["permit_id"], self.exchange / "ret.json")
        verdict = desk.verify_return(json.loads((self.exchange / "ret.json").read_text()))
        self.assertEqual(verdict["status"], "applied")
        texts = {a["id"]: a["text"] for a in museum.doc["anchors"]}
        self.assertEqual(texts["A1"], PAGE)       # first "开灯" untouched
        self.assertEqual(texts["A2"], "亮灯关灯")   # second "开灯" changed in place

    def test_museum_private_note_does_not_move_the_referent(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        self.open_shift(desk)
        # A private note hangs on A1; it must not relocate the permitted A2 span.
        museum.add_private_note("A1", NOTE, placement="before")
        coop, side, permit = self.deliver_and_permit(museum, desk, anchor="A2", start=0, end=2)
        side.delegated_edit(permit["permit_id"], "亮灯", old="开灯", occurrence=0)
        side.push_with_permit(permit["permit_id"], self.exchange / "ret.json")
        packet = json.loads((self.exchange / "ret.json").read_text())
        self.assertNotIn(NOTE, json.dumps(packet, ensure_ascii=False))
        verdict = desk.verify_return(packet)
        self.assertEqual(verdict["status"], "applied")

    # ---- privacy: delegate cannot see the other half or notes ----

    def test_delegate_cannot_see_unpublished_other_half_or_notes(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        self.open_shift(desk)
        museum.add_private_note("A1", NOTE)
        coop, side, permit = self.deliver_and_permit(museum, desk, anchor="A2", start=0, end=2)
        # Museum makes an unpublished revision of the OTHER half-sentence of A2.
        museum.edit("A2", "开灯灭灯", old=PAGE)
        # The delegate's page and the outgoing packet still show the sent sample.
        delegate_text = {a["id"]: a["text"] for a in coop.doc["anchors"]}
        self.assertEqual(delegate_text["A2"], PAGE)
        side.delegated_edit(permit["permit_id"], "亮灯", old="开灯", occurrence=0)
        side.push_with_permit(permit["permit_id"], self.exchange / "ret.json")
        findings = scan_for_leaks([self.root / "coop", self.exchange], [NOTE])
        self.assertEqual(findings, [])
        # The permit only carries the permitted half, not the other half.
        packet = json.loads((self.exchange / "ret.json").read_text())
        self.assertNotIn("灭灯", json.dumps(packet, ensure_ascii=False))

    # ---- the desk gates the live text ----

    def test_return_is_not_live_until_verified(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        self.open_shift(desk)
        coop, side, permit = self.deliver_and_permit(museum, desk, anchor="A2")
        side.delegated_edit(permit["permit_id"], "亮灯", old="开灯", occurrence=0)
        side.push_with_permit(permit["permit_id"], self.exchange / "ret.json")
        # Before verification the live page is untouched.
        self.assertEqual({a["id"]: a["text"] for a in museum.doc["anchors"]}["A2"], PAGE)
        desk.verify_return(json.loads((self.exchange / "ret.json").read_text()))
        self.assertEqual({a["id"]: a["text"] for a in museum.doc["anchors"]}["A2"], "亮灯关灯")

    def test_permit_for_first_phrase_cannot_apply_a_second_phrase_edit(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        self.open_shift(desk)
        coop, side, permit = self.deliver_and_permit(museum, desk, anchor="A1", start=0, end=2)
        # Bypass delegate UX: the returned draft edits A2 under an A1 permit.
        side.ws.edit("A2", "亮灯", old="开灯", occurrence=0)
        side.push_with_permit(permit["permit_id"], self.exchange / "ret.json")
        verdict = desk.verify_return(json.loads((self.exchange / "ret.json").read_text()))
        self.assertEqual(verdict["status"], "blocked")
        self.assertEqual(verdict["reason"], "changed-outside-anchor")
        texts = {a["id"]: a["text"] for a in museum.doc["anchors"]}
        self.assertEqual(texts, {"A1": PAGE, "A2": PAGE})

    def test_blocked_proposal_stays_inspectable_and_is_not_relocated(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        self.open_shift(desk)
        coop, side, permit = self.deliver_and_permit(museum, desk, anchor="A1", start=0, end=2)
        side.ws.edit("A2", "亮灯", old="开灯", occurrence=0)
        side.push_with_permit(permit["permit_id"], self.exchange / "ret.json")
        verdict = desk.verify_return(json.loads((self.exchange / "ret.json").read_text()))
        proposal = desk.proposal(verdict["proposal_id"])
        self.assertEqual(proposal["anchor"], "A2")          # not moved to A1
        self.assertEqual(proposal["status"], "pending")
        self.assertEqual(proposal["delegate"], "jiang")

    def test_boundary_straddle_asks_only_about_the_delegated_half(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        self.open_shift(desk)
        coop, side, permit = self.deliver_and_permit(museum, desk, anchor="A2", start=0, end=2)
        # A single patch that both starts inside and ends past the half is
        # ambiguous, not a silent write and not a hard redirect: the desk only
        # asks about the approved half-sentence.
        side.ws.edit("A2", "", start=1, end=4)
        side.push_with_permit(permit["permit_id"], self.exchange / "ret.json")
        verdict = desk.verify_return(json.loads((self.exchange / "ret.json").read_text()))
        self.assertEqual(verdict["status"], "clarify")
        self.assertEqual(verdict["reason"], "boundary-ambiguity")
        self.assertIn("approved half-sentence", verdict.get("question", ""))
        # Nothing was written.
        self.assertEqual({a["id"]: a["text"] for a in museum.doc["anchors"]}["A2"], PAGE)

    def test_delegate_can_undo_own_offline_write(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        self.open_shift(desk)
        coop, side, permit = self.deliver_and_permit(museum, desk, anchor="A2", start=0, end=2)
        side.delegated_edit(permit["permit_id"], "亮灯", old="开灯", occurrence=0)
        self.assertEqual(coop.doc["anchors"][1]["text"], "亮灯关灯")
        side.ws.undo()
        self.assertEqual(coop.doc["anchors"][1]["text"], PAGE)

    # ---- locked announcement ----

    def test_locked_announcement_blocks_even_a_valid_permit(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        self.open_shift(desk)
        coop, side, permit = self.deliver_and_permit(museum, desk, anchor="A2", start=0, end=2)
        side.delegated_edit(permit["permit_id"], "亮灯", old="开灯", occurrence=0)
        side.push_with_permit(permit["permit_id"], self.exchange / "ret.json")
        desk.lock_announcement(anchor="A2", start=0, end=2)
        verdict = desk.verify_return(json.loads((self.exchange / "ret.json").read_text()))
        self.assertEqual(verdict["status"], "blocked")
        self.assertEqual(verdict["reason"], "locked-announcement")
        self.assertEqual({a["id"]: a["text"] for a in museum.doc["anchors"]}["A2"], PAGE)

    # ---- non-overlapping work must go through ----

    def test_non_overlapping_museum_edit_and_return_both_apply(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        self.open_shift(desk)
        coop, side, permit = self.deliver_and_permit(museum, desk, anchor="A2", start=0, end=2)
        # Museum changes A1 offline (a different anchor) while Jiang works A2.
        museum.edit("A1", "熄灯关灯", old=PAGE)
        side.delegated_edit(permit["permit_id"], "亮灯", old="开灯", occurrence=0)
        side.push_with_permit(permit["permit_id"], self.exchange / "ret.json")
        verdict = desk.verify_return(json.loads((self.exchange / "ret.json").read_text()))
        self.assertEqual(verdict["status"], "applied")
        texts = {a["id"]: a["text"] for a in museum.doc["anchors"]}
        self.assertEqual(texts["A1"], "熄灯关灯")   # museum edit kept
        self.assertEqual(texts["A2"], "亮灯关灯")   # delegate edit merged in

    def test_plain_contract_packet_with_no_collision_merges(self) -> None:
        museum = self.museum()
        museum.deliver_to(self.root / "coop")
        coop = Workspace(self.root / "coop")
        coop.edit("A2", "亮灯关灯", old=PAGE)
        coop.push(self.exchange / "plain.json")
        report = museum.merge_packet(self.exchange / "plain.json")
        self.assertEqual(report["status"], "merged")

    # ---- renegotiate when the local public draft changed over the same words ----

    def test_renegotiate_when_local_draft_changed_same_words(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        self.open_shift(desk)
        coop, side, permit = self.deliver_and_permit(museum, desk, anchor="A2", start=0, end=2)
        # Museum changes the SAME permitted words after the sample was sent.
        museum.edit("A2", "灭灯关灯", old=PAGE)
        side.delegated_edit(permit["permit_id"], "亮灯", old="开灯", occurrence=0)
        side.push_with_permit(permit["permit_id"], self.exchange / "ret.json")
        verdict = desk.verify_return(json.loads((self.exchange / "ret.json").read_text()))
        self.assertEqual(verdict["status"], "renegotiate")
        self.assertEqual(verdict["reason"], "overlap-with-live-text")
        # Live text keeps the museum revision; nothing is silently overwritten.
        self.assertEqual({a["id"]: a["text"] for a in museum.doc["anchors"]}["A2"], "灭灯关灯")

    # ---- lease: legitimate overlap is queued and inspectable ----

    def test_active_lease_queues_overlapping_local_change(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        self.open_shift(desk)
        lease = desk.open_lease(anchor="A2", start=0, end=2, holder="jiang")
        result = desk.propose_local_edit("A2", "灭灯", old="开灯", occurrence=0)
        self.assertEqual(result["status"], "queued")
        self.assertEqual(result["lease_id"], lease["lease_id"])
        self.assertEqual(len(desk.pending_proposals()), 1)
        # The live page is not changed while the fragment is leased out.
        self.assertEqual({a["id"]: a["text"] for a in museum.doc["anchors"]}["A2"], PAGE)

    # ---- pending in-museum proposal cannot be skipped ----

    def test_in_museum_proposal_arrives_first_and_must_not_be_skipped(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        self.open_shift(desk)
        coop, side, permit = self.deliver_and_permit(museum, desk, anchor="A2", start=0, end=2)
        # Museum's own overlapping change lands first, parked pending.
        desk.open_lease(anchor="A2", start=0, end=2, holder="jiang")
        queued = desk.propose_local_edit("A2", "灭灯", old="开灯", occurrence=0)
        self.assertEqual(queued["status"], "queued")
        # Jiang then returns a change over the same words.
        side.delegated_edit(permit["permit_id"], "亮灯", old="开灯", occurrence=0)
        side.push_with_permit(permit["permit_id"], self.exchange / "ret.json")
        verdict = desk.verify_return(json.loads((self.exchange / "ret.json").read_text()))
        self.assertEqual(verdict["status"], "blocked")
        self.assertEqual(verdict["reason"], "pending-museum-proposal")
        # The pending in-museum proposal is still there, unresolved, and the
        # incoming delegate return was additionally parked for inspection.
        local_pending = [p for p in desk.pending_proposals() if p["kind"] == "local"]
        self.assertEqual(len(local_pending), 1)

    # ---- adjudication orders precedence ----

    def test_adjudicate_orders_precedence_without_dropping_museum_side(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        self.open_shift(desk)
        coop, side, permit = self.deliver_and_permit(museum, desk, anchor="A2", start=0, end=2)
        desk.open_lease(anchor="A2", start=0, end=2, holder="jiang")
        desk.propose_local_edit("A2", "灭灯", old="开灯", occurrence=0)
        side.delegated_edit(permit["permit_id"], "亮灯", old="开灯", occurrence=0)
        side.push_with_permit(permit["permit_id"], self.exchange / "ret.json")
        verdict = desk.verify_return(json.loads((self.exchange / "ret.json").read_text()))
        self.assertEqual(verdict["reason"], "pending-museum-proposal")
        # Order authority chooses the delegate change; museum proposal kept.
        accept = desk.adjudicate(verdict["proposal_id"], "accept-delegate")
        self.assertEqual(accept["verdict"]["status"], "applied")
        self.assertEqual({a["id"]: a["text"] for a in museum.doc["anchors"]}["A2"], "亮灯关灯")
        # The in-museum proposal is kept (superseded), never silently dropped.
        kept = [p for p in desk.state["pending_proposals"] if p["kind"] == "local"]
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["status"], "superseded")

    # ---- shift clock and clerk duties ----

    def test_permit_refused_after_shift_clock(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        desk.open_shift(
            opened_page="page-001",
            schedule=[{"author": "jiang", "until": "2000-01-01T00:00:00+00:00"}],
            shift_end="2000-01-01T06:00:00+00:00",
        )
        with self.assertRaises(DelegationError):
            desk.issue_permit(delegate="jiang", anchor="A2", start=0, end=2,
                              now="2099-01-01T00:00:00+00:00")
        # A delegate not on the schedule cannot be issued a permit either.
        desk.open_shift(opened_page="p", schedule=[{"author": "other", "until": "2099-01-01T00:00:00+00:00"}],
                        shift_end="2099-01-02T00:00:00+00:00")
        with self.assertRaises(DelegationError):
            desk.issue_permit(delegate="jiang", anchor="A2", start=0, end=2)

    def test_return_after_permit_clock_is_blocked(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        self.open_shift(desk)
        coop, side, permit = self.deliver_and_permit(museum, desk, anchor="A2")
        side.delegated_edit(permit["permit_id"], "亮灯", old="开灯", occurrence=0)
        side.push_with_permit(permit["permit_id"], self.exchange / "ret.json")
        verdict = desk.verify_return(
            json.loads((self.exchange / "ret.json").read_text()),
            now="2099-01-01T12:00:01+00:00",
        )
        self.assertEqual(verdict["status"], "blocked")
        self.assertEqual(verdict["reason"], "shift-ended")

    # ---- separate audit of accepted permits vs applied merges ----

    def test_accepted_permit_and_applied_merge_are_separately_auditable(self) -> None:
        museum = self.museum()
        desk = DelegationDesk(museum)
        self.open_shift(desk)
        coop, side, permit = self.deliver_and_permit(museum, desk, anchor="A2")
        side.delegated_edit(permit["permit_id"], "亮灯", old="开灯", occurrence=0)
        side.push_with_permit(permit["permit_id"], self.exchange / "ret.json")
        desk.verify_return(json.loads((self.exchange / "ret.json").read_text()))
        # Delegate side: the accepted permit is recorded there.
        self.assertIn(permit["permit_id"], side.state["permits"])
        self.assertTrue(side.state["claims"])
        # Desk side: the applied merge is recorded as a public op, separately.
        applied_ops = [o for o in museum.history["ops"] if o["kind"] == "verified-delegated-merge"]
        self.assertEqual(len(applied_ops), 1)
        self.assertEqual(applied_ops[0]["permit_id"], permit["permit_id"])


if __name__ == "__main__":
    unittest.main()
