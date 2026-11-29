from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from museum_update import controller, receiving as recv, transport
from museum_update.errors import TransportError
from museum_update.store import Store
from museum_update.transport import (
    BAG_ADMITTED,
    BAG_CONSUMED,
    BAG_SEALED_HOLD,
    BOX_JOINT_SEAL,
    CAP_BAG,
    CAP_BOX,
    FreightStore,
    PER_BAG_CHAIN,
    BagSpec,
)

ROOT = Path(__file__).resolve().parent.parent
MAIN_PKG = ROOT / "packages" / "gen6-main"
STANDBY_PKG = ROOT / "packages" / "gen6-standby"
SPARE_PKG = ROOT / "packages" / "gen6-spareslot"
GEN6_PKG = ROOT / "packages" / "gen6"
STAGING = ROOT / "staging"

CHASSIS_FILES = ["system/core.bin", "system/selftest.bin"]


class FreightTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.freight = FreightStore(Path(self.tmp.name) / "freight")
        self.freight.ensure_dirs()
        self.tstate = transport.initial_transport_state()
        self.rstate = recv.initial_receiving_state()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def save(self) -> None:
        self.freight.save_transport(self.tstate)
        self.freight.save_receiving(self.rstate)

    def register_world(
        self,
        *,
        route_a_stations: list[str] | None = None,
        route_b_stations: list[str] | None = None,
    ) -> None:
        transport.register_vehicle(self.freight, self.tstate, "VEH-1", "DEV-1", secret="test-secret-1")
        transport.register_station(self.freight, self.tstate, "S0", name="发运馆", capability=CAP_BAG)
        transport.register_station(self.freight, self.tstate, "S1", name="整箱接驳站", capability=CAP_BOX)
        transport.register_station(self.freight, self.tstate, "S2", name="分袋接驳站", capability=CAP_BAG)
        transport.register_route(
            self.freight, self.tstate, "ROUTE-BOX", route_a_stations or ["S1", "S2"]
        )
        transport.register_route(
            self.freight, self.tstate, "ROUTE-BAG", route_b_stations or ["S2", "S2"]
        )
        recv.register_location(self.freight, self.rstate, "Q-ONLY", note="夜到件唯一待验库位")

    def spec(self, bag_id: str, role: str, *, staging_group: str, package: Path, order_id: str,
             files: list[str]) -> BagSpec:
        return BagSpec(
            bag_id=bag_id,
            role=role,
            source_dir=STAGING / staging_group,
            approval_package=package,
            approval_order_id=order_id,
            files=files,
        )

    def run_legs(self, consignment_id: str) -> None:
        route = self.tstate["routes"][self.tstate["consignments"][consignment_id]["route_id"]]
        for _ in route["stations"]:
            transport.handoff(self.freight, self.tstate, consignment_id)
        transport.mark_arrived(self.freight, self.tstate, consignment_id)

    def eligible_bags(self, consignment_id: str) -> set[str]:
        result = transport.evaluate_arrival(self.tstate, consignment_id)
        return {b for b, d in result["bag_decisions"].items() if d["eligible"]}


class TransportRulesTests(FreightTestBase):
    def test_single_witness_device_cannot_serve_two_inflight_consignments(self):
        self.register_world()
        specs = [self.spec("BAG-H1", "chassis", staging_group="healthy", package=MAIN_PKG,
                           order_id="ORD-G6-MAIN", files=CHASSIS_FILES)]
        transport.ship_consignment(
            self.freight, self.tstate, consignment_id="C1", instrument_type=BOX_JOINT_SEAL,
            vehicle_id="VEH-1", route_id="ROUTE-BOX", bag_specs=specs,
        )
        with self.assertRaises(TransportError):
            transport.ship_consignment(
                self.freight, self.tstate, consignment_id="C2", instrument_type=BOX_JOINT_SEAL,
                vehicle_id="VEH-1", route_id="ROUTE-BOX", bag_specs=specs,
            )

    def test_per_bag_instrument_rejects_route_with_box_only_station(self):
        self.register_world()
        specs = [self.spec("BAG-H1", "chassis", staging_group="healthy", package=MAIN_PKG,
                           order_id="ORD-G6-MAIN", files=CHASSIS_FILES)]
        with self.assertRaises(TransportError):
            transport.ship_consignment(
                self.freight, self.tstate, consignment_id="C1", instrument_type=PER_BAG_CHAIN,
                vehicle_id="VEH-1", route_id="ROUTE-BOX", bag_specs=specs,
            )

    def test_box_seal_all_or_nothing_when_witness_withdrawn(self):
        self.register_world()
        specs = [
            self.spec("BAG-A1", "chassis", staging_group="friday-a", package=MAIN_PKG,
                      order_id="ORD-G6-MAIN", files=CHASSIS_FILES),
            self.spec("BAG-A2", "main_only", staging_group="friday-a", package=MAIN_PKG,
                      order_id="ORD-G6-MAIN", files=["components/main-console.pack"]),
        ]
        transport.ship_consignment(
            self.freight, self.tstate, consignment_id="BOX-A", instrument_type=BOX_JOINT_SEAL,
            vehicle_id="VEH-1", route_id="ROUTE-BOX", bag_specs=specs,
        )
        transport.handoff(self.freight, self.tstate, "BOX-A", withdraw_scope="box",
                          reason="模拟撤下一程整箱见证")
        transport.handoff(self.freight, self.tstate, "BOX-A")
        transport.mark_arrived(self.freight, self.tstate, "BOX-A")
        # Digests are still identical; nevertheless every bag loses eligibility.
        for bag in self.tstate["consignments"]["BOX-A"]["bags"]:
            digests = self.freight.digest_bag(bag["bag_id"], "in_transit", "BOX-A")
            from museum_update.security import set_digest
            self.assertEqual(set_digest(digests), bag["digest"])
        self.assertEqual(self.eligible_bags("BOX-A"), set())

    def test_per_bag_chain_admits_only_intact_subset(self):
        self.register_world()
        specs = [
            self.spec("BAG-B1", "chassis", staging_group="friday-b", package=SPARE_PKG,
                      order_id="ORD-G6-SPARESLOT", files=CHASSIS_FILES),
            self.spec("BAG-B2", "spare_only", staging_group="friday-b", package=SPARE_PKG,
                      order_id="ORD-G6-SPARESLOT", files=["components/spareslot.pack"]),
            self.spec("BAG-B3", "standby_only", staging_group="friday-b", package=STANDBY_PKG,
                      order_id="ORD-G6-STANDBY", files=["components/standby-io.pack"]),
        ]
        transport.ship_consignment(
            self.freight, self.tstate, consignment_id="SPLIT-B", instrument_type=PER_BAG_CHAIN,
            vehicle_id="VEH-1", route_id="ROUTE-BAG", bag_specs=specs,
        )
        transport.handoff(self.freight, self.tstate, "SPLIT-B", withdraw_scope="bag",
                          withdraw_bag_id="BAG-B3", reason="B3 失去保护见证")
        transport.handoff(self.freight, self.tstate, "SPLIT-B")
        transport.mark_arrived(self.freight, self.tstate, "SPLIT-B")
        self.assertEqual(self.eligible_bags("SPLIT-B"), {"BAG-B1", "BAG-B2"})

    def test_healthy_box_trip_fully_eligible(self):
        self.register_world()
        specs = [
            self.spec("BAG-H1", "chassis", staging_group="healthy", package=MAIN_PKG,
                      order_id="ORD-G6-MAIN", files=CHASSIS_FILES),
            self.spec("BAG-H2", "main_only", staging_group="healthy", package=MAIN_PKG,
                      order_id="ORD-G6-MAIN", files=["components/main-console.pack"]),
        ]
        transport.ship_consignment(
            self.freight, self.tstate, consignment_id="HEALTHY", instrument_type=BOX_JOINT_SEAL,
            vehicle_id="VEH-1", route_id="ROUTE-BOX", bag_specs=specs,
        )
        self.run_legs("HEALTHY")
        self.assertEqual(self.eligible_bags("HEALTHY"), {"BAG-H1", "BAG-H2"})

    def test_duplicate_role_on_same_vehicle_rejected(self):
        self.register_world()
        specs = [
            self.spec("BAG-B1", "chassis", staging_group="friday-b", package=SPARE_PKG,
                      order_id="ORD-G6-SPARESLOT", files=CHASSIS_FILES),
            self.spec("BAG-B2", "chassis", staging_group="friday-b", package=SPARE_PKG,
                      order_id="ORD-G6-SPARESLOT", files=CHASSIS_FILES),
        ]
        with self.assertRaises(TransportError):
            transport.ship_consignment(
                self.freight, self.tstate, consignment_id="DUP", instrument_type=PER_BAG_CHAIN,
                vehicle_id="VEH-1", route_id="ROUTE-BAG", bag_specs=specs,
            )


class ReceivingStoreTests(FreightTestBase):
    def _ship_split(self, consignment_id: str = "SPLIT") -> list[BagSpec]:
        specs = [
            self.spec("BAG-CHASSIS", "chassis", staging_group="trip-split", package=MAIN_PKG,
                      order_id="ORD-G6-MAIN", files=CHASSIS_FILES),
            self.spec("BAG-MAIN", "main_only", staging_group="trip-split", package=MAIN_PKG,
                      order_id="ORD-G6-MAIN", files=["components/main-console.pack"]),
            self.spec("BAG-STANDBY", "standby_only", staging_group="trip-split", package=STANDBY_PKG,
                      order_id="ORD-G6-STANDBY", files=["components/standby-io.pack"]),
        ]
        transport.ship_consignment(
            self.freight, self.tstate, consignment_id=consignment_id,
            instrument_type=PER_BAG_CHAIN, vehicle_id="VEH-1",
            route_id="ROUTE-BAG", bag_specs=specs,
        )
        self.run_legs(consignment_id)
        return specs

    def test_occupied_quarantine_location_blocks_direct_signoff(self):
        self.register_world()
        self._ship_split()
        recv.occupy_location(self.freight, self.rstate, "Q-ONLY", "OTHER-ORDER-9")
        record = recv.receive_consignment(
            self.freight, self.tstate, self.rstate, "SPLIT", quarantine_location="Q-ONLY"
        )
        self.assertTrue(record["held"])
        for bag in self.rstate["bags"].values():
            self.assertEqual(bag["status"], BAG_SEALED_HOLD)
            self.assertEqual(bag["disposition"], recv.LOCATION_BLOCKED)
        # Even an evidence-intact bag cannot be installed while blocked.
        with self.assertRaises(TransportError):
            recv.check_release_note(
                self.rstate, release_note_id="RN-X", consignment_id="SPLIT",
                bag_ids=["BAG-CHASSIS"], machine_id="M2",
            )
        # Freeing the location re-runs store rules; intact bags enter inventory.
        recv.release_location(self.freight, self.rstate, "Q-ONLY")
        recv.reprocess_after_location_release(self.freight, self.tstate, self.rstate, "SPLIT")
        self.assertEqual(self.rstate["bags"]["BAG-CHASSIS"]["status"], BAG_ADMITTED)

    def test_witness_gap_bag_sealed_while_healthy_subset_admitted(self):
        self.register_world()
        specs = [
            self.spec("BAG-B1", "chassis", staging_group="friday-b", package=SPARE_PKG,
                      order_id="ORD-G6-SPARESLOT", files=CHASSIS_FILES),
            self.spec("BAG-B2", "spare_only", staging_group="friday-b", package=SPARE_PKG,
                      order_id="ORD-G6-SPARESLOT", files=["components/spareslot.pack"]),
            self.spec("BAG-B3", "standby_only", staging_group="friday-b", package=STANDBY_PKG,
                      order_id="ORD-G6-STANDBY", files=["components/standby-io.pack"]),
        ]
        transport.ship_consignment(
            self.freight, self.tstate, consignment_id="SPLIT-B",
            instrument_type=PER_BAG_CHAIN, vehicle_id="VEH-1",
            route_id="ROUTE-BAG", bag_specs=specs,
        )
        transport.handoff(self.freight, self.tstate, "SPLIT-B", withdraw_scope="bag",
                          withdraw_bag_id="BAG-B3")
        transport.handoff(self.freight, self.tstate, "SPLIT-B")
        transport.mark_arrived(self.freight, self.tstate, "SPLIT-B")
        recv.receive_consignment(
            self.freight, self.tstate, self.rstate, "SPLIT-B", quarantine_location="Q-ONLY"
        )
        self.assertEqual(self.rstate["bags"]["BAG-B1"]["status"], BAG_ADMITTED)
        self.assertEqual(self.rstate["bags"]["BAG-B2"]["status"], BAG_ADMITTED)
        self.assertEqual(self.rstate["bags"]["BAG-B3"]["status"], BAG_SEALED_HOLD)


class ContractChassisTests(FreightTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.register_world()
        recv.register_assembly_rule(
            self.freight, self.rstate, "RULE-MAIN", machine_id="M2",
            required_roles=["chassis", "main_only"],
        )
        recv.register_assembly_rule(
            self.freight, self.rstate, "RULE-STANDBY", machine_id="M3",
            required_roles=["chassis", "standby_only"],
        )
        specs = [
            self.spec("BAG-CHASSIS", "chassis", staging_group="trip-split", package=MAIN_PKG,
                      order_id="ORD-G6-MAIN", files=CHASSIS_FILES),
            self.spec("BAG-MAIN", "main_only", staging_group="trip-split", package=MAIN_PKG,
                      order_id="ORD-G6-MAIN", files=["components/main-console.pack"]),
            self.spec("BAG-STANDBY", "standby_only", staging_group="trip-split", package=STANDBY_PKG,
                      order_id="ORD-G6-STANDBY", files=["components/standby-io.pack"]),
        ]
        transport.ship_consignment(
            self.freight, self.tstate, consignment_id="SPLIT",
            instrument_type=PER_BAG_CHAIN, vehicle_id="VEH-1",
            route_id="ROUTE-BAG", bag_specs=specs,
        )
        self.run_legs("SPLIT")
        recv.receive_consignment(
            self.freight, self.tstate, self.rstate, "SPLIT", quarantine_location="Q-ONLY"
        )
        recv.book_contract(
            self.freight, self.rstate, contract_id="K-MAIN", customer="主机客户",
            machine_id="M2", assembly_rule_id="RULE-MAIN",
            expected_roles=["chassis", "main_only"],
        )
        recv.book_contract(
            self.freight, self.rstate, contract_id="K-STANDBY", customer="备用机客户",
            machine_id="M3", assembly_rule_id="RULE-STANDBY",
            expected_roles=["chassis", "standby_only"],
        )

    def test_two_candidate_receipts_are_legal_but_lock_nothing(self):
        self.assertEqual(self.rstate["contracts"]["K-MAIN"]["status"], "candidate")
        self.assertTrue(self.rstate["contracts"]["K-MAIN"]["candidate_locks_nothing"])
        self.assertEqual(self.rstate["bags"]["BAG-CHASSIS"]["status"], BAG_ADMITTED)

    def test_designation_locks_chassis_and_blocks_second_contract(self):
        recv.designate_combination(
            self.freight, self.tstate, self.rstate,
            contract_id="K-MAIN", consignment_id="SPLIT",
            bag_ids=["BAG-CHASSIS", "BAG-MAIN"],
        )
        with self.assertRaises(TransportError):
            recv.designate_combination(
                self.freight, self.tstate, self.rstate,
                contract_id="K-STANDBY", consignment_id="SPLIT",
                bag_ids=["BAG-CHASSIS", "BAG-STANDBY"],
            )

    def test_failed_trial_releases_chassis_for_other_contract(self):
        recv.designate_combination(
            self.freight, self.tstate, self.rstate,
            contract_id="K-MAIN", consignment_id="SPLIT",
            bag_ids=["BAG-CHASSIS", "BAG-MAIN"],
        )
        # Simulate the real controller flow: installation moves the contract
        # to "installed" before the (failing) trial happens.
        recv.check_release_note(
            self.rstate, release_note_id="RN-M", consignment_id="SPLIT",
            bag_ids=["BAG-CHASSIS", "BAG-MAIN"], machine_id="M2", contract_id="K-MAIN",
        )
        recv.register_installation(
            self.freight, self.rstate, release_note_id="RN-M", contract_id="K-MAIN",
            consignment_id="SPLIT", bag_ids=["BAG-CHASSIS", "BAG-MAIN"],
            machine_id="M2", order_id="TICKET-M",
        )
        self.assertEqual(self.rstate["contracts"]["K-MAIN"]["status"], "installed")
        recv.release_designation_after_failed_trial(self.freight, self.rstate, "K-MAIN")
        self.assertEqual(self.rstate["bags"]["BAG-CHASSIS"]["status"], BAG_ADMITTED)
        recv.designate_combination(
            self.freight, self.tstate, self.rstate,
            contract_id="K-STANDBY", consignment_id="SPLIT",
            bag_ids=["BAG-CHASSIS", "BAG-STANDBY"],
        )

    def test_signed_off_contract_cannot_be_voided_and_chassis_not_reissuable(self):
        recv.designate_combination(
            self.freight, self.tstate, self.rstate,
            contract_id="K-MAIN", consignment_id="SPLIT",
            bag_ids=["BAG-CHASSIS", "BAG-MAIN"],
        )
        recv.check_release_note(
            self.rstate, release_note_id="RN-1", consignment_id="SPLIT",
            bag_ids=["BAG-CHASSIS", "BAG-MAIN"], machine_id="M2", contract_id="K-MAIN",
        )
        recv.register_installation(
            self.freight, self.rstate, release_note_id="RN-1", contract_id="K-MAIN",
            consignment_id="SPLIT", bag_ids=["BAG-CHASSIS", "BAG-MAIN"],
            machine_id="M2", order_id="TICKET-MAIN",
        )
        recv.signoff(self.freight, self.rstate, release_note_id="RN-1")
        self.assertEqual(self.rstate["bags"]["BAG-CHASSIS"]["status"], BAG_CONSUMED)
        with self.assertRaises(TransportError):
            recv.void_contract(self.freight, self.rstate, "K-MAIN", reason="试图抹合同")
        with self.assertRaises(TransportError):
            recv.check_release_note(
                self.rstate, release_note_id="RN-2", consignment_id="SPLIT",
                bag_ids=["BAG-CHASSIS", "BAG-STANDBY"], machine_id="M3",
                contract_id="K-STANDBY",
            )

    def test_box_joint_designation_cannot_be_split_by_later_inspection(self):
        # Build a separate box consignment sealed under joint responsibility
        # naming K-MAIN; the other contract's clean inspection cannot split it.
        box_specs = [
            self.spec("BAG-H1", "chassis", staging_group="healthy", package=MAIN_PKG,
                      order_id="ORD-G6-MAIN", files=CHASSIS_FILES),
            self.spec("BAG-H2", "main_only", staging_group="healthy", package=MAIN_PKG,
                      order_id="ORD-G6-MAIN", files=["components/main-console.pack"]),
            self.spec("BAG-H3", "standby_only", staging_group="healthy", package=STANDBY_PKG,
                      order_id="ORD-G6-STANDBY", files=["components/standby-io.pack"]),
        ]
        transport.ship_consignment(
            self.freight, self.tstate, consignment_id="BOX-JOINT",
            instrument_type=BOX_JOINT_SEAL, vehicle_id="VEH-1", route_id="ROUTE-BOX",
            bag_specs=box_specs,
            seal_designation={"contract_id": "K-MAIN", "bag_ids": [s.bag_id for s in box_specs]},
        )
        self.run_legs("BOX-JOINT")
        recv.receive_consignment(
            self.freight, self.tstate, self.rstate, "BOX-JOINT", quarantine_location="Q-ONLY"
        )
        with self.assertRaises(TransportError):
            recv.designate_combination(
                self.freight, self.tstate, self.rstate,
                contract_id="K-STANDBY", consignment_id="BOX-JOINT",
                bag_ids=["BAG-H1", "BAG-H3"],
            )
        # The named museum keeps full joint-responsibility install rights;
        # the box claim uses the full sealed bag set, not a role-exact subset.
        recv.designate_combination(
            self.freight, self.tstate, self.rstate,
            contract_id="K-MAIN", consignment_id="BOX-JOINT",
            bag_ids=["BAG-H1", "BAG-H2", "BAG-H3"],
        )
        self.assertEqual(self.rstate["contracts"]["K-MAIN"]["status"], "designated")


class ControllerInstallGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "ctl"
        self.freight_dir = Path(self.tmp.name) / "freight"
        self.store = Store(self.state_dir)
        self.freight = FreightStore(self.freight_dir)
        self.freight.ensure_dirs()
        self.ctl = controller.initialize_state(self.store, force=True, package_dir=GEN6_PKG)
        self.tstate = transport.initial_transport_state()
        self.rstate = recv.initial_receiving_state()
        transport.register_vehicle(self.freight, self.tstate, "VEH-1", "DEV-1", secret="secret")
        transport.register_station(self.freight, self.tstate, "S2", name="分袋站", capability=CAP_BAG)
        transport.register_route(self.freight, self.tstate, "R1", ["S2", "S2"])
        recv.register_location(self.freight, self.rstate, "Q-ONLY")
        recv.register_assembly_rule(
            self.freight, self.rstate, "RULE-MAIN", machine_id="M2",
            required_roles=["chassis", "main_only"],
        )
        specs = [
            BagSpec("BAG-CHASSIS", "chassis", STAGING / "trip-split", MAIN_PKG,
                    "ORD-G6-MAIN", CHASSIS_FILES),
            BagSpec("BAG-MAIN", "main_only", STAGING / "trip-split", MAIN_PKG,
                    "ORD-G6-MAIN", ["components/main-console.pack"]),
        ]
        transport.ship_consignment(
            self.freight, self.tstate, consignment_id="SPLIT",
            instrument_type=PER_BAG_CHAIN, vehicle_id="VEH-1", route_id="R1", bag_specs=specs,
        )
        for _ in self.tstate["routes"]["R1"]["stations"]:
            transport.handoff(self.freight, self.tstate, "SPLIT")
        transport.mark_arrived(self.freight, self.tstate, "SPLIT")
        recv.receive_consignment(self.freight, self.tstate, self.rstate, "SPLIT",
                                 quarantine_location="Q-ONLY")
        recv.book_contract(
            self.freight, self.rstate, contract_id="K-MAIN", customer="主机客户",
            machine_id="M2", assembly_rule_id="RULE-MAIN",
            expected_roles=["chassis", "main_only"],
        )
        recv.designate_combination(
            self.freight, self.tstate, self.rstate, contract_id="K-MAIN",
            consignment_id="SPLIT", bag_ids=["BAG-CHASSIS", "BAG-MAIN"],
        )
        self.freight.save_transport(self.tstate)
        self.freight.save_receiving(self.rstate)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _order(self, release_note: dict | None) -> dict:
        order = {
            "order_id": "TICKET-M2-FREIGHT",
            "package_order_id": "ORD-G6-001",
            "machine": "M2",
            "package": str(GEN6_PKG),
            "target_slot": "b",
        }
        if release_note is not None:
            order["release_note"] = release_note
        return order

    def test_install_without_valid_release_note_is_rejected(self):
        bad_note = {
            "release_note_id": "RN-BAD",
            "freight_state_dir": str(self.freight_dir),
            "consignment_id": "SPLIT",
            "bag_ids": ["BAG-CHASSIS", "BAG-MAIN"],
            "contract_id": "K-MAIN",
        }
        # Tamper with the designated contract so the gate must fail.
        self.rstate["contracts"]["K-MAIN"]["status"] = "candidate"
        self.freight.save_receiving(self.rstate)
        with self.assertRaises(TransportError):
            controller.install_order(self.store, self.ctl, self._order(bad_note))
        self.assertNotIn("b", self.store.load()["machines"]["M2"]["slots"])

    def test_full_install_boot_signoff_consumes_bags(self):
        note = {
            "release_note_id": "RN-1",
            "freight_state_dir": str(self.freight_dir),
            "consignment_id": "SPLIT",
            "bag_ids": ["BAG-CHASSIS", "BAG-MAIN"],
            "contract_id": "K-MAIN",
        }
        controller.install_order(self.store, self.ctl, self._order(note))
        outcome = controller.boot_machine(self.store, self.ctl, "M2", "pass")
        self.assertFalse(outcome["blocked"])
        rstate = json.loads(self.freight.receiving_path.read_text(encoding="utf-8"))
        recv.signoff(self.freight, rstate, release_note_id="RN-1")
        self.assertEqual(rstate["bags"]["BAG-CHASSIS"]["status"], BAG_CONSUMED)
        self.assertEqual(rstate["contracts"]["K-MAIN"]["status"], "signed_off")

    def test_sealed_bag_cannot_back_an_install_even_though_digests_match(self):
        # A second consignment with a withdrawn per-bag witness: bytes match
        # but the bag is sealed on arrival and must fail the install gate.
        specs = [
            BagSpec("BAG-B1", "chassis", STAGING / "friday-b", SPARE_PKG,
                    "ORD-G6-SPARESLOT", CHASSIS_FILES),
            BagSpec("BAG-B2", "spare_only", STAGING / "friday-b", SPARE_PKG,
                    "ORD-G6-SPARESLOT", ["components/spareslot.pack"]),
        ]
        transport.ship_consignment(
            self.freight, self.tstate, consignment_id="SPLIT2",
            instrument_type=PER_BAG_CHAIN, vehicle_id="VEH-1", route_id="R1", bag_specs=specs,
        )
        # Device is free only after first consignment arrived; mark consumed
        # statuses don't matter for the device since SPLIT already arrived.
        transport.handoff(self.freight, self.tstate, "SPLIT2", withdraw_scope="bag",
                          withdraw_bag_id="BAG-B1")
        transport.handoff(self.freight, self.tstate, "SPLIT2")
        transport.mark_arrived(self.freight, self.tstate, "SPLIT2")
        recv.receive_consignment(self.freight, self.tstate, self.rstate, "SPLIT2",
                                 quarantine_location="Q-ONLY")
        self.freight.save_receiving(self.rstate)
        note = {
            "release_note_id": "RN-SEALED",
            "freight_state_dir": str(self.freight_dir),
            "consignment_id": "SPLIT2",
            "bag_ids": ["BAG-B1"],
        }
        with self.assertRaises(TransportError):
            controller.install_order(self.store, self.ctl, self._order(note))


if __name__ == "__main__":
    unittest.main()
