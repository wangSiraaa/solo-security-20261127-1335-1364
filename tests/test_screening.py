from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from subtitle_studio import (  # noqa: E402
    OFFLINE_HANDOFF,
    ONLINE_RESERVE,
    FontStudio,
    ScreeningDesk,
)
from subtitle_studio.errors import (  # noqa: E402
    EntitlementConflict,
    ProgramNotPlayable,
    SlotUnavailable,
    TicketStateError,
    VenueOffline,
)

PACKAGES = ROOT / "packages"


class ScreeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.studio = FontStudio(store_dir=base / "studio")
        self.studio.import_path(PACKAGES / "fangyuan.json")
        self.desk = ScreeningDesk(store_dir=base / "desk")
        self.desk.register_venue("A", slots=["s1", "s2"])
        self.desk.register_venue("B", slots=["s1", "s2"])

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _program(self, text: str, *whole: str, **kwargs) -> dict:
        lock = self.studio.lock_layout(text, package_id="fangyuan", **kwargs)
        return self.studio.certify_program(
            lock["lock_id"], must_be_whole_chars=list(whole) or list(text)
        )

    # ---------- issuing desk: proof of real program ----------

    def test_readback_page_is_the_proof_and_forced_substitution_is_illegal(self) -> None:
        narrow = self.studio.lock_layout("永", package_id="fangyuan", line_width=15)
        self.assertEqual(narrow["glyph_results"][0]["outcome"], "substituted")
        proof = self.studio.certify_program(narrow["lock_id"], must_be_whole_chars=["永"])
        self.assertFalse(proof["playable"])
        self.assertEqual(proof["violations"][0]["reason"], "required_whole_substituted")

        with self.assertRaises(ProgramNotPlayable):
            self.desk.register_program(proof)
            self.desk.issue_online_reserve(proof["program_id"], "A", "s1")

    def test_permitted_substitution_is_playable(self) -> None:
        narrow = self.studio.lock_layout("永", package_id="fangyuan", line_width=15)
        proof = self.studio.certify_program(
            narrow["lock_id"], allowed_substitution_chars=["永"]
        )
        self.assertTrue(proof["playable"])

    # ---------- offline handoff ----------

    def test_offline_handoff_self_starts_and_is_idempotent_across_restart(self) -> None:
        proof = self._program("启明学校", "启", "明", "学", "校")
        self.desk.register_program(proof)
        ticket = self.desk.issue_offline_handoff(proof["program_id"], "A")
        self.assertEqual(ticket["contract"], OFFLINE_HANDOFF)
        self.assertEqual(ticket["artifact"]["lock_id"], proof["lock_id"])

        # A is offline; the delivered artifact still self-starts.
        self.desk.set_venue_online("A", False)
        start = self.desk.start_ticket(ticket["ticket_id"], self_start=True)
        self.assertEqual(start["venue_id"], "A")

        # A brand-new process rooted at the same store must not mint a second start.
        reopened = ScreeningDesk(store_dir=Path(self.tmp.name) / "desk")
        again = reopened.start_ticket(ticket["ticket_id"], self_start=True)
        self.assertEqual(again["start_id"], start["start_id"])
        self.assertEqual(len(reopened.list_starts()), 1)

    def test_offline_entitlement_cannot_be_reoffered_to_neighbour_until_refunded(self) -> None:
        proof = self._program("启明学校")
        self.desk.register_program(proof)
        ticket = self.desk.issue_offline_handoff(proof["program_id"], "A")
        with self.assertRaises(EntitlementConflict):
            self.desk.issue_offline_handoff(proof["program_id"], "B")

        # A held ticket cannot be recalled, only refunded off the desk.
        with self.assertRaises(TicketStateError):
            self.desk.reassign_online_ticket(ticket["ticket_id"], "B", "s1")

        self.desk.refund_offline_ticket(ticket["ticket_id"])
        moved = self.desk.issue_offline_handoff(proof["program_id"], "B")
        self.assertEqual(moved["venue_id"], "B")
        self.assertEqual(moved["state"], "handed_off")

    # ---------- online reserve ----------

    def test_online_reserve_swaps_venue_before_start_but_waits_offline(self) -> None:
        proof = self._program("王", "王")
        self.desk.register_program(proof)
        ticket = self.desk.issue_online_reserve(proof["program_id"], "A", "s1")

        # A's slot is cancelled and A is disconnected; B is online with room.
        self.desk.cancel_slot("A", "s1")
        self.desk.set_venue_online("A", False)
        moved = self.desk.change_venue(ticket["ticket_id"], "B", "s1")
        self.assertEqual((moved["venue_id"], moved["slot_id"]), ("B", "s1"))

        # B goes offline at showtime: the show must wait, no self-start.
        self.desk.set_venue_online("B", False)
        with self.assertRaises(VenueOffline):
            self.desk.start_ticket(ticket["ticket_id"])
        with self.assertRaises(TicketStateError):
            self.desk.start_ticket(ticket["ticket_id"], self_start=True)

        self.desk.set_venue_online("B", True)
        start = self.desk.start_ticket(ticket["ticket_id"])
        self.assertEqual(start["venue_id"], "B")
        self.assertEqual(self.desk.entitlement_status(ticket["ticket_id"])["occupant_venue_id"], "B")

        # Reported truthfully to both venues.
        self.assertEqual(self.desk.venue_report("B")["starts"][0]["start_id"], start["start_id"])
        self.assertEqual(self.desk.venue_report("A")["starts"], [])

    def test_online_start_is_at_most_once(self) -> None:
        proof = self._program("王")
        self.desk.register_program(proof)
        ticket = self.desk.issue_online_reserve(proof["program_id"], "A", "s1")
        first = self.desk.start_ticket(ticket["ticket_id"])
        second = self.desk.start_ticket(ticket["ticket_id"])
        self.assertEqual(first["start_id"], second["start_id"])
        self.assertEqual(len(self.desk.list_starts()), 1)

    def test_cancelled_slot_cannot_start_even_if_ticket_survives(self) -> None:
        proof = self._program("王")
        self.desk.register_program(proof)
        ticket = self.desk.issue_online_reserve(proof["program_id"], "A", "s1")
        self.desk.cancel_slot("A", "s1")
        with self.assertRaises(SlotUnavailable):
            self.desk.start_ticket(ticket["ticket_id"])

    # ---------- slot occupancy is not entitlement ----------

    def test_venue_squatting_a_slot_cannot_start_without_ticket(self) -> None:
        self.desk.venue_occupy_slot("A", "s1")
        # The squatted slot cannot be sold to a ticket.
        proof = self._program("王")
        self.desk.register_program(proof)
        with self.assertRaises(SlotUnavailable):
            self.desk.issue_online_reserve(proof["program_id"], "A", "s1")

        # Restore the original sealed page and let the venue own the slot:
        # there is still no ticket and therefore no start credential.
        self.assertEqual(self.desk.list_starts(), [])
        report = self.desk.venue_report("A")
        self.assertEqual(report["starts"], [])
        self.assertEqual(report["venue"]["slots"]["s1"]["state"], "squatted")

    # ---------- intake / stranger program ----------

    def test_intake_recomputes_playability_of_a_foreign_proof(self) -> None:
        proof = self._program("王", "王")
        # A stranger hands us JSON that *claims* to be playable while omitting
        # the whole-glyph requirement it actually violated.
        narrow = self.studio.lock_layout("永", package_id="fangyuan", line_width=15)
        forged = self.studio.certify_program(narrow["lock_id"], must_be_whole_chars=["永"])
        forged["playable"] = True  # lie
        forged["violations"] = []
        accepted = self.desk.accept_intake(forged)
        self.assertFalse(accepted["playable"])
        with self.assertRaises(ProgramNotPlayable):
            self.desk.issue_offline_handoff(accepted["program_id"], "A")

        # A genuinely whole program is accepted and issuable.
        ok = self.desk.accept_intake(proof)
        self.assertTrue(ok["playable"])

    def test_start_credential_lookup_by_ticket(self) -> None:
        proof = self._program("王")
        self.desk.register_program(proof)
        ticket = self.desk.issue_offline_handoff(proof["program_id"], "A")
        self.assertIsNone(self.desk.start_credential(ticket["ticket_id"]))
        start = self.desk.start_ticket(ticket["ticket_id"], self_start=True)
        self.assertEqual(self.desk.start_credential(ticket["ticket_id"])["start_id"], start["start_id"])


if __name__ == "__main__":
    unittest.main()
