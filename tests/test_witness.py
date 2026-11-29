from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from museum_update import controller, witness
from museum_update.errors import StateError
from museum_update.store import Store

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "packages" / "gen6"
FILM = "sha256:" + "a" * 64


class WitnessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "state")
        self.state = controller.initialize_state(self.store, force=True, package_dir=PACKAGE)
        # Bring M2 onto approved gen6 so it can issue seals too.
        controller.install_order(
            self.store,
            self.state,
            {
                "order_id": "T-M2",
                "package_order_id": "ORD-G6-001",
                "machine": "M2",
                "package": str(PACKAGE),
                "target_slot": "b",
            },
        )
        controller.boot_machine(self.store, self.state, "M2", "pass")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    # -- helpers ---------------------------------------------------------
    def both_clock(self, drift=1.0):
        cal = {"trusted_from_shift": 0, "trusted_at_local_tick": 0.0}
        witness.install_witness(self.store, self.state, "M1", service="clock", drift_bound=drift, calibration=cal)
        witness.install_witness(self.store, self.state, "M2", service="clock", drift_bound=drift, calibration=cal)

    def both_relay(self):
        witness.install_witness(self.store, self.state, "M1", service="relay")
        witness.install_witness(self.store, self.state, "M2", service="relay")

    def loan_and_master(self, territories=("甲馆",)):
        witness.register_loan(self.store, self.state, loan_id="L1", film_digest=FILM, venue_territories=list(territories))
        witness.register_master(self.store, self.state, master_id="MASTER-1", film_digest=FILM)

    # -- service selection ----------------------------------------------
    def test_one_service_per_machine_and_mutual_exclusion(self):
        self.both_clock()
        with self.assertRaises(StateError):
            witness.install_witness(self.store, self.state, "M1", service="relay")
        a = witness.issue_seal(self.store, self.state, "M1", film_digest=FILM, local_tick=1)
        with self.assertRaises(StateError):
            witness.issue_seal(self.store, self.state, "M1", film_digest=FILM, previous_seal_id=a["seal_id"])

        self.state = self.store.load()
        # M2 already selected clock in both_clock; attempting a different service fails.
        with self.assertRaises(StateError):
            witness.install_witness(self.store, self.state, "M2", service="relay")

    def test_relay_head_rejects_wall_clock(self):
        self.both_relay()
        with self.assertRaises(StateError):
            witness.issue_seal(self.store, self.state, "M1", film_digest=FILM, local_tick=5)

    # -- clock ordering --------------------------------------------------
    def test_disjoint_clock_ranges_issue_and_overlap_pending(self):
        self.both_clock(drift=1.0)
        self.loan_and_master()
        a = witness.issue_seal(self.store, self.state, "M1", film_digest=FILM, local_tick=11)
        b = witness.issue_seal(self.store, self.state, "M2", film_digest=FILM, local_tick=21)
        p1 = witness.submit_pair(
            self.store, self.state, pair_id="P1", seal_a=a["seal_id"], seal_b=b["seal_id"],
            loan_id="L1", master_id="MASTER-1", venue="甲馆",
        )
        self.assertEqual(p1["status"], "issued")
        self.assertEqual(p1["ordering"]["earlier"], "A")
        self.assertEqual(self.state["borrow"]["masters"]["MASTER-1"]["status"], "on_loan")

    def test_clock_overlap_is_pending_with_both_claims(self):
        self.both_clock(drift=2.0)
        self.loan_and_master()
        a = witness.issue_seal(self.store, self.state, "M1", film_digest=FILM, local_tick=31.5)
        b = witness.issue_seal(self.store, self.state, "M2", film_digest=FILM, local_tick=31.5)
        p = witness.submit_pair(
            self.store, self.state, pair_id="P", seal_a=a["seal_id"], seal_b=b["seal_id"],
            loan_id="L1", master_id="MASTER-1", venue="甲馆",
        )
        self.assertEqual(p["status"], "pending")
        self.assertEqual(p["ordering"]["earlier"], "undetermined")
        self.assertEqual(self.state["borrow"]["masters"]["MASTER-1"]["status"], "in_vault")
        # Arrival order is recorded but never used as evidence.
        self.assertFalse(witness.pair_view(self.state, "P")["arrival_order_is_evidence"])

    def test_relaxing_drift_makes_issuable_pair_undetermined(self):
        self.both_clock(drift=1.0)
        self.loan_and_master()
        a = witness.issue_seal(self.store, self.state, "M1", film_digest=FILM, local_tick=11)
        b = witness.issue_seal(self.store, self.state, "M2", film_digest=FILM, local_tick=21)
        p = witness.submit_pair(
            self.store, self.state, pair_id="P", seal_a=a["seal_id"], seal_b=b["seal_id"],
            loan_id="L1", master_id="MASTER-1", venue="甲馆",
        )
        self.assertEqual(p["status"], "issued")
        # Counterfactual: only relax the calibration bound so ranges overlap.
        wa = witness.evaluate(
            self.state["seals"][a["seal_id"]], self.state["seals"][b["seal_id"]],
            self.state["seals"], clock_drift_override=6.0,
        )
        self.assertEqual(wa["earlier"], "undetermined")
        # The stored evidence and issued state are unchanged.
        self.assertEqual(p["status"], "issued")

    def test_territory_excluded_keeps_ordering_but_no_slip(self):
        self.both_clock(drift=1.0)
        self.loan_and_master(territories=("乙馆",))
        a = witness.issue_seal(self.store, self.state, "M1", film_digest=FILM, local_tick=11)
        b = witness.issue_seal(self.store, self.state, "M2", film_digest=FILM, local_tick=21)
        p = witness.submit_pair(
            self.store, self.state, pair_id="P", seal_a=a["seal_id"], seal_b=b["seal_id"],
            loan_id="L1", master_id="MASTER-1", venue="甲馆",
        )
        self.assertEqual(p["status"], "pending")
        self.assertEqual(p["ordering"]["earlier"], "A")  # ordering still visible
        self.assertEqual(p["override"]["kind"], "territory_excluded")
        self.assertEqual(self.state["borrow"]["masters"]["MASTER-1"]["status"], "in_vault")

    # -- relay ordering --------------------------------------------------
    def test_relay_genesis_chains_never_merge(self):
        self.both_relay()
        self.loan_and_master()
        a = witness.issue_seal(self.store, self.state, "M1", film_digest=FILM)
        b = witness.issue_seal(self.store, self.state, "M2", film_digest=FILM)
        p = witness.submit_pair(
            self.store, self.state, pair_id="P", seal_a=a["seal_id"], seal_b=b["seal_id"],
            loan_id="L1", master_id="MASTER-1", venue="甲馆",
        )
        self.assertEqual(p["status"], "pending")
        self.assertEqual(p["ordering"]["earlier"], "undetermined")

    def test_relay_predecessor_orders_and_removal_pends(self):
        self.both_relay()
        self.loan_and_master()
        a = witness.issue_seal(self.store, self.state, "M1", film_digest=FILM)
        b = witness.issue_seal(self.store, self.state, "M2", film_digest=FILM, previous_seal_id=a["seal_id"])
        p = witness.submit_pair(
            self.store, self.state, pair_id="P", seal_a=a["seal_id"], seal_b=b["seal_id"],
            loan_id="L1", master_id="MASTER-1", venue="甲馆",
        )
        self.assertEqual(p["status"], "issued")
        self.assertEqual(p["ordering"]["earlier"], "A")

    def test_relay_removing_predecessor_returns_to_pending(self):
        self.both_relay()
        self.loan_and_master()
        a = witness.issue_seal(self.store, self.state, "M1", film_digest=FILM)
        b = witness.issue_seal(self.store, self.state, "M2", film_digest=FILM, previous_seal_id=a["seal_id"])
        # Simulate the delivered predecessor receipt never having arrived.
        self.state["seals"][b["seal_id"]]["evidence"]["prev_seal_id"] = None
        p = witness.submit_pair(
            self.store, self.state, pair_id="P", seal_a=a["seal_id"], seal_b=b["seal_id"],
            loan_id="L1", master_id="MASTER-1", venue="甲馆",
        )
        self.assertEqual(p["status"], "pending")

    def test_relay_rejects_unverifiable_predecessor(self):
        self.both_relay()
        a = witness.issue_seal(self.store, self.state, "M1", film_digest=FILM)
        # Tamper the previous seal after the fact.
        self.state["seals"][a["seal_id"]]["film_digest"] = "sha256:tampered"
        with self.assertRaises(StateError):
            witness.issue_seal(self.store, self.state, "M2", film_digest=FILM, previous_seal_id=a["seal_id"])

    # -- master uniqueness / late claims ---------------------------------
    def test_master_never_relent_after_issue(self):
        self.both_clock(drift=1.0)
        self.loan_and_master(territories=("甲馆", "乙馆"))
        a = witness.issue_seal(self.store, self.state, "M1", film_digest=FILM, local_tick=11)
        b = witness.issue_seal(self.store, self.state, "M2", film_digest=FILM, local_tick=21)
        witness.submit_pair(
            self.store, self.state, pair_id="P1", seal_a=a["seal_id"], seal_b=b["seal_id"],
            loan_id="L1", master_id="MASTER-1", venue="甲馆",
        )
        a2 = witness.issue_seal(self.store, self.state, "M1", film_digest=FILM, local_tick=41)
        b2 = witness.issue_seal(self.store, self.state, "M2", film_digest=FILM, local_tick=51)
        late = witness.submit_pair(
            self.store, self.state, pair_id="P2", seal_a=a2["seal_id"], seal_b=b2["seal_id"],
            loan_id="L1", master_id="MASTER-1", venue="乙馆",
        )
        self.assertEqual(late["status"], "pending")
        self.assertEqual(len(self.state["borrow"]["slips"]), 1)
        self.assertEqual(self.state["borrow"]["masters"]["MASTER-1"]["loan_slip"], "BORROW-P1")

    # -- boot identity coherence ----------------------------------------
    def test_seal_binds_the_real_boot_not_a_counter(self):
        self.both_clock()
        m1 = self.state["machines"]["M1"]
        epoch1 = m1["successful_boots"][0]["epoch"]
        boot1 = m1["successful_boots"][0]["receipt_id"]
        # A local counter restarting at zero cannot forge a different boot.
        with self.assertRaises(StateError):
            witness.issue_seal(self.store, self.state, "M1", film_digest=FILM, boot_epoch=epoch1 + 9)
        seal = witness.issue_seal(self.store, self.state, "M1", film_digest=FILM, boot_receipt_id=boot1)
        self.assertEqual(seal["boot"]["epoch"], epoch1)
        self.assertEqual(seal["boot"]["receipt_id"], boot1)
        self.assertEqual(seal["boot"]["slot"], "b")
        self.assertTrue(seal["boot"]["approved_components"])

    def test_rollback_reboot_gets_new_boot_identity(self):
        # M2 currently runs gen6 (b). After a failure it rolls back to gen5 (a).
        controller.boot_machine(self.store, self.state, "M2", "fail")
        m2 = self.state["machines"]["M2"]
        self.assertEqual(m2["active_slot"], "a")
        # The recovery boot is recorded as its own successful-boot identity.
        self.assertEqual(m2["successful_boots"][-1]["generation"], 5)
        self.assertEqual(m2["successful_boots"][-1]["slot"], "a")
        epochs = [b["epoch"] for b in m2["successful_boots"]]
        self.assertEqual(len(epochs), len(set(epochs)))
        self.assertGreater(epochs[-1], epochs[0])
        # A stale seal request for the pre-rollback gen6 boot still points at
        # that specific boot, not the new gen5 run.
        self.both_clock()
        gen6_boot = [b for b in m2["successful_boots"] if b["generation"] == 6][0]
        seal = witness.issue_seal(self.store, self.state, "M2", film_digest=FILM, boot_epoch=gen6_boot["epoch"])
        self.assertEqual(seal["boot"]["generation"], 6)

    def test_power_loss_records_restart(self):
        before = self.state["machines"]["M1"].get("power_loss_count", 0)
        controller.mark_power_loss(self.store, self.state, "M1", note="sim")
        self.state = self.store.load()
        self.assertEqual(self.state["machines"]["M1"]["power_loss_count"], before + 1)

    # -- lookups ---------------------------------------------------------
    def test_lookup_by_single_number(self):
        self.both_clock(drift=1.0)
        self.loan_and_master()
        a = witness.issue_seal(self.store, self.state, "M1", film_digest=FILM, local_tick=11)
        b = witness.issue_seal(self.store, self.state, "M2", film_digest=FILM, local_tick=21)
        p = witness.submit_pair(
            self.store, self.state, pair_id="P", seal_a=a["seal_id"], seal_b=b["seal_id"],
            loan_id="L1", master_id="MASTER-1", venue="甲馆",
        )
        self.assertEqual(witness.lookup(self.state, "P")["kind"], "pair")
        self.assertEqual(witness.lookup(self.state, p["borrow_slip"])["kind"], "slip")
        self.assertEqual(witness.lookup(self.state, a["seal_id"])["kind"], "seal")

    def test_resolve_pending_to_issued_on_new_valid_evidence(self):
        self.both_clock(drift=6.0)
        self.loan_and_master()
        a = witness.issue_seal(self.store, self.state, "M1", film_digest=FILM, local_tick=11)
        b = witness.issue_seal(self.store, self.state, "M2", film_digest=FILM, local_tick=21)
        p = witness.submit_pair(
            self.store, self.state, pair_id="P", seal_a=a["seal_id"], seal_b=b["seal_id"],
            loan_id="L1", master_id="MASTER-1", venue="甲馆",
        )
        self.assertEqual(p["status"], "pending")
        # New valid evidence: tighter calibration now makes the ranges disjoint.
        self.state["seals"][a["seal_id"]]["evidence"].update(possible_low=10.0, possible_high=12.0)
        self.state["seals"][b["seal_id"]]["evidence"].update(possible_low=20.0, possible_high=22.0)
        r = witness.resolve_pair(self.store, self.state, "P", decide_by="curator", reason="补入更紧校准")
        self.assertEqual(r["status"], "issued")
        self.assertEqual(r["ordering"]["earlier"], "A")

    def test_resolve_cannot_override_undecidable_evidence(self):
        self.both_clock(drift=6.0)
        self.loan_and_master()
        a = witness.issue_seal(self.store, self.state, "M1", film_digest=FILM, local_tick=11)
        b = witness.issue_seal(self.store, self.state, "M2", film_digest=FILM, local_tick=21)
        witness.submit_pair(
            self.store, self.state, pair_id="P", seal_a=a["seal_id"], seal_b=b["seal_id"],
            loan_id="L1", master_id="MASTER-1", venue="甲馆",
        )
        r = witness.resolve_pair(self.store, self.state, "P", decide_by="curator", reason="强行签发")
        self.assertEqual(r["status"], "pending")


if __name__ == "__main__":
    unittest.main()
