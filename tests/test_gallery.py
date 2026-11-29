from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from subtitle_studio import (  # noqa: E402
    COVER,
    FLIP,
    LEFT,
    RIGHT,
    FontStudio,
    GalleryHall,
    RegionPlan,
)
from subtitle_studio.errors import (  # noqa: E402
    GateSealedError,
    HardwareModeError,
    StaleReceiptError,
    WriteFailedError,
)

WIDTH, HEIGHT = 8, 6

# Fixed panel cells. The left region is columns 0..3, the right 4..7.
# A page is a single glyph whose primitive paints all of its squares at
# absolute panel coordinates (the only glyph starts at pen origin 0,0).
A = (0, 0)   # new public left cell
B = (1, 0)   # old/private left cell, allowed to remain as residue
C = (2, 0)   # extra private cell that must never leak
D = (4, 0)   # old public right cell
E = (6, 0)   # new public right cell

# glyph char -> page cells
PAGES = {
    "O": [B, D],          # old public notice
    "F": [A, E],          # final public notice (only a on the left)
    "P": [B, E],          # private preparation: left still carries b
    "G": [A, C, E],       # rebuilt page with an uncleaned extra c
}


def gallery_package() -> dict:
    primitives = {
        char: [{"op": "square", "x": x, "y": y} for (x, y) in cells]
        for char, cells in PAGES.items()
    }
    primitives["blank"] = []
    glyphs = {char: {"primitive": char, "advance": 1} for char in PAGES}
    # "z" is the approved blank fallback (its primitive paints nothing).
    glyphs["z"] = {"primitive": "blank", "advance": 1}
    return {
        "id": "gallery-pack",
        "fallback": "z",
        "glyphs": glyphs,
        "primitives": primitives,
    }


def make_lock(studio: FontStudio, text: str):
    return studio.lock_layout(
        text,
        package_id="gallery-pack",
        line_width=WIDTH,
        canvas_width=WIDTH,
        canvas_height=HEIGHT,
    )


def filled(lock) -> set[tuple[int, int]]:
    return {
        (x, y)
        for y, row in enumerate(lock["canvas"]["matrix"])
        for x, v in enumerate(row)
        if v
    }


class GalleryTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = self.tmp.name
        self.studio = FontStudio(store_dir=self.store)
        self.studio.import_dict(gallery_package())

        # The verified old public notice: left shows b, right shows d.
        self.old_lock = make_lock(self.studio, "O")
        self.assertEqual(filled(self.old_lock), {B, D})
        # The final public copy needs only a on the left; e on the right.
        self.final_lock = make_lock(self.studio, "F")
        self.assertEqual(filled(self.final_lock), {A, E})
        # The private preparation still holds b on the left.
        self.private_lock = make_lock(self.studio, "P")
        self.assertEqual(filled(self.private_lock), {B, E})

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def open_hall(self, mode: str) -> GalleryHall:
        hall = GalleryHall(
            self.studio, mode=mode, width=WIDTH, height=HEIGHT,
            store_dir=self.store, hall_id=f"hall-{mode}",
        )
        hall.mount_initial_public(self.old_lock["lock_id"])
        return hall

    def plans(self, *, final_lock=None, private_lock=None, residue=None) -> dict:
        final_lock = final_lock or self.final_lock
        private_lock = private_lock or self.private_lock
        return {
            LEFT: RegionPlan(
                LEFT, private_lock["lock_id"], final_lock["lock_id"],
                residue_cells=residue or [],
            ),
            RIGHT: RegionPlan(
                RIGHT, private_lock["lock_id"], final_lock["lock_id"],
            ),
        }


class FlipApparatusTests(GalleryTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.hall = self.open_hall(FLIP)

    def test_power_cut_retains_previous_ink_and_old_locks_still_read(self) -> None:
        panel = self.hall.panel
        before = [row[:] for row in panel.front]
        result = panel.power_cycle()
        self.assertTrue(result["retained"])
        self.assertEqual(panel.front, before)
        # Old sealed lock versions stay readable from inside the studio.
        self.assertEqual(
            self.studio.read_canvas(self.old_lock["lock_id"]).matrix,
            self.old_lock["canvas"]["matrix"],
        )

    def test_flip_continuous_public_then_atomic_whole_plate_swap(self) -> None:
        hall, panel = self.hall, self.hall.panel
        panel.begin_round()

        # Back is pre-painted in private; front stays continuously public.
        left_rcpt = panel.refresh_region(
            LEFT, hall.lock_matrix(self.final_lock["lock_id"], LEFT),
            lock_id=self.final_lock["lock_id"], frame="back",
        )
        # Right verification arrives two beats late; until then the old public
        # page remains fully and continuously readable on the front.
        self.assertEqual(panel.visible_view(), {LEFT: "visible", RIGHT: "visible"})
        self.assertEqual(panel.visible_matrix(), self.old_lock["canvas"]["matrix"])

        right_rcpt = panel.refresh_region(
            RIGHT, hall.lock_matrix(self.final_lock["lock_id"], RIGHT),
            lock_id=self.final_lock["lock_id"], frame="back",
        )

        hall.file_application("app-1", self.plans(residue=[B]), mandate="continuous-public")

        # Flipping before both regions are verified is refused: once turned,
        # the back cannot keep an unverified region hidden.
        with self.assertRaises(GateSealedError):
            hall.open_for("app-1")
        hall.verify_region("app-1", LEFT, left_rcpt)
        with self.assertRaises(GateSealedError):
            hall.open_for("app-1")
        hall.verify_region("app-1", RIGHT, right_rcpt)

        handover = hall.open_for("app-1")
        self.assertEqual(handover["facing"], "back")
        # One atomic beat: the whole plate changes old public -> new public.
        self.assertEqual(panel.visible_matrix(), self.final_lock["canvas"]["matrix"])

    def test_failed_write_keeps_old_ink_and_gate_rejects_receipt(self) -> None:
        hall, panel = self.hall, self.hall.panel
        panel.begin_round()
        failed = panel.refresh_region(
            LEFT, hall.lock_matrix(self.final_lock["lock_id"], LEFT),
            lock_id=self.final_lock["lock_id"], frame="back", fail=True,
        )
        # The back partition still holds the previous round's ink.
        self.assertEqual(
            panel.region_matrix(LEFT, frame="back"),
            hall.lock_matrix(self.old_lock["lock_id"], LEFT),
        )
        hall.file_application("app-fail", self.plans())
        with self.assertRaises(WriteFailedError):
            hall.verify_region("app-fail", LEFT, failed)

    def test_late_receipt_from_previous_round_is_refused(self) -> None:
        hall, panel = self.hall, self.hall.panel
        first = panel.begin_round()
        late = panel.refresh_region(
            LEFT, hall.lock_matrix(self.final_lock["lock_id"], LEFT),
            lock_id=self.final_lock["lock_id"], frame="back",
        )
        panel.end_round()
        # A new round starts before the old receipt is presented.
        panel.begin_round()
        hall.file_application("app-late", self.plans())
        with self.assertRaises(StaleReceiptError):
            hall.verify_region("app-late", LEFT, late)
        self.assertEqual(first, 1)

    def test_previous_show_confirmation_with_no_other_check_seals_flip(self) -> None:
        # Restore the original draft; the only left-side confirmation is
        # replaced by the previous show's lock and nothing else is confirmed.
        hall, panel = self.hall, self.hall.panel
        panel.begin_round()
        left_rcpt = panel.refresh_region(
            LEFT, hall.lock_matrix(self.final_lock["lock_id"], LEFT),
            lock_id=self.final_lock["lock_id"], frame="back",
        )
        hall.file_application(
            "prev-show",
            {
                LEFT: RegionPlan(LEFT, self.old_lock["lock_id"], self.final_lock["lock_id"]),
                RIGHT: RegionPlan(RIGHT, self.old_lock["lock_id"], self.final_lock["lock_id"]),
            },
        )
        hall.verify_region("prev-show", LEFT, left_rcpt)
        # The right region has no current-round confirmation: the door holds.
        with self.assertRaises(GateSealedError):
            hall.open_for("prev-show")
        self.assertEqual(panel.facing, "front")

    def test_flip_mode_cannot_use_windows(self) -> None:
        with self.assertRaises(HardwareModeError):
            self.hall.panel.cover_all()
        with self.assertRaises(HardwareModeError):
            self.hall.panel.unveil_window(LEFT)


class CoverApparatusTests(GalleryTestBase):
    def setUp(self) -> None:
        super().setUp()
        self.hall = self.open_hall(COVER)

    def test_window_early_unveil_while_right_stays_masked(self) -> None:
        hall, panel = self.hall, self.hall.panel
        panel.begin_round()
        # Cover first, then verify each region under the mask.
        panel.cover_all()
        left_rcpt = panel.refresh_region(
            LEFT, hall.lock_matrix(self.final_lock["lock_id"], LEFT),
            lock_id=self.final_lock["lock_id"],
        )
        right_rcpt = panel.refresh_region(
            RIGHT, hall.lock_matrix(self.final_lock["lock_id"], RIGHT),
            lock_id=self.final_lock["lock_id"],
        )

        hall.file_application("app-cover", self.plans(residue=[B]), mandate="left-window-first")
        hall.verify_region("app-cover", LEFT, left_rcpt)

        # Only the left window is bought and unveiled; right must stay covered.
        handover = hall.open_for("app-cover")
        self.assertEqual(handover["unveiled_windows"], [LEFT])
        self.assertEqual(panel.windows[RIGHT], "closed")
        view = panel.visible_view()
        self.assertEqual(view[LEFT], "visible")
        self.assertEqual(view[RIGHT], "covered")
        visible = panel.visible_matrix()
        # The right half reads blank to visitors even though ink sits underneath.
        self.assertEqual([row[4:] for row in visible], [[0, 0, 0, 0] for _ in range(HEIGHT)])
        # The left half already shows the final public copy.
        self.assertEqual(
            [row[:4] for row in visible],
            [row[:4] for row in self.final_lock["canvas"]["matrix"]],
        )

        # When the late right verification lands, its window can open too.
        hall.verify_region("app-cover", RIGHT, right_rcpt)
        again = hall.open_for("app-cover")
        self.assertEqual(set(again["unveiled_windows"]), {LEFT, RIGHT})
        self.assertEqual(panel.visible_matrix(), self.final_lock["canvas"]["matrix"])

    def test_cover_mode_cannot_flip(self) -> None:
        with self.assertRaises(HardwareModeError):
            self.hall.panel.flip()


class StandardChangeOverTests(GalleryTestBase):
    """The ordinary order: open only after both regions verify; closure allowed."""

    def test_standard_order_on_both_apparatus(self) -> None:
        for mode in (FLIP, COVER):
            with self.subTest(mode=mode):
                hall = self.open_hall(mode)
                panel = hall.panel
                panel.begin_round()
                if mode == COVER:
                    panel.cover_all()
                frame = "back" if mode == FLIP else "front"
                left_rcpt = panel.refresh_region(
                    LEFT, hall.lock_matrix(self.final_lock["lock_id"], LEFT),
                    lock_id=self.final_lock["lock_id"], frame=frame,
                )
                right_rcpt = panel.refresh_region(
                    RIGHT, hall.lock_matrix(self.final_lock["lock_id"], RIGHT),
                    lock_id=self.final_lock["lock_id"], frame=frame,
                )
                app_id = f"std-{mode}"
                hall.file_application(app_id, self.plans(residue=[B]))
                hall.verify_region(app_id, LEFT, left_rcpt)
                hall.verify_region(app_id, RIGHT, right_rcpt)
                result = hall.open_for(app_id)
                self.assertTrue(result["opened"])
                self.assertEqual(panel.visible_matrix(), self.final_lock["canvas"]["matrix"])

                # The standard order permits closing the hall between slots.
                closed = hall.close_hall(app_id)
                self.assertTrue(closed["closed"])

    def test_unclean_private_cell_c_keeps_door_shut(self) -> None:
        hall = self.open_hall(COVER)
        dirty_lock = make_lock(self.studio, "G")
        self.assertEqual(filled(dirty_lock), {A, C, E})

        panel = hall.panel
        panel.begin_round()
        panel.cover_all()
        # The left partition is repainted from the rebuilt page carrying c.
        dirty_left = panel.refresh_region(
            LEFT, hall.lock_matrix(dirty_lock["lock_id"], LEFT),
            lock_id=dirty_lock["lock_id"],
        )
        hall.file_application(
            "dirty",
            self.plans(final_lock=self.final_lock, private_lock=dirty_lock, residue=[B]),
        )
        # c is not on the final lock and not an allowed residue cell: sealed.
        with self.assertRaises(GateSealedError):
            hall.verify_region("dirty", LEFT, dirty_left)
        # Repaint the left partition from the clean final lock: now admitted.
        clean_left = panel.refresh_region(
            LEFT, hall.lock_matrix(self.final_lock["lock_id"], LEFT),
            lock_id=self.final_lock["lock_id"],
        )
        ok = hall.verify_region("dirty", LEFT, clean_left)
        self.assertTrue(ok["verified"])

    def test_stale_confirmation_replaced_by_previous_round_locks_door(self) -> None:
        hall = self.open_hall(COVER)
        panel = hall.panel
        panel.begin_round()
        panel.cover_all()
        left_rcpt = panel.refresh_region(
            LEFT, hall.lock_matrix(self.final_lock["lock_id"], LEFT),
            lock_id=self.final_lock["lock_id"],
        )
        # The only "confirmation" the sheet holds points at the previous show's
        # lock; there is no current-round confirmation for the right region.
        hall.file_application(
            "stale-confirm",
            {
                LEFT: RegionPlan(LEFT, self.old_lock["lock_id"], self.final_lock["lock_id"]),
                RIGHT: RegionPlan(RIGHT, self.old_lock["lock_id"], self.final_lock["lock_id"]),
            },
        )
        hall.verify_region("stale-confirm", LEFT, left_rcpt)
        # Nothing verifies the right region this round: the door must stay shut.
        with self.assertRaises(GateSealedError):
            hall.open_for("stale-confirm")


class ReopenAndEvidenceTests(GalleryTestBase):
    def _drive_flip_to_open(self) -> GalleryHall:
        hall = self.open_hall(FLIP)
        panel = hall.panel
        panel.begin_round()
        left = panel.refresh_region(
            LEFT, hall.lock_matrix(self.final_lock["lock_id"], LEFT),
            lock_id=self.final_lock["lock_id"], frame="back",
        )
        right = panel.refresh_region(
            RIGHT, hall.lock_matrix(self.final_lock["lock_id"], RIGHT),
            lock_id=self.final_lock["lock_id"], frame="back",
        )
        hall.file_application("f", self.plans(residue=[B]))
        hall.verify_region("f", LEFT, left)
        hall.verify_region("f", RIGHT, right)
        hall.open_for("f")
        self.assertEqual(hall.panel.facing, "back")
        return hall

    def test_reopen_reads_back_actual_face_and_window(self) -> None:
        self._drive_flip_to_open()

        cover = self.open_hall(COVER)
        cpanel = cover.panel
        cpanel.begin_round()
        cpanel.cover_all()
        left = cpanel.refresh_region(
            LEFT, cover.lock_matrix(self.final_lock["lock_id"], LEFT),
            lock_id=self.final_lock["lock_id"],
        )
        cover.file_application("c", self.plans(residue=[B]), mandate="left-window-first")
        cover.verify_region("c", LEFT, left)
        cover.open_for("c")
        self.assertEqual(cpanel.windows, {LEFT: "open", RIGHT: "closed"})

        # Reopen through the normal hand-over entrance in a fresh process.
        flip2 = GalleryHall.reopen(FontStudio(store_dir=self.store), self.store, hall_id="hall-flip")
        state = flip2.outward_state()
        self.assertEqual(state["mode"], FLIP)
        self.assertEqual(state["facing"], "back")
        self.assertEqual(state["active_frame"], "back")
        self.assertEqual(state["visible_matrix"], self.final_lock["canvas"]["matrix"])

        cover2 = GalleryHall.reopen(FontStudio(store_dir=self.store), self.store, hall_id="hall-cover")
        cstate = cover2.outward_state()
        self.assertEqual(cstate["mode"], COVER)
        self.assertEqual(cstate["windows"], {LEFT: "open", RIGHT: "closed"})
        self.assertEqual(cstate["visible_view"][RIGHT], "covered")

        # The accepted evidence bundle covers exactly the visible cells.
        evidence = cover2.public_evidence("c")
        self.assertTrue(evidence[LEFT]["visible"])
        self.assertFalse(evidence[RIGHT]["visible"])
        self.assertEqual(evidence[LEFT]["final_lock_id"], self.final_lock["lock_id"])

    def test_exclusive_mandates_match_their_apparatus_only(self) -> None:
        flip = self.open_hall(FLIP)
        cover = self.open_hall(COVER)
        with self.assertRaises(HardwareModeError):
            cover.panel.flip()
        with self.assertRaises(HardwareModeError):
            flip.panel.unveil_window(LEFT)


if __name__ == "__main__":
    unittest.main()
