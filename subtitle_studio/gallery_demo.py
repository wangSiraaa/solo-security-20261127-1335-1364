"""End-to-end walk-through of the gallery change-over narrative.

Run with::

    python3 -m subtitle_studio.gallery_demo

It drives one flip hall (client 甲) and one cover hall (client 乙) through
partition refreshes, a power cut, a late receipt, an uncleaned private cell and
a final reopen, printing what visitors can actually see at each open slot.
"""

from __future__ import annotations

import tempfile

from . import COVER, FLIP, LEFT, RIGHT, FontStudio, GalleryHall, RegionPlan
from .errors import GateSealedError, StaleReceiptError

WIDTH, HEIGHT = 8, 6
A, B, C = (0, 0), (1, 0), (2, 0)
D, E = (4, 0), (6, 0)
PAGES = {
    "O": [B, D],      # old public notice
    "F": [A, E],      # final public notice
    "P": [B, E],      # private preparation
    "G": [A, C, E],   # rebuilt page with an uncleaned extra c
}


def build(store: str) -> tuple[FontStudio, dict[str, str]]:
    studio = FontStudio(store_dir=store)
    primitives = {
        char: [{"op": "square", "x": x, "y": y} for (x, y) in cells]
        for char, cells in PAGES.items()
    }
    primitives["blank"] = []
    glyphs = {char: {"primitive": char, "advance": 1} for char in PAGES}
    glyphs["z"] = {"primitive": "blank", "advance": 1}
    studio.import_dict(
        {"id": "gallery-pack", "fallback": "z", "glyphs": glyphs, "primitives": primitives}
    )

    def lock(text: str) -> str:
        return studio.lock_layout(
            text, package_id="gallery-pack", line_width=WIDTH,
            canvas_width=WIDTH, canvas_height=HEIGHT,
        )["lock_id"]

    locks = {name: lock(char) for name, char in
             (("old", "O"), ("final", "F"), ("private", "P"), ("dirty", "G"))}
    return studio, locks


def main() -> None:
    with tempfile.TemporaryDirectory() as store:
        studio, locks = build(store)
        old, final, private, dirty = locks["old"], locks["final"], locks["private"], locks["dirty"]

        print("== flip hall: client 甲, continuous old public, one whole-plate swap ==")
        flip = GalleryHall(studio, mode=FLIP, width=WIDTH, height=HEIGHT,
                           store_dir=store, hall_id="demo-flip")
        flip.mount_initial_public(old)
        panel = flip.panel
        panel.begin_round()
        left = panel.refresh_region(LEFT, flip.lock_matrix(final, LEFT), lock_id=final, frame="back")
        # Right verification is two beats late; the front stays continuously public.
        before = [row[:] for row in panel.visible_matrix()]
        panel.power_cycle()  # power cut: bistable ink retained
        print("power cut keeps the old public page:", panel.visible_matrix() == before)
        right = panel.refresh_region(RIGHT, flip.lock_matrix(final, RIGHT), lock_id=final, frame="back")
        flip.file_application(
            "jia",
            {
                LEFT: RegionPlan(LEFT, private, final, residue_cells=[B]),
                RIGHT: RegionPlan(RIGHT, private, final),
            },
            mandate="continuous-public",
        )
        flip.verify_region("jia", LEFT, left)
        flip.verify_region("jia", RIGHT, right)
        flip.open_for("jia")
        print("after the atomic flip, facing sheet:", panel.facing)

        print("\n== cover hall: client 乙, left window first, right stays masked ==")
        cover = GalleryHall(studio, mode=COVER, width=WIDTH, height=HEIGHT,
                            store_dir=store, hall_id="demo-cover")
        cover.mount_initial_public(old)
        cpanel = cover.panel
        cpanel.begin_round()
        cpanel.cover_all()
        dirty_left = cpanel.refresh_region(LEFT, cover.lock_matrix(dirty, LEFT), lock_id=dirty)
        cover.file_application(
            "yi",
            {
                LEFT: RegionPlan(LEFT, dirty, final, residue_cells=[B]),
                RIGHT: RegionPlan(RIGHT, dirty, final),
            },
            mandate="left-window-first",
        )
        try:
            cover.verify_region("yi", LEFT, dirty_left)
        except GateSealedError as exc:
            print("uncleaned c keeps the door shut:", exc)
        clean_left = cpanel.refresh_region(LEFT, cover.lock_matrix(final, LEFT), lock_id=final)
        cover.verify_region("yi", LEFT, clean_left)
        cover.open_for("yi")
        print("windows after the early left unveil:", cpanel.windows)

        print("\n== a receipt arriving after the round moved on is refused ==")
        cpanel.begin_round()
        late = cpanel.refresh_region(RIGHT, cover.lock_matrix(final, RIGHT), lock_id=final)
        cpanel.end_round()
        cpanel.begin_round()
        try:
            cover.verify_region("yi", RIGHT, late)
        except StaleReceiptError as exc:
            print("late receipt refused:", exc)

        print("\n== reopen through the normal entrance: what is actually outward ==")
        flip2 = GalleryHall.reopen(FontStudio(store_dir=store), store, hall_id="demo-flip")
        cover2 = GalleryHall.reopen(FontStudio(store_dir=store), store, hall_id="demo-cover")
        print("flip hall facing:", flip2.outward_state()["facing"])
        print("cover hall windows:", cover2.outward_state()["windows"])


if __name__ == "__main__":
    main()
