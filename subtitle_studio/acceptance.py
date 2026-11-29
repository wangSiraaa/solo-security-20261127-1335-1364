from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
from typing import Any

from .errors import StaleAdmissionError
from .studio import FontStudio


PACKAGE_DIR = Path(__file__).resolve().parent.parent / "packages"
PASSAGE_PACKAGE = PACKAGE_DIR / "drill_passage.json"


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


# --------------------------------------------------------------------------- #
# isolation drill: duty notice cards
# --------------------------------------------------------------------------- #

DRILL_COMMANDS = [
    {"command_id": "east", "label": "改走东廊", "glyph_char": "东"},
    {"command_id": "west", "label": "改走西廊", "glyph_char": "西"},
    {"command_id": "home", "label": "归位", "glyph_char": "归"},
]


def run_drill_acceptance(verbose: bool = True, mode: str = "auxiliary") -> dict[str, Any]:
    """End-to-end narrative for the duty notice card service.

    The supplier may keep changing the drill *theme* font package, but only the
    shift desk's approval can issue a channel command.  We walk normal reads,
    ambiguity, a re-read, a continuation card (single mode) / backup code card
    (auxiliary mode), supplier package swaps, reused serials, and a handover that
    reads back exactly which cells were seen and what guidance was given, all
    the way to the fictional east/west channel controller.
    """

    from .cards import CardDesk
    from .errors import AuthorityError, CardError, StaleCardScheduleError
    from .gate import ChannelController

    checks: list[dict[str, Any]] = []

    def say(message: str) -> None:
        if verbose:
            print(message)

    with tempfile.TemporaryDirectory(prefix="drill-card-") as tmp:
        studio = FontStudio(store_dir=Path(tmp) / "studio")
        studio.import_path(PASSAGE_PACKAGE)
        desk = CardDesk(studio, store_dir=Path(tmp) / "desk")
        controller = ChannelController(desk, trusted_signer=desk.signer, current_shift="A")

        # 1. Schedule: row 0 of east/west/home is 110 / 101 / 001 and lower rows match.
        sched = desk.make_schedule(
            shift="A",
            package_id="drill-passage",
            commands=DRILL_COMMANDS,
            approval_id="approval-A-001",
            card_mode=mode,
            valid_from=0,
            valid_until=100,
        )
        row0 = {cid: sched.commands[cid]["board"][0] for cid in ("east", "west", "home")}
        assert row0 == {"east": [1, 1, 0], "west": [1, 0, 1], "home": [0, 0, 1]}, row0
        assert all(
            sched.commands[cid]["board"][1:] == sched.commands["east"]["board"][1:]
            for cid in ("west", "home")
        )
        _step(checks, "schedule_renders_real_lit_cells", {"row0": row0})
        say("[ok] scheduled; row0 east=110 west=101 home=001, lower rows identical")

        # 2. Normal read resolves a unique command and the gate opens it.
        main = desk.issue_main(sched.schedule_id, approval_id="approval-A-001", truth_command="east")
        ctrl = ChannelController(desk, trusted_signer=desk.signer, current_shift="A")
        opened = ctrl.present(main.card_id, observed_at=10)
        assert opened["status"] == "resolved" and opened["command"] == "east"
        assert opened["opened"] == "east" and ctrl.status()["east"] == "open"
        _step(checks, "normal_read_opens_east", {"decision": opened["status"], "opened": opened["opened"]})
        say("[ok] normal read resolved east and the gate opened the east channel")

        # 3. Only the first cell readable: 1 -> {east, west}.  The gate must not open.
        amb = ctrl.present(main.card_id, observed_cells=[[0, 0]], observed_values="1", observed_at=11)
        assert amb["status"] == "needs_reread"
        assert set(amb["candidates"]) == {"east", "west"}
        assert amb["opened"] is None
        # The re-read proposal must expose a cell that genuinely separates them.
        proposal = desk.propose_reread(main.card_id, observed_cells=[[0, 0]], observed_at=12)
        assert proposal["required_cells"] == [[1, 0]] or [0, 0] not in proposal["required_cells"]
        assert [0, 0] not in proposal["required_cells"]
        # A pending re-read sheet can be delivered to the channel entry; it is
        # not a command, so it cannot open anything by itself.
        sheet = ctrl.deliver_reread_request(
            main.card_id, proposal=proposal, note="东/西未分，需补读第二格", at=12
        )
        assert sheet["verb"] == "deliver_reread_request"
        assert sheet["required_cells"] == proposal["required_cells"]
        assert ctrl.status()["east"] == "open"  # unchanged by a sheet
        _step(
            checks,
            "first_cell_only_is_ambiguous_and_reread_is_helpful",
            {"candidates": amb["candidates"], "required_cells": proposal["required_cells"]},
        )
        say(f"[ok] first-cell-only read is ambiguous; helpful re-read exposes {proposal['required_cells']}; "
            f"pending re-read sheet delivered")

        # 4. Broken middle cell: east and west still separate on outer cells.
        broken = ctrl.present(main.card_id, broken_cells=[[1, 0]], observed_at=13)
        assert broken["status"] == "resolved" and broken["command"] == "east"
        _step(checks, "broken_middle_cell_still_separates_east_west", {"command": broken["command"]})
        say("[ok] with the middle cell dead, east and west are still distinguishable")

        # 5. Re-read with the missing outer cell resolves uniquely.
        reread = ctrl.present(
            main.card_id, observed_cells=[[0, 0], [2, 0]], observed_values="10", observed_at=14
        )
        assert reread["command"] == "east"
        west_outer = ctrl.present(
            main.card_id, observed_cells=[[0, 0], [2, 0]], observed_values="11", observed_at=15
        )
        assert west_outer["command"] == "west"
        _step(checks, "reread_with_outer_cell_separates_east_and_west", {})
        say("[ok] re-read exposing the outer cell separates 10->east from 11->west")

        # 6. Both modes: ambiguity is never steered by the "most likely" command.
        #    single -> re-read / continuation; auxiliary -> backup cross-read.
        dominated = desk.make_schedule(
            shift="A",
            package_id="drill-passage",
            commands=DRILL_COMMANDS,
            approval_id="approval-A-002",
            card_mode="single",
        )
        main_s = desk.issue_main(dominated.schedule_id, approval_id="approval-A-002", truth_command="east")
        ctrl_s = ChannelController(desk, trusted_signer=desk.signer, current_shift="A")
        partial = ctrl_s.request_open(
            main_s.card_id, observed_cells=[[0, 0]], observed_values="1", observed_at=20
        )
        assert partial["opened"] is None and partial["request"] == "reread"
        cont = desk.issue_continuation(
            main_s.card_id, approval_id="approval-A-002", candidates=["east", "west"],
            truth_command="east", issued_at=21,
        )
        cont_open = ctrl_s.present(cont.card_id, observed_at=22)
        assert cont_open["status"] == "resolved" and cont_open["command"] == "east"
        assert cont_open["opened"] == "east"
        _step(
            checks,
            "single_mode_reread_then_continuation",
            {"continuation": cont.card_id, "opened": cont_open["opened"]},
        )
        say("[ok] single-slot mode: ambiguous -> re-read; second-attendance continuation opens east")

        # 7. Supplier swaps the package revision: old card and old schedule stop working.
        before = studio.import_path(PASSAGE_PACKAGE)["content_hash"]
        mutated = json.loads(PASSAGE_PACKAGE.read_text(encoding="utf-8"))
        mutated["primitives"]["ask"][0]["x"] = 2  # change the theme art, new revision
        studio.import_dict(mutated)
        stale_issue = None
        try:
            desk.issue_main(sched.schedule_id, approval_id="approval-A-001", truth_command="east")
        except StaleCardScheduleError:
            stale_issue = True
        assert stale_issue
        after_swap = ctrl.present(main.card_id, observed_at=30)
        assert after_swap["opened"] is None
        assert "package_revision_not_approved_for_this_shift" in after_swap["trust"]["reasons"]
        _step(
            checks,
            "supplier_package_swap_keeps_isolation",
            {"trust_reasons": after_swap["trust"]["reasons"]},
        )
        say("[ok] supplier package swap: old card/schedule cannot open; system stays isolated")

        # Re-import the exact original theme and re-approve a fresh schedule.
        restored = studio.import_dict(json.loads(PASSAGE_PACKAGE.read_text(encoding="utf-8")))
        assert restored["content_hash"] == before
        sched2 = desk.make_schedule(
            shift="A", package_id="drill-passage", commands=DRILL_COMMANDS,
            approval_id="approval-A-003", card_mode="single",
        )
        main2 = desk.issue_main(sched2.schedule_id, approval_id="approval-A-003", truth_command="east")
        reopened = ctrl.present(main2.card_id, observed_at=31)
        assert reopened["status"] == "resolved" and reopened["opened"] == "east"
        _step(checks, "reapproved_package_restores_operation", {})

        # 8. Supplier renders west identical to east: even the full window cannot
        #    separate them, so a re-read is refused and the gate never opens.
        identical = json.loads(PASSAGE_PACKAGE.read_text(encoding="utf-8"))
        identical["primitives"]["west"] = identical["primitives"]["east"]
        studio_id = FontStudio(store_dir=Path(tmp) / "studio-id")
        studio_id.import_dict(identical)
        desk_id = CardDesk(studio_id, store_dir=Path(tmp) / "desk-id")
        sched_id = desk_id.make_schedule(
            shift="A", package_id="drill-passage", approval_id="approval-id-1",
            commands=DRILL_COMMANDS, card_mode="single",
        )
        main_id = desk_id.issue_main(sched_id.schedule_id, approval_id="approval-id-1", truth_command="east")
        ctrl_id = ChannelController(desk_id, trusted_signer=desk_id.signer, current_shift="A")
        clash = ctrl_id.present(main_id.card_id, observed_at=40)
        assert clash["status"] == "ambiguous" and clash["opened"] is None
        assert set(clash["candidates"]) == {"east", "west"}
        reread_refused = None
        try:
            desk_id.propose_reread(main_id.card_id)
        except CardError:
            reread_refused = True
        assert reread_refused
        _step(
            checks,
            "identical_shapes_unresolvable_by_reread",
            {"candidates": clash["candidates"], "reread_refused": reread_refused},
        )
        say("[ok] supplier-rendered identical shapes: ambiguous, re-read refused, gate stays closed")

        # 9. Missing approval can never issue a command (supplier cannot self-authorise).
        no_auth = None
        try:
            desk.issue_main(sched.schedule_id, approval_id="")
        except AuthorityError:
            no_auth = True
        wrong_auth = None
        try:
            desk.issue_main(sched.schedule_id, approval_id="approval-A-003")
        except AuthorityError:
            wrong_auth = True
        assert no_auth and wrong_auth
        _step(checks, "supplier_cannot_issue_without_approval", {})

        # 10. A supplier-supplied command name is recorded but never used to open.
        ctrl_hint = ChannelController(desk, trusted_signer=desk.signer, current_shift="A")
        hint = ctrl_hint.present(main2.card_id, command_name_hint="west", observed_at=50)
        # This particular read resolves east; the hint must be ignored.
        assert hint["supplier_hint_used"] is False
        assert hint["opened"] == "east"
        _step(checks, "supplier_command_name_is_ignored", {"opened": hint["opened"]})

        # 11. Auxiliary mode: always-attached backup code card cross-read, and the
        #     backup itself failing to read cleanly keeps the gate shut.
        aux_sched = desk.make_schedule(
            shift="A", package_id="drill-passage", commands=DRILL_COMMANDS,
            approval_id="approval-A-aux", card_mode="auxiliary",
        )
        aux_main = desk.issue_main(aux_sched.schedule_id, approval_id="approval-A-aux", truth_command="east")
        aux_backup = desk.issue_backup(
            aux_sched.schedule_id, approval_id="approval-A-aux",
            candidate_region=["east", "west"], truth_command="east",
        )
        assert aux_backup.boards["east"][0] != aux_backup.boards["west"][0]
        ctrl_aux = ChannelController(desk, trusted_signer=desk.signer, current_shift="A")
        # Damaged main (first cell only => east/west); backup cross-read resolves east.
        cross = ctrl_aux.request_open(
            aux_main.card_id, observed_cells=[[0, 0]], observed_values="1", observed_at=60
        )
        assert cross["opened"] == "east"
        assert cross["backup"]["command"] == "east"
        # Backup blind on all readable cells => refuse rather than guess.
        blind = ctrl_aux.request_open(
            aux_main.card_id, observed_cells=[[0, 0]], observed_values="1",
            backup_broken_cells=[[0, 0], [1, 0], [2, 0]], observed_at=61,
        )
        assert blind["opened"] is None
        assert blind["reason"] == "backup_not_cleanly_readable"
        _step(
            checks,
            "auxiliary_backup_crossread_and_blind_backup",
            {"cross": cross["opened"], "blind": blind["reason"]},
        )
        say("[ok] auxiliary: ambiguous main cross-reads body code card; blind backup refuses")

        # 12. Reusing last shift's serial / card at a different shift never opens.
        other_shift = ChannelController(desk, trusted_signer=desk.signer, current_shift="B")
        reused = other_shift.present(main2.card_id, observed_at=70)
        assert reused["opened"] is None
        assert "card_from_other_shift" in reused["trust"]["reasons"]
        _step(checks, "reused_card_at_another_shift_is_refused", {"reasons": reused["trust"]["reasons"]})

        # 13. Delivery + handover: real signed cards travel to the channel entry,
        #     open/close both east and west, then a handover reads back exactly
        #     which cells were seen and what guidance was given.
        deliver_ctrl = ChannelController(
            desk, trusted_signer=desk.signer, store_dir=Path(tmp) / "gate", current_shift="A"
        )

        # East card delivered and opened.
        east_card = main2  # truth=east, shift A schedule
        deliver_ctrl.deliver(east_card.card_id, note="东廊演练签发")
        deliver_ctrl.deliver(aux_backup.card_id, note="备用码牌随发")
        east_open = deliver_ctrl.present(east_card.card_id, observed_at=80)
        assert east_open["opened"] == "east"
        # West card delivered and opened, so both channels were exercised.
        west_card = desk.issue_main(sched2.schedule_id, approval_id="approval-A-003", truth_command="west")
        deliver_ctrl.deliver(west_card.card_id, note="西廊演练签发")
        west_open = deliver_ctrl.present(west_card.card_id, observed_at=81)
        assert west_open["opened"] == "west"
        # Close east by a second east instruction being cleared.
        deliver_ctrl.close_channel("east", by="gate_post", reason="东廊演练结束", at=82)
        assert deliver_ctrl.status()["east"] == "closed"
        assert deliver_ctrl.status()["west"] == "open"

        hand = deliver_ctrl.handover(east_card.card_id, by="next_shift_lead", note="交班复核")
        assert hand["delivered"] is True
        assert any(g["verb"] == "open" and g["target"] == "east" for g in hand["guidance"])
        assert any(s["observed_values"] is not None for s in hand["seen"])
        # A handover of the west card proves its readback too.
        west_hand = deliver_ctrl.handover(west_card.card_id, by="next_shift_lead")
        assert any(g["verb"] == "open" and g["target"] == "west" for g in west_hand["guidance"])
        # Reopening the record through a fresh controller object reads the same
        # journal (delivery survives a handover).
        reopened = ChannelController(
            desk, trusted_signer=desk.signer, store_dir=Path(tmp) / "gate", current_shift="A"
        )
        replay = reopened.handover(east_card.card_id, by="auditor")
        assert replay["delivered"] is True
        assert any(s["observed_values"] is not None for s in replay["seen"])
        _step(
            checks,
            "delivery_and_handover_readback",
            {
                "final_state": deliver_ctrl.status(),
                "east_guidance": [g for g in hand["guidance"] if g["verb"] in {"open", "close"}],
                "replayed_delivered": replay["delivered"],
            },
        )
        say("[ok] delivered signed east/west cards; opened both, closed east; handover reads back cells+guidance")

    return {"ok": True, "checks": checks, "mode": mode}


if __name__ == "__main__":
    result = run_acceptance()
    print(f"PASS: {len(result['checks'])} acceptance checks")