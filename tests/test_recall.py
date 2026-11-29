from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from museum_update import controller, recall
from museum_update.errors import StateError, VerificationError
from museum_update.security import sha256_file
from museum_update.store import Store

ROOT = Path(__file__).resolve().parent.parent
RECALL_PKG = ROOT / "packages" / "gen6-recall"
CLEAN_PKG = ROOT / "packages" / "gen6-clean"
ORIGINAL_PKG = ROOT / "packages" / "gen6"

RECALL_DIGEST = sha256_file(RECALL_PKG / "files" / "components" / "reader.pack")
CLEAN_DIGEST = sha256_file(CLEAN_PKG / "files" / "components" / "reader.pack")


class RecallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "state"
        self.store = Store(self.state_dir)
        self.state = controller.initialize_state(self.store, force=True, package_dir=ORIGINAL_PKG)
        self.recall_id = "RCL-READER-R7"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def reload(self):
        self.state = self.store.load()
        return self.state

    def _install(self, machine, package, order_id, package_order_id, stage_only):
        order = {
            "order_id": order_id,
            "package_order_id": package_order_id,
            "machine": machine,
            "package": str(package),
            "target_slot": "b",
        }
        controller.install_order(self.store, self.state, order, stage_only=stage_only)

    def _assign(self, door, machine, slot, standby=None):
        recall.assign_door(self.store, self.state, door, machine, slot=slot, standby_machine=standby)

    def _issue(self, recall_id=None):
        return recall.issue_recall(
            self.store,
            self.state,
            recall_id=recall_id or self.recall_id,
            component="reader",
            digests=[RECALL_DIGEST],
        )

    def _both_gen6_packages_verify(self):
        from museum_update.packages import verify_package

        recall_pkg = verify_package(RECALL_PKG)
        clean_pkg = verify_package(CLEAN_PKG)
        self.assertEqual(recall_pkg.generation, 6)
        self.assertEqual(clean_pkg.generation, 6)
        self.assertNotEqual(recall_pkg.file_digests["components/reader.pack"], clean_pkg.file_digests["components/reader.pack"])
        self.assertEqual(clean_pkg.file_digests["components/reader.pack"], sha256_file(CLEAN_PKG / "files" / "components" / "reader.pack"))

    def _baseline_prompt_scenario(self):
        # Two ordinary gen6 packages that both pass package verification.
        self._both_gen6_packages_verify()
        # M1 boots FROM the recalled package -> active b is recalled bytes.
        self._install("M1", RECALL_PKG, "T-M1-RECALL", "ORD-G6-RECALL-R7", stage_only=False)
        controller.boot_machine(self.store, self.state, "M1", "pass")
        # M2 only stores the recalled package in its spare b slot.
        self._install("M2", RECALL_PKG, "T-M2-SPARE", "ORD-G6-RECALL-R7", stage_only=True)
        # M3 holds a verified safe substitute in b.
        self._install("M3", CLEAN_PKG, "T-M3-SAFE", "ORD-G6-CLEAN", stage_only=True)
        # East is wired to M1's b (the booted system); west to M2's a.
        recall.assign_door(self.store, self.state, "east", "M1", slot="b")
        recall.assign_door(self.store, self.state, "west", "M2", slot="a")
        self._issue()

    def test_only_the_recalled_reader_digest_is_hit_not_the_generation(self):
        self._baseline_prompt_scenario()
        state = self.reload()
        report = recall.assess_recall(self.store, state, self.recall_id, apply=False)
        dispo = {
            (m["machine"], s["slot"]): s["disposition"] for m in report["machines"] for s in m["slots"]
        }
        self.assertEqual(dispo[("M1", "b")], "deactivate_active")
        self.assertEqual(dispo[("M2", "b")], "quarantine_spare")
        # M3's b is a sixth-generation package too, but its reader bytes are safe.
        self.assertEqual(dispo[("M3", "b")], "no_action")

    def test_prompt_flow_substitute_and_spare_quarantine(self):
        self._baseline_prompt_scenario()
        report = recall.assess_recall(self.store, self.state, self.recall_id, apply=True)
        self.reload()

        # After the first pass east is paused, west remains served by M2.
        doors = recall.door_query(self.state, self.recall_id)
        self.assertEqual(doors["east"]["status"], "paused_needs_loan")
        self.assertEqual(doors["west"]["status"], "served_by_original")
        self.assertFalse(doors["east"]["serving"])
        self.assertTrue(doors["west"]["serving"])

        # M2's spare slot is quarantined; usable list excludes stopped M1.
        self.assertEqual(self.state["machines"]["M2"]["slots"]["b"]["status"], "quarantined")
        collection = recall.collect_usable(self.store, self.state, self.recall_id)
        self.assertNotIn("M1", collection["usable_machines"])
        self.assertIn("M3", collection["usable_machines"])

        # The verified substitute takes over east; west keeps M2.
        recall.confirm_handoff(self.store, self.state, "east", "M3")
        self.reload()
        doors = recall.door_query(self.state, self.recall_id)
        self.assertEqual(doors["east"]["status"], "served_by_substitute")
        self.assertEqual(doors["east"]["machine"], "M3")
        self.assertEqual(doors["west"]["status"], "served_by_original")
        self.assertEqual(doors["west"]["machine"], "M2")
        # The takeover is recorded and survives a fresh load (controller restart).
        persisted = Store(self.state_dir).load()
        doors2 = recall.door_query(persisted, self.recall_id)
        self.assertEqual(doors2["east"]["status"], "served_by_substitute")
        self.assertEqual(doors2["east"]["machine"], "M3")

    def test_clean_active_bytes_keep_door_on_original(self):
        self._baseline_prompt_scenario()  # M1 east on recalled b
        controller.swap_active_slot(self.store, self.state, "M1", package_dir=CLEAN_PKG)
        self.reload()
        doors = recall.door_query(self.state, self.recall_id)
        self.assertEqual(doors["east"]["status"], "served_by_original")
        self.assertEqual(doors["east"]["machine"], "M1")
        self.assertFalse(recall.slot_hits(self.state["machines"]["M1"], "b", self.state["recalls"][self.recall_id]))

    def test_restore_and_unwire_pauses_east_keeps_west(self):
        self._baseline_prompt_scenario()
        recall.assess_recall(self.store, self.state, self.recall_id, apply=True)
        # Bring M1 back to an un-recalled in-service version and take east home.
        controller.swap_active_slot(self.store, self.state, "M1", package_dir=CLEAN_PKG)
        self.reload()
        self.assertEqual(recall.door_query(self.state, self.recall_id)["east"]["status"], "served_by_original")

        # Restore the recalled bytes and remove the substitute's wiring.
        controller.swap_active_slot(self.store, self.state, "M1", package_dir=RECALL_PKG)
        recall.confirm_handoff(self.store, self.state, "east", "M3")
        recall.unwire_door(self.store, self.state, "east")
        self.reload()
        doors = recall.door_query(self.state, self.recall_id)
        self.assertEqual(doors["east"]["status"], "paused_needs_loan")
        self.assertFalse(doors["east"]["serving"])
        self.assertEqual(doors["west"]["status"], "served_by_original")
        self.assertTrue(doors["west"]["serving"])

    def test_same_borrowed_machine_cannot_guard_two_doors(self):
        self._baseline_prompt_scenario()
        # Make west's home machine serve on its recalled b slot too, so both
        # doors are paused and both would want the one safe substitute M3.
        recall.assign_door(self.store, self.state, "west", "M2", slot="b")
        recall.assess_recall(self.store, self.state, self.recall_id, apply=True)
        self.reload()
        recall.confirm_handoff(self.store, self.state, "east", "M3")
        with self.assertRaises(StateError):
            recall.confirm_handoff(self.store, self.state, "west", "M3")
        doors = recall.door_query(self.state, self.recall_id)
        self.assertEqual(doors["east"]["machine"], "M3")
        self.assertEqual(doors["east"]["status"], "served_by_substitute")
        self.assertFalse(doors["west"]["serving"])

    def test_booting_a_recalled_slot_is_blocked(self):
        self._issue()
        self._install("M2", RECALL_PKG, "T-M2", "ORD-G6-RECALL-R7", stage_only=True)
        recall.assess_recall(self.store, self.state, self.recall_id, apply=True)
        self.reload()
        outcome = controller.boot_machine(self.store, self.state, "M2", "pass", slot="b")
        self.assertTrue(outcome["blocked"])
        self.assertEqual(self.reload()["machines"]["M2"]["slots"]["b"]["status"], "quarantined")

    def test_higher_same_machine_generation_blocks_low_safe_copy(self):
        # Burn M1's bridge to 6, then recall its active b.  The only safe copy
        # on M1 is gen5, so no same-machine replacement is lawful; deactivation
        # is the honest outcome.
        self._baseline_prompt_scenario()
        controller.burn_bridge(
            self.store, self.state, "M1", by="test", reason="floor raised", accept_early_risk=True
        )
        self.reload()
        report = recall.assess_recall(self.store, self.state, self.recall_id, apply=True)
        dispo = {
            (m["machine"], s["slot"]): s["disposition"] for m in report["machines"] for s in m["slots"]
        }
        self.assertEqual(dispo[("M1", "b")], "deactivate_active")
        with self.assertRaises(StateError):
            recall.replace_slot(self.store, self.state, "M1", "b", recall_id=self.recall_id)

    def test_strategic_lock_standby_keeps_door_open_without_pause(self):
        self._baseline_prompt_scenario()
        # Replace west's plain arrangement with a pre-locked standby M3.
        recall.assign_door(
            self.store, self.state, "west", "M2", slot="b", standby_machine="M3"
        )
        recall.assess_recall(self.store, self.state, self.recall_id, apply=True)
        self.reload()
        doors = recall.door_query(self.state, self.recall_id)
        self.assertEqual(doors["west"]["status"], "served_by_locked_standby")
        self.assertTrue(doors["west"]["serving"])

    def test_recall_registry_rejects_rewrites_but_survives_reload(self):
        self._issue()
        with self.assertRaises(StateError):
            recall.issue_recall(
                self.store, self.state, recall_id=self.recall_id, component="reader", digests=["sha256:dead"]
            )
        self.reload()
        again = recall.issue_recall(
            self.store, self.state, recall_id=self.recall_id, component="reader", digests=[RECALL_DIGEST]
        )
        self.assertEqual(again["digests"], [RECALL_DIGEST])

    def test_same_machine_replacement_keeps_door_served(self):
        # Floor is 5 here, so M1's gen5 a slot is a lawful safe copy for its
        # recalled gen6 b slot.  Replacing in place keeps east on M1 without
        # pausing, and the door shows the safe-copy takeover.
        self._baseline_prompt_scenario()
        self._issue()  # idempotent, same recall number
        recall.assess_recall(self.store, self.state, self.recall_id, apply=True)
        self.reload()
        record = recall.replace_slot(
            self.store, self.state, "M1", "b", recall_id=self.recall_id
        )
        self.assertEqual(record["disposition"], "replaced")
        self.assertEqual(self.state["machines"]["M1"]["slots"]["b"]["generation"], 5)
        self.reload()
        doors = recall.door_query(self.state, self.recall_id)
        self.assertEqual(doors["east"]["status"], "served_by_replacement")
        self.assertTrue(doors["east"]["serving"])
        self.assertEqual(doors["east"]["machine"], "M1")

    def test_takeover_history_survives_restart(self):
        self._baseline_prompt_scenario()
        recall.assess_recall(self.store, self.state, self.recall_id, apply=True)
        recall.confirm_handoff(self.store, self.state, "east", "M3")
        self.reload()
        first = recall.door_query(self.state, self.recall_id)
        self.assertEqual(first["east"]["status"], "served_by_substitute")
        self.assertEqual(first["east"]["takeover_history"][0]["to_machine"], "M3")
        # Fresh store load represents a controller restart.
        reopened = Store(self.state_dir).load()
        second = recall.door_query(reopened, self.recall_id)
        self.assertEqual(second["east"]["status"], "served_by_substitute")
        self.assertEqual(second["east"]["takeover_history"], first["east"]["takeover_history"])

    def test_collect_usable_never_double_books_a_machine(self):
        self._baseline_prompt_scenario()
        # Pause both doors so both would like the single substitute M3.
        recall.assign_door(self.store, self.state, "west", "M2", slot="b")
        recall.assess_recall(self.store, self.state, self.recall_id, apply=True)
        self.reload()
        collection = recall.collect_usable(self.store, self.state, self.recall_id)
        served = [d["machine"] for d in collection["doors"] if d["machine"]]
        self.assertEqual(len(served), len(set(served)))  # no borrowed machine twice


if __name__ == "__main__":
    unittest.main()
