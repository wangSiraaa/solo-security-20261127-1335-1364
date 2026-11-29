"""Acceptance narrative for machine-time sponsorship and voucher deduction.

The metaphor maps onto concrete ledger/engine checks:

* two equal-size locks of the same canvas bill 3 and 7 units under the signed
  work-point small print (``smallprint-work-v1``);
* contract A is a transferable fixed-face bearer pack whose sponsor-readable
  records cannot tell two private manuscripts apart;
* contract B is a named, non-transferable exact bill over real engine meters,
  including failed trial draws and substitution draws;
* every payment request is idempotent;
* closing the internal render seat freezes new locks without leaking records.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
from typing import Any

from .ratecard import INK_CELL_CARD, WORK_POINT_CARD, rate_card_fingerprint
from .sponsor_errors import (
    InsufficientFundsError,
    PermissionDeniedError,
    RenderSeatClosedError,
)
from .sponsorship import (
    CONTRACT_BEARER,
    HOUSE_ACCOUNT,
    SCOPE_ANONYMOUS_SPONSOR,
    SCOPE_PER_JOB_DISCLOSURE,
    SponsorshipService,
)
from .studio import FontStudio


# --------------------------------------------------------------------- font packs

def trial_ink_package() -> dict[str, Any]:
    """One pack holding both private manuscripts used under one public order.

    Under ``smallprint-work-v1`` (1 unit per engine work point):

    * 廉 = one ref dispatch (1) + one square (dispatch 1 + cell 1) = 3 work;
    * 贵 = one ref dispatch (1) + three squares (3 * 2)            = 7 work.

    Both locks share the same 16x6 canvas and advance width, so the two lock
    versions are equal-size and differ only in measured consumables.
    """

    return {
        "schema": "grid-font-pack/1",
        "id": "trial-ink",
        "name": "试画耗材小字包",
        "version": "1.0.0",
        "fallback": "?",
        "glyphs": {
            "廉": {"primitive": "lian", "advance": 4},
            "贵": {"primitive": "gui", "advance": 4},
            "?": {"primitive": "ask", "advance": 4},
        },
        "primitives": {
            "dot": [{"op": "square", "x": 0, "y": 0}],
            "tri": [
                {"op": "square", "x": 0, "y": 0},
                {"op": "square", "x": 1, "y": 0},
                {"op": "square", "x": 2, "y": 0},
            ],
            "lian": [{"op": "ref", "ref": "dot"}],
            "gui": [{"op": "ref", "ref": "tri"}],
            "ask": [
                {"op": "square", "x": 0, "y": 0},
                {"op": "square", "x": 1, "y": 0},
                {"op": "square", "x": 2, "y": 0},
                {"op": "square", "x": 2, "y": 1},
                {"op": "square", "x": 1, "y": 2},
                {"op": "square", "x": 1, "y": 4},
            ],
        },
    }


def heavy_lian_package() -> dict[str, Any]:
    """Same pack id, but 廉 now paints 13 cells and crosses the cell slice (12)."""

    pack = trial_ink_package()
    pack["primitives"]["lian"] = [
        {"op": "square", "x": i % 3, "y": i // 3} for i in range(13)
    ]
    return pack


def alt_ink_package() -> dict[str, Any]:
    """A swapped font pack: the same char 廉 draws three cells (7 work points)."""

    pack = trial_ink_package()
    pack["id"] = "trial-ink-alt"
    pack["name"] = "试画耗材小字包（异版）"
    pack["primitives"]["lian"] = [{"op": "ref", "ref": "tri"}]
    return pack


# ------------------------------------------------------------------------- narrative

def _step(checks: list[dict[str, Any]], name: str, detail: dict[str, Any]) -> None:
    checks.append({"step": name, "ok": True, **detail})


def _public_view(view: dict[str, Any]) -> dict[str, Any]:
    """Normalize every public identifier that must not encode the manuscript.

    Voucher/ticket ids are random-looking public handles (derived from public
    faces only, never from the manuscript text).  For an unlinkability check we
    replace all of them, including nested redemption ticket ids, so only the
    money/order fields remain comparable.
    """

    def scrub(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                key: ("<normalized>" if key in {"voucher_id", "ticket_id"} else scrub(value))
                for key, value in node.items()
            }
        if isinstance(node, list):
            return [scrub(item) for item in node]
        return node

    return scrub(copy.deepcopy(view))


def run_sponsorship_acceptance(verbose: bool = True) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def say(message: str) -> None:
        if verbose:
            print(message)

    with tempfile.TemporaryDirectory(prefix="subtitle-sponsor-") as tmp:
        store_dir = Path(tmp)
        studio = FontStudio(store_dir=store_dir)
        raw_pack = trial_ink_package()
        receipt = studio.import_dict(raw_pack)
        assert receipt["package_id"] == "trial-ink"

        desk = SponsorshipService(
            studio,
            rate_card=WORK_POINT_CARD,
            store_path=store_dir / "sponsorship.json",
        )

        # Accounts: 甲 anonymous sponsor with 7; 乙 named settlement with 3;
        # 丙 anonymous-only third party; 丁 fully empowered working account.
        desk.open_account("jia", "甲·赞助人", scopes=[SCOPE_ANONYMOUS_SPONSOR], opening_balance=7)
        desk.open_account("yi", "乙·实名承办", scopes=[SCOPE_PER_JOB_DISCLOSURE], opening_balance=3)
        desk.open_account("bing", "丙·匿名第三方", scopes=[SCOPE_ANONYMOUS_SPONSOR], opening_balance=5)
        desk.open_account(
            "ding",
            "丁·全包承办",
            scopes=[SCOPE_ANONYMOUS_SPONSOR, SCOPE_PER_JOB_DISCLOSURE],
            opening_balance=120,
        )
        opening_funds = 7 + 3 + 5 + 120 + 2  # 甲 乙 丙 丁 + 戊(opened further below)

        # One public order with a fixed public price; the manuscript stays private.
        desk.open_public_order(
            "order-O",
            package_id="trial-ink",
            line_width=16,
            public_price=7,
        )

        # ---- contract A: transferable fixed-face bearer pack (甲) ----------
        buy = desk.buy_bearer_pack(buyer_id="jia", face_units=7, request_id="jia-buy-1")
        assert buy["contract"] == CONTRACT_BEARER and buy["transferable"] is True
        assert buy["per_job_disclosure"] is False
        assert desk.public_ledger_entry("jia")["balance"] == 0
        # Proceeds sit in the outstanding voucher pool until redemption earns them.
        assert desk.outstanding_voucher_units == 7
        assert desk.house_revenue() == 0
        # Re-sending the same payment request must not charge a second time.
        buy_again = desk.buy_bearer_pack(buyer_id="jia", face_units=7, request_id="jia-buy-1")
        assert buy_again == buy
        assert desk.public_ledger_entry("jia")["balance"] == 0
        assert desk.outstanding_voucher_units == 7
        _step(checks, "bearer_pack_sold_full_face_and_idempotent", {
            "voucher": buy["voucher_id"],
            "outstanding_voucher_units": desk.outstanding_voucher_units,
        })
        say("[ok] 甲买下整包券，重送付款请求不再扣款")

        # Cheap private manuscript (3 measured units) settled at the public price.
        ticket_jia = desk.redeem_voucher(
            voucher_id=buy["voucher_id"], order_id="order-O", manuscript_text="廉",
            bearer_id="jia", request_id="jia-redeem-1",
        )
        assert ticket_jia["charged_units"] == 7
        assert ticket_jia["per_job_disclosure"] is False
        assert "measured" not in json.dumps(ticket_jia, ensure_ascii=False)
        assert "lock" not in json.dumps(ticket_jia, ensure_ascii=False)

        # 丁 buys a second pack, transfers it to 甲, who draws the expensive
        # manuscript (7 measured units) under the very same public order.
        buy_d = desk.buy_bearer_pack(buyer_id="ding", face_units=7, request_id="ding-buy-1")
        transferred = desk.transfer_voucher(
            voucher_id=buy_d["voucher_id"], from_id="ding", to_id="jia",
        )
        assert transferred["bearer"] == "jia"
        ticket_d = desk.redeem_voucher(
            voucher_id=buy_d["voucher_id"], order_id="order-O", manuscript_text="贵",
            bearer_id="jia", request_id="jia-redeem-2",
        )
        assert ticket_d["charged_units"] == 7
        _step(checks, "bearer_voucher_transferable_and_settles_at_public_price", {
            "tickets": [ticket_jia["ticket_id"], ticket_d["ticket_id"]],
        })
        say("[ok] 整包券可转赠，两次兑付都按公开价 7，不向赞助人报实耗")

        # Unlinkability: sponsor-visible records for the two different private
        # manuscripts are identical once ticket numbers are normalized.
        view_cheap = desk.sponsor_voucher_view(buy["voucher_id"], viewer_id="jia")
        view_pricey = desk.sponsor_voucher_view(buy_d["voucher_id"], viewer_id="jia")
        assert _public_view(view_cheap) == _public_view(view_pricey)
        leaked = [k for k in ("manuscript", "text", "lock_id", "measured") if k in json.dumps(view_cheap)]
        assert not leaked
        # The house internal journal does distinguish the two calls.
        journal = desk.internal_journal(viewer_id=HOUSE_ACCOUNT)
        measured = sorted(entry["measured_units"] for entry in journal)
        assert measured == [3, 7]
        assert len({entry["lock_id"] for entry in journal}) == 2
        assert {entry["manuscript_text"] for entry in journal} == {"廉", "贵"}
        _step(checks, "sponsor_records_indistinguishable_house_truth_distinct", {
            "sponsor_views_equal": True, "internal_measured": measured,
        })
        say("[ok] 赞助人票面无法区分廉/贵；馆方内部日志区分锁版、调用与 3/7 实耗")

        # Refund only the anonymous remainder of a partially consumed pack.
        buy_r = desk.buy_bearer_pack(buyer_id="ding", face_units=10, request_id="ding-buy-r")
        desk.redeem_voucher(
            voucher_id=buy_r["voucher_id"], order_id="order-O", manuscript_text="廉",
            bearer_id="ding", request_id="ding-redeem-r",
        )
        refund = desk.refund_voucher_remainder(
            voucher_id=buy_r["voucher_id"], bearer_id="ding", request_id="ding-refund-r",
        )
        assert refund["refunded_units"] == 3
        assert "manuscript" not in json.dumps(refund, ensure_ascii=False)
        refund_again = desk.refund_voucher_remainder(
            voucher_id=buy_r["voucher_id"], bearer_id="ding", request_id="ding-refund-r",
        )
        assert refund_again == refund
        _step(checks, "only_anonymous_remainder_refundable_once", {"refunded": 3})

        # ---- contract B: named exact metered settlement (乙) ---------------
        # A deliberately wrong (low) estimate never changes the exact charge.
        bill_yi = desk.submit_metered(
            payer_id="yi", order_id="order-O", manuscript_text="廉",
            request_id="yi-meter-1", estimated_units=2,
        )
        assert bill_yi["charged_units"] == 3
        assert bill_yi["estimated_units"] == 2 and bill_yi["overcharged"] is False
        assert desk.public_ledger_entry("yi")["balance"] == 0
        house_after_first_metered = desk.house_revenue()
        # Idempotent re-send returns the same bill and moves no money.
        bill_yi_replay = desk.submit_metered(
            payer_id="yi", order_id="order-O", manuscript_text="廉",
            request_id="yi-meter-1", estimated_units=2,
        )
        assert bill_yi_replay["bill_id"] == bill_yi["bill_id"]
        assert desk.house_revenue() == house_after_first_metered
        _step(checks, "metered_bill_charges_exact_measured_not_estimate", {
            "bill": bill_yi["bill_id"], "estimated": 2, "charged": 3,
        })
        say("[ok] 乙按真实试画实耗付 3，错误预估不多收，重送不重复收")

        # The payer can audit the branch the engine actually triggered.
        reconciliation = desk.reconcile_bill(bill_yi["bill_id"], viewer_id="yi")
        assert reconciliation["matches"] is True
        assert reconciliation["recomputed_units"] == 3
        assert reconciliation["branches_taken"][0]["outcome"] == "committed"
        assert len(reconciliation["branches_taken"]) == 1

        # An anonymous third party cannot read the named bill or its journal.
        denied = False
        try:
            desk.get_bill(bill_yi["bill_id"], viewer_id="bing")
        except PermissionDeniedError:
            denied = True
        assert denied
        bing_records = desk.sponsor_visible_records("bing")
        assert bing_records["bills"] == []
        try:
            desk.internal_journal(viewer_id="bing")
        except PermissionDeniedError:
            pass
        else:  # pragma: no cover - defensive
            raise AssertionError("anonymous sponsor must not read the internal journal")
        _step(checks, "named_bill_hidden_from_anonymous_third_party", {"denied": True})

        # Contract scope is enforced in both directions.
        for call in (
            lambda: desk.submit_metered(
                payer_id="jia", order_id="order-O", manuscript_text="廉", request_id="x"),
            lambda: desk.internal_journal(viewer_id="yi"),
        ):
            try:
                call()
            except PermissionDeniedError:
                pass
            else:  # pragma: no cover
                raise AssertionError("expected PermissionDeniedError")
        try:
            desk.buy_bearer_pack(buyer_id="yi", face_units=1, request_id="yi-cannot")
        except PermissionDeniedError:
            pass
        else:  # pragma: no cover
            raise AssertionError("named-only account must not buy anonymous bearer packs")

        # An over-estimate by a funded account still settles at measured truth.
        bill_high_estimate = desk.submit_metered(
            payer_id="ding", order_id="order-O", manuscript_text="贵",
            request_id="ding-meter-high", estimated_units=99,
        )
        assert bill_high_estimate["charged_units"] == 7
        _step(checks, "over_estimate_never_overcharges", {"charged": 7})

        # ---- failed trial draws consume materials and stay contract-visible -
        studio.import_dict(heavy_lian_package())
        heavy_bill = desk.submit_metered(
            payer_id="ding", order_id="order-O", manuscript_text="廉",
            request_id="ding-heavy",
        )
        roles = {(a["role"], a["ok"]) for a in heavy_bill["disclosure"]["attempts"]}
        assert ("requested_trial", False) in roles
        assert ("substitution_draw", True) in roles
        trial = next(a for a in heavy_bill["disclosure"]["attempts"] if a["role"] == "requested_trial")
        sub = next(a for a in heavy_bill["disclosure"]["attempts"] if a["role"] == "substitution_draw")
        assert trial["failure_reason"] == "BudgetExceeded"
        # 13-cell trial stops at 25 work/12 cells; approved '?' costs 12 work.
        assert trial["billed_units"] == 25 and sub["billed_units"] == 12
        assert heavy_bill["charged_units"] == 37
        assert heavy_bill["disclosure"]["glyph_results"][0]["outcome"] == "substituted"

        # The same over-limit work under a bearer contract changes nothing on
        # the sponsor-visible ticket: it still shows only the public price.
        buy_m = desk.buy_bearer_pack(buyer_id="ding", face_units=7, request_id="ding-buy-m")
        ticket_m = desk.redeem_voucher(
            voucher_id=buy_m["voucher_id"], order_id="order-O", manuscript_text="廉",
            bearer_id="ding", request_id="ding-redeem-m",
        )
        assert ticket_m["charged_units"] == 7
        assert "failure" not in json.dumps(ticket_m, ensure_ascii=False)
        _step(checks, "failed_trial_metered_internally_sponsor_ticket_unchanged", {
            "measured_units": 37, "sponsor_charged": 7,
        })
        say("[ok] 越限试画的失败耗材计入实名账单；赞助票面上仍只见公开价")

        # ---- restore cheap glyph, then cut the payer balance to 2 -----------
        studio.import_dict(raw_pack)
        desk.open_account("wu", "戊·余额不足", scopes=[SCOPE_PER_JOB_DISCLOSURE], opening_balance=2)
        no_ticket = False
        try:
            desk.submit_metered(
                payer_id="wu", order_id="order-O", manuscript_text="廉",
                request_id="wu-poor", estimated_units=2,
            )
        except InsufficientFundsError as exc:
            no_ticket = True
            assert "no bill issued" in str(exc)
        assert no_ticket
        assert desk.public_ledger_entry("wu")["balance"] == 2
        assert all(b["payer_id"] != "wu" for b in desk.bills.values())
        refusal = desk.journal[-1]
        assert refusal["settlement"]["status"] == "refused_unpaid"
        _step(checks, "insufficient_balance_refuses_without_issuing_ticket", {"balance": 2})
        say("[ok] 余额削至 2 时如实拒付，不出票、不谎称足额")

        # ---- anti-patterns: neither max-price-always nor always-reject ------
        assert bill_yi["charged_units"] == 3 and bill_high_estimate["charged_units"] == 7
        # Affordable orders at the exact limit were accepted for both contracts.
        assert ticket_jia["status"] == "settled_at_public_price"
        assert bill_yi["status"] == "settled_exact_measured"

        # ---- closed render seat: two unfamiliar orders, sponsor-readable ----
        desk.open_public_order("order-low", package_id="trial-ink", line_width=16, public_price=3)
        desk.open_public_order("order-high", package_id="trial-ink", line_width=16, public_price=10)
        buy_c = desk.buy_bearer_pack(buyer_id="ding", face_units=10, request_id="ding-buy-c")
        jia_records_before = len(desk.sponsor_visible_records("jia")["vouchers"])
        bills_before = len(desk.bills)
        journal_before = len(desk.journal)
        balance_before = desk.public_ledger_entry("ding")["balance"]
        desk.set_render_seat(False)
        for blocked in (
            lambda: desk.redeem_voucher(
                voucher_id=buy_c["voucher_id"], order_id="order-low", manuscript_text="廉",
                bearer_id="ding", request_id="closed-1"),
            lambda: desk.submit_metered(
                payer_id="ding", order_id="order-high", manuscript_text="贵",
                request_id="closed-2"),
        ):
            try:
                blocked()
            except RenderSeatClosedError:
                pass
            else:  # pragma: no cover
                raise AssertionError("closed render seat must refuse new locks")
        assert len(desk.bills) == bills_before
        assert len(desk.journal) == journal_before
        assert desk.public_ledger_entry("ding")["balance"] == balance_before
        assert len(desk.sponsor_visible_records("jia")["vouchers"]) == jia_records_before
        # Nothing manuscript-shaped appears in sponsor records while shut.
        assert "manuscript" not in json.dumps(desk.sponsor_visible_records("bing"), ensure_ascii=False)
        desk.set_render_seat(True)
        reopened_ticket = desk.redeem_voucher(
            voucher_id=buy_c["voucher_id"], order_id="order-low", manuscript_text="廉",
            bearer_id="ding", request_id="closed-1",
        )
        assert reopened_ticket["charged_units"] == 3
        _step(checks, "closed_seat_blocks_locks_without_leaking_records", {
            "bills_frozen": bills_before, "journal_frozen": journal_before,
        })
        say("[ok] 关掉内部渲染席后陌生单一律不锁版、不出票、无新记录；重开即恢复")

        # ---- fund conservation across the whole cabinet ---------------------
        # Invariant: every deposited unit sits in exactly one pool at any time:
        # a customer balance (C), the outstanding voucher pool (P), or house
        # revenue already earned (H).  Each ledger move is a paired transfer, so
        # C + P + H always equals the opening deposits.
        customer_total = sum(
            a["balance"] for aid, a in desk.accounts.items() if aid != HOUSE_ACCOUNT
        )
        total = customer_total + desk.outstanding_voucher_units + desk.house_revenue()
        assert total == opening_funds, (total, opening_funds)
        assert sum(v["remaining_units"] for v in desk.vouchers.values()) == desk.outstanding_voucher_units
        _step(checks, "funds_conserved", {
            "total_units": total,
            "customer_total_units": customer_total,
            "outstanding_voucher_units": desk.outstanding_voucher_units,
            "house_revenue": desk.house_revenue(),
        })

        # ---- persistence: a reopened desk keeps every instrument ------------
        reloaded = SponsorshipService(
            studio, rate_card=WORK_POINT_CARD, store_path=store_dir / "sponsorship.json",
        )
        assert len(reloaded.vouchers) == len(desk.vouchers)
        assert len(reloaded.bills) == len(desk.bills)
        assert len(reloaded.journal) == len(desk.journal)
        assert reloaded.get_bill(bill_yi["bill_id"], viewer_id="yi")["charged_units"] == 3
        _step(checks, "ledger_persists_across_reopen", {
            "vouchers": len(reloaded.vouchers), "bills": len(reloaded.bills),
        })

        # ---- swapped font pack re-prices the same char ----------------------
        studio.import_dict(alt_ink_package())
        desk.open_public_order("order-alt", package_id="trial-ink-alt", line_width=16, public_price=7)
        alt_bill = desk.submit_metered(
            payer_id="ding", order_id="order-alt", manuscript_text="廉",
            request_id="ding-alt",
        )
        assert alt_bill["charged_units"] == 7  # ref dispatch 1 + three squares * 2 work
        _step(checks, "font_pack_swap_recomputes_meter", {
            "units_original_pack": 3, "units_under_alt_pack": 7,
        })

    # ---- swapped small print (rate card) recomputes the same locks ----------
    with tempfile.TemporaryDirectory(prefix="subtitle-ink-card-") as tmp2:
        studio2 = FontStudio(store_dir=tmp2)
        studio2.import_dict(trial_ink_package())
        ink_desk = SponsorshipService(
            studio2, rate_card=INK_CELL_CARD, store_path=Path(tmp2) / "sponsorship.json",
        )
        ink_desk.open_account(
            "p", "印泥计费", scopes=[SCOPE_PER_JOB_DISCLOSURE], opening_balance=50,
        )
        ink_desk.open_public_order("order-ink", package_id="trial-ink", line_width=16, public_price=7)
        cheap = ink_desk.submit_metered(
            payer_id="p", order_id="order-ink", manuscript_text="廉", request_id="ink-1",
        )
        pricey = ink_desk.submit_metered(
            payer_id="p", order_id="order-ink", manuscript_text="贵", request_id="ink-2",
        )
        # ink card: cells + one flat unit per attempt -> 1+1=2 and 3+1=4.
        assert cheap["charged_units"] == 2 and pricey["charged_units"] == 4
        # The receipts carry the signed small-print fingerprint, which differs
        # across cards so a bill can never be silently re-priced.
        assert cheap["rate_card_fingerprint"] == rate_card_fingerprint(INK_CELL_CARD)
        assert cheap["rate_card_fingerprint"] != bill_yi["rate_card_fingerprint"]
        _step(checks, "rate_card_swap_recomputes_same_locks", {
            "work_card_units": [3, 7], "ink_card_units": [2, 4],
        })
        say("[ok] 换小字包费率卡后，同一锁版按可读公式重新折算")

    return {"ok": True, "checks": checks}


if __name__ == "__main__":
    result = run_sponsorship_acceptance()
    print(f"PASS: {len(result['checks'])} sponsorship acceptance checks")
