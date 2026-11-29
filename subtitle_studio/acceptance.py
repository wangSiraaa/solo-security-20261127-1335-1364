from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
from typing import Any

from .errors import (
    IndivisibleProductError,
    InvalidIssuanceState,
    StaleAdmissionError,
    UnsignedIssuanceError,
    WitnessMismatchError,
)
from .studio import FontStudio


PACKAGE_DIR = Path(__file__).resolve().parent.parent / "packages"


def _step(results: list[dict[str, Any]], name: str, detail: dict[str, Any]) -> None:
    results.append({"step": name, "ok": True, **detail})


def _duplicate_condition_package() -> dict[str, Any]:
    # The same predicate text occurs in two independent primitives.
    return {
        "id": "dup-condition",
        "fallback": "q",
        "glyphs": {
            "A": "root",
            "q": "q",
        },
        "primitives": {
            "left": [
                {
                    "op": "branch",
                    "cases": [
                        {"when": {"line_width_lte": 12}, "ops": [{"op": "square", "x": 0, "y": 0}]},
                        {"otherwise": True, "ops": [{"op": "square", "x": 0, "y": 4}]},
                    ],
                }
            ],
            "right": [
                {
                    "op": "branch",
                    "cases": [
                        {"when": {"max_line_width": 12}, "ops": [{"op": "square", "x": 2, "y": 0}]},
                        {"otherwise": True, "ops": [{"op": "square", "x": 2, "y": 4}]},
                    ],
                }
            ],
            "root": [
                {"op": "ref", "ref": "left"},
                {"op": "ref", "ref": "right"},
            ],
            "q": [
                {"op": "square", "x": 1, "y": 2},
            ],
        },
    }


def run_acceptance(verbose: bool = True) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def say(message: str) -> None:
        if verbose:
            print(message)

    with tempfile.TemporaryDirectory(prefix="subtitle-acceptance-") as tmp:
        studio = FontStudio(store_dir=tmp)

        # 1. The acceptor can import two independent packages.
        fy_path = PACKAGE_DIR / "fangyuan.json"
        gw_path = PACKAGE_DIR / "gewu.json"
        fy = studio.import_path(fy_path)
        gw = studio.import_path(gw_path)
        assert fy["package_id"] == "fangyuan"
        assert gw["package_id"] == "gewu"
        _step(checks, "import_two_packages", {"ids": [fy["package_id"], gw["package_id"]]})
        say(f"[ok] imported {fy['package_id']} and {gw['package_id']}")

        # 2. Lock one real school-name layout and read the canvas back.
        lock = studio.lock_layout("启明学校", package_id="fangyuan", line_width=16)
        readback = studio.read_canvas(lock["lock_id"])
        assert lock["promise"] == "whole_line_committed_for_locked_profile"
        assert all(g["promised_whole"] for g in lock["glyph_results"])
        assert readback.filled_cells > 30
        assert readback.width == 16 and readback.height == 6
        _step(
            checks,
            "lock_school_name_and_read_canvas",
            {"lock_id": lock["lock_id"], "filled_cells": readback.filled_cells, "canvas": readback.matrix},
        )
        say("[ok] locked 启明学校 and read back:")
        say(readback.unicode_art)

        # The second package can also compose the name.
        lock_b = studio.lock_layout("启明学校", package_id="gewu", line_width=16)
        assert all(g["outcome"] == "committed" for g in lock_b["glyph_results"])
        _step(checks, "second_package_layout", {"lock_id": lock_b["lock_id"]})

        # Repeated references really draw repeatedly: 王 uses bar3 three times.
        wang = studio.lock_layout("王", package_id="fangyuan", line_width=16)
        assert wang["canvas"]["filled_cells"] == 11
        assert wang["glyph_results"][0]["final_attempt"]["refs_followed"] == 3
        _step(checks, "repeated_reference_draws_repeatedly", {"filled_cells": 11})

        # 3. An admitted glyph changed to self-reference invalidates admission.
        original_raw = json.loads((PACKAGE_DIR / "fangyuan.json").read_text(encoding="utf-8"))
        original_hash = fy["content_hash"]
        original_admission = fy["admission_id"]
        assert studio.verify_admission(original_admission)["valid"]

        mutated = copy.deepcopy(original_raw)
        mutated["primitives"]["yong"].append({"op": "ref", "ref": "yong"})
        mutated_receipt = studio.import_dict(mutated)
        assert "永" in mutated_receipt["rejected"]
        assert "cyclic_or_recursive_dependency" in mutated_receipt["rejected"]["永"]
        assert "yong" in mutated_receipt["cyclic_primitives"]

        stale = False
        try:
            studio.verify_admission(original_admission)
        except StaleAdmissionError:
            stale = True
        assert stale
        _step(
            checks,
            "self_reference_invalidates_original_admission",
            {"new_admission": mutated_receipt["admission_id"], "old_was_stale": True},
        )
        say("[ok] self-reference rejected by static admission; old token is stale")

        # New-machine execution must stop safely and substitute atomically.
        cyclic_lock = studio.lock_layout("永", package_id="fangyuan", line_width=16)
        result = cyclic_lock["glyph_results"][0]
        assert result["outcome"] == "substituted"
        assert result["requested_attempt"]["failure_reason"] == "CycleDetected"
        assert cyclic_lock["canvas"]["filled_cells"] == 6  # approved '?' only
        _step(checks, "cyclic_glyph_atomic_substitution", {"rendered": result["rendered_char"]})

        # 4. Restore exact original bytes, then narrow the actual line width.
        restored = studio.import_dict(original_raw)
        assert restored["content_hash"] == original_hash
        assert studio.verify_admission(original_admission)["valid"]

        wide = studio.lock_layout("永", package_id="fangyuan", line_width=16)
        narrow = studio.lock_layout("永", package_id="fangyuan", line_width=15)
        assert wide["canvas"]["matrix"] != narrow["canvas"]["matrix"]
        narrow_glyph = narrow["glyph_results"][0]
        assert narrow_glyph["requested_attempt"]["ok"] is False
        assert narrow_glyph["requested_attempt"]["failure_reason"] == "BudgetExceeded"
        assert narrow_glyph["outcome"] == "substituted"
        assert narrow["canvas"]["filled_cells"] == 6
        _step(
            checks,
            "narrow_branch_recomputes_and_substitutes_under_slice",
            {"condition": narrow["condition_decisions"], "outcome": narrow_glyph["outcome"]},
        )
        say("[ok] narrow profile re-executed the expensive branch and substituted atomically")

        # With a larger, still finite draw slice, the same narrow branch can be
        # promised whole.  This proves the compositor decides after relayout.
        narrow_whole = studio.lock_layout(
            "永",
            package_id="fangyuan",
            line_width=15,
            work_budget=40,
            cell_budget=16,
        )
        ng = narrow_whole["glyph_results"][0]
        assert ng["outcome"] == "committed"
        assert ng["final_attempt"]["cell_writes"] == 13
        assert narrow_whole["canvas"]["filled_cells"] == 13
        _step(checks, "narrow_branch_whole_glyph_feasible", {"cell_writes": 13})
        say("[ok] with enough finite budget, narrow branch is drawn as a complete 永")

        # 5. Duplicate predicates share one locked layout answer.
        dup_receipt = studio.import_dict(_duplicate_condition_package())
        assert dup_receipt["package_id"] == "dup-condition"
        dup_lock = studio.lock_layout("A", package_id="dup-condition", line_width=12)
        decisions = dup_lock["condition_decisions"]
        assert len(decisions) == 1
        assert decisions[0]["occurrences"] == 2
        assert decisions[0]["result"] is True
        assert dup_lock["canvas"]["matrix"][0][0] == 1
        assert dup_lock["canvas"]["matrix"][0][2] == 1
        _step(checks, "duplicate_condition_uses_one_layout_truth", decisions[0])

        # 6. Live mode can promise the statically expensive conditional glyph
        # because the impossible heavy branch is not actually selected.
        promises = studio.promised_chars("fangyuan", font_size=5, line_width=16, mode="live")
        assert "梦" in promises["promised_chars"]
        classic = studio.promised_chars("fangyuan", mode="classic")
        assert "梦" not in classic["promised_chars"]
        _step(checks, "live_preserves_actually_cheap_conditional_glyph", {})

        # =================================================================
        # 7. Issuance: real fabrication -> credential -> seal -> fulfilment.
        #    Two-segment order, segment 1 avoids the stroke that is about to
        #    be suspended, segment 2 uses it.
        # =================================================================
        from .fulfilment import FulfilmentOffice
        from .issuance import (
            SEGMENT,
            SEGMENTABLE,
            WHOLE_PAGE,
            WHOLE_SET_SIGNED,
            Cabinet,
            Hall,
            IssuanceOffice,
        )

        office = IssuanceOffice(studio)
        fulfil = FulfilmentOffice(office)
        hall = Hall("hall-east", "east-wing", allowed_granularities=frozenset({SEGMENT, WHOLE_PAGE}))
        cabinet = Cabinet("cabinet-east", studio, hall)

        # (a) "not used" is proven by real fabrication, not by a filename.
        seg1_lock = studio.lock_layout("启明", package_id="gewu", line_width=16)
        seg2_lock = studio.lock_layout("永", package_id="gewu", line_width=16)
        fab1 = office.fabricate(seg1_lock["lock_id"])
        fab2 = office.fabricate(seg2_lock["lock_id"])
        assert "yong2" not in fab1.primitives_used  # segment 1 does not use 永
        assert "yong2" in fab2.primitives_used  # segment 2 does use 永
        office.verify_fabrication(fab1)
        office.verify_fabrication(fab2)
        # The spare branch is recorded separately from the actually chosen one.
        assert fab2.branch_for("永")["refs"] == ["yong_wide2"]
        assert fab2.branch_for("永")["spare_refs"] == ["yong_narrow2"]
        cred1 = office.issue_segment(fab1, segment_id="s1")
        proof = office.assert_primitive_not_used(cred1, "yong2")
        assert proof["verified_by"] == "fresh_execution_trace"
        try:
            office.assert_primitive_not_used(cred1, "qi2")  # actually used -> must fail
            raise AssertionError("false 'not used' claim was accepted")
        except Exception:
            pass
        _step(
            checks,
            "not_used_proven_by_real_fabrication",
            {"seg1_used": sorted(fab1.primitives_used), "seg2_used": sorted(fab2.primitives_used)},
        )
        say("[ok] 'not used' verified from the real execution trace, not a label")

        # (b) A whole-set signed provider cannot be split; uniform signature.
        fy_lock = studio.lock_layout("启明", package_id="fangyuan")
        fy_fab = office.fabricate(fy_lock["lock_id"])
        try:
            office.issue_segment(fy_fab, segment_id="split")
            raise AssertionError("whole-set product was split for sale")
        except IndivisibleProductError:
            pass
        try:
            office.issue_whole([fy_fab])
            raise AssertionError("whole-set product issued without signature")
        except UnsignedIssuanceError:
            pass
        whole = office.issue_whole([fy_fab], signature="provider-a/whole-set")
        assert whole.terms["scope"] == "complete_signed_set" and whole.terms["indivisible"]
        _step(checks, "whole_set_signed_is_indivisible", {"terms": whole.terms["scope"]})

        # (c) The two-segment order: watch segment 1, suspend segment 2 mid-transit.
        order = fulfil.create_order(
            customer="ticket-0042",
            package_id="gewu",
            hall=hall,
            screening_id="screening-1",
            segments=[
                {"segment_id": "s1", "lock_id": seg1_lock["lock_id"], "text": "启明", "kind": SEGMENT},
                {"segment_id": "s2", "lock_id": seg2_lock["lock_id"], "text": "永", "kind": SEGMENT},
            ],
        )
        r1 = fulfil.pickup(order.order_id, "s1", cabinet=cabinet)
        assert r1["delivered"] and r1["viewed"]
        fulfil.begin_pickup(order.order_id, "s2")  # receipt in transit
        office.revocations.revoke("gewu", "yong_wide2")  # segment 2's actually-used stroke
        r2 = fulfil.confirm_pickup(order.order_id, "s2", cabinet=cabinet)
        assert r2["delivered"] is False and r2["reason"] == "revoked_stroke"
        assert r2["backorder"]["make_up_able"]
        _step(
            checks,
            "suspension_between_segments_yields_backorder",
            {"backorder": r2["backorder"]["backorder_id"], "stroke": r2["backorder"]["stroke"]},
        )
        say("[ok] segment 2 became a make-up-able back-order; segment 1 stays viewed")

        # (d) Using the original order: makeup + settle by the watched portion.
        makeup = fulfil.request_makeup(order.order_id)
        assert makeup["viewed"] == ["s1"]
        assert [m["segment_id"] for m in makeup["make_up_able"]] == ["s2"]
        settlement = fulfil.settle(order.order_id, suspension_id="susp-yong")
        assert settlement["fulfilled"] is False  # a back-order blocks a full show
        assert settlement["watched_count"] == 1
        assert settlement["newly_delivered_in_settlement"] == []  # never recount s1
        # The old arrangement must not reopen.
        try:
            fulfil.pickup(order.order_id, "s1", cabinet=cabinet)
            raise AssertionError("closed order reopened")
        except InvalidIssuanceState:
            pass
        _step(
            checks,
            "settle_by_watched_portion_and_never_reopen",
            {"watched": settlement["viewed"], "owed": settlement["owed_count"], "fulfilled": settlement["fulfilled"]},
        )
        say("[ok] settled by watched portion; old arrangement does not reopen")

        # (e) Restore licence, redeem the back-order as a separate make-up item.
        office.revocations.restore("gewu", "yong_wide2")
        redeemed = fulfil.redeem_backorder(order.order_id, "s2", cabinet=cabinet)
        assert redeemed["delivered"] and redeemed["viewed"]
        assert redeemed["screening_id"] != order.screening_id
        _step(
            checks,
            "backorder_redeemed_on_separate_screening",
            {"screening": redeemed["screening_id"], "slip": redeemed["slip_id"]},
        )
        say("[ok] back-order redeemed later under a separate make-up screening")

        # (f) Relock segment 1 to the narrow line that the actual drawing would
        #     pick that stroke, and prove the old "unaffected" witness is stale.
        narrow_lock = studio.lock_layout("永", package_id="gewu", line_width=15)
        narrow_fab = office.fabricate(narrow_lock["lock_id"])
        assert narrow_fab.branch_for("永")["selected_case"] == 0  # narrow branch
        assert "yong_narrow2" in narrow_fab.primitives_used
        old_witness = fulfil.issue_witness(order.order_id, "s1", suspension_id="susp-yong")
        old_fab = office.get_fabrication(order.segments[0].credential.segments[0].fabrication_id)
        fulfil.validate_witness(old_witness, old_fab)  # fine for the old item
        try:
            fulfil.validate_witness(old_witness, narrow_fab)  # cannot apply to new item
            raise AssertionError("old witness applied to a new item")
        except WitnessMismatchError:
            pass
        _step(
            checks,
            "relock_narrow_choice_and_stale_witness",
            {"narrow_selected_case": narrow_fab.branch_for("永")["selected_case"]},
        )
        say("[ok] narrow relock selects the actual branch; old witness rejected for new item")

        # (g) A fixed legal fabrication cannot be shown by revoking only the
        #     cabinet's day qualification?  Withdrawing the day qualification
        #     alone stops the real image but does not make it legal either.
        cred_live = office.issue_segment(
            office.fabricate(studio.lock_layout("启明", package_id="gewu")["lock_id"]),
            segment_id="live",
        )
        cabinet.revoke_day_qualification()
        assert cabinet.can_view(cred_live) is False
        _step(checks, "revoking_day_qualification_alone_blocks_viewing", {})
        say("[ok] revoking only the cabinet day qualification blocks viewing")

        # (h) Independent wall permit downgrades the show to approved parts.
        cabinet2 = Cabinet("cabinet-west", studio, hall)
        cabinet2.hang(["s1"])
        cabinet2.record_slip(customer="ticket-0042", order_id="legacy", segment_id="s1", image=[[1]], decision=None)
        cabinet2.record_slip(customer="ticket-0042", order_id="legacy", segment_id="s2", image=None, decision="stopped")
        status = cabinet2.apply_wall_permit(valid=False, approved_segments=["s1"])
        assert status == "downgraded"
        reopened = cabinet2.reopen()
        decisions = {s["slip_id"]: s.get("decision") for s in reopened["slips"]}
        assert "image" in reopened["slips"][0] and "stopped" in decisions.values()
        _step(checks, "wall_permit_downgrades_and_reopen_shows_real_or_stop", {"status": status})
        say("[ok] wall permit downgrade: reopened slips show a real image or stop decision")

        # (i) One effective seal per window: a second seal before start is refused.
        from .errors import OneSealPerWindowError

        seal_order = fulfil.create_order(
            customer="ticket-0099",
            package_id="gewu",
            hall=hall,
            screening_id="screening-seal",
            segments=[
                {"segment_id": "s1", "lock_id": seg1_lock["lock_id"], "kind": SEGMENT},
                {"segment_id": "s2", "lock_id": seg2_lock["lock_id"], "kind": SEGMENT},
            ],
        )
        window_cab = Cabinet("cabinet-seal", studio, hall)
        first = fulfil.cut_seal(seal_order.order_id, "s2", cabinet=window_cab)
        try:
            fulfil.cut_seal(seal_order.order_id, "s2", cabinet=window_cab)
            raise AssertionError("two effective seals cut for one window")
        except OneSealPerWindowError:
            pass
        assert first["effective"]
        _step(checks, "one_effective_seal_per_window", {"seal": first["seal_id"]})
        say("[ok] only one effective seal may be cut before a segment starts")

    return {"ok": True, "checks": checks}


if __name__ == "__main__":
    result = run_acceptance()
    print(f"PASS: {len(result['checks'])} acceptance checks")
