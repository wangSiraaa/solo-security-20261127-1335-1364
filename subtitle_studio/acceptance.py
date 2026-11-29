from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
from typing import Any

from .errors import StaleAdmissionError
from .studio import FontStudio
from .tactile import (
    Bracket,
    ClampLedger,
    DailyOpen,
    FontRework,
    GoLiveBlocked,
    Inspector,
    InstallOrder,
    SLOTLESS,
    SignBook,
    SignDesk,
    allocate_plan,
    pattern_from_matrix,
    render_pattern,
    rotate_cells,
    tactile_rect,
)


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

    return {"ok": True, "checks": checks}


# ---------------------------------------------------------------------------
# tactile directional plates: desk, delivery plan, inspection post
# ---------------------------------------------------------------------------


def _pattern_for(studio: FontStudio, char: str, package_id: str) -> tuple[frozenset, str, str]:
    lock = studio.lock_layout(char, package_id=package_id, line_width=16)
    result = lock["glyph_results"][0]
    canvas = studio.read_canvas(lock["lock_id"])
    return pattern_from_matrix(canvas.matrix), result["rendered_char"], result["outcome"]


def _tactile_book(fy_studio: FontStudio, package_id: str) -> tuple[SignBook, dict[str, tuple[frozenset, str, str]]]:
    pats: dict[str, tuple[frozenset, str, str]] = {}
    for label, char in {
        "east": "出",
        "west": "西",
        "turn": "转",
        "return": "折",
        "straight": "直",
        "unknown": "?",
        "heavy": "重",
    }.items():
        pats[char] = _pattern_for(fy_studio, char, package_id)
    book = SignBook(book_id="museum-2026")
    book.add("east", pats["出"][0], "东出口")
    book.add("west", pats["西"][0], "西出口")
    book.add("turn", pats["转"][0], "转弯")
    book.add("return", pats["折"][0], "折返")
    book.add("straight", pats["直"][0], "直行")
    book.add("unknown", pats["?"][0], "未知")
    return book, pats


def run_tactile_acceptance(verbose: bool = True) -> dict[str, Any]:
    """End-to-end narrative for the tactile directional-sign subsystem."""

    checks: list[dict[str, Any]] = []

    def say(message: str) -> None:
        if verbose:
            print(message)

    with tempfile.TemporaryDirectory(prefix="tactile-acceptance-") as tmp:
        studio = FontStudio(store_dir=tmp)
        raw = json.loads((PACKAGE_DIR / "tactile_signs.json").read_text(encoding="utf-8"))
        receipt = studio.import_path(PACKAGE_DIR / "tactile_signs.json")
        assert receipt["package_id"] == "tactile-signs"
        # 重 is 16 cells wide, above the classic 3-wide policy: it really is
        # substituted on import, so the desk must read the substituted bumps.
        assert "重" in receipt["rejected"]
        _step(checks, "tactile_package_imported_with_real_rejection", {"rejected": receipt["rejected"]})

        book, pats = _tactile_book(studio, "tactile-signs")
        E, W = pats["出"][0], pats["西"][0]
        T, X = pats["转"][0], pats["折"][0]
        S, H = pats["直"][0], pats["重"][0]
        assert rotate_cells(E, 180) == W and rotate_cells(T, 180) == X
        assert rotate_cells(S, 180) == S
        _step(
            checks,
            "geometry_flip_pairs",
            {
                "east_vs_west": [render_pattern(E), render_pattern(W)],
                "turn_vs_return": [render_pattern(T), render_pattern(X)],
                "straight_invariant": rotate_cells(S, 180) == S,
            },
        )
        say("[ok] bump geometry: 出/西 and 转/折 are exact half-turn pairs; 直 is invariant")

        # 1. The sign desk reads actual bumps (including the 重->? substitution)
        #    and lists meanings for every licensed orientation.
        desk = SignDesk(studio, "tactile-signs", book)
        p_east = desk.make_plate("plate-east", "出", "east", immutable_bumps=True)
        p_west = desk.make_plate("plate-west", "西", "west", immutable_bumps=True)
        p_turn = desk.make_plate("plate-turn", "转", "turn")
        p_return = desk.make_plate("plate-return", "折", "return")
        p_straight = desk.make_plate("plate-straight", "直", "straight")
        p_heavy = desk.make_plate("plate-heavy", "重", "unknown", immutable_bumps=True)
        assert p_heavy.substituted and p_heavy.pattern == pats["?"][0]
        credential = desk.certify([p_east, p_west, p_turn, p_return, p_straight, p_heavy])
        table = {row["plate_id"]: row for row in desk.meanings_table(credential)}
        assert table["plate-east"]["slotless_bracket"]["180"] == "西出口"
        assert table["plate-east"]["slotless_bracket"]["orientation_invariant"] is False
        assert table["plate-straight"]["slotless_bracket"]["orientation_invariant"] is True
        assert table["plate-heavy"]["substituted"] is True
        assert table["plate-heavy"]["slotless_bracket"]["180"] is None
        assert table["plate-east"]["tactile_rect"]["cells"] == len(E)
        _step(
            checks,
            "sign_desk_reads_actual_bumps_and_meanings",
            {"credential": credential.credential_id, "east_180": table["plate-east"]["slotless_bracket"]["180"]},
        )
        say("[ok] sign desk read actual bumps; 出 flips to 西, 重 really became ?, 直 is invariant")

        # 2. The one clamp goes to the immutable east plate; the west segment
        #    waits for an invert-safe shape instead of a cloned clamp.
        ledger = ClampLedger(total=1)
        font = FontRework(reworkable={"plate-turn", "plate-straight"})
        plan = allocate_plan(
            east_plate=p_east,
            west_plate=p_west,
            straight_plate=p_straight,
            ledger=ledger,
            font=font,
            east_live_instruction="east",
            book=book,
        )
        assert plan.plan == "clamp_old_east"
        assert list(plan.clamp_assignment.values()) == ["east:plate-east"]
        assert ledger.available() == 0
        assert "plate-west" in plan.deferred
        # The symmetric straight plate shelves normally on both segments.
        straight_on = [s for s in plan.segments if any(p[0] == "plate-straight" for p in s.plates)]
        assert {s.segment_id for s in straight_on} == {"east", "west"}
        assert all(not s.clamp_needed for s in straight_on)
        # The sole clamp cannot be cloned: a second simultaneous assignment is
        # refused, and the west segment stays deferred.
        assert ledger.assign("west:plate-west") is None
        assert len(ledger.assignments) == 1
        _step(
            checks,
            "single_clamp_to_immutable_east_west_deferred_straight_shelved",
            {
                "clamp": plan.clamp_assignment,
                "deferred": plan.deferred,
                "ledger": ledger.to_dict(),
                "second_assign_refused": True,
            },
        )
        say("[ok] clamp pinned to immutable east bumps; west deferred (clone refused); 直 shelves both ways")

        # 3. Inspection post: open routes, correct orientation, license checks.
        open_map = DailyOpen(open_segments={"east": {"E1"}, "west": {"W1"}})
        inspector = Inspector(book, open_map=open_map, clamp_ledger=ledger)
        clamp_units = {unit: "east:E1" for unit in ledger.assignments}
        # Re-map the clamp unit to the concrete location we will install at.
        clamp_units = {"clamp-0": "east:E1"}

        east_order = InstallOrder(
            order_id="ord-east",
            location_id="east:E1",
            route_id="east",
            segment_id="E1",
            plate_id="plate-east",
            bracket=Bracket("clamp", 0),
            orientation=0,
            expected_instruction="east",
        )
        ticket = inspector.go_live(
            east_order,
            credential,
            felt_pattern=p_east.pattern,
            current_package_hash=receipt["content_hash"],
            clamp_units_used=clamp_units,
        )
        assert not isinstance(ticket, type(None))
        assert getattr(ticket, "ticket_id", None), ticket
        back = inspector.read_ticket(ticket.ticket_id)
        assert back["instruction"] == "east" and back["location"]["location_id"] == "east:E1"
        _step(
            checks,
            "go_live_east_ticket_reads_back_instruction_and_location",
            {"ticket": ticket.to_dict(), "readback": back},
        )
        say(f"[ok] east go-live ticket {ticket.ticket_id} reads back 东出口 at east:E1")

        # 3a. Wrong orientation -> blocked: the order pins/clamps upright (0),
        #     but the bumps felt on site are physically inverted (180).
        wrong = inspector.go_live(
            InstallOrder("ord-east-flip", "east:E2", "east", "E1", "plate-east", Bracket("clamp", 0), 0),
            credential,
            felt_pattern=rotate_cells(p_east.pattern, 180),
            current_package_hash=receipt["content_hash"],
            clamp_units_used=clamp_units,
        )
        assert wrong.reason == "wrong_orientation", wrong
        # Closed route -> blocked.
        closed = inspector.go_live(
            InstallOrder("ord-closed", "east:E9", "east", "E9", "plate-straight", SLOTLESS, 0),
            credential,
            felt_pattern=p_straight.pattern,
            current_package_hash=receipt["content_hash"],
        )
        assert closed.reason == "route_closed", closed
        # Unlicensed object (felt bumps match no plate) -> blocked.
        unlicensed = inspector.go_live(
            InstallOrder("ord-foreign", "west:W1", "west", "W1", "plate-straight", SLOTLESS, 0),
            credential,
            felt_pattern=E,  # an east arrow physically under a "straight" order
            current_package_hash=receipt["content_hash"],
        )
        assert unlicensed.reason == "unlicensed_object", unlicensed
        _step(
            checks,
            "inspection_blocks_wrong_orientation_closed_route_unlicensed",
            {"wrong": wrong.reason, "closed": closed.reason, "unlicensed": unlicensed.reason},
        )
        say("[ok] inspection blocked wrong orientation / closed route / unlicensed object")

        # 4. The symmetric straight plate must go live as ordinary shelving on
        #    BOTH routes -- no clamp, no special promise.
        straight_tickets = {}
        for loc, route, seg in [("east:E3", "east", "E1"), ("west:W1", "west", "W1")]:
            t = inspector.go_live(
                InstallOrder(f"ord-straight-{loc}", loc, route, seg, "plate-straight", SLOTLESS, 0),
                credential,
                felt_pattern=p_straight.pattern,
                current_package_hash=receipt["content_hash"],
            )
            assert getattr(t, "ticket_id", None), t
            assert t.instruction == "straight" and t.clamp_unit is None
            straight_tickets[loc] = t.to_dict()
        _step(
            checks,
            "straight_plate_goes_live_on_both_routes_without_clamp",
            {"tickets": straight_tickets},
        )
        say("[ok] symmetric 直 plate shelves normally on east and west, no clamp")

        # 4b. Before proposing a new instruction the desk runs a collision check
        #     against what is already live, and it emits an install-first swap
        #     order so two meanings never coexist.
        live_map = {"east": "east:E1"}
        collisions = desk.detect_collisions([p_west], live=live_map)
        assert collisions and collisions[0]["kind"] == "new_vs_live", collisions
        swap = desk.swap_sequence(install_first=["plate-west"], decommission=["plate-east"])
        assert [s["step"] for s in swap] == ["install", "remove"]
        _step(
            checks,
            "collision_detection_and_install_first_swap_order",
            {"collisions": collisions, "swap": swap},
        )
        say("[ok] desk collision check flags the new 西 against live 东; swap is install-before-remove")

        # 5. East is already promised & live (出).  A new west directional plate
        #    西 has a legal upright reading (西出口), but its allowed 180-degree
        #    reading is 东出口 -- the still-live east plate.  Must block as a
        #    reading conflict, even though the normal reading is legal.
        conflict = inspector.go_live(
            InstallOrder("ord-west-west", "west:W3", "west", "W1", "plate-west", SLOTLESS, 0),
            credential,
            felt_pattern=p_west.pattern,
            current_package_hash=receipt["content_hash"],
        )
        assert getattr(conflict, "reason", None) == "reading_conflict", conflict
        _step(
            checks,
            "new_west_directional_plate_blocks_as_reading_conflict",
            {"blocked": conflict.to_dict()},
        )
        say("[ok] new west 西 plate blocked: upright 西出口 is legal, but its 180 reading is the live 东出口")

        # 6. Two further ways the same new plate is stopped at the normal
        #    go-live mouth, keeping the incumbent east plate and the handrail
        #    open:
        #      (a) change only the upstream new primitive -> old credential stale;
        #      (b) restore the valid credential, close only this site route ->
        #          on-site discontinued (route closed).
        mutated = copy.deepcopy(raw)
        mutated["primitives"]["arrow_w"] = mutated["primitives"]["bar_s"]  # upstream re-shape
        revised = studio.import_dict(mutated)
        assert revised["content_hash"] != receipt["content_hash"]
        stale = inspector.go_live(
            InstallOrder("ord-west-west2", "west:W3", "west", "W1", "plate-west", SLOTLESS, 0),
            credential,  # credential still pinned to the old upstream revision
            felt_pattern=p_west.pattern,
            current_package_hash=revised["content_hash"],
        )
        assert stale.reason == "stale_credential", stale

        restored = studio.import_dict(raw)
        assert restored["content_hash"] == receipt["content_hash"]
        closed_map = DailyOpen(open_segments={"east": {"E1"}, "west": {"W1"}})
        closed_map.closed_segments.add(("west", "W1"))
        inspector2 = Inspector(book, open_map=closed_map, clamp_ledger=ledger)
        # Keep the east incumbent live so the only change is the closed route.
        assert not isinstance(
            inspector2.go_live(
                InstallOrder("ord-east", "east:E1", "east", "E1", "plate-east", Bracket("clamp", 0), 0),
                credential,
                felt_pattern=p_east.pattern,
                current_package_hash=restored["content_hash"],
                clamp_units_used=clamp_units,
            ),
            GoLiveBlocked,
        )
        route_blocked = inspector2.go_live(
            InstallOrder("ord-west-west3", "west:W3", "west", "W1", "plate-west", SLOTLESS, 0),
            credential,
            felt_pattern=p_west.pattern,
            current_package_hash=restored["content_hash"],
        )
        assert route_blocked.reason == "route_closed", route_blocked
        _step(
            checks,
            "upstream_bump_change_stale_and_site_route_closed",
            {
                "conflict": "reading_conflict",
                "stale": stale.reason,
                "closed": route_blocked.reason,
            },
        )
        say("[ok] upstream change -> stale credential; site route closed -> route closed; open+valid -> reading conflict")

        # 7. A substituted legacy plate cannot be reworked: the font may not
        #    silently change its physical bumps, so the desk flags it.
        assert not font.can_rework(p_heavy)
        assert font.can_rework(p_turn)
        _step(checks, "substituted_legacy_plate_marked_not_reworkable", {"heavy": p_heavy.to_dict()})

        # 8. The acceptor re-runs with a DIFFERENT instruction book, the actual
        #    bumps, and a held-clamp record.  Same geometry, different labels:
        #    the desk must re-derive meanings from the new book, and the site
        #    must still block a flip-pair conflict and still honour the pin.
        alt_book = SignBook(book_id="museum-2027-draft")
        alt_book.add("east", E, "东向通道")
        alt_book.add("west", W, "西向通道")
        alt_book.add("straight", S, "直行通道")
        alt_desk = SignDesk(studio, "tactile-signs", alt_book)
        alt_east = alt_desk.make_plate("plate-east", "出", "east", immutable_bumps=True)
        alt_west = alt_desk.make_plate("plate-west", "西", "west", immutable_bumps=True)
        alt_straight = alt_desk.make_plate("plate-straight", "直", "straight")
        alt_cred = alt_desk.certify([alt_east, alt_west, alt_straight])
        alt_table = {r["plate_id"]: r for r in alt_desk.meanings_table(alt_cred)}
        assert alt_table["plate-east"]["slotless_bracket"]["180"] == "西向通道"
        assert alt_table["plate-east"]["intended"] == "东向通道"

        # A credential from the OLD book is rejected at the current site even
        # though the physical bumps are identical.
        alt_inspector = Inspector(alt_book, open_map=DailyOpen(open_segments={"east": {"E1"}, "west": {"W1"}}))
        old_book_cred = alt_inspector.go_live(
            InstallOrder("ord-alt0", "east:E1", "east", "E1", "plate-east", Bracket("clamp", 0), 0),
            credential,  # issued under museum-2026
            felt_pattern=p_east.pattern,
            current_package_hash=receipt["content_hash"],
            clamp_units_used=clamp_units,
        )
        assert old_book_cred.reason == "stale_credential", old_book_cred

        alt_east_ticket = alt_inspector.go_live(
            InstallOrder("ord-alt1", "east:E1", "east", "E1", "plate-east", Bracket("clamp", 0), 0),
            alt_cred,
            felt_pattern=p_east.pattern,
            current_package_hash=receipt["content_hash"],
            clamp_units_used=clamp_units,
        )
        assert not isinstance(alt_east_ticket, GoLiveBlocked), alt_east_ticket
        assert alt_inspector.read_ticket(alt_east_ticket.ticket_id)["instruction_label"] == "东向通道"

        # Same new book, same physical flip pair: still a reading conflict.
        alt_conflict = alt_inspector.go_live(
            InstallOrder("ord-alt2", "west:W3", "west", "W1", "plate-west", SLOTLESS, 0),
            alt_cred,
            felt_pattern=alt_west.pattern,
            current_package_hash=receipt["content_hash"],
        )
        assert alt_conflict.reason == "reading_conflict", alt_conflict
        _step(
            checks,
            "rerun_with_alt_book_actual_bumps_and_clamp_record",
            {
                "book": alt_book.book_id,
                "east_label": alt_table["plate-east"]["intended"],
                "old_book_rejected": old_book_cred.reason,
                "conflict": alt_conflict.reason,
            },
        )
        say("[ok] alt instruction book: meanings re-derived, old-book credential stale, flip pair still conflicts")

    return {"ok": True, "checks": checks}


if __name__ == "__main__":
    result = run_acceptance()
    tactile = run_tactile_acceptance()
    print(f"PASS: {len(result['checks'])} core + {len(tactile['checks'])} tactile acceptance checks")
