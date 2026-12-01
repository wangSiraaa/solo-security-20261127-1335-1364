from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from museum_update import controller, custody
from museum_update.errors import StateError
from museum_update.store import Store

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "packages" / "gen6"


class CustodyTests(unittest.TestCase):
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

    def install(self, machine: str):
        controller.install_order(
            self.store,
            self.state,
            {
                "order_id": f"T-{machine}",
                "package_order_id": "ORD-G6-001",
                "machine": machine,
                "package": str(PACKAGE),
                "target_slot": "b",
            },
        )

    def test_digest_belongs_to_single_family(self):
        digest = controller.READER_LIBRARY["Y"]["digest"]
        with self.assertRaises(StateError):
            custody.register_family(
                self.state, family="Z", components=[{"name": "clone", "digest": digest}]
            )

    def test_spare_slot_write_earns_no_ticket(self):
        controller.advance_shift(self.store, self.state, 1)
        self.install("M2")
        # b slot written but not booted this shift -> no duty ticket.
        tickets = custody.issue_duty_tickets(self.state)
        self.assertEqual([t["machine"] for t in tickets], [])
        m2 = self.state["machines"]["M2"]
        self.assertFalse(m2.get("duty_tickets"))

    def test_ticket_records_package_and_families(self):
        controller.advance_shift(self.store, self.state, 1)
        controller.boot_machine(self.store, self.state, "M1", "pass")
        controller.boot_machine(self.store, self.state, "M2", "pass", slot="a")
        state = self.reload()
        tickets = custody.issue_duty_tickets(state, 1)
        self.assertEqual(sorted(t["machine"] for t in tickets), ["M1", "M2"])
        m1_ticket = next(t for t in tickets if t["machine"] == "M1")
        self.assertEqual(m1_ticket["families"], ["X"])
        self.assertEqual(m1_ticket["generation"], 6)
        self.assertEqual(m1_ticket["package_set_digest"], state["machines"]["M1"]["slots"]["b"]["set_digest"])
        # package traceability: order id recorded
        self.assertEqual(m1_ticket["order_id"], "ORD-G6-001")

    def test_same_family_pair_stays_closed(self):
        controller.advance_shift(self.store, self.state, 1)
        controller.boot_machine(self.store, self.state, "M1", "pass")  # X
        controller.boot_machine(self.store, self.state, "M2", "pass", slot="a")  # X
        outcome = custody.evaluate_interlock(self.state)
        self.assertFalse(outcome["independent"])

    def test_disjoint_family_pair_opens(self):
        controller.advance_shift(self.store, self.state, 1)
        controller.boot_machine(self.store, self.state, "M1", "pass")  # X
        self.install("M2")
        controller.boot_machine(self.store, self.state, "M2", "pass")  # Y
        outcome = custody.evaluate_interlock(self.state)
        self.assertTrue(outcome["independent"])
        self.assertEqual({t["machine"] for t in outcome["witnesses"]}, {"M1", "M2"})

    def test_switch_back_to_old_x_slot_recloses_interlock(self):
        controller.advance_shift(self.store, self.state, 1)
        controller.boot_machine(self.store, self.state, "M1", "pass")  # X
        self.install("M2")
        controller.boot_machine(self.store, self.state, "M2", "pass")  # Y -> open
        self.assertTrue(custody.evaluate_interlock(self.state)["independent"])
        # B re-boots its old a slot (still X) within the same shift.
        controller.boot_machine(self.store, self.state, "M2", "pass", slot="a")
        outcome = custody.evaluate_interlock(self.state)
        self.assertFalse(outcome["independent"])

    def test_unregistered_family_is_withheld(self):
        self.state["machines"]["M3"]["slots"]["a"]["verification"] = [
            {"name": "reader-zc", "brand": "brand-C", "digest": "sha256:unregistered"}
        ]
        self.store.save(self.state)
        controller.advance_shift(self.store, self.state, 1)
        controller.boot_machine(self.store, self.state, "M1", "pass")
        controller.boot_machine(self.store, self.state, "M3", "pass", slot="a")
        outcome = custody.evaluate_interlock(self.state)
        self.assertFalse(outcome["independent"])
        withheld = {w["ticket"] for w in outcome["withheld"]}
        self.assertIn("DT-M3-S1", withheld)

    def test_max_whole_loans_prefers_count_then_earlier(self):
        # alice [1,2) + carol [2,3) = 2 whole beats bob [1,3) = 1 whole.
        custody.register_loan(self.state, borrower="alice", negative="A", start=1, end=2, machines=["M1", "M2"])
        custody.register_loan(self.state, borrower="bob", negative="B", start=1, end=3, machines=["M1", "M2"])
        custody.register_loan(self.state, borrower="carol", negative="C", start=2, end=3, machines=["M1", "M2"])
        controller.advance_shift(self.store, self.state, 1)
        controller.boot_machine(self.store, self.state, "M1", "pass")
        self.install("M2")
        controller.boot_machine(self.store, self.state, "M2", "pass")
        plan = custody.plan_batch(self.state, 1)
        committed = {a["borrower"] for a in plan["assignments"]}
        self.assertEqual(committed, {"alice", "carol"})
        self.assertIn("LOAN-0002", [d["loan"] for d in plan["deferred"]])

    def test_tie_break_prefers_earlier_registration(self):
        # same window, only one can fit; earlier registered wins.
        l1 = custody.register_loan(self.state, borrower="early", negative="E", start=1, end=2, machines=["M1", "M2"])
        l2 = custody.register_loan(self.state, borrower="late", negative="L", start=1, end=2, machines=["M1", "M2"])
        controller.advance_shift(self.store, self.state, 1)
        controller.boot_machine(self.store, self.state, "M1", "pass")
        self.install("M2")
        controller.boot_machine(self.store, self.state, "M2", "pass")
        plan = custody.plan_batch(self.state, 1)
        self.assertEqual([a["loan"] for a in plan["assignments"]], [l1["id"]])

    def test_lent_station_keeps_other_slip_pending(self):
        custody.register_loan(self.state, borrower="alice", negative="A", start=1, end=3, machines=["M1", "M2"])
        custody.register_loan(self.state, borrower="dave", negative="D", start=1, end=2, machines=["M1", "M2"])
        controller.advance_shift(self.store, self.state, 1)
        controller.boot_machine(self.store, self.state, "M1", "pass")
        self.install("M2")
        controller.boot_machine(self.store, self.state, "M2", "pass")
        plan = custody.plan_batch(self.state, 1)
        self.assertEqual([a["borrower"] for a in plan["assignments"]], ["alice"])
        # dave's slip remains on the register (pending), not discarded.
        dave = next(l for l in self.state["loans"] if l["borrower"] == "dave")
        self.assertEqual(dave["status"], "pending")
        deferred = {d["loan"] for d in plan["deferred"]}
        self.assertIn(dave["id"], deferred)

    def test_return_releases_stations(self):
        custody.register_loan(self.state, borrower="alice", negative="A", start=1, end=3, machines=["M1", "M2"])
        controller.advance_shift(self.store, self.state, 1)
        controller.boot_machine(self.store, self.state, "M1", "pass")
        self.install("M2")
        controller.boot_machine(self.store, self.state, "M2", "pass")
        plan = custody.plan_batch(self.state, 1)
        loan_id = plan["assignments"][0]["loan"]
        self.assertEqual(set(self.state["occupancy"]), {"M1", "M2"})
        result = custody.return_loan(self.state, loan_id)
        self.assertEqual(set(result["stations_released"]), {"M1", "M2"})
        self.assertEqual(self.state["occupancy"], {})
        self.assertEqual(self.state["loans"][0]["status"], "returned")

    def test_no_interlock_means_no_assignment(self):
        custody.register_loan(self.state, borrower="alice", negative="A", start=1, end=2, machines=["M1", "M2"])
        controller.advance_shift(self.store, self.state, 1)
        controller.boot_machine(self.store, self.state, "M1", "pass")   # X
        controller.boot_machine(self.store, self.state, "M2", "pass", slot="a")  # X
        plan = custody.plan_batch(self.state, 1)
        self.assertEqual(plan["assignments"], [])
        self.assertTrue(any("联锁闭合" in d["reason"] for d in plan["deferred"]))


if __name__ == "__main__":
    unittest.main()
