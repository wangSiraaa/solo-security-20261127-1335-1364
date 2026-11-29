from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from museum_update import controller
from museum_update import reading_room as rr
from museum_update.errors import StateError
from museum_update.store import Store

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "packages" / "gen6"

SCOPE = {
    "operations": ["read-archive-card"],
    "card_prefixes": ["CARD-10"],
    "machines": ["M2"],
    "generations": [5],
    "max_shift": 2,
}


class ArchiveBase(unittest.TestCase):
    """Build a state where M2 actually runs gen5 at shift 1 with a field operation."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "state")
        self.state = controller.initialize_state(self.store, force=True, package_dir=PACKAGE)
        rr.ensure_archive(self.state)
        rr.add_maintainer(
            self.store,
            self.state,
            employee_id="E-JIA",
            name="甲",
            hired_shift=0,
            retired_shift=3,
            scope=dict(SCOPE),
        )
        # A genuine signed boot receipt for M2 gen5 at shift 1, then advance to shift 1.
        controller.boot_machine(self.store, self.state, "M2", "pass", slot="a", shift=1)
        controller.advance_shift(self.store, self.state, 1)
        controller.field_operation(
            self.store, self.state, "M2", "read-archive-card CARD-1042", operator="staff-lin"
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def order(self, order_id="O1", **overrides):
        kwargs = dict(
            order_id=order_id,
            maintainer_id="E-JIA",
            machine="M2",
            shift=1,
            generation=5,
            operation="read-archive-card",
            card="CARD-1042",
            signature_mark="甲",
        )
        kwargs.update(overrides)
        return rr.add_work_order(self.store, self.state, **kwargs)

    def recognize(self, order_id="O1"):
        return rr.recognize(self.store, self.state, order_id)


class RecognitionTests(ArchiveBase):
    def test_accepted_when_boot_acceptance_and_scope_all_hold(self):
        self.order()
        result = self.recognize()
        self.assertEqual(result["verdict"], rr.ACCEPTED)
        self.assertEqual(result["reasons"], [])
        self.assertFalse(result["evidence"]["signature_is_proof"])
        self.assertEqual(result["evidence"]["claimed_signer"], "甲")

    def test_missing_real_boot_receipt_is_insufficient(self):
        # An order on M3 where no gen5 boot receipt exists at shift 1.
        controller.field_operation(
            self.store, self.state, "M3", "read-archive-card CARD-1042", operator="staff-lin"
        )
        rr.set_scope(
            self.store,
            self.state,
            employee_id="E-JIA",
            scope={**SCOPE, "machines": ["M2", "M3"]},
            by="curator",
            reason="allow test",
        )
        self.order(order_id="O-M3", machine="M3")
        result = self.recognize("O-M3")
        self.assertEqual(result["verdict"], rr.INSUFFICIENT)
        self.assertIn("no_real_boot_receipt", [r["code"] for r in result["reasons"]])

    def test_missing_acceptance_record_is_insufficient(self):
        # Boot receipt exists, but no field operation or counter record for this card.
        self.order(card="CARD-1099")
        result = self.recognize()
        self.assertEqual(result["verdict"], rr.INSUFFICIENT)
        self.assertIn("no_acceptance_record", [r["code"] for r in result["reasons"]])

    def test_counter_record_provides_acceptance(self):
        self.order(card="CARD-1099")
        self.assertEqual(self.recognize()["verdict"], rr.INSUFFICIENT)
        rr.add_counter_record(
            self.store,
            self.state,
            record_id="CR-1",
            machine="M2",
            shift=1,
            operation="read-archive-card",
            card="CARD-1099",
            operator="counter-desk",
        )
        self.assertEqual(self.recognize()["verdict"], rr.ACCEPTED)

    def test_narrowing_scope_flips_acceptance_to_ultra(self):
        self.order()
        self.assertEqual(self.recognize()["verdict"], rr.ACCEPTED)
        rr.set_scope(
            self.store,
            self.state,
            employee_id="E-JIA",
            scope={**SCOPE, "operations": ["locate-box"]},
            by="curator",
            reason="只为交接收窄读档授权",
        )
        result = self.recognize()
        self.assertEqual(result["verdict"], rr.ULTRA)
        self.assertIn("scope_operation", [r["code"] for r in result["reasons"]])

    def test_signed_on_retirement_day_is_ultra(self):
        self.order(order_id="O-RET", shift=3)
        result = self.recognize("O-RET")
        self.assertEqual(result["verdict"], rr.ULTRA)
        self.assertIn("signed_after_retirement", [r["code"] for r in result["reasons"]])

    def test_new_terminal_resend_is_ultra(self):
        self.order(order_id="O-NEW", generation=6, origin="new_terminal_resend")
        result = self.recognize("O-NEW")
        self.assertEqual(result["verdict"], rr.ULTRA)
        self.assertIn("new_terminal_resend", [r["code"] for r in result["reasons"]])

    def test_scope_still_applies_after_archive_cleanup(self):
        # Scope is a separately registered fact; narrowing it yields ultra_vires even
        # after the original volume is cleaned (no longer just "material insufficient").
        self.order()
        rr.book_witness(self.store, self.state, holder="A", for_shift=3, by="A")
        rr.witness_cleanup(self.store, self.state, by="A", immediate=True)
        rr.set_scope(
            self.store,
            self.state,
            employee_id="E-JIA",
            scope={**SCOPE, "operations": ["locate-box"]},
            by="curator",
            reason="收窄",
        )
        result = self.recognize()
        self.assertEqual(result["verdict"], rr.ULTRA)
        self.assertIn("scope_operation", [r["code"] for r in result["reasons"]])

    def test_signature_mark_alone_is_not_proof(self):
        self.order(card="CARD-1099")  # 甲 written on paper, but no acceptance
        result = self.recognize()
        self.assertEqual(result["verdict"], rr.INSUFFICIENT)
        self.assertEqual(result["evidence"]["claimed_signer"], "甲")
        self.assertFalse(result["evidence"]["signature_is_proof"])


class DeliveryTests(ArchiveBase):
    def test_delivery_requires_valid_delegation_and_is_single_redemption(self):
        self.order()
        rr.issue_delegation(
            self.store, self.state, delegation_id="DG1", order_id="O1", party="P-A", holder="room"
        )
        red = rr.deliver(self.store, self.state, "O1", by="clerk")
        self.assertEqual(red["redemption_id"], "RED-O1-001")
        with self.assertRaises(StateError):
            rr.deliver(self.store, self.state, "O1", by="clerk")

    def test_no_delegation_means_no_delivery(self):
        self.order()
        with self.assertRaises(StateError):
            rr.deliver(self.store, self.state, "O1", by="clerk")

    def test_revoking_current_party_stops_delivery_but_keeps_legality(self):
        self.order()
        rr.issue_delegation(
            self.store, self.state, delegation_id="DG1", order_id="O1", party="P-A", holder="room"
        )
        rr.revoke_delegation(self.store, self.state, "DG1", by="curator", reason="撤现任当事人委托")
        with self.assertRaises(StateError):
            rr.deliver(self.store, self.state, "O1", by="clerk")
        # Legality record is unchanged: the order is still accepted at time.
        self.assertEqual(rr.query_order(self.store, self.state, "O1")["verdict"], rr.ACCEPTED)

    def test_query_reports_basis_deliverer_and_redeemed(self):
        self.order()
        rr.issue_delegation(
            self.store, self.state, delegation_id="DG1", order_id="O1", party="P-A", holder="room"
        )
        rr.deliver(self.store, self.state, "O1", by="clerk-lin")
        q = rr.query_order(self.store, self.state, "O1")
        self.assertTrue(q["redeemed"])
        self.assertTrue(q["delivered"])
        self.assertEqual(q["delivered_by"], "clerk-lin")
        self.assertIn("field_operation", [a["source"] for a in q["acceptance_basis"]])
        self.assertEqual(q["claimed_signer"], "甲")
        self.assertFalse(q["signature_is_proof"])

    def test_ultra_order_cannot_be_delivered(self):
        self.order(order_id="O-RET", shift=3)
        rr.issue_delegation(
            self.store, self.state, delegation_id="DG1", order_id="O-RET", party="P-A", holder="room"
        )
        with self.assertRaises(StateError):
            rr.deliver(self.store, self.state, "O-RET", by="clerk")

    def test_scope_narrowing_after_recognition_blocks_delivery(self):
        self.order()
        rr.issue_delegation(
            self.store, self.state, delegation_id="DG1", order_id="O1", party="P-A", holder="room"
        )
        self.assertEqual(self.recognize()["verdict"], rr.ACCEPTED)  # stale-accepted in state
        rr.set_scope(
            self.store,
            self.state,
            employee_id="E-JIA",
            scope={**SCOPE, "operations": ["locate-box"]},
            by="curator",
            reason="交接收窄",
        )
        # Delivery must re-judge against current scope, not the stale acceptance.
        with self.assertRaises(StateError):
            rr.deliver(self.store, self.state, "O1", by="clerk")
        self.assertFalse(self.state["archive"]["orders"]["O1"]["delivery"]["redeemed"])


class ServiceTests(ArchiveBase):
    def test_only_one_service_lease(self):
        rr.select_service(self.store, self.state, rr.SERVICE_WITNESS, lease_holder="L", by="curator")
        with self.assertRaises(StateError):
            rr.select_service(
                self.store, self.state, rr.SERVICE_CONTROLLED, lease_holder="L2", by="curator"
            )

    def test_permanent_purge_and_indefinite_retention_are_exclusive(self):
        rr.set_purge_promise(self.store, self.state, permanent=True, by="curator")
        with self.assertRaises(StateError):
            rr.set_indefinite_retention(self.store, self.state, enabled=True, by="curator")

    def test_indefinite_retention_then_purge_is_exclusive(self):
        rr.set_indefinite_retention(self.store, self.state, enabled=True, by="curator")
        with self.assertRaises(StateError):
            rr.set_purge_promise(self.store, self.state, permanent=True, by="curator")

    def test_immediate_cleanup_cannot_retain_backup(self):
        rr.select_service(self.store, self.state, rr.SERVICE_WITNESS, lease_holder="L", by="curator")
        with self.assertRaises(StateError):
            rr.witness_cleanup(self.store, self.state, by="curator", immediate=True, retain_backup=True)


class WitnessAndControlledTests(ArchiveBase):
    def test_migrated_order_survives_purge_but_unlisted_paper_does_not(self):
        self.order(order_id="O-SEEN")
        # B's order is in the same volume but is never presented before cleanup.
        controller.field_operation(
            self.store, self.state, "M2", "read-archive-card CARD-1050", operator="staff-lin"
        )
        self.order(order_id="O-B", card="CARD-1050")
        rr.book_witness(self.store, self.state, holder="A", for_shift=3, by="A")
        rr.witness_migrate(self.store, self.state, ["O-SEEN"], by="A")
        rr.witness_cleanup(self.store, self.state, by="A", immediate=True)

        self.assertEqual(self.recognize("O-SEEN")["verdict"], rr.ACCEPTED)
        b = self.recognize("O-B")
        self.assertEqual(b["verdict"], rr.INSUFFICIENT)
        self.assertIn("authorization_unavailable", [r["code"] for r in b["reasons"]])

    def test_controlled_verify_reads_intact_volume_within_retention(self):
        self.order(order_id="O-B")
        rr.select_service(
            self.store, self.state, rr.SERVICE_CONTROLLED, lease_holder="L", by="curator"
        )
        rr.set_indefinite_retention(self.store, self.state, enabled=True, by="curator")
        rr.witness_cleanup(
            self.store, self.state, by="L", permit_retention_until=_weeks(self.state, 2)
        )
        self.assertEqual(rr.controlled_verify(self.store, self.state, "O-B")["verdict"], rr.ACCEPTED)

    def test_controlled_verify_rejects_split_volume(self):
        self.order(order_id="O-B")
        rr.select_service(
            self.store, self.state, rr.SERVICE_CONTROLLED, lease_holder="L", by="curator"
        )
        rr.set_indefinite_retention(self.store, self.state, enabled=True, by="curator")
        rr.witness_cleanup(
            self.store, self.state, by="L", permit_retention_until=_weeks(self.state, 2)
        )
        rr.split_volume(self.store, self.state, by="clerk")
        with self.assertRaises(StateError):
            rr.controlled_verify(self.store, self.state, "O-B")

    def test_controlled_verify_rejects_after_retention_window(self):
        self.order(order_id="O-B")
        rr.select_service(
            self.store, self.state, rr.SERVICE_CONTROLLED, lease_holder="L", by="curator"
        )
        rr.set_indefinite_retention(self.store, self.state, enabled=True, by="curator")
        rr.witness_cleanup(
            self.store, self.state, by="L", permit_retention_until=_weeks(self.state, 1)
        )
        controller.advance_shift(self.store, self.state, 2)
        with self.assertRaises(StateError):
            rr.controlled_verify(self.store, self.state, "O-B")


def _weeks(state, n):
    return int(state["clock"]["shift"]) + n


class ABJointTests(ArchiveBase):
    def _setup_two_orders(self):
        self.order(order_id="O-A")  # A's, booked for witness
        controller.field_operation(
            self.store, self.state, "M2", "read-archive-card CARD-1050", operator="staff-lin"
        )
        self.order(order_id="O-B", card="CARD-1050")  # B's, not pre-registered

    def test_immediate_cleanup_without_retention_breaks_b(self):
        self._setup_two_orders()
        rr.book_witness(self.store, self.state, holder="A", for_shift=3, by="A")
        rr.witness_migrate(self.store, self.state, ["O-A"], by="A")
        rr.witness_cleanup(self.store, self.state, by="A", immediate=True)
        conflict = rr.immediate_cleanup_conflict(self.store, self.state, "O-B")
        self.assertFalse(conflict["resolvable"])
        # B cannot be revalidated from a cleaned archive or split pages.
        self.assertEqual(self.recognize("O-B")["verdict"], rr.INSUFFICIENT)

    def test_common_acceptance_with_witness_and_retention(self):
        self._setup_two_orders()
        rr.book_witness(self.store, self.state, holder="A", for_shift=3, by="A")
        rr.witness_migrate(self.store, self.state, ["O-A"], by="A")
        # Permit retention so the complete volume survives for B's late-arriving order.
        rr.witness_cleanup(
            self.store, self.state, by="A", permit_retention_until=_weeks(self.state, 2)
        )
        result = rr.common_acceptance(
            self.store, self.state, "O-B", witnessed=True, retention_permitted=True
        )
        self.assertEqual(result["verdict"], rr.ACCEPTED)
        self.assertEqual(result["joint_basis"]["authorization_sources"], ["original_volume"])

    def test_common_acceptance_requires_witness_and_retention(self):
        self.order(order_id="O-B")
        with self.assertRaises(StateError):
            rr.common_acceptance(
                self.store, self.state, "O-B", witnessed=False, retention_permitted=True
            )


class CredentialTests(ArchiveBase):
    def test_credential_only_for_accepted_and_signature_verifies(self):
        self.order()
        receipt = rr.issue_recognition_credential(self.store, self.state, "O1", by="archive")
        self.assertEqual(receipt["order_id"], "O1")
        self.assertTrue(rr.verify_recognition_credential(self.state, receipt))
        q = rr.query_receipt(self.store, self.state, receipt["receipt_id"])
        self.assertTrue(q["signature_valid"])
        self.assertFalse(q["signature_is_proof"])
        self.assertEqual(q["claimed_signer"], "甲")

    def test_no_credential_for_insufficient(self):
        self.order(order_id="O-B", card="CARD-1099")
        with self.assertRaises(StateError):
            rr.issue_recognition_credential(self.store, self.state, "O-B")


if __name__ == "__main__":
    unittest.main()
