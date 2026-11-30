from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from museum_update import controller
from museum_update import print_routing as pr
from museum_update.errors import StateError, VerificationError
from museum_update.store import Store

ROOT = Path(__file__).resolve().parent.parent
PKG_V2 = ROOT / "packages" / "gen6"
PKG_FIXED = ROOT / "packages" / "gen6-fixed"
PKG_OU = ROOT / "packages" / "gen6-ou"

ORDER_IDS = {
    str(PKG_V2): "ORD-G6-001",
    str(PKG_FIXED): "ORD-G6-002",
    str(PKG_OU): "ORD-G6-003",
}


class PrintRoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "state"
        self.store = Store(self.state_dir)
        self.state = controller.initialize_state(self.store, force=True, package_dir=PKG_V2)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def reload(self):
        self.state = self.store.load()
        return self.state

    def order(self, machine, package):
        return {
            "order_id": f"T-{machine}-{Path(package).name}",
            "package_order_id": ORDER_IDS[str(Path(package).resolve())],
            "machine": machine,
            "package": str(package),
            "target_slot": "b",
        }

    def install_boot(self, machine, package):
        controller.install_order(self.store, self.state, self.order(machine, package), base_dir=ROOT)
        return self.reload()

    # ---- simulation -------------------------------------------------------

    def test_parity_odd_and_even(self):
        graph = pr.validate_dispatch_graph(
            json.loads((PKG_V2 / "files" / "config" / "dispatch.json").read_text())
        )
        odd = pr.simulate_dispatch(graph, 1)
        even = pr.simulate_dispatch(graph, 2)
        self.assertEqual(odd.trays, ["P"])
        self.assertEqual(odd.stub_count, 1)
        self.assertEqual(even.trays, ["P", "Q"])
        self.assertEqual(even.stub_count, 2)

    def test_split_propagates_original_count_and_one_stub_per_tray(self):
        graph = pr.validate_dispatch_graph({
            "buttons": {"SEND": {"id": "SEND", "to": ["PARITY"]}},
            "queues": [
                {"id": "PARITY", "mode": "parity", "even": ["A", "B"], "odd": ["A", "B"]},
                {"id": "A", "mode": "split", "to": ["P1", "P2"]},
                {"id": "B", "mode": "split", "to": ["P1", "P3"]},
            ],
            "trays": [
                {"id": "P1", "room": "signing-room"},
                {"id": "P2", "room": "signing-room"},
                {"id": "P3", "room": "signing-room"},
            ],
        })
        res = pr.simulate_dispatch(graph, 4)
        self.assertEqual(res.trays, ["P1", "P2", "P3"])
        # P1 is reachable via both A and B but gets exactly one stub.
        self.assertEqual(res.stub_count, 3)

    def test_reachable_loop_suspends_whole_order(self):
        graph = pr.validate_dispatch_graph({
            "buttons": {"SEND": {"id": "SEND", "to": ["A"]}},
            "queues": [
                {"id": "A", "mode": "split", "to": ["B", "P"]},
                {"id": "B", "mode": "split", "to": ["A"]},
            ],
            "trays": [{"id": "P", "room": "signing-room"}],
        })
        res = pr.simulate_dispatch(graph, 1)
        self.assertTrue(res.loop)
        self.assertEqual(res.trays, [])
        self.assertEqual(res.stub_count, 0)

    def _install_graph(self, graph):
        self.state["approved_dispatch_graphs"]["6"] = graph
        self.store.save(self.state)
        controller.boot_machine(self.store, self.state, "M1", "pass")
        return self.reload()

    def test_loop_job_produces_no_paper(self):
        graph = {
            "buttons": {"SEND": {"id": "SEND", "to": ["A"]}},
            "queues": [
                {"id": "A", "mode": "split", "to": ["B", "P"]},
                {"id": "B", "mode": "split", "to": ["A"]},
            ],
            "trays": [{"id": "P", "room": "signing-room"}],
        }
        state = self._install_graph(graph)
        audit = pr.submit_print_job(
            self.store, state, {"job_id": "LOOP", "machine": "M1", "ticket_kind": "BLUE-6", "count": 1}
        )
        self.assertEqual(audit["outcome"], "suspended_loop")
        self.assertFalse(audit["passed"])
        self.assertEqual(audit["reachable_trays"], [])

    # ---- activation gating ------------------------------------------------

    def test_written_but_not_booted_table_is_not_in_force(self):
        state = self.install_boot("M2", PKG_V2)
        self.assertIsNone(pr.active_dispatch(state, "M2"))
        with self.assertRaises(StateError):
            pr.submit_print_job(
                self.store, state, {"job_id": "X", "machine": "M2", "ticket_kind": "BLUE-6", "count": 1}
            )

    def test_table_activates_only_after_successful_boot(self):
        state = self.install_boot("M2", PKG_V2)
        controller.boot_machine(self.store, state, "M2", "pass")
        state = self.reload()
        active = pr.active_dispatch(state, "M2")
        self.assertIsNotNone(active)
        self.assertEqual(active["generation"], 6)

    def test_rollback_deactivates_newer_table(self):
        state = self.install_boot("M2", PKG_V2)
        controller.boot_machine(self.store, state, "M2", "pass")
        state = self.reload()
        self.assertIsNotNone(pr.active_dispatch(state, "M2"))
        controller.boot_machine(self.store, state, "M2", "fail")
        state = self.reload()
        self.assertIsNone(pr.active_dispatch(state, "M2"))

    # ---- receptionist audit ----------------------------------------------

    def test_blue_odd_prints_blue_even_rejected(self):
        # M1 already in force from the seed.
        state = self.reload()
        odd = pr.submit_print_job(
            self.store, state, {"job_id": "B1", "machine": "M1", "ticket_kind": "BLUE-6", "count": 1}
        )
        self.assertTrue(odd["passed"])
        self.assertEqual(odd["reachable_trays"], ["P"])
        even = pr.submit_print_job(
            self.store, state, {"job_id": "B2", "machine": "M1", "ticket_kind": "BLUE-6", "count": 2}
        )
        self.assertFalse(even["passed"])
        self.assertEqual(even["outcome"], "rejected_unapproved_room")
        self.assertIn("Q", [t["tray"] for t in even["unapproved_trays"]])

    def test_generic_even_reaches_both_approved_rooms(self):
        state = self.reload()
        audit = pr.submit_print_job(
            self.store, state, {"job_id": "G2", "machine": "M1", "ticket_kind": "GENERIC", "count": 2}
        )
        self.assertTrue(audit["passed"])
        self.assertEqual(audit["reachable_trays"], ["P", "Q"])

    def test_failed_job_keeps_counter_records(self):
        state = self.reload()
        papers_before = dict(state["print_desk"]["paper_drawers"])
        audit = pr.submit_print_job(
            self.store, state, {"job_id": "B2", "machine": "M1", "ticket_kind": "BLUE-6", "count": 2}
        )
        self.assertFalse(audit["passed"])
        state = self.reload()
        self.assertIn("B2", state["print_jobs"])
        # No deduction happened and no drawer was cleared.
        self.assertEqual(state["print_desk"]["paper_drawers"], papers_before)

    def test_missing_signature_room_rejected(self):
        graph = {
            "buttons": {"SEND": {"id": "SEND", "to": ["Q"]}},
            "queues": [],
            "trays": [{"id": "Q", "room": "back-office"}],
        }
        state = self._install_graph(graph)
        audit = pr.submit_print_job(
            self.store, state, {"job_id": "NO-SIG", "machine": "M1", "ticket_kind": "GENERIC", "count": 1}
        )
        self.assertFalse(audit["passed"])
        self.assertEqual(audit["outcome"], "rejected_no_signature")

    def test_require_positive_count(self):
        state = self.reload()
        with self.assertRaises(StateError):
            pr.submit_print_job(
                self.store, state, {"job_id": "Z", "machine": "M1", "ticket_kind": "BLUE-6", "count": 0}
            )

    # ---- same-generation swaps -------------------------------------------

    def test_same_generation_fixed_table_prints_even(self):
        state = self.install_boot("M1", PKG_FIXED)
        controller.boot_machine(self.store, state, "M1", "pass")
        state = self.reload()
        audit = pr.submit_print_job(
            self.store, state, {"job_id": "F2", "machine": "M1", "ticket_kind": "BLUE-6", "count": 2}
        )
        self.assertTrue(audit["passed"])
        self.assertEqual(audit["reachable_trays"], ["P"])

    def test_same_generation_outsourced_table_holds_all_counts(self):
        state = self.install_boot("M1", PKG_OU)
        controller.boot_machine(self.store, state, "M1", "pass")
        state = self.reload()
        for count in (1, 2, 3):
            audit = pr.submit_print_job(
                self.store, state, {"job_id": f"OU{count}", "machine": "M1", "ticket_kind": "BLUE-6", "count": count}
            )
            self.assertFalse(audit["passed"])
            self.assertEqual(audit["outcome"], "rejected_unapproved_room")
            self.assertIn("P", [t["tray"] for t in audit["unapproved_trays"]])
            self.assertIn("outsource", [t["room"] for t in audit["unapproved_trays"]])

    # ---- ops review -------------------------------------------------------

    def test_ops_review_finds_affecting_landing_from_imported_table(self):
        state = self.install_boot("M1", PKG_OU)
        controller.boot_machine(self.store, state, "M1", "pass")
        state = self.reload()
        pr.submit_print_job(
            self.store, state, {"job_id": "OU2", "machine": "M1", "ticket_kind": "BLUE-6", "count": 2}
        )
        state = self.reload()
        raw_ou = json.loads((PKG_OU / "files" / "config" / "dispatch.json").read_text())
        review = pr.cutover_review(self.store, state, "M1", imported_graph=raw_ou, job_id="OU2")
        self.assertEqual(review["active_graph_generation"], 6)
        self.assertEqual(review["job"]["decisive_landing"]["kind"], "unapproved")
        self.assertEqual(review["job"]["decisive_landing"]["room"], "outsource")
        self.assertEqual(review["imported_audit"]["decisive_landing"]["room"], "outsource")

    def test_awaiting_boot_cannot_print(self):
        state = self.install_boot("M2", PKG_V2)  # install -> trial_awaiting_boot
        self.assertEqual(state["machines"]["M2"]["state"], "trial_awaiting_boot")
        with self.assertRaises(StateError):
            pr.submit_print_job(
                self.store, state, {"job_id": "AW", "machine": "M2", "ticket_kind": "BLUE-6", "count": 1}
            )

    # ---- package binding --------------------------------------------------

    def test_tampered_dispatch_content_is_rejected(self):
        import shutil
        bad = Path(self.tmp.name) / "bad"
        shutil.copytree(PKG_V2, bad)
        dispatch = bad / "files" / "config" / "dispatch.json"
        # Change an approved table's semantics without refreshing approval.json.
        dispatch.write_bytes(dispatch.read_bytes().replace(b'"back-office"', b'"reading-room"'))
        from museum_update.packages import verify_package

        with self.assertRaises(VerificationError):
            verify_package(bad)


if __name__ == "__main__":
    unittest.main()
