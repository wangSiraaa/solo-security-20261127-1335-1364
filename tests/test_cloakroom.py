from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from duty_tape.cloakroom import (
    ADDRESS_STABLE,
    DOOR_PINNED,
    ClaimEndpoint,
    Cloakroom,
    ContractError,
    DeliveryError,
    IntakeWindow,
    MovingDesk,
    RelabelDesk,
    RelabelError,
    TicketError,
)
from duty_tape.protocol import artifact_records, build_artifact, seal_artifact, write_tape
from duty_tape.query import QueryEndpoint
from duty_tape.receiver import RecoveryTerminal
from duty_tape.sealer import TestSealer

# Fixed physical door bodies (甲/乙/旁排); the public plate numbers swap on
# 甲/乙 between the old and new locker roll.
LOCKERS_OLD = """locker_id,locker_number
L1,01
L2,02
L3,03
"""

LOCKERS_NEW = """locker_id,locker_number
L1,02
L2,01
L3,03
"""

NOW = "2026-11-29T08:00:00+00:00"


def _locker_artifact(sealer: TestSealer, body: str, generation: int, batch: str):
    art = build_artifact(
        batch=batch,
        kind="lockers",
        generation=generation,
        body=body,
        issued_at=NOW,
    )
    seal_artifact(art, sealer)
    return art


class CloakroomTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tempdir.name) / "terminal"
        self.sealer = TestSealer()
        self.old_art = _locker_artifact(self.sealer, LOCKERS_OLD, 1, "B-OLD-PLATES")
        self.new_art = _locker_artifact(self.sealer, LOCKERS_NEW, 2, "B-NEW-PLATES")
        self.feed(self.old_art)

    def tearDown(self) -> None:
        self._tempdir.cleanup()

    def open_room(self) -> Cloakroom:
        # A fresh RecoveryTerminal/Cloakroom each time proves state is on disk.
        terminal = RecoveryTerminal(self.root, sealer=self.sealer, clock=lambda: NOW)
        endpoint = QueryEndpoint(self.root, terminal=terminal)
        return Cloakroom(self.root, terminal=terminal, endpoint=endpoint, clock=lambda: NOW)

    def feed(self, artifact) -> None:
        terminal = RecoveryTerminal(self.root, sealer=self.sealer, clock=lambda: NOW)
        blob = "".join(
            json.dumps(record, sort_keys=True) + "\n" for record in artifact_records(artifact)
        ).encode("utf-8")
        result = terminal.feed_bytes(blob)
        self.assertFalse(result["rejected"], result["rejected"])

    def mount_new_roll(self) -> None:
        self.feed(self.new_art)

    def deposit_s(self, contract: str, *, door: str = "L1", seal: str = "SEAL-S"):
        return self.open_room().deposit(
            seal_id=seal,
            owner="Lin Zhao",
            description="paper envelope",
            content="certificate-S",
            door_id=door,
            contract=contract,
        )

    def relabel_door(self, door: str):
        room = self.open_room()
        plan = room.prepare_relabel(door, candidate_digest=self.new_art["digest"])
        return room.accept_relabel(plan["plan_id"])

    def do_full_swap(self):
        """Mount the new roll and accept both on-site stickers (L1 then L2)."""
        self.mount_new_roll()
        self.relabel_door("L1")
        self.relabel_door("L2")

    def move_stable_bag(self, order_id: str):
        """Entrust at L1, carry to the door now bearing the old plate, receive."""
        custody = MovingDesk(self.open_room()).entrust(order_id)
        return MovingDesk(self.open_room()).deliver_to_destination(custody["custody_id"])


class DoorPinnedContractTests(CloakroomTestCase):
    def test_old_ticket_follows_same_physical_door_even_though_plate_changed(self):
        receipt = self.deposit_s(DOOR_PINNED)
        paper = receipt["paper_serial"]

        self.do_full_swap()

        room = self.open_room()
        # The fixed door L1 (甲) now physically displays 02.
        self.assertEqual(room.physical_plate("L1"), "02")
        self.assertEqual(room.mounted_plate("L1"), "02")

        located = ClaimEndpoint(self.root).where_is(paper)
        self.assertEqual(located["resolution"], "fixed_door")
        self.assertEqual(located["door_id"], "L1")
        self.assertEqual(located["plate_number"], "02")
        self.assertEqual(located["seal_id_promised"], "SEAL-S")

        record = ClaimEndpoint(self.root).handover(paper)
        self.assertEqual(record["seal_id"], "SEAL-S")
        self.assertEqual(record["door_id"], "L1")
        self.assertEqual(record["plate_number"], "02")
        self.assertEqual(record["contract"], DOOR_PINNED)

        # One-time: the consumed paper cannot pay a second time.
        with self.assertRaises(DeliveryError):
            ClaimEndpoint(self.root).handover(paper)

    def test_pinned_bag_cannot_leave_its_door_without_owner_consent(self):
        receipt = self.deposit_s(DOOR_PINNED)
        room = self.open_room()
        with self.assertRaises(ContractError):
            room.entrust_to_mover(receipt["order_id"])
        refused = room.history({"move_refused_contract"})
        self.assertEqual(len(refused), 1)
        # The bag is still physically at L1.
        self.assertEqual(room.get_bag("SEAL-S").door_id, "L1")

    def test_reset_old_generation_pin_blocks_sticker_acceptance(self):
        # 复位一：恢复台仍锁旧柜号代。新卷可验证但绝不能自称完成换签。
        receipt = self.deposit_s(DOOR_PINNED)
        terminal = RecoveryTerminal(self.root, sealer=self.sealer, clock=lambda: NOW)
        terminal.pin_kind("lockers", self.old_art["digest"])

        self.feed(self.new_art)
        room = self.open_room()
        plan = room.prepare_relabel("L1", candidate_digest=self.new_art["digest"])
        with self.assertRaises(RelabelError):
            room.accept_relabel(plan["plan_id"])

        # Blocked acceptance is audited; the physical sticker stays on 01 and
        # the old ticket continues to pay from door L1 under the old plate.
        blocked = room.history({"relabel_acceptance_blocked"})
        self.assertEqual(len(blocked), 1)
        self.assertEqual(self.open_room().physical_plate("L1"), "01")
        record = ClaimEndpoint(self.root).handover(receipt["paper_serial"])
        self.assertEqual(record["door_id"], "L1")
        self.assertEqual(record["plate_number"], "01")
        self.assertEqual(record["seal_id"], "SEAL-S")


class AddressStableContractTests(CloakroomTestCase):
    def test_old_plate_forever_yields_original_bag_with_custody_evidence(self):
        receipt = self.deposit_s(ADDRESS_STABLE)
        paper = receipt["paper_serial"]
        self.mount_new_roll()

        # Half-done swap: L1 already wears 02 while L2 still shows 02, so plate
        # 02 is physically duplicated and no order on that ambiguous address can pay.
        self.relabel_door("L1")
        room = self.open_room()
        self.assertEqual(
            room.duplicate_plates(),
            [{"plate_number": "02", "doors": ["L1", "L2"]}],
        )
        with self.assertRaises(DeliveryError):
            ClaimEndpoint(self.root).handover(paper)

        # The moving desk takes the same sealed bag into transit custody.
        custody = MovingDesk(self.open_room()).entrust(receipt["order_id"])
        # In transit the claim endpoint refuses payment and points at custody.
        with self.assertRaises(DeliveryError):
            ClaimEndpoint(self.root).handover(paper)
        # Destination acceptance re-reads the seal/content evidence at L2.
        received = MovingDesk(self.open_room()).deliver_to_destination(custody["custody_id"])
        self.assertEqual(received["to_door_id"], "L2")
        self.assertTrue(received["closed"])

        # Finishing L2's sticker resolves the duplicate-number window.
        self.relabel_door("L2")
        self.assertEqual(self.open_room().duplicate_plates(), [])
        located = ClaimEndpoint(self.root).where_is(paper)
        self.assertEqual(located["resolution"], "stable_plate")
        self.assertEqual(located["plate_number"], "01")
        self.assertEqual(located["door_id"], "L2")
        self.assertEqual(located["seal_id_promised"], "SEAL-S")

        record = ClaimEndpoint(self.root).handover(paper)
        self.assertEqual(record["seal_id"], "SEAL-S")
        self.assertEqual(record["door_id"], "L2")
        self.assertEqual(record["plate_number"], "01")
        self.assertEqual(record["contract"], ADDRESS_STABLE)

        # Entrust + arrival evidence both name the same seal and content digest.
        self.assertTrue(custody["entrust_digest"])
        events = self.open_room().history(
            {"bag_entrusted_to_mover", "bag_received_at_destination"}
        )
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["seal_id"], "SEAL-S")
        self.assertEqual(events[1]["seal_id"], "SEAL-S")
        self.assertEqual(events[0]["content_digest"], events[1]["content_digest"])

    def test_decoy_bag_with_same_wrapping_is_refused(self):
        # 复位二：新代已恢复，目的门里的 S 被换成外观一样的 T，不能交 T。
        receipt = self.deposit_s(ADDRESS_STABLE)
        paper = receipt["paper_serial"]
        self.do_full_swap()
        self.move_stable_bag(receipt["order_id"])
        self.assertEqual(self.open_room().duplicate_plates(), [])

        room = self.open_room()
        RelabelDesk(room).swap_substitution(
            "L2",
            decoy_seal_id="SEAL-T",
            content="certificate-T",
            owner="Lin Zhao",
            description="paper envelope",
        )
        with self.assertRaises(DeliveryError):
            ClaimEndpoint(self.root).handover(paper)
        mismatch = self.open_room().history({"claim_refused_seal_mismatch"})
        self.assertEqual(len(mismatch), 1)
        self.assertEqual(mismatch[0]["expected_seal"], "SEAL-S")
        self.assertEqual(mismatch[0]["observed_seal"], "SEAL-T")

        # Restoring the original sealed bag makes the old ticket payable again.
        RelabelDesk(self.open_room()).restore_original("L2")
        record = ClaimEndpoint(self.root).handover(paper)
        self.assertEqual(record["seal_id"], "SEAL-S")
        self.assertEqual(record["door_id"], "L2")

    def test_side_row_order_unaffected_by_the_swap(self):
        # 旁排 03 可以照办。
        receipt = IntakeWindow(self.root).accept_storage(
            seal_id="SEAL-U",
            owner="Wang Yi",
            description="small box",
            content="personal-items-U",
            door_id="L3",
            contract=DOOR_PINNED,
        )
        self.do_full_swap()
        self.assertEqual(self.open_room().physical_plate("L3"), "03")
        record = ClaimEndpoint(self.root).handover(receipt["paper_serial"])
        self.assertEqual(record["seal_id"], "SEAL-U")
        self.assertEqual(record["door_id"], "L3")
        self.assertEqual(record["plate_number"], "03")


class ContractAndTicketRulesTests(CloakroomTestCase):
    def test_same_swap_pays_different_doors_per_selected_contract(self):
        # Two independent resets of the same physical swap: each order honors
        # only the single contract printed on its own paper.
        pinned = self.deposit_s(DOOR_PINNED, seal="SEAL-S1")
        self.do_full_swap()
        pinned_record = ClaimEndpoint(self.root).handover(pinned["paper_serial"])
        self.assertEqual(pinned_record["door_id"], "L1")  # 原门不动, now showing 02
        self.assertEqual(pinned_record["plate_number"], "02")

        with tempfile.TemporaryDirectory() as td:
            other = Path(td) / "terminal"
            sealer = TestSealer()
            old_art = _locker_artifact(sealer, LOCKERS_OLD, 1, "B-OLD-PLATES")
            new_art = _locker_artifact(sealer, LOCKERS_NEW, 2, "B-NEW-PLATES")

            def feed(art):
                RecoveryTerminal(other, sealer=sealer, clock=lambda: NOW).feed_bytes(
                    "".join(
                        json.dumps(r, sort_keys=True) + "\n"
                        for r in artifact_records(art)
                    ).encode()
                )

            feed(old_art)
            term = RecoveryTerminal(other, sealer=sealer, clock=lambda: NOW)
            room = Cloakroom(
                other, terminal=term, endpoint=QueryEndpoint(other, terminal=term), clock=lambda: NOW
            )
            stable = room.deposit(
                seal_id="SEAL-S2",
                owner="Lin Zhao",
                description="paper envelope",
                content="certificate-S2",
                door_id="L1",
                contract=ADDRESS_STABLE,
            )
            feed(new_art)
            room2 = Cloakroom(
                other,
                terminal=RecoveryTerminal(other, sealer=sealer, clock=lambda: NOW),
                clock=lambda: NOW,
            )
            for door in ("L1", "L2"):
                plan = room2.prepare_relabel(door, candidate_digest=new_art["digest"])
                room2.accept_relabel(plan["plan_id"])
            custody = MovingDesk(room2).entrust(stable["order_id"])
            MovingDesk(room2).deliver_to_destination(custody["custody_id"])
            record = ClaimEndpoint(other).handover(stable["paper_serial"])
            self.assertEqual(record["door_id"], "L2")  # 旧号 01 now on 乙
            self.assertEqual(record["plate_number"], "01")

    def test_reprint_voids_old_paper_against_same_seal(self):
        receipt = self.deposit_s(DOOR_PINNED)
        room = self.open_room()
        reprinted = room.reprint_ticket(receipt["order_id"], reason="paper soaked")
        self.assertEqual(reprinted["voided_serials"], [receipt["paper_serial"]])

        # The old paper is dead; the new paper still names the same physical bag.
        with self.assertRaises(TicketError):
            ClaimEndpoint(self.root).handover(receipt["paper_serial"])
        self.assertEqual(self.open_room().get_order(receipt["order_id"]).seal_id, "SEAL-S")
        record = ClaimEndpoint(self.root).handover(reprinted["paper_serial"])
        self.assertEqual(record["seal_id"], "SEAL-S")

    def test_two_identical_packages_distinguished_by_seal_number(self):
        intake = IntakeWindow(self.root)
        # Same owner, same wrapping description; different seals and doors.
        intake.accept_storage(
            seal_id="SEAL-S",
            owner="Lin Zhao",
            description="paper envelope",
            content="certificate-S",
            door_id="L1",
            contract=DOOR_PINNED,
        )
        second = intake.accept_storage(
            seal_id="SEAL-S2",
            owner="Lin Zhao",
            description="paper envelope",
            content="certificate-S2",
            door_id="L2",
            contract=DOOR_PINNED,
        )
        record = ClaimEndpoint(self.root).handover(second["paper_serial"])
        self.assertEqual(record["seal_id"], "SEAL-S2")
        self.assertEqual(record["door_id"], "L2")

    def test_normal_order_without_any_renumber_still_pays(self):
        receipt = self.deposit_s(DOOR_PINNED)
        # No new roll, no relabel at all: ordinary ticket pays normally.
        record = ClaimEndpoint(self.root).handover(receipt["paper_serial"])
        self.assertEqual(record["seal_id"], "SEAL-S")
        self.assertEqual(record["door_id"], "L1")
        self.assertEqual(record["plate_number"], "01")

    def test_ledger_hash_chain_verifies(self):
        self.deposit_s(DOOR_PINNED)
        self.do_full_swap()
        chain = self.open_room().verify_history()
        self.assertTrue(chain["valid"])
        self.assertGreaterEqual(chain["events"], 3)


class CloakroomCliProcessTest(unittest.TestCase):
    """The recipient works from another process using only the paper serial."""

    def test_claim_from_separate_process_finds_door_seal_and_handover(self):
        workspace = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "state"
            tape = Path(td) / "lockers.jsonl"
            base = [sys.executable, "-m", "duty_tape", "--root", str(root)]

            def run(*args, expect: int = 0):
                proc = subprocess.run(
                    base + list(args),
                    cwd=workspace,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, expect, proc.stderr + proc.stdout)
                return json.loads(proc.stdout) if proc.stdout.strip() else {}

            sealer = TestSealer()
            old_art = _locker_artifact(sealer, LOCKERS_OLD, 1, "B-CLI-OLD")
            new_art = _locker_artifact(sealer, LOCKERS_NEW, 2, "B-CLI-NEW")
            write_tape(tape, [old_art])
            run("feed", "--tape", str(tape))

            deposited = run(
                "room",
                "deposit",
                "--seal",
                "SEAL-S",
                "--owner",
                "Lin Zhao",
                "--description",
                "paper envelope",
                "--content",
                "certificate-S",
                "--door",
                "L1",
                "--contract",
                ADDRESS_STABLE,
            )
            paper = deposited["paper_serial"]
            order_id = deposited["order_id"]

            new_tape = Path(td) / "lockers-new.jsonl"
            write_tape(new_tape, [new_art])
            run("feed", "--tape", str(new_tape))
            for door in ("L1", "L2"):
                plan = run("room", "prepare", "--door", door, "--candidate-digest", new_art["digest"])
                run("room", "accept", plan["plan_id"])

            custody = run("room", "entrust", order_id)
            run("room", "receive", custody["custody_id"])

            # A brand-new process: resolve by the original paper, read the real
            # door/plate/seal, then take physical delivery exactly once.
            located = run("room", "locate", paper)
            self.assertEqual(located["door_id"], "L2")
            self.assertEqual(located["plate_number"], "01")
            self.assertEqual(located["seal_id_promised"], "SEAL-S")

            handover = run("room", "claim", paper)
            self.assertEqual(handover["seal_id"], "SEAL-S")
            self.assertEqual(handover["door_id"], "L2")
            records = run("room", "handovers")
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["handover_id"], handover["handover_id"])
            chain = run("room", "history", "--verify")
            self.assertTrue(chain["valid"])

            # Second presentation of the same paper fails in the other process.
            run("room", "claim", paper, expect=1)


if __name__ == "__main__":
    unittest.main()
