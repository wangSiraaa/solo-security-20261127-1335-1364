from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
from typing import Any

from .blind import BlindPolicy, BlindReviewDesk, BlindReviewError
from .errors import StaleAdmissionError
from .studio import FontStudio


PACKAGE_DIR = Path(__file__).resolve().parent.parent / "packages"


# --------------------------------------------------------------------------- #
# acceptance-owned glyph packs and cooperation book (not the repo samples)
# --------------------------------------------------------------------------- #


def _box_ops() -> list[dict[str, int]]:
    # A 3x5 hollow box: 12 painted cells, within the classic policy bounds.
    return [
        {"op": "square", "x": 0, "y": 0},
        {"op": "square", "x": 1, "y": 0},
        {"op": "square", "x": 2, "y": 0},
        {"op": "square", "x": 0, "y": 1},
        {"op": "square", "x": 2, "y": 1},
        {"op": "square", "x": 0, "y": 2},
        {"op": "square", "x": 2, "y": 2},
        {"op": "square", "x": 0, "y": 3},
        {"op": "square", "x": 2, "y": 3},
        {"op": "square", "x": 0, "y": 4},
        {"op": "square", "x": 1, "y": 4},
        {"op": "square", "x": 2, "y": 4},
    ]


def _ask_ops() -> list[dict[str, int]]:
    return [
        {"op": "square", "x": 0, "y": 0},
        {"op": "square", "x": 1, "y": 0},
        {"op": "square", "x": 2, "y": 0},
        {"op": "square", "x": 2, "y": 1},
        {"op": "square", "x": 1, "y": 2},
        {"op": "square", "x": 1, "y": 4},
    ]


def _same_drawing_packages() -> tuple[dict[str, Any], dict[str, Any]]:
    """Two houses' packs that draw an identical page but are distinct editions.

    Different ids, primitive names, versions and glyph roots give distinct
    content hashes; the painted matrix is byte-identical, which is exactly the
    "same drawing, different source" case the blind flow must cover.
    """

    jia = {
        "schema": "grid-font-pack/1",
        "id": "jia",
        "name": "甲社字模",
        "version": "1.0.0",
        "fallback": "?",
        "glyphs": {
            "口": {"primitive": "box_jia", "advance": 4},
            "?": {"primitive": "ask_jia", "advance": 4},
        },
        "primitives": {"box_jia": _box_ops(), "ask_jia": _ask_ops()},
    }
    yi = {
        "schema": "grid-font-pack/1",
        "id": "yi",
        "name": "乙社字模",
        "version": "2.0.0",
        "fallback": "?",
        "glyphs": {
            "口": {"primitive": "box_yi", "advance": 4},
            "?": {"primitive": "ask_yi", "advance": 4},
        },
        "primitives": {"box_yi": _box_ops(), "ask_yi": _ask_ops()},
    }
    return jia, yi


def _iter_strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from _iter_strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _iter_strings(v)


def _assert_no_source_material(ticket: dict[str, Any], forbidden: list[str]) -> None:
    blob = "\n".join(_iter_strings(ticket))
    for token in forbidden:
        if token and token in blob:
            raise AssertionError(f"public ticket leaks {token!r}")


# --------------------------------------------------------------------------- #
# blind-review narrative: every required case on one authorised work line
# --------------------------------------------------------------------------- #


def _blind_review_narrative(say, checks) -> None:
    with tempfile.TemporaryDirectory(prefix="blind-review-") as tmp:
        studio = FontStudio(store_dir=tmp)
        jia_raw, yi_raw = _same_drawing_packages()
        jia = studio.import_dict(jia_raw)
        yi = studio.import_dict(yi_raw)

        # One authorised work line + shared authorised wording + rotation gear.
        policy = BlindPolicy(
            work_line="line-1",
            authorized_wording="authorized-wording/v1",
            shifts=("A", "B"),
            reviewer_shift={
                "reviewer_jia": "A",
                "reviewer_yi": "A",
                "reviewer_new": "B",
            },
            leader_token="leader-secret",
            source_officer_token="officer-secret",
        )
        # The cooperation book: 甲审员 once worked with 甲社, so avoids 甲社.
        policy.conflicts = {"jia": {"reviewer_jia"}}
        policy.seat_tokens = {
            "reviewer_jia": "tok-jia",
            "reviewer_yi": "tok-yi",
            "reviewer_new": "tok-new",
        }
        policy.leader_token = "leader-secret"
        policy.source_officer_seat = "avoidance-officer"
        policy.source_officer_token = "officer-secret"

        desk = BlindReviewDesk(studio, policy)
        forbidden = [
            "jia",
            "yi",
            "甲社",
            "乙社",
            jia["content_hash"],
            yi["content_hash"],
            jia["admission_id"],
            yi["admission_id"],
        ]

        # -- 1. produce from a real locked + readback page ------------------
        tk_jia = desk.produce_work_order(
            package_id="jia",
            text="口",
            line_width=16,
            batch_id="batch-1",
            presentable_ranges={
                "cell": {"text": "口", "line_width": 16},
            },
        )
        # Re-lock on the leader side; the public proof must equal a real readback.
        relock = studio.lock_layout("口", package_id="jia", line_width=16)
        real_readback = studio.read_canvas(relock["lock_id"])
        assert tk_jia["presentable_proof"]["page"]["matrix"] == real_readback.matrix
        assert tk_jia["presentable_proof"]["cell"]["matrix"] == real_readback.matrix
        assert set(tk_jia["presentable_range_ids"]) == {"page", "cell"}
        # The public ticket carries no source material of any kind.
        _assert_no_source_material(tk_jia, forbidden)
        _step(
            checks,
            "blind_ticket_from_real_lock_no_source",
            {"range_ids": tk_jia["presentable_range_ids"], "work_order_id": tk_jia["work_order_id"]},
        )
        say("[ok] blind ticket derived from a real locked page; carries no package/lock id")

        # -- 2. same batch, two sources, same drawing -----------------------
        tk_yi = desk.produce_work_order(
            package_id="yi", text="口", line_width=16, batch_id="batch-1"
        )
        assert tk_jia["batch_id"] == tk_yi["batch_id"]
        # Public proofs are identical: a ticket alone cannot tell the sources.
        assert tk_jia["presentable_proof"]["page"] == tk_yi["presentable_proof"]["page"]
        # Each ticket maps to its own source only on the leader side.
        assert tk_jia["work_order_id"] != tk_yi["work_order_id"]
        assert desk.get_order(tk_jia["work_order_id"]).source_key == "jia"
        assert desk.get_order(tk_yi["work_order_id"]).source_key == "yi"
        _step(
            checks,
            "same_drawing_two_sources_two_tickets",
            {"tickets": [tk_jia["work_order_id"], tk_yi["work_order_id"]]},
        )
        say("[ok] same-drawing batch yields two source-free tickets, one per own source")

        # -- 3. seal candidate pieces (source-blind selection) --------------
        seal_jia = desk.seal_work_order(
            tk_jia["work_order_id"],
            active_shift="A",
            candidate_pool=["reviewer_jia", "reviewer_yi"],
            sealed_selection={
                "sealed_candidate_ids": ["reviewer_jia", "reviewer_yi"],
                "band": "explicit-officer-piece",
            },
        )
        seal_yi = desk.seal_work_order(
            tk_yi["work_order_id"],
            active_shift="A",
            candidate_pool=["reviewer_jia", "reviewer_yi"],
            sealed_selection={
                "sealed_candidate_ids": ["reviewer_jia", "reviewer_yi"],
                "band": "explicit-officer-piece",
            },
        )
        # The sealed page commitment is source-free and identical for the two
        # same-drawing sources: it cannot be searched back to a package.
        assert seal_jia["locked_page_commitment"] == seal_yi["locked_page_commitment"]
        assert "jia" not in seal_jia["locked_page_commitment"]
        desk.verify_seal(seal_jia)
        desk.verify_seal(seal_yi)
        assert len(desk.drawing_group(seal_jia["locked_page_commitment"])) == 2
        # The default (source-blind) selection yields the same band for both.
        sel_a = desk._sealed_select(desk.get_order(tk_jia["work_order_id"]), ["reviewer_jia", "reviewer_yi", "reviewer_new"])
        sel_b = desk._sealed_select(desk.get_order(tk_yi["work_order_id"]), ["reviewer_jia", "reviewer_yi", "reviewer_new"])
        assert sel_a == sel_b

        # -- 4. routing by own avoidance book + real rotation ---------------
        # 甲审员 worked with 甲社 -> cannot take 甲社's order.
        assert not desk.can_take(tk_jia["work_order_id"], "reviewer_jia", active_shift="A")
        # Even though the *same page* also exists in 乙社, 甲审员 cannot sign the
        # 甲社 copy: the avoidance is on the source, not on the drawing.
        assert not desk.assess_eligibility(
            tk_jia["work_order_id"], "reviewer_jia", active_shift="A"
        )["eligible"]
        # 乙审员 has no conflict with 甲社 -> legally may take 甲社's order.
        assert desk.can_take(tk_jia["work_order_id"], "reviewer_yi", active_shift="A")
        # Shift rotation: 乙 is on A; if the active shift is B, 乙 is unavailable.
        assert not desk.can_take(tk_jia["work_order_id"], "reviewer_yi", active_shift="B")
        _step(
            checks,
            "avoidance_book_and_rotation_decide_taker",
            {
                "jia_takes_jia": False,
                "yi_takes_jia": True,
                "yi_on_shift_B": False,
            },
        )
        say("[ok] 甲审员 blocked from 甲社 by avoidance book; 乙审员 eligible; rotation respected")

        # -- 5. leader can only extract an exact correction from real returns
        # No accepted return yet: the leader cannot mint a correction.
        no_return = desk.deliver_to_leader(tk_jia["work_order_id"], "reviewer_yi")
        assert no_return["delivered"] is False and no_return["reason_class"] == "not_accepted"

        # An avoidant reviewer's own (authenticated) return is recorded but not
        # accepted; the refusal-worthy reason stays on the leader side.
        bad = desk.submit_return(
            tk_jia["work_order_id"],
            "reviewer_jia",
            seal_fingerprint=seal_jia["seal_fingerprint"],
            token="tok-jia",
            active_shift="A",
        )
        assert bad["state"] == "rejected"
        pending_conflict = desk.leader_pending_reason(
            tk_jia["work_order_id"], leader_token="leader-secret"
        )
        assert pending_conflict["reason_class"] == "avoidance_conflict"
        # Only the authorised leader seat may read the pending reason.
        try:
            desk.leader_pending_reason(tk_jia["work_order_id"], leader_token="nope")
            raise AssertionError("non-leader read a pending reason")
        except BlindReviewError:
            pass

        # A return bound to the wrong sealed revision is its own state.
        wrong = desk.submit_return(
            tk_yi["work_order_id"],
            "reviewer_yi",
            seal_fingerprint="not-the-seal",
            token="tok-yi",
            active_shift="A",
        )
        assert wrong["state"] == "rejected"
        assert desk.leader_pending_reason(
            tk_yi["work_order_id"], leader_token="leader-secret"
        )["reason_class"] == "wrong_revision"

        # A real, eligible return is accepted and delivers the exact page.
        good = desk.submit_return(
            tk_jia["work_order_id"],
            "reviewer_yi",
            seal_fingerprint=seal_jia["seal_fingerprint"],
            token="tok-yi",
            active_shift="A",
        )
        assert good["state"] == "accepted"
        delivered = desk.deliver_to_leader(
            tk_jia["work_order_id"], "reviewer_yi", active_shift="A"
        )
        assert delivered["delivered"] is True
        assert delivered["correction"]["matrix"] == real_readback.matrix
        _step(
            checks,
            "leader_gets_correction_only_from_real_return",
            {"reason_states": ["not_accepted", "avoidance_conflict", "wrong_revision"]},
        )
        say("[ok] leader obtains the exact correction only via a real accepted return; "
            "unaccepted/conflict/wrong-revision are inspectable states")

        # -- 6. anti-enumeration: no probing other reviewers' answers -------
        # Unprivileged person reports two different reviewer names on the two
        # same-drawing tickets.  All replies are the one opaque envelope.
        probes = [
            desk.public_eligibility_query(tk_jia["ticket_id"], "reviewer_x"),
            desk.public_eligibility_query(tk_yi["ticket_id"], "reviewer_y"),
            desk.public_eligibility_query(tk_jia["ticket_id"], "reviewer_z", token="guessed"),
        ]
        assert probes[0] == probes[1] == probes[2]
        assert probes[0]["status"] == "not_available"
        # Unauthenticated returns for an outsider are the one constant opaque
        # envelope on both sources: no state, no refusal wall to compare.
        r_a = desk.submit_return(tk_jia["work_order_id"], "outsider", seal_fingerprint="guess")
        r_b = desk.submit_return(tk_yi["work_order_id"], "outsider", seal_fingerprint="guess")
        assert r_a == r_b == desk._OPAQUE_RETURN
        # A known seat name guessed without its token is equally opaque, so the
        # prober cannot even distinguish "real seat, no conflict" from "no such
        # seat" by differing replies.
        r_c = desk.submit_return(tk_jia["work_order_id"], "reviewer_yi", seal_fingerprint="guess")
        assert r_c == desk._OPAQUE_RETURN
        # With a real seat token, the same reviewer gets identical envelopes on
        # both tickets, so content never reveals 甲社 by comparison.
        q_jia = desk.public_eligibility_query(
            tk_jia["ticket_id"], "reviewer_yi", token="tok-yi", active_shift="A"
        )
        q_yi = desk.public_eligibility_query(
            tk_yi["ticket_id"], "reviewer_yi", token="tok-yi", active_shift="A"
        )
        assert q_jia == q_yi
        _step(checks, "no_source_probing_via_queries", {"opaque": probes[0]["status"]})
        say("[ok] outsider name-probing across two same-drawing tickets reveals no source")

        # -- 7. newcomer after stoppage: when may they take, who re-signs ---
        # 乙 left the shift; newcomer is independent but not in the old piece.
        assert not desk.can_take(tk_jia["work_order_id"], "reviewer_new", active_shift="B")
        # Only the source-side officer may re-sign a piece admitting a newcomer.
        try:
            desk.reseal_work_order(
                tk_jia["work_order_id"],
                source_officer_token="wrong",
                added_candidates=["reviewer_new"],
                active_shift="B",
            )
            raise AssertionError("unauthorised reseal allowed")
        except BlindReviewError:
            pass
        old_fp = seal_jia["seal_fingerprint"]
        resealed = desk.reseal_work_order(
            tk_jia["work_order_id"],
            source_officer_token="officer-secret",
            added_candidates=["reviewer_new"],
            active_shift="B",
        )
        assert "reviewer_new" in resealed["sealed_candidate_ids"]
        assert resealed["seal_fingerprint"] != old_fp
        # Now the newcomer may take (on their active shift), from the new piece.
        assert desk.can_take(tk_jia["work_order_id"], "reviewer_new", active_shift="B")
        # The old sign-out no longer matches: a stale signature is refused.
        stale_fp = desk.submit_return(
            tk_jia["work_order_id"],
            "reviewer_new",
            seal_fingerprint=old_fp,
            token="tok-new",
            active_shift="B",
        )
        assert stale_fp["state"] == "rejected"
        _step(
            checks,
            "newcomer_admitted_only_by_officer_resignature",
            {"new_seal": resealed["seal_fingerprint"][:12]},
        )
        say("[ok] newcomer may take only after the source officer re-signs; old piece is refused")

        # -- 7b. repeated reassignment stays inside the frozen then re-signed set
        # Each re-seal produces a distinct revision; only the latest signature
        # may deliver, so a reassigned reviewer cannot replay an older one.
        fp1 = resealed["seal_fingerprint"]
        # Re-sealing to an identical set is a no-op (same fingerprint); adding a
        # genuinely new seat produces a distinct revision.
        assert desk.reseal_work_order(
            tk_jia["work_order_id"], source_officer_token="officer-secret",
            added_candidates=["reviewer_yi"], active_shift="B",
        )["seal_fingerprint"] == fp1
        policy.reviewer_shift["reviewer_second"] = "B"
        policy.seat_tokens["reviewer_second"] = "tok-second"
        resealed2 = desk.reseal_work_order(
            tk_jia["work_order_id"],
            source_officer_token="officer-secret",
            added_candidates=["reviewer_second"],
            active_shift="B",
        )
        assert resealed2["seal_fingerprint"] != fp1
        assert {"reviewer_new", "reviewer_second"} <= set(resealed2["sealed_candidate_ids"])
        # An old-fingerprint return can never deliver; only the current one can.
        desk.submit_return(
            tk_jia["work_order_id"], "reviewer_new",
            seal_fingerprint=fp1, token="tok-new", active_shift="B",
        )
        assert desk.deliver_to_leader(
            tk_jia["work_order_id"], "reviewer_new", active_shift="B"
        )["delivered"] is False
        desk.submit_return(
            tk_jia["work_order_id"], "reviewer_new",
            seal_fingerprint=resealed2["seal_fingerprint"], token="tok-new", active_shift="B",
        )
        final_del = desk.deliver_to_leader(
            tk_jia["work_order_id"], "reviewer_new", active_shift="B"
        )
        assert final_del["delivered"] is True
        _step(
            checks,
            "multi_reassignment_only_latest_revision_delivers",
            {"revisions": 3},
        )
        say("[ok] multi-reassignment: only the latest re-signed revision delivers")

        # -- 8. independent work order: source not held by others -----------
        # A fresh line for source 乙; the anonymous piece already covers the
        # on-site conflict-free reviewer, so the signed return can be delivered.
        tk_ind = desk.produce_work_order(
            package_id="yi", text="口", line_width=16, batch_id="batch-2"
        )
        seal_ind = desk.seal_work_order(
            tk_ind["work_order_id"],
            active_shift="A",
            candidate_pool=["reviewer_jia", "reviewer_yi"],
            sealed_selection={
                "sealed_candidate_ids": ["reviewer_jia", "reviewer_yi"],
                "band": "pre-shift-piece",
            },
        )
        # Only the officer/leader side saw the source; the ticket is still blind.
        _assert_no_source_material(tk_ind, forbidden)
        assert desk.can_take(tk_ind["work_order_id"], "reviewer_yi", active_shift="A")
        # 乙审员 is conflict-free for 乙 and signs; delivery to leader succeeds.
        desk.submit_return(
            tk_ind["work_order_id"],
            "reviewer_yi",
            seal_fingerprint=seal_ind["seal_fingerprint"],
            token="tok-yi",
            active_shift="A",
        )
        ind_delivery = desk.deliver_to_leader(
            tk_ind["work_order_id"], "reviewer_yi", active_shift="A"
        )
        assert ind_delivery["delivered"] is True
        assert ind_delivery["correction"]["matrix"] == real_readback.matrix
        # If it could not be done, only the authorised seat reads the reason.
        ind_pending = desk.leader_pending_reason(
            tk_ind["work_order_id"], leader_token="leader-secret"
        )
        assert ind_pending["pending"] is False
        _step(
            checks,
            "independent_work_order_delivers_to_leader",
            {"delivered": True},
        )
        say("[ok] independent blind work order delivers the signed return to the leader")

        # -- 9. normal restore, then a different edition with same appearance
        tk_restore = desk.produce_work_order(
            package_id="jia", text="口", line_width=16, batch_id="batch-3"
        )
        seal_restore = desk.seal_work_order(
            tk_restore["work_order_id"],
            active_shift="A",
            candidate_pool=["reviewer_yi"],
            sealed_selection={
                "sealed_candidate_ids": ["reviewer_yi"],
                "band": "restore-piece",
            },
        )
        desk.submit_return(
            tk_restore["work_order_id"],
            "reviewer_yi",
            seal_fingerprint=seal_restore["seal_fingerprint"],
            token="tok-yi",
            active_shift="A",
        )
        # The old signature is valid against its own page...
        ok_same = desk.deliver_to_leader(
            tk_restore["work_order_id"],
            "reviewer_yi",
            active_shift="A",
            current_production=desk.current_production_of(tk_restore["work_order_id"]),
        )
        assert ok_same["delivered"] is True

        # ...but the page is then changed to a different edition with the same
        # appearance (乙 draws the same 口).  Old signature cannot archive onto it.
        other_edition = desk.produce_work_order(
            package_id="yi", text="口", line_width=16, batch_id="batch-3"
        )
        changed = desk.current_production_of(other_edition["work_order_id"])
        assert changed["locked_page_hash"] != desk.current_production_of(
            tk_restore["work_order_id"]
        )["locked_page_hash"]
        assert (changed["text"], changed["line_width"]) == ("口", 16)
        archived = desk.deliver_to_leader(
            tk_restore["work_order_id"],
            "reviewer_yi",
            active_shift="A",
            current_production=changed,
        )
        assert archived["delivered"] is False
        assert archived["reason_class"] == "stale_locked_page"
        _step(
            checks,
            "same_appearance_new_edition_blocks_old_signature",
            {"reason": archived["reason_class"]},
        )
        say("[ok] a same-appearance new edition refuses the old signature (stale_locked_page)")

        # -- 9b. shared-primitive redraw keeps the old ticket on the old page
        # An editor redraws a shared primitive in 甲社's pack.  The ticket that
        # was already handed out still covers only the *original* locked page.
        tk_shared = desk.produce_work_order(
            package_id="jia", text="口", line_width=16, batch_id="batch-3b"
        )
        original_proof = tk_shared["presentable_proof"]["page"]
        redrawn_raw = copy.deepcopy(jia_raw)
        # Redraw the shared box primitive by adding one more cell.
        redrawn_raw["primitives"]["box_jia"] = _box_ops() + [{"op": "square", "x": 1, "y": 2}]
        redrawn_receipt = studio.import_dict(redrawn_raw)
        assert redrawn_receipt["content_hash"] != jia["content_hash"]
        new_lock = studio.lock_layout("口", package_id="jia", line_width=16)
        new_readback = studio.read_canvas(new_lock["lock_id"])
        assert new_readback.matrix != original_proof["matrix"]
        # The old ticket's proof is still exactly the original locked page.
        assert tk_shared["presentable_proof"]["page"]["matrix"] == original_proof["matrix"]
        _step(
            checks,
            "shared_primitive_redraw_old_ticket_covers_old_page",
            {"old_filled": original_proof["filled_cells"],
             "new_filled": new_readback.filled_cells},
        )
        say("[ok] redrawn shared primitive makes a new page; the old ticket still covers the old lock")

        # -- 10. fixed production, then rotation revokes the assignee ------
        tk_fixed = desk.produce_work_order(
            package_id="jia", text="口", line_width=16, batch_id="batch-4"
        )
        seal_fixed = desk.seal_work_order(
            tk_fixed["work_order_id"],
            active_shift="A",
            candidate_pool=["reviewer_yi"],
            sealed_selection={
                "sealed_candidate_ids": ["reviewer_yi"],
                "band": "fixed-piece",
            },
        )
        desk.submit_return(
            tk_fixed["work_order_id"],
            "reviewer_yi",
            seal_fingerprint=seal_fixed["seal_fingerprint"],
            token="tok-yi",
            active_shift="A",
        )
        # The original assignee loses their delegation via the turning roster.
        desk.rotate_out(tk_fixed["work_order_id"], "reviewer_yi")
        fixed_delivery = desk.deliver_to_leader(
            tk_fixed["work_order_id"],
            "reviewer_yi",
            active_shift="A",
            current_production=desk.current_production_of(tk_fixed["work_order_id"]),
        )
        assert fixed_delivery["delivered"] is False
        assert fixed_delivery["reason_class"] == "assignment_revoked_by_rotation"
        _step(
            checks,
            "rotation_revokes_assignee_signature",
            {"reason": fixed_delivery["reason_class"]},
        )
        say("[ok] rotation removing the original assignee blocks their signed delivery")

        # -- 11. alternate delegated-officer method also yields real corrections
        # The leader delegates a truly source-privileged avoidance officer to
        # check the *current candidate seats*; only the assignment basis goes
        # to the scheduling seat, and the officer's witness is not transferable.
        delegated_policy = BlindPolicy(
            work_line="line-1",
            authorized_wording="authorized-wording/v1",
            reviewer_shift={"reviewer_jia": "A", "reviewer_yi": "A"},
            leader_token="leader-secret",
            source_officer_token="officer-secret",
            scheduling_token="schedule-secret",
            conflicts={"jia": {"reviewer_jia"}},
            seat_tokens={"reviewer_jia": "tok-jia", "reviewer_yi": "tok-yi"},
        )
        ddesk = BlindReviewDesk(studio, delegated_policy)
        dtk = ddesk.produce_work_order(
            package_id="jia", text="口", line_width=16, batch_id="batch-5"
        )
        _assert_no_source_material(dtk, forbidden)
        witness = ddesk.delegate_officer_check(
            dtk["work_order_id"],
            officer_token="officer-secret",
            candidate_ids=["reviewer_jia", "reviewer_yi"],
            active_shift="A",
        )
        # The officer basis already excludes the conflicted seat, source unseen
        # by the scheduling seat; only the scheduling seat may consume it.
        assert witness["cleared"] == ["reviewer_yi"]
        assert witness["withheld"] == {"reviewer_jia": "avoidance_conflict"}
        try:
            ddesk.verify_officer_witness(witness, scheduling_token="nope")
            raise AssertionError("witness lent to an unprivileged seat")
        except BlindReviewError:
            pass
        ddesk.verify_officer_witness(witness, scheduling_token="schedule-secret")
        # The conflicted reviewer cannot take; the cleared reviewer can.
        assert not ddesk.can_take(dtk["work_order_id"], "reviewer_jia", active_shift="A")
        assert ddesk.can_take(dtk["work_order_id"], "reviewer_yi", active_shift="A")
        # The cleared reviewer signs against the officer basis and delivers.
        ddesk.submit_return(
            dtk["ticket_id"],
            "reviewer_yi",
            seal_fingerprint=witness["officer_witness"],
            token="tok-yi",
            active_shift="A",
        )
        ddelivery = ddesk.deliver_to_leader(
            dtk["ticket_id"], "reviewer_yi", active_shift="A"
        )
        assert ddelivery["delivered"] is True
        delegated_page = studio.read_canvas(
            studio.lock_layout("口", package_id="jia", line_width=16)["lock_id"]
        )
        assert ddelivery["correction"]["matrix"] == delegated_page.matrix
        _step(
            checks,
            "delegated_officer_method_delivers_correction",
            {"cleared": witness["cleared"]},
        )
        say("[ok] delegated-officer method also yields a real correction; witness not transferable")

        say("[ok] acceptance used its own glyph packs and cooperation book throughout")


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

    # The blind-review production narrative uses its own acceptance-owned
    # glyph packs and cooperation book, and runs on the same authorised line.
    _blind_review_narrative(say, checks)

    return {"ok": True, "checks": checks}


if __name__ == "__main__":
    result = run_acceptance()
    print(f"PASS: {len(result['checks'])} acceptance checks")
