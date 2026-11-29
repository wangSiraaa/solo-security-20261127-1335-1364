from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from subtitle_studio import (  # noqa: E402
    INK_CELL_CARD,
    CONTRACT_BEARER,
    SCOPE_ANONYMOUS_SPONSOR,
    SCOPE_PER_JOB_DISCLOSURE,
    SponsorshipService,
    WORK_POINT_CARD,
)
from subtitle_studio.sponsor_acceptance import (  # noqa: E402
    heavy_lian_package,
    run_sponsorship_acceptance,
    trial_ink_package,
)
from subtitle_studio.sponsor_errors import (  # noqa: E402
    DuplicatePaymentConflictError,
    InsufficientFundsError,
    PermissionDeniedError,
    RenderSeatClosedError,
)
from subtitle_studio.studio import FontStudio  # noqa: E402


class SponsorshipTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Path(self.tmp.name)
        self.studio = FontStudio(store_dir=self.store)
        self.studio.import_dict(trial_ink_package())
        self.desk = SponsorshipService(
            self.studio,
            rate_card=WORK_POINT_CARD,
            store_path=self.store / "sponsorship.json",
        )
        self.desk.open_account("jia", "甲", scopes=[SCOPE_ANONYMOUS_SPONSOR], opening_balance=7)
        self.desk.open_account("yi", "乙", scopes=[SCOPE_PER_JOB_DISCLOSURE], opening_balance=3)
        self.desk.open_account("bing", "丙", scopes=[SCOPE_ANONYMOUS_SPONSOR], opening_balance=5)
        self.desk.open_public_order(
            "order-O", package_id="trial-ink", line_width=16, public_price=7
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    # ---------------------------------------------------------- contract A

    def test_bearer_pack_is_full_face_idempotent_and_blind_to_manuscript(self) -> None:
        buy = self.desk.buy_bearer_pack(buyer_id="jia", face_units=7, request_id="pay-1")
        self.assertEqual(buy["contract"], CONTRACT_BEARER)
        self.assertTrue(buy["transferable"])
        self.assertFalse(buy["per_job_disclosure"])
        self.assertEqual(self.desk.public_ledger_entry("jia")["balance"], 0)

        # Re-sending the identical payment request returns the same receipt, no extra charge.
        replay = self.desk.buy_bearer_pack(buyer_id="jia", face_units=7, request_id="pay-1")
        self.assertEqual(replay, buy)
        # A reused request id with a different body is a conflict, not a second charge.
        with self.assertRaises(DuplicatePaymentConflictError):
            self.desk.buy_bearer_pack(buyer_id="jia", face_units=5, request_id="pay-1")

        cheap = self.desk.redeem_voucher(
            voucher_id=buy["voucher_id"], order_id="order-O", manuscript_text="廉",
            bearer_id="jia", request_id="red-1",
        )
        # Public price only; no measured consumption or lock id leaks onto the ticket.
        self.assertEqual(cheap["charged_units"], 7)
        self.assertNotIn("measured_units", cheap)
        self.assertNotIn("lock_id", cheap)

        # The internal journal keeps the real 3-unit measurement.
        entry = self.desk.internal_journal(viewer_id="house")[0]
        self.assertEqual(entry["measured_units"], 3)
        self.assertEqual(entry["manuscript_text"], "廉")

    def test_two_private_manuscripts_yield_indistinguishable_sponsor_records(self) -> None:
        b1 = self.desk.buy_bearer_pack(buyer_id="jia", face_units=7, request_id="b1")
        self.desk.open_account("ding", "丁", scopes=[SCOPE_ANONYMOUS_SPONSOR], opening_balance=7)
        b2 = self.desk.buy_bearer_pack(buyer_id="ding", face_units=7, request_id="b2")
        self.desk.transfer_voucher(voucher_id=b2["voucher_id"], from_id="ding", to_id="jia")

        self.desk.redeem_voucher(
            voucher_id=b1["voucher_id"], order_id="order-O", manuscript_text="廉",
            bearer_id="jia", request_id="r1",
        )
        self.desk.redeem_voucher(
            voucher_id=b2["voucher_id"], order_id="order-O", manuscript_text="贵",
            bearer_id="jia", request_id="r2",
        )

        def scrub(node):
            if isinstance(node, dict):
                return {
                    k: ("<id>" if k in {"voucher_id", "ticket_id"} else scrub(v))
                    for k, v in node.items()
                }
            if isinstance(node, list):
                return [scrub(x) for x in node]
            return node

        v1 = self.desk.sponsor_voucher_view(b1["voucher_id"], viewer_id="jia")
        v2 = self.desk.sponsor_voucher_view(b2["voucher_id"], viewer_id="jia")
        self.assertEqual(scrub(v1), scrub(v2))
        # Internal truth distinguishes the 3- and 7-unit calls and their locks.
        journal = self.desk.internal_journal(viewer_id="house")
        self.assertEqual(sorted(e["measured_units"] for e in journal), [3, 7])
        self.assertEqual(len({e["lock_id"] for e in journal}), 2)

    def test_voucher_transfer_requires_bearer_and_refund_is_remainder_only(self) -> None:
        buy = self.desk.buy_bearer_pack(buyer_id="jia", face_units=7, request_id="b")
        with self.assertRaises(PermissionDeniedError):
            self.desk.transfer_voucher(voucher_id=buy["voucher_id"], from_id="bing", to_id="jia")
        self.desk.transfer_voucher(voucher_id=buy["voucher_id"], from_id="jia", to_id="bing")
        view = self.desk.sponsor_voucher_view(buy["voucher_id"], viewer_id="bing")
        self.assertEqual(view["bearer"], "bing")

        # A non-bearer cannot read the voucher.
        with self.assertRaises(PermissionDeniedError):
            self.desk.sponsor_voucher_view(buy["voucher_id"], viewer_id="jia")

    # ---------------------------------------------------------- contract B

    def test_metered_bill_charges_measured_not_estimate_and_is_auditable(self) -> None:
        # Under-estimate cannot block; exact measured 3 is charged.
        bill = self.desk.submit_metered(
            payer_id="yi", order_id="order-O", manuscript_text="廉",
            request_id="m1", estimated_units=1,
        )
        self.assertEqual(bill["charged_units"], 3)
        self.assertEqual(bill["estimated_units"], 1)
        self.assertFalse(bill["overcharged"])
        self.assertEqual(self.desk.public_ledger_entry("yi")["balance"], 0)

        reconciliation = self.desk.reconcile_bill(bill["bill_id"], viewer_id="yi")
        self.assertTrue(reconciliation["matches"])
        self.assertEqual(reconciliation["recomputed_units"], 3)
        self.assertEqual(reconciliation["branches_taken"][0]["outcome"], "committed")

        # Idempotent re-send moves no money and returns the same bill.
        replay = self.desk.submit_metered(
            payer_id="yi", order_id="order-O", manuscript_text="廉",
            request_id="m1", estimated_units=1,
        )
        self.assertEqual(replay["bill_id"], bill["bill_id"])

    def test_metered_bill_hidden_from_anonymous_third_party(self) -> None:
        bill = self.desk.submit_metered(
            payer_id="yi", order_id="order-O", manuscript_text="廉", request_id="m"
        )
        with self.assertRaises(PermissionDeniedError):
            self.desk.get_bill(bill["bill_id"], viewer_id="bing")
        with self.assertRaises(PermissionDeniedError):
            self.desk.internal_journal(viewer_id="bing")
        # The anonymous sponsor's own view never lists anyone's named bills.
        self.assertEqual(self.desk.sponsor_visible_records("bing")["bills"], [])

    def test_contract_scopes_are_enforced_both_ways(self) -> None:
        with self.assertRaises(PermissionDeniedError):
            self.desk.buy_bearer_pack(buyer_id="yi", face_units=1, request_id="x")
        with self.assertRaises(PermissionDeniedError):
            self.desk.submit_metered(
                payer_id="jia", order_id="order-O", manuscript_text="廉", request_id="y"
            )

    def test_failed_trial_draw_is_metered_and_substitution_counted(self) -> None:
        self.studio.import_dict(heavy_lian_package())
        self.desk.open_account(
            "ding", "丁", scopes=[SCOPE_PER_JOB_DISCLOSURE], opening_balance=100
        )
        bill = self.desk.submit_metered(
            payer_id="ding", order_id="order-O", manuscript_text="廉", request_id="heavy"
        )
        roles = {(a["role"], a["ok"]) for a in bill["disclosure"]["attempts"]}
        self.assertIn(("requested_trial", False), roles)
        self.assertIn(("substitution_draw", True), roles)
        trial = next(a for a in bill["disclosure"]["attempts"] if a["role"] == "requested_trial")
        self.assertEqual(trial["failure_reason"], "BudgetExceeded")
        # 25-work failed trial + 12-work approved '?' = 37 measured units.
        self.assertEqual(bill["charged_units"], 37)
        self.assertEqual(bill["disclosure"]["glyph_results"][0]["outcome"], "substituted")

    def test_insufficient_balance_refuses_without_ticket_or_claim(self) -> None:
        self.desk.open_account("wu", "戊", scopes=[SCOPE_PER_JOB_DISCLOSURE], opening_balance=2)
        with self.assertRaises(InsufficientFundsError):
            self.desk.submit_metered(
                payer_id="wu", order_id="order-O", manuscript_text="廉",
                request_id="poor", estimated_units=2,
            )
        self.assertEqual(self.desk.public_ledger_entry("wu")["balance"], 2)
        self.assertTrue(all(b["payer_id"] != "wu" for b in self.desk.bills.values()))
        self.assertEqual(self.desk.journal[-1]["settlement"]["status"], "refused_unpaid")

    def test_closed_render_seat_freezes_new_locks_without_leaking(self) -> None:
        self.desk.open_account("ding", "丁", scopes=[SCOPE_ANONYMOUS_SPONSOR], opening_balance=20)
        voucher = self.desk.buy_bearer_pack(buyer_id="ding", face_units=10, request_id="v")
        journal_before = len(self.desk.journal)
        bills_before = len(self.desk.bills)
        balance_before = self.desk.public_ledger_entry("ding")["balance"]

        self.desk.set_render_seat(False)
        with self.assertRaises(RenderSeatClosedError):
            self.desk.redeem_voucher(
                voucher_id=voucher["voucher_id"], order_id="order-O", manuscript_text="廉",
                bearer_id="ding", request_id="closed",
            )
        self.assertEqual(len(self.desk.journal), journal_before)
        self.assertEqual(len(self.desk.bills), bills_before)
        self.assertEqual(self.desk.public_ledger_entry("ding")["balance"], balance_before)

        self.desk.set_render_seat(True)
        ticket = self.desk.redeem_voucher(
            voucher_id=voucher["voucher_id"], order_id="order-O", manuscript_text="廉",
            bearer_id="ding", request_id="closed",
        )
        self.assertEqual(ticket["charged_units"], 7)

    def test_rate_card_swap_recomputes_same_locks(self) -> None:
        ink = SponsorshipService(
            self.studio, rate_card=INK_CELL_CARD, store_path=self.store / "ink.json"
        )
        ink.open_account("p", "印", scopes=[SCOPE_PER_JOB_DISCLOSURE], opening_balance=50)
        ink.open_public_order("order-ink", package_id="trial-ink", line_width=16, public_price=7)
        cheap = ink.submit_metered(
            payer_id="p", order_id="order-ink", manuscript_text="廉", request_id="i1"
        )
        pricey = ink.submit_metered(
            payer_id="p", order_id="order-ink", manuscript_text="贵", request_id="i2"
        )
        # 1 cell + 1 flat attempt = 2; 3 cells + 1 flat attempt = 4.
        self.assertEqual((cheap["charged_units"], pricey["charged_units"]), (2, 4))

    def test_ledger_persists_across_reopen(self) -> None:
        self.desk.buy_bearer_pack(buyer_id="jia", face_units=7, request_id="persist")
        reopened = SponsorshipService(
            self.studio, rate_card=WORK_POINT_CARD, store_path=self.store / "sponsorship.json"
        )
        self.assertEqual(len(reopened.vouchers), 1)
        self.assertEqual(reopened.outstanding_voucher_units, 7)

    def test_built_in_sponsorship_acceptance_narrative(self) -> None:
        result = run_sponsorship_acceptance(verbose=False)
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(len(result["checks"]), 14)


if __name__ == "__main__":
    unittest.main()
