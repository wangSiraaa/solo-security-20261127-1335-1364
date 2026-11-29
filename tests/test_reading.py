from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from museum_update import controller, reading
from museum_update.errors import StateError
from museum_update.store import Store, add_event

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "packages" / "gen6"

STD = "standard"
CUSTOM = "custom_special"


class ReadingServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "state"
        self.store = Store(self.state_dir)
        self.state = controller.initialize_state(self.store, force=True, package_dir=PACKAGE)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def reload(self):
        self.state = self.store.load()
        return self.state

    def card(self, machine="M1", holder="读者甲", duty="值守-林", scope=None):
        return reading.issue_card(
            self.store,
            self.state,
            machine_id=machine,
            holder=holder,
            purpose="无障碍借阅",
            duty_officer=duty,
            scope=scope,
        )

    # ------------------------------------------------------------------ #
    # Capability proof is independent of boot success
    # ------------------------------------------------------------------ #
    def test_proof_is_independent_and_names_both_lexicons(self):
        proof = reading.prove_capability(self.store, self.state, "M1")
        self.assertEqual(proof["slot"], "b")
        self.assertTrue(proof["independent_of_boot_receipt"])
        self.assertTrue(proof["lexicons"][STD]["complete"])
        self.assertFalse(proof["lexicons"]["custom"]["complete"])
        self.assertIn("SEG-PLACE-OLD", proof["lexicons"]["custom"]["segments"])
        # The proof records the actual approved lexicon digests.
        recorded = reading.lexicon_digests(self.state, "M1", "b")
        self.assertEqual(proof["lexicons"][STD]["digest"], recorded["standard"])
        self.assertEqual(proof["lexicons"]["custom"]["digest"], recorded["custom"])

    def test_boot_success_does_not_prove_a_gen5_slot_without_lexicons(self):
        # M2 is gen5: it boots fine but has no approved lexicon bytes.
        controller.boot_machine(self.store, self.state, "M2", "pass")
        with self.assertRaises(StateError):
            reading.prove_capability(self.store, self.state, "M2")
        self.assertIsNone(reading.current_proof(self.state, "M2"))

    # ------------------------------------------------------------------ #
    # One live read-check per shift, shared by both stations
    # ------------------------------------------------------------------ #
    def test_one_live_check_per_shift_is_shared(self):
        card = self.card()
        reading.live_recheck_segment(
            self.store, self.state, card["card_id"], f"{CUSTOM}:SEG-PLACE-OLD",
            witness="评校-周",
        )
        self.assertEqual(reading.checks_remaining(self.state), 0)
        # A second borrow anywhere in the same shift must fail.
        with self.assertRaises(StateError):
            reading.live_recheck_segment(
                self.store, self.state, card["card_id"], f"{STD}:SEG-WELCOME",
                witness="评校-周",
            )
        # Advancing a shift makes one new check available.
        controller.advance_shift(self.store, self.state, 1)
        self.assertEqual(reading.checks_remaining(self.state), 1)

    def test_live_check_rejects_wrong_heard_text(self):
        card = self.card()
        with self.assertRaises(StateError):
            reading.live_recheck_segment(
                self.store, self.state, card["card_id"], f"{CUSTOM}:SEG-PLACE-OLD",
                witness="评校-周", heard_text="完全不同的内容",
            )
        # No quota consumed by the failed check.
        self.assertEqual(reading.checks_remaining(self.state), 1)

    # ------------------------------------------------------------------ #
    # Acceptance case A: special place name, correct live but incomplete deps
    # ------------------------------------------------------------------ #
    def test_special_place_name_live_correct_but_pending_without_deps(self):
        card = self.card()
        # Before any check the special segment is pending, naming the gap.
        outcome = reading.deliver_segment(
            self.store, self.state, card["card_id"], f"{CUSTOM}:SEG-PLACE-OLD", actor="desk"
        )
        self.assertEqual(outcome["status"], "pending")
        self.assertTrue(any("依赖" in m or "复核" in m for m in outcome["missing"]))

        # A live check lets it be delivered *for this segment only*.
        reading.live_recheck_segment(
            self.store, self.state, card["card_id"], f"{CUSTOM}:SEG-PLACE-OLD",
            witness="评校-周",
        )
        decisions = reading.card_decisions(self.state, card["card_id"])
        self.assertEqual(decisions[f"{CUSTOM}:SEG-PLACE-OLD"]["state"], "delivered")
        # The other special segment is not attested and so never enters the
        # default card, and the standard segments are still undelivered:
        # no blanket guarantee from one segment's proof.
        self.assertNotIn(f"{CUSTOM}:SEG-PLACE-ALT", decisions)
        self.assertNotEqual(decisions[f"{STD}:SEG-ARCHIVE"]["state"], "delivered")

    # ------------------------------------------------------------------ #
    # Acceptance case B: standard word list proven, but quota already spent
    # ------------------------------------------------------------------ #
    def test_standard_delivered_by_compatibility_when_quota_spent(self):
        card = self.card()
        # Spend the shift's single check on the special segment (case A).
        reading.live_recheck_segment(
            self.store, self.state, card["card_id"], f"{CUSTOM}:SEG-PLACE-OLD",
            witness="评校-周",
        )
        self.assertEqual(reading.checks_remaining(self.state), 0)
        # Standard segment still deliverable via compatibility proof (no quota).
        outcome = reading.deliver_segment(
            self.store, self.state, card["card_id"], f"{STD}:SEG-ARCHIVE", actor="desk"
        )
        self.assertEqual(outcome["status"], "delivered")
        self.assertEqual(outcome["via"], "compatibility_proof")

    # ------------------------------------------------------------------ #
    # Output component swap: old standard proof must NOT be reused
    # ------------------------------------------------------------------ #
    def test_output_swap_invalidates_standard_and_blocks_quota_reuse(self):
        card = self.card()
        # Spend this shift's single live check on the special segment.
        reading.live_recheck_segment(
            self.store, self.state, card["card_id"], f"{CUSTOM}:SEG-PLACE-OLD",
            witness="评校-周",
        )
        # Delivery under the original output device is fine via compatibility.
        first = reading.deliver_segment(
            self.store, self.state, card["card_id"], f"{STD}:SEG-ARCHIVE", actor="desk"
        )
        self.assertEqual(first["status"], "delivered")
        # Replace the output component: same standard word list, same text, but
        # now misread at this station.
        reading.set_output_digest(self.store, self.state, "M1", "sha256:swapped-output")
        again = reading.deliver_segment(
            self.store, self.state, card["card_id"], f"{STD}:SEG-ARCHIVE", actor="desk"
        )
        self.assertEqual(again["status"], "pending")
        self.assertTrue(any("输出" in m for m in again["missing"]))

        # The already-used quota cannot be borrowed again this shift.
        with self.assertRaises(StateError):
            reading.live_recheck_segment(
                self.store, self.state, card["card_id"], f"{STD}:SEG-ARCHIVE",
                witness="评校-周",
            )

    # ------------------------------------------------------------------ #
    # Slot replacement: same-named old card does not silently cover new slot
    # ------------------------------------------------------------------ #
    def test_old_card_does_not_cover_replaced_slot(self):
        card = self.card()
        reading.deliver_segment(
            self.store, self.state, card["card_id"], f"{STD}:SEG-ARCHIVE", actor="desk"
        )
        # Switch M1's active slot to a (gen5, no lexicons).
        controller.boot_machine(self.store, self.state, "M1", "pass", slot="a")
        self.assertIsNone(reading.current_proof(self.state, "M1", self.store))
        with self.assertRaises(StateError):
            reading.deliver_segment(
                self.store, self.state, card["card_id"], f"{STD}:SEG-CLOSING", actor="desk"
            )
        # The old card itself is still bound to b, not rewritten to a.
        self.assertEqual(self.state["reading"]["cards"][card["card_id"]]["slot"], "b")

    def test_old_card_with_stale_set_digest_is_refused(self):
        card = self.card()
        # Simulate an old card bound to a previous approved set on the same
        # slot (e.g. the slot was re-flashed with a new approved set).
        self.state["reading"]["cards"][card["card_id"]]["slot_set_digest"] = "sha256:stale-set"
        with self.assertRaises(StateError):
            reading.deliver_segment(
                self.store, self.state, card["card_id"], f"{STD}:SEG-ARCHIVE", actor="desk"
            )

    def test_reissue_creates_new_card_and_old_stays_bound(self):
        card = self.card()
        # Move to b (already b) but simulate a new set by re-proving: instead
        # exercise reissue on the same slot; the old card must not be overwritten.
        new = reading.reissue_card(
            self.store, self.state, card["card_id"], duty_officer="值守-陈",
            reason="旧卡待核实",
        )
        self.assertNotEqual(new["card_id"], card["card_id"])
        self.assertEqual(new["reissued_from"], card["card_id"])
        self.assertEqual(self.state["reading"]["cards"][card["card_id"]]["superseded_by"], new["card_id"])
        # New card segments start pending (reissued), not silently delivered.
        decisions = reading.card_decisions(self.state, new["card_id"])
        for info in decisions.values():
            self.assertEqual(info["state"], "reissued_pending")

    # ------------------------------------------------------------------ #
    # Restart verification ties a delivery to a real word list
    # ------------------------------------------------------------------ #
    def test_restart_verify_identifies_real_word_list(self):
        card = self.card()
        reading.deliver_segment(
            self.store, self.state, card["card_id"], f"{STD}:SEG-ARCHIVE", actor="desk"
        )
        # Simulate restart: reload from disk only.
        fresh = Store(self.state_dir).load()
        result = reading.verify_receipts(fresh, card_id=card["card_id"])
        self.assertTrue(result["all_verified"])
        receipt = result["receipts"][0]
        self.assertEqual(
            receipt["lexicon_standard_digest"],
            reading.lexicon_digests(fresh, "M1", "b")["standard"],
        )

    def test_restart_verify_fails_after_slot_set_replaced(self):
        card = self.card()
        reading.deliver_segment(
            self.store, self.state, card["card_id"], f"{STD}:SEG-ARCHIVE", actor="desk"
        )
        # Re-flash the slot with a different approved set digest (new install),
        # keeping the same lexicon bytes: the old receipt must not validate
        # against the new slot identity.
        self.state["machines"]["M1"]["slots"]["b"]["set_digest"] = "sha256:new-approved-set"
        result = reading.verify_receipts(self.state, card_id=card["card_id"])
        self.assertFalse(result["all_verified"])
        self.assertTrue(
            any(c["name"] == "slot-set-digest" and not c["ok"] for c in result["receipts"][0]["checks"])
        )

    def test_restart_verify_fails_after_tampered_lexicon_bytes(self):
        card = self.card()
        reading.deliver_segment(
            self.store, self.state, card["card_id"], f"{STD}:SEG-ARCHIVE", actor="desk"
        )
        # Tamper the on-disk lexicon in the slot.
        lex = self.store.slot_dir("M1", "b") / reading.LEXICON_STANDARD_PATH
        lex.write_bytes(lex.read_bytes() + b" ")
        fresh = Store(self.state_dir).load()
        result = reading.verify_receipts(fresh, card_id=card["card_id"], store=Store(self.state_dir))
        self.assertFalse(result["all_verified"])

    # ------------------------------------------------------------------ #
    # Read-slip scope redaction
    # ------------------------------------------------------------------ #
    def test_narrowing_reader_scope_redacts_audio(self):
        card = self.card()
        for seg in (f"{STD}:SEG-ARCHIVE", f"{STD}:SEG-WELCOME"):
            reading.deliver_segment(self.store, self.state, card["card_id"], seg, actor="desk")
        full = reading.issue_read_slip(self.state, card["card_id"], reader_scope=["all"])
        self.assertIsNotNone(full["segments"][f"{STD}:SEG-ARCHIVE"]["audio"])
        self.assertIsNotNone(full["segments"][f"{STD}:SEG-WELCOME"]["audio"])
        narrow = reading.issue_read_slip(
            self.state, card["card_id"], reader_scope=[f"{STD}:SEG-ARCHIVE"]
        )
        self.assertIsNotNone(narrow["segments"][f"{STD}:SEG-ARCHIVE"]["audio"])
        self.assertIsNone(narrow["segments"][f"{STD}:SEG-WELCOME"]["audio"])
        self.assertEqual(narrow["segments"][f"{STD}:SEG-WELCOME"]["state"], "redacted")

    # ------------------------------------------------------------------ #
    # Falsifiability: fixing window/duty, changing a proven segment or whole
    # set changes the card's outcome.
    # ------------------------------------------------------------------ #
    def test_changing_proven_segment_changes_outcome(self):
        card = self.card()
        before = reading.deliver_segment(
            self.store, self.state, card["card_id"], f"{STD}:SEG-ARCHIVE", actor="desk"
        )
        self.assertEqual(before["status"], "delivered")
        # Corrupt the approved standard lexicon in the slot: proof is no longer
        # current, so the same card cannot deliver against it.
        lex = self.store.slot_dir("M1", "b") / reading.LEXICON_STANDARD_PATH
        original = lex.read_bytes()
        lex.write_bytes(original.replace("档案室".encode("utf-8"), "档案厅".encode("utf-8")))
        self.assertIsNone(reading.current_proof(self.state, "M1", self.store))
        with self.assertRaises(StateError):
            reading.deliver_segment(
                self.store, self.state, card["card_id"], f"{STD}:SEG-WELCOME", actor="desk"
            )


if __name__ == "__main__":
    unittest.main()
