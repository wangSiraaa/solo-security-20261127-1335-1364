from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from museum_update import controller, rental
from museum_update.errors import StateError, VerificationError
from museum_update.store import Store

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "packages" / "gen6"


class RentalDeskTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "state"
        self.store = Store(self.state_dir)
        self.state = controller.initialize_state(self.store, force=True, package_dir=PACKAGE)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    # -- helpers -----------------------------------------------------------
    def reload(self):
        self.state = self.store.load()
        return self.state

    def install_and_seal(self, machine="M2"):
        order = {
            "order_id": f"INSTALL-{machine}",
            "package_order_id": "ORD-G6-001",
            "machine": machine,
            "package": str(PACKAGE),
            "target_slot": "b",
        }
        controller.install_order(self.store, self.state, order)
        return rental.issue_seal(self.store, self.state, machine)

    def settle_sealed(self, machine="M2", customer="tenant-a", deposit=100.0, rent=300.0):
        self.install_and_seal(machine)
        order = rental.create_order(
            self.store, self.state, machine_id=machine, mode="sealed",
            customer=customer, deposit=deposit, rent=rent,
        )
        rental.handover(self.store, self.state, order["rental_order_id"])
        rental.boot_first(
            self.store, self.state, order["rental_order_id"],
            result="pass", experiencer=customer,
        )
        rental.record_signoff(
            self.store, self.state, order["rental_order_id"], signed_by=customer
        )
        rental.settle(self.store, self.state, order["rental_order_id"])
        return order["rental_order_id"]

    # -- product mode ------------------------------------------------------
    def test_product_mode_switch_does_not_reopen_spent_opportunity(self):
        self.install_and_seal("M2")
        rental.declare_product_mode(self.store, self.state, "witnessed", by="product", reason="switch")
        order = rental.create_order(
            self.store, self.state, machine_id="M2", mode="witnessed",
            customer="guest", deposit=10, rent=20,
        )
        rental.boot_first(self.store, self.state, order["rental_order_id"],
                          result="pass", experiencer="desk-op")
        rental.declare_product_mode(self.store, self.state, "sealed", by="product", reason="switch back")
        m2 = self.reload()["machines"]["M2"]
        self.assertTrue(m2["first_boot_consumed"])
        with self.assertRaises(StateError):
            rental.issue_seal(self.store, self.state, "M2")

    # -- seal identity -----------------------------------------------------
    def test_seal_binds_this_install_and_byte_set(self):
        seal = self.install_and_seal("M2")
        self.assertEqual(seal["install_id"], "INST-M2-0001")
        self.assertEqual(seal["machine"], "M2")
        self.assertEqual(seal["device_serial"], "YI-0002")
        self.assertTrue(rental.verify_seal_blob(self.state, rental.export_seal(self.state, seal["seal_id"])))

    def test_other_install_round_cannot_stand_in(self):
        seal = self.install_and_seal("M2")
        rental.create_order(self.store, self.state, machine_id="M2", mode="sealed",
                            customer="t", deposit=1, rent=1)
        # Forge a receipt that looks like it came from a different install round.
        machine = self.state["machines"]["M2"]
        fake = {
            "schema": "museum-boot-receipt/v1", "receipt_id": "R-FAKE",
            "machine": "M2", "device_serial": "YI-0002", "shift": 0,
            "slot": "b", "generation": 6, "order_id": "INSTALL-M2",
            "install_id": "INST-M2-9999", "package_set_digest": seal["package_set_digest"],
            "kind": "boot_self_check", "result": "pass", "note": "", "checks": [],
        }
        from museum_update.security import sign_payload
        fake["signature"] = sign_payload(machine["device_secret"], fake)
        machine.setdefault("receipts", []).append(fake)
        with self.assertRaises(VerificationError):
            rental.validate_receipt_for_seal(self.state, seal, "R-FAKE")

    def test_foreign_receipt_does_not_exist_on_this_machine(self):
        seal = self.install_and_seal("M2")
        # M1's seeded receipt is from another machine.
        with self.assertRaises(StateError):
            rental.validate_receipt_for_seal(self.state, seal, "R-M1-0001")

    # -- model separation --------------------------------------------------
    def test_witnessed_must_spend_first_boot_before_handover(self):
        self.install_and_seal("M3")
        order = rental.create_order(self.store, self.state, machine_id="M3",
                                    mode="witnessed", customer="guest", deposit=5, rent=50)
        with self.assertRaises(StateError):
            rental.handover(self.store, self.state, order["rental_order_id"])

    def test_witnessed_customer_cannot_be_the_experiencer(self):
        self.install_and_seal("M3")
        order = rental.create_order(self.store, self.state, machine_id="M3",
                                    mode="witnessed", customer="guest", deposit=5, rent=50)
        with self.assertRaises(StateError):
            rental.boot_first(self.store, self.state, order["rental_order_id"],
                              result="pass", experiencer="guest")

    def test_sealed_requires_handover_before_tenant_boot(self):
        self.install_and_seal("M2")
        order = rental.create_order(self.store, self.state, machine_id="M2",
                                    mode="sealed", customer="t", deposit=5, rent=50)
        with self.assertRaises(StateError):
            rental.boot_first(self.store, self.state, order["rental_order_id"],
                              result="pass", experiencer="t")

    def test_sealed_handover_writes_opportunity_not_verified_machine(self):
        self.install_and_seal("M2")
        order = rental.create_order(self.store, self.state, machine_id="M2",
                                    mode="sealed", customer="t", deposit=5, rent=50)
        rental.handover(self.store, self.state, order["rental_order_id"])
        self.assertEqual(order["handover"]["item"], "first_trial_boot_right")

    # -- receipt cannot be back-filled ------------------------------------
    def test_pass_receipt_cannot_be_backfilled_to_another_experiencer(self):
        oid = self.settle_sealed(customer="tenant-a")
        state = self.reload()
        # try signoff again claiming someone else -- already signed, but check
        # the validation path directly with a fresh order context.
        order = state["rental"]["orders"][oid]
        signoff = state["rental"]["signoffs"][order["signoff_id"]]
        self.assertEqual(signoff["experiencer"], "tenant-a")
        # A second signoff attempt for a different claim is rejected outright.
        with self.assertRaises(StateError):
            rental.record_signoff(self.store, self.state, oid, signed_by="tenant-a")

    def test_claimed_experiencer_mismatch_is_rejected(self):
        self.install_and_seal("M2")
        order = rental.create_order(self.store, self.state, machine_id="M2",
                                    mode="sealed", customer="tenant-a", deposit=5, rent=50)
        rental.handover(self.store, self.state, order["rental_order_id"])
        rental.boot_first(self.store, self.state, order["rental_order_id"],
                          result="pass", experiencer="tenant-a")
        with self.assertRaises(VerificationError):
            rental.record_signoff(self.store, self.state, order["rental_order_id"],
                                  signed_by="tenant-a", claimed_experiencer="someone-else")

    # -- failure accounting ------------------------------------------------
    def test_witnessed_failure_never_yields_verified_stock_or_revenue(self):
        self.install_and_seal("M2")
        order = rental.create_order(self.store, self.state, machine_id="M2",
                                    mode="witnessed", customer="guest", deposit=80, rent=200)
        rental.boot_first(self.store, self.state, order["rental_order_id"],
                          result="fail", experiencer="desk-op")
        state = self.reload()
        self.assertEqual(state["rental"]["orders"][order["rental_order_id"]]["status"], "failed")
        self.assertEqual(rental.verified_stock(state), [])
        self.assertEqual(rental.revenue_summary(state)["recognized_total"], 0.0)
        self.assertNotIn("M2", rental.verified_stock(state))
        with self.assertRaises(StateError):
            rental.handover(self.store, self.state, order["rental_order_id"])

    def test_sealed_deposit_is_not_revenue_of_a_delivered_machine(self):
        self.install_and_seal("M2")
        order = rental.create_order(self.store, self.state, machine_id="M2",
                                    mode="sealed", customer="t", deposit=100, rent=300)
        rental.handover(self.store, self.state, order["rental_order_id"])
        # Still undelivered-as-verified and no first receipt: deposit is held.
        summary = rental.revenue_summary(self.reload())
        self.assertEqual(summary["recognized_total"], 0.0)
        self.assertEqual(summary["held_total"], 100.0)
        self.assertFalse(summary["held_deposits"][0]["revenue"])

    def test_sealed_deposit_only_converts_after_tenant_first_receipt(self):
        oid = self.settle_sealed(customer="tenant-a", deposit=100, rent=300)
        state = self.reload()
        col = state["rental"]["collections"][state["rental"]["orders"][oid]["collection_id"]]
        self.assertEqual(col["revenue_lot"], "sealed_first_boot_rent")
        self.assertEqual(col["deposit_component"], 100.0)
        self.assertEqual(state["rental"]["orders"][oid]["deposit"]["status"], "converted")

    # -- one signoff, one collection --------------------------------------
    def test_one_signoff_cannot_pay_twice(self):
        oid = self.settle_sealed()
        with self.assertRaises(StateError):
            rental.settle(self.store, self.state, oid)

    def test_machine_swap_keeps_revenue_of_settled_orders(self):
        oid1 = self.settle_sealed(customer="t1")
        # Build a second, not-yet-settled order on M3.
        self.install_and_seal("M3")
        rental.create_order(self.store, self.state, machine_id="M3",
                            mode="sealed", customer="t2", deposit=90, rent=280)
        state = self.reload()
        self.assertEqual(state["rental"]["orders"][oid1]["status"], "settled")
        self.assertEqual(rental.revenue_summary(state)["recognized_total"], 400.0)
        self.assertEqual(rental.revenue_summary(state)["held_total"], 90.0)

    def test_reassignment_blocks_original_order(self):
        # Make a sealed order, get first boot + signoff but do NOT settle.
        self.install_and_seal("M2")
        order = rental.create_order(self.store, self.state, machine_id="M2",
                                    mode="sealed", customer="t1", deposit=100, rent=300)
        rental.handover(self.store, self.state, order["rental_order_id"])
        rental.boot_first(self.store, self.state, order["rental_order_id"],
                          result="pass", experiencer="t1")
        signoff = rental.record_signoff(self.store, self.state,
                                        order["rental_order_id"], signed_by="t1")
        # A second sealed order exists as the reassignment target.
        self.install_and_seal("M3")
        target = rental.create_order(self.store, self.state, machine_id="M3",
                                     mode="sealed", customer="t2", deposit=90, rent=280)
        rental.reassign_signoff(self.store, self.state,
                                signoff["signoff_id"], target["rental_order_id"])
        with self.assertRaises(StateError):
            rental.settle(self.store, self.state, order["rental_order_id"])
        self.assertEqual(rental.revenue_summary(self.reload())["recognized_total"], 0.0)

    # -- customer change / swap -------------------------------------------
    def test_customer_change_does_not_reset_spent_first_boot(self):
        self.install_and_seal("M2")
        order = rental.create_order(self.store, self.state, machine_id="M2",
                                    mode="witnessed", customer="a", deposit=5, rent=50)
        rental.boot_first(self.store, self.state, order["rental_order_id"],
                          result="pass", experiencer="desk-op")
        rental.change_customer(self.store, self.state, order["rental_order_id"], "b")
        self.assertTrue(self.reload()["machines"]["M2"]["first_boot_consumed"])
        with self.assertRaises(StateError):
            rental.issue_seal(self.store, self.state, "M2")

    def test_sealed_customer_change_after_boot_is_refused(self):
        self.install_and_seal("M2")
        order = rental.create_order(self.store, self.state, machine_id="M2",
                                    mode="sealed", customer="a", deposit=5, rent=50)
        rental.handover(self.store, self.state, order["rental_order_id"])
        rental.boot_first(self.store, self.state, order["rental_order_id"],
                          result="pass", experiencer="a")
        with self.assertRaises(StateError):
            rental.change_customer(self.store, self.state, order["rental_order_id"], "b")

    def test_swap_opens_independent_record_and_verifies(self):
        self.install_and_seal("M2")
        self.install_and_seal("M3")
        order = rental.create_order(self.store, self.state, machine_id="M2",
                                    mode="sealed", customer="t1", deposit=100, rent=300)
        result = rental.swap_machine(self.store, self.state,
                                     order["rental_order_id"], "M3")
        state = self.reload()
        rental.verify_swap_records(state, order["rental_order_id"])
        self.assertEqual(result["new"]["replaces"], order["rental_order_id"])
        self.assertEqual(state["rental"]["orders"][order["rental_order_id"]]["status"], "swapped_out")
        self.assertNotEqual(result["new"]["seal_id"], order["seal_id"])
        self.assertEqual(state["rental"]["orders"][order["rental_order_id"]]["deposit"]["status"], "carried_over")
        # Deposit carried, not double-counted.
        self.assertEqual(rental.revenue_summary(state)["held_total"], 100.0)

    def test_controller_rollback_does_not_reopen_spent_first_boot(self):
        # A failed trial makes the controller roll back to gen5.  The rental
        # layer must still treat the one-time opportunity as spent.
        self.install_and_seal("M2")
        order = rental.create_order(self.store, self.state, machine_id="M2",
                                    mode="witnessed", customer="guest", deposit=10, rent=20)
        rental.boot_first(self.store, self.state, order["rental_order_id"],
                          result="fail", experiencer="desk-op")
        state = self.reload()
        m2 = state["machines"]["M2"]
        self.assertEqual(m2["state"], "rolled_back_gen5")
        self.assertTrue(m2["first_boot_consumed"])
        with self.assertRaises(StateError):
            rental.issue_seal(self.store, self.state, "M2")
        self.assertEqual(rental.verified_stock(state), [])

    def test_cross_model_prohibitions(self):
        # witnessed can precommit; sealed cannot.
        self.install_and_seal("M2")
        w = rental.create_order(self.store, self.state, machine_id="M2",
                                mode="witnessed", customer="c", deposit=5, rent=50)
        rental.boot_first(self.store, self.state, w["rental_order_id"],
                          result="pass", experiencer="desk-op")
        pre = rental.precommit_verified(self.store, self.state, w["rental_order_id"])
        self.assertEqual(pre["promise"], "verified_machine")

        self.install_and_seal("M3")
        s = rental.create_order(self.store, self.state, machine_id="M3",
                                mode="sealed", customer="c2", deposit=5, rent=50)
        with self.assertRaises(StateError):
            rental.precommit_verified(self.store, self.state, s["rental_order_id"])


if __name__ == "__main__":
    unittest.main()
