from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from subtitle_studio import FontStudio  # noqa: E402
from subtitle_studio.errors import (  # noqa: E402
    DeliveryBlockedError,
    GranularityError,
    IndivisibleProductError,
    InvalidIssuanceState,
    OneSealPerWindowError,
    UnsignedIssuanceError,
    WitnessMismatchError,
)
from subtitle_studio.fulfilment import FulfilmentOffice  # noqa: E402
from subtitle_studio.issuance import (  # noqa: E402
    SEGMENT,
    SEGMENTABLE,
    WHOLE_PAGE,
    WHOLE_SET_SIGNED,
    Cabinet,
    Hall,
    IssuanceOffice,
    ProviderRegistry,
    RevocationRegistry,
)

PACKAGES = ROOT / "packages"


class IssuanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.studio = FontStudio(store_dir=self.tmp.name)
        self.studio.import_path(PACKAGES / "fangyuan.json")
        self.studio.import_path(PACKAGES / "gewu.json")
        self.office = IssuanceOffice(self.studio)
        self.fulfil = FulfilmentOffice(self.office)
        self.hall = Hall("hall", "loc", allowed_granularities=frozenset({SEGMENT, WHOLE_PAGE}))
        self.cabinet = Cabinet("cab", self.studio, self.hall)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _fab(self, text: str, *, package: str = "gewu", line_width: int = 16):
        lock = self.studio.lock_layout(text, package_id=package, line_width=line_width)
        return self.office.fabricate(lock["lock_id"])

    # -- fabrication evidence --

    def test_used_and_spare_are_real_not_labelled(self) -> None:
        fab = self._fab("永", line_width=16)
        self.assertIn("yong_wide2", fab.primitives_used)
        self.assertEqual(fab.spare_primitives, ("yong_narrow2",))
        self.assertTrue(self.office.verify_fabrication(fab)["valid"])

    def test_not_used_claim_requires_real_trace(self) -> None:
        fab = self._fab("启明")
        cred = self.office.issue_segment(fab, segment_id="s1")
        # True claim about an absent primitive.
        proof = self.office.assert_primitive_not_used(cred, "yong2")
        self.assertEqual(proof["verified_by"], "fresh_execution_trace")
        # False claim about a used primitive is rejected.
        with self.assertRaises(Exception):
            self.office.assert_primitive_not_used(cred, "qi2")

    def test_branch_selected_vs_spare_distinguished(self) -> None:
        wide = self._fab("永", line_width=16)
        narrow = self._fab("永", line_width=15)
        self.assertEqual(wide.branch_for("永")["selected_case"], 1)
        self.assertEqual(narrow.branch_for("永")["selected_case"], 0)
        self.assertIn("yong_wide2", wide.primitives_used)
        self.assertNotIn("yong_narrow2", wide.primitives_used)
        self.assertIn("yong_narrow2", narrow.primitives_used)

    def test_tampered_fabrication_evidence_is_rejected(self) -> None:
        import dataclasses

        fab = self._fab("永", line_width=16)
        tampered = dataclasses.replace(fab, primitives_used=("yong2", "yong_narrow2"))
        with self.assertRaises(WitnessMismatchError):
            self.office.verify_fabrication(tampered)

    # -- provider granularity --

    def test_whole_set_provider_cannot_split(self) -> None:
        fab = self._fab("启明", package="fangyuan")
        with self.assertRaises(IndivisibleProductError):
            self.office.issue_segment(fab, segment_id="x")

    def test_whole_set_requires_signature_and_binds_complete_terms(self) -> None:
        fab = self._fab("启明", package="fangyuan")
        with self.assertRaises(UnsignedIssuanceError):
            self.office.issue_whole([fab])
        cred = self.office.issue_whole([fab], signature="sig")
        self.assertEqual(cred.terms["scope"], "complete_signed_set")
        self.assertTrue(cred.terms["indivisible"])
        self.assertIn("qi", cred.terms["primitive_ids"])

    def test_segmentable_provider_allows_segment(self) -> None:
        fab = self._fab("永")
        cred = self.office.issue_segment(fab, segment_id="s1")
        self.assertEqual(cred.kind, SEGMENT)
        self.assertEqual(cred.provider_mode, SEGMENTABLE)

    def test_geometry_can_be_reconfigured_by_acceptor(self) -> None:
        providers = ProviderRegistry({"gewu": WHOLE_SET_SIGNED})
        office = IssuanceOffice(self.studio, providers=providers)
        fab = office.fabricate(self.studio.lock_layout("永", package_id="gewu")["lock_id"])
        with self.assertRaises(IndivisibleProductError):
            office.issue_segment(fab, segment_id="s1")
        # Restore and confirm the split works again.
        providers.register("gewu", SEGMENTABLE)
        office.issue_segment(fab, segment_id="s1")

    # -- revocation --

    def test_seal_before_revocation_cannot_deliver_after(self) -> None:
        order = self._order()
        # Cut a seal for segment 2 BEFORE revoking.
        self.fulfil.cut_seal(order.order_id, "s2", cabinet=self.cabinet)
        self.office.revocations.revoke("gewu", "yong_wide2")
        result = self.fulfil.pickup(order.order_id, "s2", cabinet=self.cabinet)
        self.assertFalse(result["delivered"])
        self.assertEqual(result["reason"], "revoked_stroke")

    def test_backorder_blocks_viewing_until_restored(self) -> None:
        order = self._order()
        self.office.revocations.revoke("gewu", "yong_wide2")
        res = self.fulfil.pickup(order.order_id, "s2", cabinet=self.cabinet)
        self.assertTrue(res["backorder"]["make_up_able"])
        # Cannot redeem while still revoked.
        with self.assertRaises(DeliveryBlockedError):
            self.fulfil.redeem_backorder(order.order_id, "s2", cabinet=self.cabinet)
        self.office.revocations.restore("gewu", "yong_wide2")
        ok = self.fulfil.redeem_backorder(order.order_id, "s2", cabinet=self.cabinet)
        self.assertTrue(ok["delivered"])

    def test_restoring_revocation_does_not_reopen_old_arrangement(self) -> None:
        order = self._order()
        self.fulfil.pickup(order.order_id, "s1", cabinet=self.cabinet)
        self.office.revocations.revoke("gewu", "yong_wide2")
        self.fulfil.pickup(order.order_id, "s2", cabinet=self.cabinet)
        self.fulfil.settle(order.order_id)
        self.office.revocations.restore("gewu", "yong_wide2")
        with self.assertRaises(InvalidIssuanceState):
            self.fulfil.pickup(order.order_id, "s1", cabinet=self.cabinet)

    # -- seals --

    def test_only_one_effective_seal_per_window(self) -> None:
        order = self._order()
        first = self.fulfil.cut_seal(order.order_id, "s2", cabinet=self.cabinet)
        self.assertTrue(first["effective"])
        with self.assertRaises(OneSealPerWindowError):
            self.fulfil.cut_seal(order.order_id, "s2", cabinet=self.cabinet)

    def test_no_seal_after_segment_started(self) -> None:
        order = self._order()
        self.fulfil.pickup(order.order_id, "s1", cabinet=self.cabinet)
        with self.assertRaises(OneSealPerWindowError):
            self.fulfil.cut_seal(order.order_id, "s1", cabinet=self.cabinet)

    # -- cabinet / wall permit --

    def test_cabinet_reads_both_seal_kinds(self) -> None:
        # A modern cabinet physically reads both granularities...
        self.assertTrue(self.cabinet.reads_seal(SEGMENT))
        self.assertTrue(self.cabinet.reads_seal(WHOLE_PAGE))
        # ...while hall policy independently decides what it accepts.
        seg_only = Hall("seg", "loc", allowed_granularities=frozenset({SEGMENT}))
        self.assertFalse(seg_only.allows(WHOLE_PAGE))
        self.assertTrue(seg_only.allows(SEGMENT))

    def test_granularity_mismatch_blocks_pickup(self) -> None:
        seg_only = Hall("seg", "loc", allowed_granularities=frozenset({SEGMENT}))
        cab = Cabinet("c", self.studio, seg_only)
        fab = self._fab("启明")
        cred = self.office.issue_whole([fab], segment_names={fab.fabrication_id: "whole"})
        order = self.fulfil.create_order(
            customer="c",
            package_id="gewu",
            hall=seg_only,
            screening_id="scr",
            segments=[{"segment_id": "whole", "lock_id": fab.lock_id, "kind": WHOLE_PAGE}],
        )
        with self.assertRaises(GranularityError):
            self.fulfil.pickup(order.order_id, "whole", cabinet=cab)

    def test_day_qualification_alone_insufficient(self) -> None:
        cred = self.office.issue_segment(self._fab("启明"), segment_id="s")
        self.assertTrue(self.cabinet.can_view(cred))
        self.cabinet.revoke_day_qualification()
        self.assertFalse(self.cabinet.can_view(cred))

    def test_location_mismatch_blocks_viewing(self) -> None:
        cred = self.office.issue_segment(self._fab("启明"), segment_id="s")
        self.cabinet.actual_location = "elsewhere"
        self.assertFalse(self.cabinet.can_view(cred))

    def test_wall_permit_downgrade_reopen(self) -> None:
        self.cabinet.hang(["s1"])
        self.cabinet.record_slip(customer="c", order_id="o", segment_id="s1", image=[[1, 0]], decision=None)
        self.cabinet.record_slip(customer="c", order_id="o", segment_id="s2", image=None, decision="stopped")
        status = self.cabinet.apply_wall_permit(valid=False, approved_segments=["s1"])
        self.assertEqual(status, "downgraded")
        reopened = self.cabinet.reopen()
        decisions = [s.get("decision") for s in reopened["slips"]]
        self.assertIn("stopped", decisions)
        self.assertTrue(any("image" in s for s in reopened["slips"]))

    def test_wall_withdrawal_stops_everything(self) -> None:
        self.cabinet.record_slip(customer="c", order_id="o", segment_id="s1", image=[[1]], decision=None)
        status = self.cabinet.apply_wall_permit(valid=False)
        self.assertEqual(status, "withdrawn")
        self.assertFalse(self.cabinet.can_view(self.office.issue_segment(self._fab("启明"), segment_id="s")))
        self.assertTrue(all(s.get("decision") == "stopped" for s in self.cabinet.reopen()["slips"]))

    # -- witnesses --

    def test_old_witness_not_applied_to_new_relock(self) -> None:
        order = self._order()
        witness = self.fulfil.issue_witness(order.order_id, "s1", suspension_id="susp")
        old_fab = self.office.get_fabrication(order.segments[0].credential.segments[0].fabrication_id)
        self.assertTrue(self.fulfil.validate_witness(witness, old_fab)["valid"])
        new_fab = self._fab("永", line_width=15)
        with self.assertRaises(WitnessMismatchError):
            self.fulfil.validate_witness(witness, new_fab)

    # -- settlement --

    def test_full_show_only_counted_with_real_evidence(self) -> None:
        order = self._order()
        self.fulfil.pickup(order.order_id, "s1", cabinet=self.cabinet)
        self.fulfil.begin_pickup(order.order_id, "s2")
        self.office.revocations.revoke("gewu", "yong_wide2")
        self.fulfil.confirm_pickup(order.order_id, "s2", cabinet=self.cabinet)
        settlement = self.fulfil.settle(order.order_id)
        self.assertFalse(settlement["fulfilled"])
        self.assertFalse(settlement["full_show_counted"])
        self.assertEqual(settlement["viewed"], ["s1"])
        self.assertEqual(settlement["newly_delivered_in_settlement"], [])

    def test_both_segments_legal_fulfils(self) -> None:
        order = self._order()
        self.fulfil.pickup(order.order_id, "s1", cabinet=self.cabinet)
        self.fulfil.pickup(order.order_id, "s2", cabinet=self.cabinet)
        settlement = self.fulfil.settle(order.order_id)
        self.assertTrue(settlement["fulfilled"])
        self.assertEqual(settlement["watched_count"], 2)

    def _order(self):
        s1 = self.studio.lock_layout("启明", package_id="gewu", line_width=16)
        s2 = self.studio.lock_layout("永", package_id="gewu", line_width=16)
        return self.fulfil.create_order(
            customer="c",
            package_id="gewu",
            hall=self.hall,
            screening_id="scr",
            segments=[
                {"segment_id": "s1", "lock_id": s1["lock_id"], "kind": SEGMENT},
                {"segment_id": "s2", "lock_id": s2["lock_id"], "kind": SEGMENT},
            ],
        )


if __name__ == "__main__":
    unittest.main()
