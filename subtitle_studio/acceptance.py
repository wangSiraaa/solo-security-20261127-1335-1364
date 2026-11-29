from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
from typing import Any

from .errors import StaleAdmissionError
from .inspection import InspectionOffice, ReadHead
from .studio import FontStudio


PACKAGE_DIR = Path(__file__).resolve().parent.parent / "packages"


def run_inspection_acceptance(verbose: bool = True) -> dict[str, Any]:
    """Narrative for the touring-hall remote inspection layer.

    It builds on the normal import/lock/readback entry points and proves that
    a correct picture alone cannot sign a round: only material *plus* local,
    round-bound evidence can, and only for whoever currently may sign the hall.
    """

    checks: list[dict[str, Any]] = []

    def say(message: str) -> None:
        if verbose:
            print(message)

    with tempfile.TemporaryDirectory(prefix="subtitle-inspection-") as tmp:
        studio = FontStudio(store_dir=tmp)
        studio.import_path(PACKAGE_DIR / "fangyuan.json")

        office = InspectionOffice(studio)
        # Two halls with different device grant lists and permissions.
        office.register_hall(
            "甲", approved_margin_columns=[15], allow_visible_marker=True, allow_hidden=True
        )
        office.register_hall(
            "乙", approved_margin_columns=[15], allow_visible_marker=False, allow_hidden=True
        )
        office.register_device("head-jia", "secret-jia", halls=["甲"])
        office.register_device("head-yi", "secret-yi", halls=["乙"])
        office.grant_signer("甲", "alice")
        office.grant_signer("乙", "bob")
        office.grant_checker("甲", "audit-jia")
        office.grant_checker("乙", "audit-yi")
        head_jia = ReadHead("head-jia", "secret-jia")
        head_yi = ReadHead("head-yi", "secret-yi")

        lock = studio.lock_layout("启明学校", package_id="fangyuan", line_width=16)
        protected = ["启", "明", "学", "校"]

        # --- First: a normal slip; both options must be submittable. ---------
        office.set_custody(
            "head-jia", [{"hall_id": "甲", "start_beat": 0, "end_beat": 10, "witnessed": True}]
        )
        rnd = office.open_round("甲", lock["lock_id"], protected_chars=protected, start_beat=0)
        pv = office.plan_for(rnd["round_id"], "visible")
        ph = office.plan_for(rnd["round_id"], "hidden")
        assert pv["marker_cells"] and all(
            x in pv["margin_columns"] for x, _ in pv["marker_cells"]
        )
        assert not (set(pv["margin_columns"]) & set(pv["protected_columns"]))

        vis = office.submit_inspection(
            pv["plan_id"],
            head_jia.capture(
                office.build_display(pv["plan_id"]),
                hall_id="甲",
                round_nonce=pv["round_nonce"],
                beat=1,
            ),
            "alice",
            observed_marker=pv["marker_cells"],
        )
        hid = office.submit_inspection(
            ph["plan_id"],
            head_jia.capture(
                office.build_display(ph["plan_id"]),
                hall_id="甲",
                round_nonce=ph["round_nonce"],
                beat=1,
            ),
            "alice",
        )
        assert vis["status"] == hid["status"] == "passed"
        _step(
            checks,
            "normal_slip_both_options_submittable",
            {"visible": vis["status"], "hidden": hid["status"]},
        )
        say("[ok] normal slip: visible and hidden options both signed on a complete device witness")

        # --- 甲: handoff segment cannot prove; person present; margin allowed.
        office.set_custody(
            "head-jia",
            [
                {"hall_id": "乙", "start_beat": 0, "end_beat": 2, "witnessed": True},
                {"hall_id": "甲", "start_beat": 2, "end_beat": 6, "witnessed": False},
            ],
        )
        rj = office.open_round("甲", lock["lock_id"], protected_chars=protected, start_beat=2)
        pj_v = office.plan_for(rj["round_id"], "visible")
        pj_h = office.plan_for(rj["round_id"], "hidden")
        jia_v = office.submit_inspection(
            pj_v["plan_id"],
            head_jia.capture(
                office.build_display(pj_v["plan_id"]),
                hall_id="甲",
                round_nonce=pj_v["round_nonce"],
                beat=3,
            ),
            "alice",
            observed_marker=pj_v["marker_cells"],
        )
        jia_h = office.submit_inspection(
            pj_h["plan_id"],
            head_jia.capture(
                office.build_display(pj_h["plan_id"]),
                hall_id="甲",
                round_nonce=pj_h["round_nonce"],
                beat=3,
            ),
            "alice",
        )
        assert jia_v["status"] == "passed"
        assert jia_h["status"] == "under_inspection"
        assert "current_custody_not_witnessed" in jia_h["deficiencies"]
        _step(
            checks,
            "hall_jia_visible_bypasses_broken_custody_hidden_goes_under",
            {"visible": jia_v["status"], "hidden": jia_h["deficiencies"]},
        )
        say("[ok] 甲: broken handoff -> visible pass (person present), hidden -> 欠查")

        # --- 乙: custody provable, audience must not notice -> hidden only. --
        office.set_custody(
            "head-yi", [{"hall_id": "乙", "start_beat": 0, "end_beat": 20, "witnessed": True}]
        )
        ry = office.open_round("乙", lock["lock_id"], protected_chars=protected, start_beat=4)
        py_v = office.plan_for(ry["round_id"], "visible")
        py_h = office.plan_for(ry["round_id"], "hidden")
        yi_v = office.submit_inspection(
            py_v["plan_id"],
            head_yi.capture(
                office.build_display(py_v["plan_id"]),
                hall_id="乙",
                round_nonce=py_v["round_nonce"],
                beat=5,
            ),
            "bob",
            observed_marker=py_v["marker_cells"],
        )
        yi_h = office.submit_inspection(
            py_h["plan_id"],
            head_yi.capture(
                office.build_display(py_h["plan_id"]),
                hall_id="乙",
                round_nonce=py_h["round_nonce"],
                beat=5,
            ),
            "bob",
        )
        assert yi_v["status"] == "under_inspection"
        assert "visible_marker_not_allowed_by_hall" in yi_v["deficiencies"]
        assert yi_h["status"] == "passed"
        _step(
            checks,
            "hall_yi_forbids_noticeable_marker_hidden_passes",
            {"visible": yi_v["deficiencies"], "hidden": yi_h["status"]},
        )
        say("[ok] 乙: must hide from audience -> visible refused, hidden pass; independent slip")

        # --- After the round, a same-picture old proof cannot carry a new slip.
        office.close_round(ry["round_id"])
        rnew = office.open_round("甲", lock["lock_id"], protected_chars=protected, start_beat=20)
        pn_h = office.plan_for(rnew["round_id"], "hidden")
        # The base picture is cell-for-cell identical; only the round nonce / beat
        # / hall differ.  Reuse the closed round's signed read verbatim.
        old_read = head_yi.capture(
            office.build_display(py_h["plan_id"]),
            hall_id="乙",
            round_nonce=py_h["round_nonce"],
            beat=5,
        )
        assert old_read["picture"] == pn_h["picture"]  # identical pixels, still refused
        rejected = office.submit_inspection(pn_h["plan_id"], old_read, "alice")
        assert rejected["status"] == "under_inspection"
        assert "stale_round_nonce" in rejected["deficiencies"]
        assert "outside_validity_window" in rejected["deficiencies"]
        _step(
            checks,
            "same_picture_old_proof_cannot_sign_new_round",
            {"deficiencies": rejected["deficiencies"], "identical_pixels": True},
        )
        say("[ok] identical old picture rejected for the new round (nonce/window/hall)")

        # --- Changing the template: protected glyph substituted -> plan dies.
        raw = json.loads((PACKAGE_DIR / "fangyuan.json").read_text(encoding="utf-8"))
        padded = copy.deepcopy(raw)
        padded["primitives"]["xue"] = padded["primitives"]["xue"] + [
            {"op": "square", "x": 1, "y": 1} for _ in range(12)
        ]
        studio.import_dict(padded)
        bad_lock = studio.lock_layout("启明学校", package_id="fangyuan", line_width=16)
        assert any(g["outcome"] != "committed" for g in bad_lock["glyph_results"])
        bad = office.submit_inspection(
            pn_h["plan_id"], None, "alice", current_lock_id=bad_lock["lock_id"]
        )
        assert bad["status"] == "under_inspection" and "plan_invalidated" in bad["deficiencies"]
        _step(
            checks,
            "protected_substitution_invalidates_plan",
            {"deficiencies": bad["deficiencies"]},
        )
        say("[ok] a substituted protected glyph invalidates the accepted plan")

        # --- Real ink filling the margin also invalidates a visible plan.
        studio.import_dict(raw)  # restore qualified glyphs
        qualified = studio.lock_layout("启明学校", package_id="fangyuan", line_width=16)
        fill_raw = copy.deepcopy(raw)
        fill_raw["primitives"]["xiao"].append({"op": "square", "x": 3, "y": 0})  # into col 15
        studio.import_dict(fill_raw)
        fill_lock = studio.lock_layout("启明学校", package_id="fangyuan", line_width=16)
        studio.import_dict(raw)  # keep plan picture on the qualified revision
        rfill = office.open_round("甲", qualified["lock_id"], protected_chars=protected, start_beat=40)
        pf = office.plan_for(rfill["round_id"], "visible")
        filled = office.submit_inspection(
            pf["plan_id"], None, "alice", current_lock_id=fill_lock["lock_id"]
        )
        assert filled["status"] == "under_inspection"
        assert "margin_not_free" in filled["deficiencies"]
        _step(checks, "margin_fill_invalidates_visible_plan", {"deficiencies": filled["deficiencies"]})
        say("[ok] real ink reaching the approved margin invalidates the visible plan")

        # --- Material without local evidence is only 欠查.
        no_evidence = office.submit_inspection(ph["plan_id"], None, "alice")
        assert no_evidence["status"] == "under_inspection"
        assert "missing_local_evidence" in no_evidence["deficiencies"]
        # A raw canvas readback from the studio is not on-site evidence either.
        fake = {
            "kind": "studio_canvas",
            "device_id": "head-jia",
            "hall_id": "甲",
            "round_nonce": ph["round_nonce"],
            "beat": 1,
            "picture": studio.read_canvas(lock["lock_id"]).matrix,
            "picture_hash": "",
            "credential": "forged",
        }
        forged = office.submit_inspection(ph["plan_id"], fake, "alice")
        assert forged["status"] == "under_inspection"
        _step(
            checks,
            "material_without_local_evidence_is_under_inspection",
            {"no_evidence": no_evidence["deficiencies"], "forged": forged["deficiencies"]},
        )
        say("[ok] material alone, or a studio canvas readback, is 欠查 — never a pass")

        # --- Revoking the signing post (or stale/other-hall device) blocks new.
        office.set_custody(
            "head-jia", [{"hall_id": "甲", "start_beat": 20, "end_beat": 30, "witnessed": True}]
        )
        office.revoke_signer("甲", "alice")
        revoked = office.submit_inspection(
            pn_h["plan_id"],
            head_jia.capture(
                office.build_display(pn_h["plan_id"]),
                hall_id="甲",
                round_nonce=pn_h["round_nonce"],
                beat=20,
            ),
            "alice",
        )
        assert revoked["status"] == "under_inspection"
        assert "signer_not_authorized" in revoked["deficiencies"]
        office.grant_signer("甲", "alice")
        cross = office.submit_inspection(
            pn_h["plan_id"],
            head_yi.capture(
                office.build_display(pn_h["plan_id"]),
                hall_id="甲",
                round_nonce=pn_h["round_nonce"],
                beat=20,
            ),
            "alice",
        )
        assert "device_not_registered_for_hall" in cross["deficiencies"]
        _step(
            checks,
            "revoked_signer_and_foreign_device_blocked",
            {"revoked": revoked["deficiencies"], "cross": cross["deficiencies"]},
        )
        say("[ok] revoked signing post and a device from another hall both block a new slip")

        # --- Reopening a signed slip returns the real read and the pass reason,
        #     but only to someone permitted to inspect that hall.
        reopened = office.reopen_receipt(vis["receipt_id"], "audit-jia")
        assert reopened["actual_read_picture"] == vis["actual_read_picture"]
        assert reopened["pass_reason"]
        denied = False
        try:
            office.reopen_receipt(vis["receipt_id"], "audit-yi")
        except Exception:
            denied = True
        assert denied
        _step(
            checks,
            "receipt_reopen_returns_read_and_reason_with_permission",
            {"receipt": vis["receipt_id"], "foreign_checker_denied": True},
        )
        say("[ok] reopening a slip returns the actual read + pass reason; foreign checker denied")

        # --- The acceptor can get a fresh result for another small image through
        #     the normal entry (its own round, window and witness).
        small = studio.lock_layout("永", package_id="fangyuan", line_width=16)
        office.set_custody(
            "head-jia", [{"hall_id": "甲", "start_beat": 60, "end_beat": 70, "witnessed": True}]
        )
        rsmall = office.open_round("甲", small["lock_id"], protected_chars=["永"], start_beat=60)
        ps = office.plan_for(rsmall["round_id"], "hidden")
        small_res = office.submit_inspection(
            ps["plan_id"],
            head_jia.capture(
                office.build_display(ps["plan_id"]),
                hall_id="甲",
                round_nonce=ps["round_nonce"],
                beat=60,
            ),
            "alice",
        )
        assert small_res["status"] == "passed"
        assert small_res["actual_read_picture"] == small["canvas"]["matrix"]
        _step(
            checks,
            "fresh_result_for_another_small_image",
            {"lock_id": small["lock_id"], "receipt": small_res["receipt_id"]},
        )
        say("[ok] normal entry yields a fresh result for another small image (永)")

    return {"ok": True, "checks": checks}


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

    return {"ok": True, "checks": checks}


if __name__ == "__main__":
    result = run_acceptance()
    inspection = run_inspection_acceptance()
    print(f"PASS: {len(result['checks'])} acceptance checks + {len(inspection['checks'])} inspection checks")
