from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from duty_tape.callback import (
    DELIVERED,
    HELD,
    NOT_TAKEN,
    AccessDenied,
    CallbackSwitchboard,
    DutyRosterAuthority,
    ExtensionBook,
    FrontDeskExport,
    IntakeDesk,
    NotEntitled,
    SelfServiceQuery,
    TellerView,
)
from duty_tape.protocol import artifact_records, build_artifact, dependency_pin, seal_artifact
from duty_tape.receiver import RecoveryTerminal
from duty_tape.sealer import TestSealer

SEALER = TestSealer()
WORKSPACE = Path(__file__).resolve().parents[1]
EXAMPLES = WORKSPACE / "examples"
NOW = "2026-11-27T08:00:00+00:00"


def _blob(*artifacts) -> bytes:
    return "".join(
        json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n"
        for art in artifacts
        for r in artifact_records(art)
    ).encode("utf-8")


def mount_duty(
    root: Path,
    *,
    duty_csv: str,
    batch: str,
    gen: int,
    contacts_csv: str,
) -> RecoveryTerminal:
    """Build and feed a consistent contacts/lockers/duty volume into ``root``."""
    contacts = build_artifact(
        batch=batch, kind="contacts", generation=gen, body=contacts_csv, issued_at=NOW
    )
    lockers = build_artifact(
        batch=batch,
        kind="lockers",
        generation=gen,
        body=(EXAMPLES / "new" / "lockers.csv").read_text(encoding="utf-8"),
        issued_at=NOW,
    )
    duty = build_artifact(
        batch=batch,
        kind="duty",
        generation=gen,
        body=duty_csv,
        issued_at=NOW,
        dependencies=[dependency_pin(lockers)],
    )
    for art in (contacts, lockers, duty):
        seal_artifact(art, SEALER)
    term = RecoveryTerminal(root, sealer=SEALER, clock=lambda: NOW)
    result = term.feed_bytes(_blob(contacts, lockers, duty))
    assert not result["rejected"], result["rejected"]
    return term


# pA and pB share both name and abbreviation "CA" but are different people.
# pA and pC are both entitled on the night shift; pB is the incoming successor.
CONTACTS_SAME_ABBR = """person_id,name,abbr
pA,Chen An,CA
pB,Chen An,CA
pC,Wang Yi,WY
"""

DUTY_TO_PA = """date,shift,person_id,locker_id
2026-11-27,day,pB,L2
2026-11-27,night,pA,L1
2026-11-27,night,pC,L1
"""

DUTY_TO_PB = """date,shift,person_id,locker_id
2026-11-27,day,pB,L2
2026-11-27,night,pB,L1
2026-11-27,night,pC,L1
"""


class CallbackTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.base = Path(self._tempdir.name)
        self.root = self.base / "terminal"
        self.cb_root = self.base / "callback"
        self.book = ExtensionBook(self.base / "extensions.json")

        self.book.register("pA", "ext-A1", label="甲's desk")
        self.book.verify("ext-A1")
        self.book.register("pB", "ext-B1", label="乙's mobile")
        self.book.verify("ext-B1")
        self.book.register("pC", "ext-C1", label="丙's desk")
        self.book.verify("ext-C1")

        self.term = mount_duty(
            self.root, duty_csv=DUTY_TO_PA, batch="B-SHIFT-1", gen=1,
            contacts_csv=CONTACTS_SAME_ABBR,
        )
        self.switch = self.wire()

    def tearDown(self) -> None:
        self._tempdir.cleanup()

    def wire(self) -> CallbackSwitchboard:
        term = RecoveryTerminal(self.root, sealer=SEALER, clock=lambda: NOW)
        return CallbackSwitchboard(
            self.cb_root, self.book, DutyRosterAuthority(term), clock=lambda: NOW
        )

    def mount_switch(self, duty_csv: str, gen: int) -> None:
        self.term = mount_duty(
            self.root, duty_csv=duty_csv, batch=f"B-SHIFT-{gen}", gen=gen,
            contacts_csv=CONTACTS_SAME_ABBR,
        )
        self.switch = self.wire()


class SameAbbreviationDeliveryTests(CallbackTestCase):
    def test_same_abbreviation_does_not_merge_people(self):
        from duty_tape.query import QueryEndpoint

        q = QueryEndpoint(self.root)
        self.assertEqual(q.abbreviation("pA")["abbreviation"], "CA")
        self.assertEqual(q.abbreviation("pB")["abbreviation"], "CA")
        self.assertNotEqual(
            q.abbreviation("pA")["person_id"], q.abbreviation("pB")["person_id"]
        )

    def test_delivery_goes_to_original_answerer_not_successor_after_switch(self):
        desk = IntakeDesk(self.switch)
        opened = self.switch.open_order(
            date="2026-11-27", shift="night", answerer_person_id="pA"
        )
        oid = opened["order"]["order_id"]
        cred = opened["credential"]

        # The new shift is verified and switched to pB for the same post.
        self.mount_switch(DUTY_TO_PB, gen=2)
        from duty_tape.query import QueryEndpoint

        night_roster = QueryEndpoint(self.root).duty_roster("2026-11-27")
        # pB can open its own duty business (it is on the switched night roster)...
        self.assertIn(
            ("pB", "night"), {(r["person_id"], r["shift"]) for r in night_roster}
        )

        # Material arrives; 甲 collects with 甲's own continuation credential.
        desk.accept(oid, description="customer supplement", received_from="front-desk")
        # 乙 cannot take on behalf: no credential -> stays at desk.
        self.assertEqual(desk.hand_over(oid, credential=None)["status"], HELD)
        with self.assertRaises(AccessDenied):
            desk.hand_over(oid, credential="not-甲's-proof")
        # No counterpart signature yet.
        self.assertIsNone(desk.private_receipt_for(oid))

        result = desk.hand_over(oid, credential=cred)
        self.assertEqual(result["status"], DELIVERED)
        self.assertEqual(result["private_receipt"]["received_by_person"], "pA")
        self.assertEqual(result["private_receipt"]["endpoint_id"], "ext-A1")

        status = SelfServiceQuery(self.switch).redeemable_status(
            oid, credential=cred, claim_note=opened["claim_note"]
        )
        self.assertTrue(status["available"])
        self.assertTrue(status["claimed"])
        self.assertEqual(status["original_answerer"], "pA")

    def test_front_desk_export_has_no_private_extension(self):
        opened = self.switch.open_order(
            date="2026-11-27", shift="night", answerer_person_id="pA"
        )
        oid = opened["order"]["order_id"]
        work_order = FrontDeskExport(self.switch).work_order(oid)
        blob = json.dumps(work_order, ensure_ascii=False)
        self.assertNotIn("ext-A1", blob)
        self.assertNotIn("endpoint", blob)
        self.assertIsNone(work_order["recipient_contact"])

    def test_status_is_not_redeemable_before_material_or_not_taken(self):
        opened = self.switch.open_order(
            date="2026-11-27", shift="night", answerer_person_id="pA"
        )
        oid = opened["order"]["order_id"]
        status = SelfServiceQuery(self.switch).redeemable_status(
            oid, credential=opened["credential"]
        )
        self.assertFalse(status["available"])
        self.assertEqual(status["state"], "pending")
        self.assertFalse(status["claimed"])

        self.switch.mark_not_taken(oid, by="intake-desk")
        status = SelfServiceQuery(self.switch).redeemable_status(
            oid, credential=opened["credential"]
        )
        self.assertTrue(status["available"])
        self.assertEqual(status["state"], NOT_TAKEN)
        self.assertFalse(status["claimed"])

    def test_unentitled_answerer_is_refused(self):
        with self.assertRaises(NotEntitled):
            self.switch.open_order(
                date="2026-11-27", shift="day", answerer_person_id="pA"
            )


class RosterFixedActualAnswererTests(CallbackTestCase):
    def test_same_fixed_roster_routes_to_whoever_actually_answered(self):
        opened_a = self.switch.open_order(
            date="2026-11-27", shift="night", answerer_person_id="pA"
        )
        # Roster unchanged; this call was actually picked up by pC.
        opened_c = self.switch.open_order(
            date="2026-11-27", shift="night", answerer_person_id="pC"
        )
        desk = IntakeDesk(self.switch)
        oid_c = opened_c["order"]["order_id"]
        desk.accept(oid_c, description="papers", received_from="front-desk")
        result = desk.hand_over(oid_c, credential=opened_c["credential"])
        self.assertEqual(result["status"], DELIVERED)
        self.assertEqual(result["private_receipt"]["endpoint_id"], "ext-C1")
        self.assertEqual(result["private_receipt"]["received_by_person"], "pC")

        # pC's credential does not open pA's order.
        oid_a = opened_a["order"]["order_id"]
        desk.accept(oid_a, description="a-papers", received_from="front-desk")
        with self.assertRaises(AccessDenied):
            desk.hand_over(oid_a, credential=opened_c["credential"])
        self.assertNotEqual(self.switch.order_record(oid_a)["status"], DELIVERED)

    def test_revoke_intake_endpoint_without_proof_holds_at_desk(self):
        opened = self.switch.open_order(
            date="2026-11-27", shift="night", answerer_person_id="pA"
        )
        oid = opened["order"]["order_id"]
        desk = IntakeDesk(self.switch)
        desk.accept(oid, description="supplement", received_from="front-desk")
        # Revoke the intake endpoint and give no valid continuation proof.
        self.switch.revoke_route(oid, reason="endpoint withdrawn")

        result = desk.hand_over(oid, credential=opened["credential"])
        self.assertEqual(result["status"], HELD)
        self.assertIsNone(result["private_receipt"])
        self.assertIsNone(desk.private_receipt_for(oid))

        status = SelfServiceQuery(self.switch).redeemable_status(
            oid, credential=opened["credential"], claim_note=opened["claim_note"]
        )
        self.assertFalse(status["available"])
        self.assertFalse(status["claimed"])
        self.assertEqual(status["original_answerer"], "pA")


class TwoOrdersSamePersonUnlinkableTests(CallbackTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.book.remove("ext-A1")
        self.book.register("pA", "ext-A-OLD", label="old handset")
        self.book.verify("ext-A-OLD")
        self.switch = self.wire()

        self.o1 = self.switch.open_order(
            date="2026-11-27", shift="night", answerer_person_id="pA"
        )
        self.o2 = self.switch.open_order(
            date="2026-11-27", shift="night", answerer_person_id="pA"
        )

        # Old device is scrapped; a legally verified new phone is registered.
        self.book.remove("ext-A-OLD")
        self.book.register("pA", "ext-A-NEW", label="new phone")
        self.book.verify("ext-A-NEW")

    def test_order_store_retains_no_identity(self):
        for opened in (self.o1, self.o2):
            record = self.switch.order_record(opened["order"]["order_id"])
            for forbidden in ("person_id", "name", "abbr", "abbreviation", "endpoint_id"):
                self.assertNotIn(forbidden, record)
        # The on-disk order store has no plaintext endpoint and no person link.
        raw = (self.cb_root / "orders.json").read_text(encoding="utf-8")
        for forbidden in ("ext-A", "person_id", "pA", "name", "abbr"):
            self.assertNotIn(forbidden, raw)

    def test_one_credential_retained_other_lost(self):
        desk = IntakeDesk(self.switch)
        oid1 = self.o1["order"]["order_id"]
        oid2 = self.o2["order"]["order_id"]

        desk.accept(oid1, description="old order supplement", received_from="front-desk")
        desk.accept(oid2, description="old order supplement", received_from="front-desk")

        # Old routes point at the scrapped endpoint: both hold at the desk.
        self.assertEqual(
            desk.hand_over(oid1, credential=self.o1["credential"])["status"], HELD
        )
        self.assertEqual(
            desk.hand_over(oid2, credential=self.o2["credential"])["status"], HELD
        )

        # Order 1: continuation credential kept -> legal re-route to new phone.
        self.switch.reroute_with_credential(
            oid1, credential=self.o1["credential"], new_endpoint_id="ext-A-NEW"
        )
        delivered = desk.hand_over(oid1, credential=self.o1["credential"])
        self.assertEqual(delivered["status"], DELIVERED)
        self.assertEqual(delivered["private_receipt"]["received_by_person"], "pA")

        # Order 2: credential truly lost -> cannot prove holding original; the
        # cross-order credential must not work either.
        with self.assertRaises(AccessDenied):
            self.switch.reroute_with_credential(
                oid2, credential=self.o1["credential"], new_endpoint_id="ext-A-NEW"
            )
        self.assertEqual(
            desk.hand_over(oid2, credential=self.o2["credential"])["status"], HELD
        )
        self.assertIsNone(desk.private_receipt_for(oid2))

    def test_teller_receipts_cannot_reconstruct_same_person(self):
        desk = IntakeDesk(self.switch)
        oid1 = self.o1["order"]["order_id"]
        oid2 = self.o2["order"]["order_id"]
        desk.accept(oid1, description="a", received_from="front-desk")
        desk.accept(oid2, description="b", received_from="front-desk")
        self.switch.reroute_with_credential(
            oid1, credential=self.o1["credential"], new_endpoint_id="ext-A-NEW"
        )
        desk.hand_over(oid1, credential=self.o1["credential"])
        desk.hand_over(oid2, credential=self.o2["credential"])  # held

        teller = TellerView(self.switch)
        r1 = teller.receipt(oid1)
        r2 = teller.receipt(oid2)
        self.assertEqual(r1["status"], "delivered")
        self.assertEqual(r2["status"], "held_at_desk")
        raw = json.loads((self.cb_root / "teller_receipts.json").read_text(encoding="utf-8"))
        blob = json.dumps(raw, ensure_ascii=False)
        for forbidden in ("person_id", "pA", "ext-A", "name", "abbr"):
            self.assertNotIn(forbidden, blob)
        verdict = teller.linkage(oid1, oid2)
        self.assertFalse(verdict["linked"])
        self.assertFalse(verdict["determinable"])


if __name__ == "__main__":
    unittest.main()
