from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from duty_tape.protocol import build_artifact, seal_artifact
from duty_tape.rooms import SharedReceiver
from duty_tape.sealer import TestSealer

NOW = "2026-11-27T08:00:00+00:00"
SEALER = TestSealer()

# Room A's pre-existing directory (its own old catalog).
A_OLD_CONTACTS = """person_id,name,abbr
p4,Zhou Ning,ZN-OLD
p6,Old Hand,OH
"""

# Room A's urgent purchase: a two-line contacts table whose row updates p4.
A_URGENT_CONTACTS = """person_id,name,abbr
p4,Zhou Ning,ZN
"""

# Room B's pre-existing directory.
B_OLD_CONTACTS = """person_id,name,abbr
q1,Qin Hao,QH-OLD
q2,Ru Lan,RL
"""

# Room B's ordinary volume: a two-line contacts table.
B_ORDINARY_CONTACTS = """person_id,name,abbr
q1,Qin Hao,QH
"""


def make_artifact(batch, kind, generation, body):
    art = build_artifact(
        batch=batch, kind=kind, generation=generation, body=body, issued_at=NOW
    )
    seal_artifact(art, SEALER)
    return art


class SharedReceiverScenarioTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name) / "receiver"
        self.now = NOW

        def clock():
            return self.now

        self.rx = SharedReceiver(self.root, sealer=SEALER, clock=clock)
        self.rx.configure(slots=4, hold_seconds=3600)

        self.a_old = make_artifact("B-A-OLD", "contacts", 1, A_OLD_CONTACTS)
        self.a_urgent = make_artifact("B-A-URG", "contacts", 4, A_URGENT_CONTACTS)
        self.b_old = make_artifact("B-B-OLD", "contacts", 1, B_OLD_CONTACTS)
        self.b_ord = make_artifact("B-B-ORD", "contacts", 3, B_ORDINARY_CONTACTS)

        self.rx.room("A").seed_old([self.a_old])
        self.rx.room("B").seed_old([self.b_old])

    def tearDown(self) -> None:
        self._td.cleanup()

    # ---------------------------------------------------------- main story

    def test_withdrawn_receipt_blocks_remount_until_restored(self):
        rx = self.rx
        rx.guarantee("A", 2, work_order="a-urgent", artifact=self.a_urgent)
        first = rx.deliver("A", "a-urgent", self.a_urgent)
        self.assertTrue(first["mounted"])
        self.assertEqual(rx.room("A").query.abbreviation("Zhou Ning")["abbreviation"], "ZN")

        rx.withdraw("A", self.a_urgent)
        self.assertEqual(rx.room("A").query.abbreviation("Zhou Ning")["abbreviation"], "ZN-OLD")

        # Re-delivering the same fully staged lines must not remount while the
        # receipt is withdrawn, even though every slot is occupied.
        again = rx.deliver("A", "a-urgent", self.a_urgent)
        self.assertFalse(again["mounted"])
        self.assertEqual(rx.room("A").query.abbreviation("Zhou Ning")["abbreviation"], "ZN-OLD")
        # Slots were neither duplicated nor lost.
        self.assertEqual(rx.occupancy()["used_slots"], 2)

        rx.restore("A", "a-urgent", self.a_urgent)
        self.assertEqual(rx.room("A").query.abbreviation("Zhou Ning")["abbreviation"], "ZN")

    def test_full_story(self):
        rx = self.rx

        # A is promised 2 urgent slots; B delivers one ordinary line with a
        # valid (returnable) hold.
        g = rx.guarantee("A", 2, work_order="a-urgent", artifact=self.a_urgent)
        self.assertEqual(g["commitments"]["committed"], 2)
        b_first = rx.deliver("B", "b-ordinary", self.b_ord, count=1)
        self.assertTrue(b_first["admitted"][0]["accepted"], b_first)
        self.assertEqual(b_first["received_lines"], 1)
        self.assertIsNotNone(b_first["hold_until"])

        # Another process sees actual occupancy, next resumable position and
        # the retention deadline.
        other = SharedReceiver(self.root, sealer=SEALER, clock=lambda: self.now)
        occ = other.occupancy()
        self.assertEqual(occ["used_slots"], 1)
        self.assertEqual(occ["free_slots"], 3)
        b_resume = other.resume("B", "b-ordinary", self.b_ord)
        self.assertEqual(b_resume["next_resume_index"], 1)
        self.assertEqual(b_resume["hold_until"], b_first["hold_until"])

        # Re-submitting the same B line must not consume another slot.
        b_dupe = rx.deliver("B", "b-ordinary", self.b_ord, indices=[0])
        self.assertTrue(b_dupe["admitted"][0]["duplicate"])
        self.assertEqual(rx.occupancy()["used_slots"], 1)

        # Handle A's two-line contact table through the original seal.
        a_delivery = rx.deliver("A", "a-urgent", self.a_urgent)
        self.assertTrue(all(a["accepted"] for a in a_delivery["admitted"]), a_delivery)
        self.assertTrue(a_delivery["complete"])
        self.assertIsNotNone(a_delivery["mounted"])
        self.assertEqual(a_delivery["mounted"]["tenant"], "A")

        # A's caller really reads the new abbreviation through the original
        # person-abbreviation query entry.
        self.assertEqual(rx.room("A").query.abbreviation("Zhou Ning")["abbreviation"], "ZN")
        self.assertEqual(rx.occupancy()["used_slots"], 3)

        # Withdraw only A's last receipt: staged lines stay, query falls back
        # to the old abbreviation.
        rx.withdraw("A", self.a_urgent, reason="sealer receipt withdrawn at issuer")
        self.assertEqual(rx.room("A").query.abbreviation("Zhou Ning")["abbreviation"], "ZN-OLD")
        staged = SharedReceiver(self.root, sealer=SEALER, clock=lambda: self.now)
        a_order = staged.staging.get_order(
            tenant="A", work_order="a-urgent", kind="contacts", digest=self.a_urgent["digest"]
        )
        self.assertEqual(len(a_order["lines"]), 2)

        # Restore the receipt: A reads the new abbreviation again.
        rx.restore("A", "a-urgent", self.a_urgent)
        self.assertEqual(rx.room("A").query.abbreviation("Zhou Ning")["abbreviation"], "ZN")

    # ------------------------------------------------- two-slot new round

    def test_two_slot_round_overcommit_and_completion(self):
        # A fresh round that only changes the shared disk to 2 slots.  B
        # already holds one non-expired non-returnable line.
        root = Path(self._td.name) / "receiver-2"
        rx2 = SharedReceiver(root, sealer=SEALER, clock=lambda: self.now)
        rx2.configure(slots=2, hold_seconds=3600)
        a_old = make_artifact("B-A-OLD2", "contacts", 1, A_OLD_CONTACTS)
        a_urgent = make_artifact("B-A-URG2", "contacts", 4, A_URGENT_CONTACTS)
        b_old = make_artifact("B-B-OLD2", "contacts", 1, B_OLD_CONTACTS)
        b_ord = make_artifact("B-B-ORD2", "contacts", 3, B_ORDINARY_CONTACTS)
        rx2.room("A").seed_old([a_old])
        rx2.room("B").seed_old([b_old])

        b1 = rx2.deliver("B", "b-ordinary", b_ord, count=1, hold_kind="non-returnable")
        self.assertTrue(b1["admitted"][0]["accepted"], b1)
        self.assertEqual(b1["hold_kind"], "non-returnable")

        # A fresh 2-slot guarantee for room A cannot coexist with B's
        # preserved line: 2 + 1 would be 3 slots on a 2-slot disk.
        with self.assertRaises(Exception) as ctx:
            rx2.guarantee("A", 2, work_order="a-urgent", artifact=a_urgent)
        self.assertIn("shared staging disk", str(ctx.exception))

        # B continues through the normal resumption entry and completes;
        # the chosen borrowing contract allows the mount here.
        b2 = rx2.deliver("B", "b-ordinary", b_ord)
        self.assertEqual(b2["admitted"][0]["index"], 1)
        self.assertTrue(b2["complete"])
        self.assertIsNotNone(b2["mounted"])
        # B's caller reads the new abbreviation through the normal entry.
        self.assertEqual(rx2.room("B").query.abbreviation("Qin Hao")["abbreviation"], "QH")
        self.assertEqual(rx2.occupancy()["used_slots"], 2)

    # -------------------------------------------------------- isolation

    def test_other_room_same_name_cannot_fill_lines(self):
        # A tries to feed room B's ordinary artifact under room A's work order.
        with self.assertRaises(Exception):
            self.rx.deliver("B", "b-ordinary", self.b_ord, count=1)
            self.rx.staging.receive_line(
                tenant="A",
                work_order="b-ordinary",
                kind="contacts",
                digest=self.b_ord["digest"],
                index=0,
                text="person_id,name,abbr",
            )

    def test_hold_survives_restart_and_expires(self):
        self.rx.deliver("B", "b-ordinary", self.b_ord, count=1, hold_kind="non-returnable")
        # Restart: a new service instance over the same root keeps the hold.
        later = SharedReceiver(self.root, sealer=SEALER, clock=lambda: self.now)
        notes = later.occupancy(tenant="B")["tenants"][0]
        self.assertEqual(notes["orders_detail"][0]["hold_kind"], "non-returnable")
        self.assertIsNotNone(notes["orders_detail"][0]["hold_until"])

        # Advance the clock past the deadline on a fresh instance: the hold
        # becomes returnable, so its slot may be reclaimed.
        future = "2026-11-28T08:00:01+00:00"
        after = SharedReceiver(self.root, sealer=SEALER, clock=lambda: future)
        view = after.occupancy(tenant="B")["tenants"][0]
        self.assertEqual(view["orders_detail"][0]["hold_kind"], "returnable")

    def test_nonreturnable_ordinary_line_flagged_when_budget_short(self):
        # Three-slot disk, urgent A keeps one guarantee slot, and B tries to
        # promise both of its ordinary lines non-returnably: only one fits.
        self.rx.configure(slots=3)
        self.rx.guarantee("A", 1, work_order="a-urgent", artifact=self.a_urgent)
        first = self.rx.deliver("B", "b-ordinary", self.b_ord, count=1, hold_kind="non-returnable")
        self.assertTrue(first["admitted"][0]["accepted"], first)
        # The second B line would make commitments 1 + 2 = 3, which fits; the
        # third ordinary line would not.  A two-line body cannot over-promise
        # here, so re-use a longer ordinary volume to force the refusal.
        longer = make_artifact(
            "B-B-LONG", "contacts", 5,
            "person_id,name,abbr\nq1,Qin Hao,QH\nq2,Ru Lan,RL\nq3,Tao Bo,TB\n",
        )
        out = self.rx.deliver("B", "b-long", longer, count=1, hold_kind="non-returnable")
        self.assertTrue(out["admitted"][0]["accepted"], out)
        # Now commitments are 1 (A) + 2 (B ordinary) = 3 of 3.
        refused = self.rx.deliver("B", "b-long", longer, indices=[1], hold_kind="non-returnable")
        self.assertFalse(refused["admitted"])
        self.assertTrue(refused["refused"][0]["needs_returnable_hold"])
        # It is still admissible as a returnable hold.
        ok = self.rx.deliver("B", "b-long", longer, indices=[1], hold_kind="returnable")
        self.assertTrue(ok["admitted"][0]["accepted"])

    def test_reclaim_returnable_line_for_guaranteed_urgent(self):
        # B fills the whole 2-slot disk with returnable ordinary lines; then
        # A holds a 2-slot guarantee and sends urgent lines.  B's most recent
        # returnable line is reclaimed and B is told where to re-submit.
        rx = SharedReceiver(Path(self._td.name) / "reclaim", sealer=SEALER, clock=lambda: self.now)
        rx.configure(slots=2, hold_seconds=3600)
        a_urgent = make_artifact("B-A-R", "contacts", 4, A_URGENT_CONTACTS)
        b_ord = make_artifact("B-B-R", "contacts", 3, B_ORDINARY_CONTACTS)
        rx.room("B").seed_old([make_artifact("B-B-OLD-R", "contacts", 1, B_OLD_CONTACTS)])
        rx.deliver("B", "b-ordinary", b_ord, count=2, hold_kind="returnable")
        self.assertEqual(rx.occupancy()["used_slots"], 2)
        rx.guarantee("A", 2, work_order="a-urgent", artifact=a_urgent)
        out = rx.deliver("A", "a-urgent", a_urgent)
        self.assertTrue(out["admitted"], out)
        notes = rx.resubmit_notes(tenant="B", work_order="b-ordinary")
        self.assertTrue(notes)
        self.assertIn("resume_from_index", notes[-1])
        # The reclaimed B slot is gone, A's two lines are present.
        occ = rx.occupancy()
        self.assertEqual(occ["used_slots"], 2)
        self.assertEqual(rx.room("A").query.abbreviation("Zhou Ning")["abbreviation"], "ZN")


if __name__ == "__main__":
    unittest.main()
