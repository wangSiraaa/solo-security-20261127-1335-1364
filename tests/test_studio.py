from __future__ import annotations

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from subtitle_studio import FontStudio, LayoutProfile  # noqa: E402
from subtitle_studio.acceptance import run_acceptance, run_tactile_acceptance  # noqa: E402
from subtitle_studio.errors import PackageQuotaError, StaleAdmissionError  # noqa: E402
from subtitle_studio.tactile import (  # noqa: E402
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
    rotate_cells,
    tactile_rect,
)

PACKAGES = ROOT / "packages"


class StudioTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.studio = FontStudio(store_dir=self.tmp.name)
        self.fangyuan = self.studio.import_path(PACKAGES / "fangyuan.json")
        self.gewu = self.studio.import_path(PACKAGES / "gewu.json")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_built_in_acceptance_narrative(self) -> None:
        result = run_acceptance(verbose=False)
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(len(result["checks"]), 8)

    def test_two_packages_and_persisted_canvas_readback(self) -> None:
        self.assertEqual({p["package_id"] for p in self.studio.list_packages()}, {"fangyuan", "gewu"})
        lock = self.studio.lock_layout("启明学校", package_id="gewu", line_width=16)
        again = self.studio.read_canvas(lock["lock_id"])
        self.assertEqual(again.width, 16)
        self.assertEqual(again.height, 6)
        self.assertEqual(again.matrix, lock["canvas"]["matrix"])
        self.assertTrue(all(g["promised_whole"] for g in lock["glyph_results"]))

        # A new studio process rooted at the same store can read the lock.
        reopened = FontStudio(store_dir=self.tmp.name)
        self.assertEqual(reopened.read_canvas(lock["lock_id"]).matrix, again.matrix)

    def test_self_reference_makes_old_admission_stale(self) -> None:
        old_id = self.fangyuan["admission_id"]
        raw = json.loads((PACKAGES / "fangyuan.json").read_text(encoding="utf-8"))
        mutated = copy.deepcopy(raw)
        mutated["primitives"]["yong"].append({"op": "ref", "ref": "yong"})
        revised = self.studio.import_dict(mutated)

        self.assertIn("永", revised["rejected"])
        with self.assertRaises(StaleAdmissionError):
            self.studio.verify_admission(old_id)

        lock = self.studio.lock_layout("永", package_id="fangyuan", line_width=16)
        glyph = lock["glyph_results"][0]
        self.assertEqual(glyph["outcome"], "substituted")
        self.assertEqual(glyph["requested_attempt"]["failure_reason"], "CycleDetected")
        self.assertEqual(lock["canvas"]["filled_cells"], 6)

        restored = self.studio.import_dict(raw)
        self.assertEqual(restored["content_hash"], self.fangyuan["content_hash"])
        self.assertTrue(self.studio.verify_admission(old_id)["valid"])

    def test_narrow_profile_forces_new_whole_or_fallback_decision(self) -> None:
        wide = self.studio.lock_layout("永", package_id="fangyuan", line_width=16)
        narrow = self.studio.lock_layout("永", package_id="fangyuan", line_width=15)
        self.assertNotEqual(wide["canvas"]["matrix"], narrow["canvas"]["matrix"])
        self.assertEqual(narrow["glyph_results"][0]["outcome"], "substituted")

        whole = self.studio.lock_layout(
            "永",
            package_id="fangyuan",
            line_width=15,
            work_budget=40,
            cell_budget=16,
        )
        self.assertEqual(whole["glyph_results"][0]["outcome"], "committed")
        self.assertEqual(whole["glyph_results"][0]["final_attempt"]["cell_writes"], 13)

    def test_duplicate_condition_records_one_decision(self) -> None:
        pack = {
            "id": "dup",
            "glyphs": {"A": "root"},
            "primitives": {
                "a": [
                    {
                        "op": "branch",
                        "when": {"line_width_lte": 10},
                        "then": [{"op": "square", "x": 0, "y": 0}],
                        "else": [{"op": "square", "x": 0, "y": 4}],
                    }
                ],
                "b": [
                    {
                        "op": "branch",
                        "when": {"max_line_width": 10},
                        "then": [{"op": "square", "x": 2, "y": 0}],
                        "else": [{"op": "square", "x": 2, "y": 4}],
                    }
                ],
                "root": [{"ref": "a"}, {"ref": "b"}],
            },
        }
        self.studio.import_dict(pack)
        lock = self.studio.lock_layout("A", package_id="dup", line_width=10)
        self.assertEqual(len(lock["condition_decisions"]), 1)
        self.assertEqual(lock["condition_decisions"][0]["occurrences"], 2)
        self.assertEqual(lock["condition_decisions"][0]["result"], True)

    def test_classic_cut_is_all_admitted(self) -> None:
        cut = self.studio.classic_cut("fangyuan")
        imported = self.studio.import_dict(cut)
        self.assertEqual(set(imported["classic_glyphs"]), set(cut["glyphs"]))
        lock = self.studio.lock_layout("启明学校", package_id=cut["id"], mode="classic", line_width=16)
        self.assertEqual(lock["promise"], "whole_line_install_time_guaranteed")

    def test_package_byte_quota_checked(self) -> None:
        from subtitle_studio.profiles import ImportLimits

        small = FontStudio(import_limits=ImportLimits(max_package_bytes=128))
        with self.assertRaises(PackageQuotaError):
            small.import_path(PACKAGES / "fangyuan.json")

    def test_profile_rejects_bad_mode(self) -> None:
        with self.assertRaises(ValueError):
            LayoutProfile(text="x", mode="weird")


class TactileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.studio = FontStudio(store_dir=self.tmp.name)
        self.raw = json.loads((PACKAGES / "tactile_signs.json").read_text(encoding="utf-8"))
        self.receipt = self.studio.import_path(PACKAGES / "tactile_signs.json")
        self.book, self.pats = self._book()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _pattern(self, char: str):
        lock = self.studio.lock_layout(char, package_id="tactile-signs", line_width=16)
        result = lock["glyph_results"][0]
        return self.studio.read_canvas(lock["lock_id"]).matrix, result

    def _book(self):
        from subtitle_studio.tactile import pattern_from_matrix

        book = SignBook(book_id="museum-2026")
        pats = {}
        for instruction, char, label in [
            ("east", "出", "东出口"),
            ("west", "西", "西出口"),
            ("turn", "转", "转弯"),
            ("return", "折", "折返"),
            ("straight", "直", "直行"),
            ("unknown", "?", "未知"),
        ]:
            m, _ = self._pattern(char)
            p = pattern_from_matrix(m)
            pats[char] = p
            book.add(instruction, p, label)
        return book, pats

    def test_rotation_model_pairs(self) -> None:
        E, W = self.pats["出"], self.pats["西"]
        T, X = self.pats["转"], self.pats["折"]
        S = self.pats["直"]
        self.assertEqual(rotate_cells(E, 180), W)
        self.assertEqual(rotate_cells(W, 180), E)
        self.assertEqual(rotate_cells(T, 180), X)
        self.assertEqual(rotate_cells(S, 180), S)
        # two quarter turns compose to a half turn (180 degrees).
        self.assertEqual(rotate_cells(rotate_cells(E, 90), 90), rotate_cells(E, 180))
        # four quarter turns return the normalized shape.
        self.assertEqual(
            rotate_cells(rotate_cells(rotate_cells(rotate_cells(E, 90), 90), 90), 90),
            rotate_cells(E, 0),
        )

    def test_desk_reads_actual_substituted_bumps(self) -> None:
        self.assertIn("重", self.receipt["rejected"])
        desk = SignDesk(self.studio, "tactile-signs", self.book)
        heavy = desk.make_plate("plate-heavy", "重", "unknown", immutable_bumps=True)
        self.assertTrue(heavy.substituted)
        self.assertEqual(heavy.rendered_char, "?")
        self.assertEqual(heavy.pattern, self.pats["?"])

    def test_meanings_cover_both_slotless_orientations(self) -> None:
        desk = SignDesk(self.studio, "tactile-signs", self.book)
        east = desk.make_plate("plate-east", "出", "east", immutable_bumps=True)
        straight = desk.make_plate("plate-straight", "直", "straight")
        cred = desk.certify([east, straight])
        table = {r["plate_id"]: r for r in desk.meanings_table(cred)}
        self.assertEqual(table["plate-east"]["slotless_bracket"]["0"], "东出口")
        self.assertEqual(table["plate-east"]["slotless_bracket"]["180"], "西出口")
        self.assertFalse(table["plate-east"]["slotless_bracket"]["orientation_invariant"])
        self.assertTrue(table["plate-straight"]["slotless_bracket"]["orientation_invariant"])
        self.assertEqual(tactile_rect(east.pattern)["cells"], len(east.pattern))

    def test_delivery_plan_consumes_single_clamp_and_defers(self) -> None:
        desk = SignDesk(self.studio, "tactile-signs", self.book)
        east = desk.make_plate("plate-east", "出", "east", immutable_bumps=True)
        west = desk.make_plate("plate-west", "西", "west", immutable_bumps=True)
        straight = desk.make_plate("plate-straight", "直", "straight")
        ledger = ClampLedger(total=1)
        plan = allocate_plan(
            east_plate=east,
            west_plate=west,
            straight_plate=straight,
            ledger=ledger,
            font=FontRework(reworkable={"plate-straight"}),
            east_live_instruction="east",
            book=self.book,
        )
        self.assertEqual(list(plan.clamp_assignment.values()), ["east:plate-east"])
        self.assertEqual(ledger.available(), 0)
        self.assertIn("plate-west", plan.deferred)
        # 直 shelves on both segments with no clamp.
        straight_segments = {s.segment_id for s in plan.segments if any(p[0] == "plate-straight" for p in s.plates)}
        self.assertEqual(straight_segments, {"east", "west"})

    def test_inspection_blocks_and_permits(self) -> None:
        desk = SignDesk(self.studio, "tactile-signs", self.book)
        east = desk.make_plate("plate-east", "出", "east", immutable_bumps=True)
        west = desk.make_plate("plate-west", "西", "west", immutable_bumps=True)
        straight = desk.make_plate("plate-straight", "直", "straight")
        cred = desk.certify([east, west, straight])
        open_map = DailyOpen(open_segments={"east": {"E1"}, "west": {"W1"}})
        inspector = Inspector(self.book, open_map=open_map)
        clamp_units = {"clamp-0": "east:E1"}

        ticket = inspector.go_live(
            InstallOrder("o1", "east:E1", "east", "E1", "plate-east", Bracket("clamp", 0), 0),
            cred,
            felt_pattern=east.pattern,
            current_package_hash=self.receipt["content_hash"],
            clamp_units_used=clamp_units,
        )
        self.assertNotIsInstance(ticket, GoLiveBlocked)
        self.assertEqual(inspector.read_ticket(ticket.ticket_id)["instruction"], "east")

        # upright legal, but flip reading collides with live east -> conflict.
        conflict = inspector.go_live(
            InstallOrder("o2", "west:W3", "west", "W1", "plate-west", SLOTLESS, 0),
            cred,
            felt_pattern=west.pattern,
            current_package_hash=self.receipt["content_hash"],
        )
        self.assertIsInstance(conflict, GoLiveBlocked)
        self.assertEqual(conflict.reason, "reading_conflict")

        # closed route blocks a straight plate that would otherwise pass.
        closed = Inspector(
            self.book,
            open_map=DailyOpen(open_segments={"east": {"E1"}, "west": {"W1"}}, closed_segments={("west", "W1")}),
        )
        blocked = closed.go_live(
            InstallOrder("o3", "west:W1", "west", "W1", "plate-straight", SLOTLESS, 0),
            cred,
            felt_pattern=straight.pattern,
            current_package_hash=self.receipt["content_hash"],
        )
        self.assertEqual(blocked.reason, "route_closed")

        # wrong orientation: order pins upright, felt bumps inverted.
        wrong = inspector.go_live(
            InstallOrder("o4", "east:E2", "east", "E1", "plate-east", Bracket("clamp", 0), 0),
            cred,
            felt_pattern=rotate_cells(east.pattern, 180),
            current_package_hash=self.receipt["content_hash"],
            clamp_units_used=clamp_units,
        )
        self.assertEqual(wrong.reason, "wrong_orientation")

        # unlicensed: felt bumps are not this plate at all.
        foreign = inspector.go_live(
            InstallOrder("o5", "west:W1", "west", "W1", "plate-straight", SLOTLESS, 0),
            cred,
            felt_pattern=east.pattern,
            current_package_hash=self.receipt["content_hash"],
        )
        self.assertEqual(foreign.reason, "unlicensed_object")

        # stale credential: upstream revision changed.
        stale = inspector.go_live(
            InstallOrder("o6", "west:W3", "west", "W1", "plate-west", SLOTLESS, 0),
            cred,
            felt_pattern=west.pattern,
            current_package_hash="0" * 64,
        )
        self.assertEqual(stale.reason, "stale_credential")

    def test_tactile_acceptance_narrative(self) -> None:
        result = run_tactile_acceptance(verbose=False)
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(len(result["checks"]), 8)

    def test_collision_detection_swap_order_and_no_clone(self) -> None:
        desk = SignDesk(self.studio, "tactile-signs", self.book)
        west = desk.make_plate("plate-west", "西", "west", immutable_bumps=True)
        east = desk.make_plate("plate-east", "出", "east", immutable_bumps=True)
        straight = desk.make_plate("plate-straight", "直", "straight")
        # new-vs-live collision against the still-live east meaning.
        collisions = desk.detect_collisions([west], live={"east": "east:E1"})
        self.assertTrue(any(c["kind"] == "new_vs_live" for c in collisions))
        # new-vs-new collision: same bumps, different instruction.
        clash = SignDesk(self.studio, "tactile-signs", self.book)
        twin = clash.make_plate("plate-twin", "出", "west")  # 出 bumps, but intended west
        newnew = clash.detect_collisions([east, twin])
        self.assertTrue(any(c["kind"] == "new_vs_new" for c in newnew))
        # install-before-remove ordering.
        swap = desk.swap_sequence(install_first=["plate-west"], decommission=["plate-east"])
        self.assertEqual([s["step"] for s in swap], ["install", "remove"])
        # the single clamp cannot be cloned.
        ledger = ClampLedger(total=1)
        self.assertIsNotNone(ledger.assign("east:E1"))
        self.assertIsNone(ledger.assign("west:W1"))
        self.assertEqual(len(ledger.assignments), 1)
        # reinstall moves the same unit, still only one.
        ledger.reinstall("clamp-0", "west:W1")
        self.assertEqual(ledger.location_of("clamp-0"), "west:W1")


if __name__ == "__main__":
    unittest.main()
