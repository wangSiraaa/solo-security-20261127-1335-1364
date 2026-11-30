from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from collab_editor.capacity import (
    PROTECTED_PUBLIC_UNITS,
    PUBLIC_PEAK_UNITS,
    STEADY_PRIVATE_UNITS,
    TOTAL_UNITS,
    TRANSITION_UNITS,
    CapacityError,
    CapacityReceiver,
    PublicCapacityLedger,
    calculate_public_usage,
    issue_capacity_ticket,
    verify_capacity_ticket,
)
from collab_editor.privacy import scan_for_leaks

CANARY = "CAPACITY-PRIVATE-CANARY：馆内旁注不能进入容量票"


class CapacityModelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="capacity-test-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def packet(self, packet_id: str, *, private_marker: bool = False):
        change = {
            "id": "PUB-C-0001",
            "kind": "edit",
            "author": "coop",
            "anchor": "A2",
            "inserted": "静音之后",
            "removed": "静音",
        }
        if private_marker:
            change["note"] = CANARY
        return {
            "packet_id": packet_id,
            "anchors": [
                {"id": "A1", "text": "静音"},
                {"id": "A2", "text": "静音"},
            ],
            "changes": [change],
        }

    def test_ticket_uses_public_events_and_excludes_private_facts(self) -> None:
        events = [
            {"id": "H1", "type": "public_merge", "units": 1},
            {"id": "H2", "type": "retained_history", "units": 1},
            {"id": "F1", "type": "sent_unacked_public", "units": 1},
            {"id": "R1", "type": "validation_receipt", "units": 1},
        ]
        ticket = issue_capacity_ticket(request_id="REQ-1", units=2, public_events=events)
        verify_capacity_ticket(ticket)
        self.assertEqual(ticket["public_usage"]["peak_reservation"], 4)
        self.assertEqual(ticket["available_after"], 0)
        self.assertEqual(ticket["public_usage"]["in_flight_public"], 1)
        encoded = json.dumps(ticket, ensure_ascii=False)
        self.assertNotIn("private", encoded.lower())
        self.assertNotIn(CANARY, encoded)

    def test_distinct_anchors_disambiguate_identical_silent_words(self) -> None:
        receiver = CapacityReceiver(self.root / "silent", "fixed-protected")
        ticket = issue_capacity_ticket(request_id="REQ-SILENT", units=1, public_events=[])
        answer = receiver.receive_public_commit(
            self.packet("REQ-SILENT"), ticket
        )
        commit = json.loads(
            (receiver.public_dir / "REQ-SILENT.json").read_text(encoding="utf-8")
        )
        self.assertEqual(answer["status"], "committed")
        self.assertEqual(commit["changes"][0]["anchor"], "A2")
        self.assertNotIn("A1", json.dumps(commit["changes"], ensure_ascii=False))

    def test_sent_unacked_public_is_not_reclaimable_garbage(self) -> None:
        events = [
            {"id": "F1", "type": "sent_unacked_public", "units": 4},
            {"id": "H1", "type": "public_merge", "units": 3},
        ]
        with self.assertRaises(CapacityError) as ctx:
            issue_capacity_ticket(request_id="REQ-2", units=1, public_events=events)
        self.assertEqual(ctx.exception.status, "public-reservation-insufficient")
        self.assertEqual(ctx.exception.details["current_public_reservation"], 7)
        self.assertEqual(ctx.exception.details["projected_public_reservation"], 8)

    def test_late_ack_converts_inflight_to_receipt_without_hiding_it(self) -> None:
        ledger = PublicCapacityLedger(
            [
                {"id": "F1", "type": "sent_unacked_public", "units": 2},
                {"id": "M1", "type": "public_merge", "units": 1},
            ]
        )
        self.assertEqual(ledger.usage()["in_flight_public"], 2)
        ledger.acknowledge_sent("F1")
        usage = ledger.usage()
        self.assertEqual(usage["in_flight_public"], 0)
        self.assertEqual(usage["by_type"]["validation_receipt"], 2)
        self.assertEqual(usage["peak_reservation"], 3)

    def test_same_private_worlds_produce_same_public_answer(self) -> None:
        events = [
            {"id": "M1", "type": "public_merge", "units": 1},
            {"id": "H1", "type": "retained_history", "units": 1},
        ]
        packet = self.packet("REQ-SAME")
        answers = []
        for layout_mode in ("fixed-protected", "reclaimable"):
            for fill_private in (False, True):
                receiver = CapacityReceiver(
                    self.root / f"{layout_mode}-{fill_private}", layout_mode
                )
                if fill_private:
                    # Fill every private unit allowed by the physical layout.
                    # Reclaimable mode may use the two idle transition slots.
                    units = (
                        STEADY_PRIVATE_UNITS + TRANSITION_UNITS
                        if layout_mode == "reclaimable"
                        else STEADY_PRIVATE_UNITS
                    )
                    receiver.stage_private(
                        "PV-1", units, durable=False
                    )
                ticket = issue_capacity_ticket(
                    request_id="REQ-SAME", units=2, public_events=events
                )
                answer = receiver.receive_public_commit(packet, ticket)
                answers.append(
                    {key: answer[key] for key in ("status", "packet_id", "ticket_id", "units")}
                )
        self.assertEqual(len(answers), 4)
        self.assertTrue(all(answer == answers[0] for answer in answers))

    def test_fixed_and_reclaimable_have_same_public_limits_but_different_idle_slots(self) -> None:
        fixed = CapacityReceiver(self.root / "fixed", "fixed-protected")
        reclaimable = CapacityReceiver(self.root / "reclaim", "reclaimable")
        self.assertEqual(fixed.layout.idle_private_slots, STEADY_PRIVATE_UNITS)
        self.assertEqual(
            reclaimable.layout.idle_private_slots,
            STEADY_PRIVATE_UNITS + TRANSITION_UNITS,
        )
        self.assertEqual(
            TOTAL_UNITS,
            PROTECTED_PUBLIC_UNITS + STEADY_PRIVATE_UNITS + TRANSITION_UNITS,
        )
        self.assertEqual(PUBLIC_PEAK_UNITS, PROTECTED_PUBLIC_UNITS + TRANSITION_UNITS)

        # A one-unit temporary note can use an idle transition slot only when
        # reclamation is registered.
        fixed.stage_private("T1", STEADY_PRIVATE_UNITS, durable=False)
        with self.assertRaises(CapacityError):
            fixed.stage_private("T2", 1, durable=False)
        reclaimable.stage_private("T1", STEADY_PRIVATE_UNITS, durable=False)
        reclaimable.stage_private("T2", 1, durable=False)
        self.assertEqual(reclaimable.layout.borrowed_private_units, 1)

    def test_signed_public_promise_can_force_abandon_of_borrowed_private_note(self) -> None:
        receiver = CapacityReceiver(self.root / "evict", "reclaimable")
        receiver.stage_private("PV-1", STEADY_PRIVATE_UNITS + TRANSITION_UNITS, durable=False)
        ticket = issue_capacity_ticket(
            request_id="REQ-EVICT",
            units=PUBLIC_PEAK_UNITS,
            public_events=[],
        )
        answer = receiver.receive_public_commit(self.packet("REQ-EVICT"), ticket)
        self.assertEqual(answer["status"], "committed")
        self.assertEqual(receiver.layout.public_units, PUBLIC_PEAK_UNITS)
        self.assertEqual(receiver.layout.private_units, STEADY_PRIVATE_UNITS)
        self.assertEqual(receiver.layout.evicted[0]["units"], TRANSITION_UNITS)

    def test_must_abandon_when_no_reclaimable_borrow_exists(self) -> None:
        receiver = CapacityReceiver(self.root / "no-borrow", "reclaimable")
        # Four public units fill the protected area. A fifth public unit needs
        # transition space, but the transition slot is not currently borrowed.
        receiver.layout.public_units = PROTECTED_PUBLIC_UNITS
        with self.assertRaises(CapacityError) as ctx:
            receiver.layout.allocate_public(1, reason="REQ-NO-BORROW")
        self.assertEqual(ctx.exception.status, "must-abandon-uncommitted-private")

    def test_announced_fault_prevents_delivery_despite_valid_ticket(self) -> None:
        receiver = CapacityReceiver(self.root / "fault", "reclaimable")
        receiver.announce_fault("FAULT-1", "receiving area announced independently")
        ticket = issue_capacity_ticket(request_id="REQ-FAULT", units=1, public_events=[])
        answer = receiver.receive_public_commit(self.packet("REQ-FAULT"), ticket)
        self.assertEqual(answer["status"], "announced-receiver-fault")
        self.assertFalse(receiver.has_public_receipt("REQ-FAULT"))
        self.assertNotIn(ticket["ticket_id"], receiver.consumed)

    def test_power_loss_does_not_settle_private_or_public_bytes(self) -> None:
        receiver = CapacityReceiver(self.root / "power", "reclaimable")
        receiver.stage_private("PV-STAGE", 1, durable=False)
        packet = self.packet("REQ-POWER")
        ticket = issue_capacity_ticket(request_id="REQ-POWER", units=1, public_events=[])
        answer = receiver.simulate_power_loss_before_commit(packet, ticket)
        self.assertEqual(answer["status"], "lost-before-durable-commit")
        self.assertFalse(receiver.has_public_receipt("REQ-POWER"))
        self.assertNotIn(ticket["ticket_id"], receiver.consumed)
        # The ticket remains valid and the same public decision can be retried.
        retry = receiver.receive_public_commit(packet, ticket)
        self.assertEqual(retry["status"], "committed")
        self.assertTrue(receiver.has_public_receipt("REQ-POWER"))

    def test_receiver_rejects_ticket_when_physical_public_space_is_short(self) -> None:
        receiver = CapacityReceiver(self.root / "physical-short", "fixed-protected")
        ticket = issue_capacity_ticket(
            request_id="REQ-PHYSICAL",
            units=PUBLIC_PEAK_UNITS + 1,
            public_events=[],
            public_quota=PUBLIC_PEAK_UNITS + 1,
            protected_quota=PROTECTED_PUBLIC_UNITS,
            transition_quota=TRANSITION_UNITS + 1,
        )
        with self.assertRaises(CapacityError) as ctx:
            receiver.receive_public_commit(self.packet("REQ-PHYSICAL"), ticket)
        self.assertEqual(ctx.exception.status, "public-reservation-insufficient")
        self.assertFalse(receiver.has_public_receipt("REQ-PHYSICAL"))

    def test_journal_crash_reopens_without_ticket_consumption_or_receipt(self) -> None:
        root = self.root / "journal-crash"
        receiver = CapacityReceiver(root, "reclaimable")
        packet = self.packet("REQ-CRASH")
        ticket = issue_capacity_ticket(request_id="REQ-CRASH", units=1, public_events=[])
        answer = receiver.simulate_crash_after_journal(packet, ticket)
        self.assertEqual(answer["status"], "lost-before-durable-commit")
        self.assertFalse(receiver.has_public_receipt("REQ-CRASH"))

        reopened = CapacityReceiver.open(root, "reclaimable")
        self.assertEqual(reopened.layout.public_units, 0)
        self.assertNotIn(ticket["ticket_id"], reopened.consumed)
        retry = reopened.receive_public_commit(packet, ticket)
        self.assertEqual(retry["status"], "committed")
        self.assertTrue(reopened.has_public_receipt("REQ-CRASH"))

    def test_private_marker_is_not_exported_by_receiver(self) -> None:
        receiver = CapacityReceiver(self.root / "leak", "reclaimable")
        receiver.stage_private("PV-LEAK", 1, durable=False)
        ticket = issue_capacity_ticket(request_id="REQ-LEAK", units=1, public_events=[])
        packet = self.packet("REQ-LEAK", private_marker=True)
        answer = receiver.receive_public_commit(packet, ticket)
        self.assertEqual(answer["status"], "committed")
        findings = scan_for_leaks(
            [receiver.public_dir, receiver.receipt_dir],
            [CANARY],
        )
        self.assertEqual(findings, [])


if __name__ == "__main__":
    unittest.main()
