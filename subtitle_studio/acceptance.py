from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
from typing import Any

from .errors import (
    DisclosureError,
    ExpiredCredentialError,
    StaleAdmissionError,
    UnqualifiedPressError,
    WrongPlateError,
)
from .studio import FontStudio
from .archive import Archive
from .verify import APPROVED, PRIVATE, Region, Verifier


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

        # 7. Ordinary enrollment of a page with both public text and a private
        # seal, plus plate credentials that survive a pixel-identical revision.
        archive, plate_checks = _plate_and_archive_story(studio, tmp)
        checks.extend(plate_checks)

        # 8. The bounded verification service.
        verify_checks = _verification_story(studio, tmp)
        checks.extend(verify_checks)

        # 9. Extensibility: an unfamiliar package, an on-site press, and a
        # different disclosure boundary all work without code changes.
        checks.extend(_extensibility_story(studio, tmp))

    return {"ok": True, "checks": checks}


def _extensibility_story(studio: FontStudio, tmp: str) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []

    # A "stranger" package the archive has never seen: one glyph with a long
    # horizontal bar spanning columns 0..7 at row 2.
    stranger = {
        "id": "onsite-pack",
        "fallback": "?",
        "glyphs": {"且": "bar", "?": "ask"},
        "primitives": {
            "bar": [{"op": "square", "x": x, "y": 2} for x in range(8)],
            "ask": [{"op": "square", "x": 1, "y": 4}],
        },
    }
    studio.import_dict(stranger)

    # An on-site press, registered at intake time with its own machine slice.
    archive = Archive(Path(tmp) / "archive_onsite")
    machine = {"canvas_width": 16, "canvas_height": 6, "work_budget": 40, "cell_budget": 24}
    archive.register_press("press_onsite", machine=machine)
    archive.open_shift("shift_onsite", qualified_presses=["press_onsite"])

    lock = studio.lock_layout(
        "且",
        package_id="onsite-pack",
        line_width=16,
        work_budget=machine["work_budget"],
        cell_budget=machine["cell_budget"],
    )
    cred = studio.issue_plate_credential(lock["lock_id"], press_id="press_onsite")
    order = archive.open_plate_order(credential_id=cred["credential_id"], shift_id="shift_onsite")
    delivery = archive.record_delivery(
        credential_id=cred["credential_id"],
        press_id="press_onsite",
        delivery_no="ON-1",
        actual_matrix=lock["canvas"]["matrix"],
        shift_id="shift_onsite",
    )
    enrollment = archive.enroll(order["order_id"], delivery["delivery_id"], plates=studio.plates)
    assert enrollment["version"] == 1
    _step(checks, "stranger_package_and_onsite_press_enroll", {"package": "onsite-pack"})

    # A different disclosure boundary from the earlier story: public columns
    # 0..3, private columns 4..15.  The bar crosses at seam 4.
    matrix = lock["canvas"]["matrix"]
    regions = [
        Region("public_left", APPROVED, 0, 4),
        Region("private_right", PRIVATE, 4, 16),
    ]
    verifier = Verifier(verifier_id="ver_onsite")
    session = verifier.intake_witness(matrix, regions)
    answer = verifier.challenge_linkage(session["handoff_id"], axis="vertical", seam=4)
    assert answer["proven"] and answer["crossings"]
    assert all(c["seam"] == 4 for c in answer["crossings"])
    assert answer["private_cells_exposed"] is False
    _step(
        checks,
        "different_disclosure_boundary_crossing",
        {"seam": 4, "crossings": len(answer["crossings"])},
    )
    return checks


def _plate_and_archive_story(studio: FontStudio, tmp: str) -> tuple[Archive, list[dict[str, Any]]]:
    checks: list[dict[str, Any]] = []
    archive = Archive(Path(tmp) / "archive")

    machine = {"canvas_width": 16, "canvas_height": 6, "work_budget": 32, "cell_budget": 12}
    archive.register_press("press_a", machine=machine)
    archive.register_press("press_b", machine=dict(machine))
    archive.open_shift("shift_1", qualified_presses=["press_a"])
    _step(checks, "archive_shift_and_presses", {"shift": "shift_1", "qualified": ["press_a"]})

    # A page whose 王 is whole (public text); ordinary enrollment.
    lock = studio.lock_layout("王", package_id="fangyuan", line_width=16)
    cred_a = studio.issue_plate_credential(lock["lock_id"], press_id="press_a")
    assert cred_a["all_whole"] and cred_a["substituted_count"] == 0

    order = archive.open_plate_order(credential_id=cred_a["credential_id"], shift_id="shift_1")
    delivery = archive.record_delivery(
        credential_id=cred_a["credential_id"],
        press_id="press_a",
        delivery_no="A-0001",
        actual_matrix=lock["canvas"]["matrix"],
        shift_id="shift_1",
    )
    enrollment = archive.enroll(order["order_id"], delivery["delivery_id"], plates=studio.plates)
    assert enrollment["version"] == cred_a["version"]
    _step(checks, "ordinary_enrollment_whole_and_seal_page", {"enrollment": enrollment["enrollment_id"]})

    # A revised package that happens to print exactly the same pixels still
    # produces a new version and a distinct credential.
    raw = json.loads((PACKAGE_DIR / "fangyuan.json").read_text(encoding="utf-8"))
    revised_raw = copy.deepcopy(raw)
    revised_raw["version"] = "1.0.1-revised"
    studio.import_dict(revised_raw)
    revised_lock = studio.lock_layout("王", package_id="fangyuan", line_width=16)
    assert revised_lock["canvas"]["matrix"] == lock["canvas"]["matrix"]
    cred_b = studio.issue_plate_credential(revised_lock["lock_id"])
    assert cred_b["version"] == cred_a["version"] + 1
    assert cred_b["credential_id"] != cred_a["credential_id"]
    assert cred_b["supersedes"] == cred_a["credential_id"]
    _step(
        checks,
        "pixel_identical_revision_gets_new_version",
        {"version": cred_b["version"], "supersedes": cred_a["credential_id"]},
    )

    # Present the ORIGINAL delivery receipt against the NEW order -> wrong plate.
    new_order = archive.open_plate_order(credential_id=cred_b["credential_id"], shift_id="shift_1")
    wrong = False
    try:
        archive.enroll(new_order["order_id"], delivery["delivery_id"], plates=studio.plates)
    except WrongPlateError:
        wrong = True
    assert wrong
    _step(checks, "pixel_identical_other_revision_is_wrong_plate", {"rejected": True})

    # Restore the old revision; a credential rerun on an unqualified press is
    # refused even though the matrix is identical.
    studio.import_dict(raw)
    order_old = archive.open_plate_order(credential_id=cred_a["credential_id"], shift_id="shift_1")
    bad_delivery = archive.record_delivery(
        credential_id=cred_a["credential_id"],
        press_id="press_b",
        delivery_no="B-0001",
        actual_matrix=lock["canvas"]["matrix"],
        shift_id="shift_1",
    )
    unqualified = False
    try:
        archive.enroll(order_old["order_id"], bad_delivery["delivery_id"], plates=studio.plates)
    except UnqualifiedPressError:
        unqualified = True
    assert unqualified
    _step(checks, "unqualified_press_refused", {"rejected": True})

    # Expiry: history stays verifiable, but a fresh print is refused.
    studio.expire_plate_credential(cred_a["credential_id"])
    history = archive.verify_enrollment(enrollment["enrollment_id"], plates=studio.plates)
    assert history["valid"] and history["historical_only"]

    exp_order = archive.open_plate_order(credential_id=cred_a["credential_id"], shift_id="shift_1")
    exp_delivery = archive.record_delivery(
        credential_id=cred_a["credential_id"],
        press_id="press_a",
        delivery_no="A-0002",
        actual_matrix=lock["canvas"]["matrix"],
        shift_id="shift_1",
    )
    expired = False
    try:
        archive.enroll(exp_order["order_id"], exp_delivery["delivery_id"], plates=studio.plates)
    except ExpiredCredentialError:
        expired = True
    assert expired
    _step(checks, "expired_credential_history_yes_new_print_no", {"history_ok": True, "new_print": "refused"})

    return archive, checks


def _verification_story(studio: FontStudio, tmp: str) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []

    # A page where public text is column 0 and the seal is private.  In 王 the
    # horizontal strokes leave column 0 and continue into the seal.
    lock = studio.lock_layout("王", package_id="fangyuan", line_width=16)
    matrix = lock["canvas"]["matrix"]
    regions = [
        Region("public_col", APPROVED, 0, 1),
        Region("private_seal", PRIVATE, 1, 16),
    ]

    # --- Path chosen: full-page source retained at intake, reopened on demand,
    # with per-region local proofs also taken at print time (so they survive a
    # later revocation).  Both routes are actually deliverable.
    # Case 1: the dispute arrives while the source is still reopenable.
    live = Verifier(verifier_id="ver_live")
    live_session = live.intake_witness(matrix, regions)
    live_id = live_session["handoff_id"]

    # Per-region proofs are taken at print time: public cells are independently
    # verifiable; the private region yields only a non-readback description.
    public_att = live.serve_approved(live_id)["attestations"]["public_col"]
    assert live.verify_approved_attestation(public_att)["boundary_contained"]
    assert live_session["private_descriptions"]["private_seal"]["payload"]["readback"] is False
    private_readback_refused = False
    try:
        live.serve_approved(live_id, ["private_seal"])
    except DisclosureError:
        private_readback_refused = True
    assert private_readback_refused
    _step(checks, "per_region_proofs_public_only", {"private_readback_refused": True})

    # Late linkage challenge: the last horizontal stroke continues into the
    # private region.  Reopening proves *which* stroke crossed without copying
    # the seal.  Authorization history is sealed for the archive to audit.
    answer = live.challenge_linkage(live_id)
    assert answer["proven"] and answer["crossings"]
    assert answer["private_cells_exposed"] is False
    assert live.verify_minimal_proof(live_id, answer["minimal_proof"])
    auth_ev = live.authorization_evidence(live_id)
    assert live.verify_authorization_evidence(live_id, auth_ev)["valid"]
    _step(
        checks,
        "late_linkage_provable_while_source_open",
        {"crossings": len(answer["crossings"]), "exposes_private": False},
    )

    # --- Case 2: permission to reopen is later revoked, but public-region
    # attestations were already signed.  The crossing becomes unprovable; the
    # public part still stands and the service never becomes a whole-page witness.
    revoked = Verifier(verifier_id="ver_revoked")
    revoked_session = revoked.intake_witness(matrix, regions)
    revoked_id = revoked_session["handoff_id"]
    revoked.revoke_reopen(revoked_id)

    late = revoked.challenge_linkage(revoked_id)
    assert late["proven"] is False and late["linkage_unprovable"] is True
    assert late["whole_page_witness"] is False
    still_public = revoked.serve_approved(revoked_id)
    assert still_public["served"] == ["public_col"] and still_public["whole_page_witness"] is False
    revoked_ev = revoked.authorization_evidence(revoked_id)
    assert revoked.verify_authorization_evidence(revoked_id, revoked_ev)["revocation_count"] == 1
    _step(
        checks,
        "revoked_reopen_cannot_prove_linkage_nor_witness_page",
        {"unprovable": True, "public_still_served": still_public["served"]},
    )

    # --- The alternative deliverable design: local proofs only.  Public part
    # survives forever, but a late cross-seam linkage was never capturable.
    local = Verifier(verifier_id="ver_local")
    local_session = local.intake_witness(matrix, regions, design="local_proofs")
    assert local_session["full_source_retained"] is False
    local_answer = local.challenge_linkage(local_session["handoff_id"])
    assert local_answer["proven"] is False
    assert local.serve_approved(local_session["handoff_id"])["served"] == ["public_col"]
    _step(checks, "local_proofs_route_public_only", {"crossing_unprovable": True})

    # --- A handoff retained without any reopenable full source: same outcome,
    # no inference from the public text.
    no_source = Verifier(verifier_id="ver_nosource")
    ns_session = no_source.intake_witness(matrix, regions, retain_full_source=False)
    ns = no_source.challenge_linkage(ns_session["handoff_id"])
    assert ns["proven"] is False and ns["linkage_unprovable"] is True
    _step(checks, "no_reopenable_handoff_means_unprovable", {"unprovable": True})

    return checks


if __name__ == "__main__":
    result = run_acceptance()
    print(f"PASS: {len(result['checks'])} acceptance checks")
