#!/usr/bin/env python3
"""Generate the small declarative badge packages used by the badge acceptance.

Each package is a self-contained ``grid-font-pack/1`` document.  A badge face is
composited from a two-character text:

    x0..2   the shared巡馆 family mark  (identical for every unit in this story)
    x3      advance gap
    x4..6   the unit flourish; only x6 carries ink, x4/x5 stay clear for the
            venue-issued two-column supplement
    x7+     unused

The device contracts sample **columns 0..3** (old machine) or **columns 0..5**
(new machine: four base columns + two venue supplement columns).  Column 6 is
part of the *full* face but outside every read region, so it can make designs
"全幅略异" without changing any sampled strip.

Because the sampled family mark is shared, every unit badge reads the *same*
four columns; two units only become distinguishable through the venue supplement
columns or through pixels outside the read region.  That is the "collision"
the story is about.

Run: python examples/build_badge_packages.py
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def squares(rows: list[str]) -> list[dict[str, int]]:
    ops: list[dict[str, int]] = []
    width = len(rows[0])
    for y, row in enumerate(rows):
        if len(row) != width:
            raise ValueError("badge rows must all be the same width")
        for x, cell in enumerate(row):
            if cell == "#":
                ops.append({"op": "square", "x": x, "y": y})
            elif cell != ".":
                raise ValueError("badge rows may only contain # and .")
    return ops


# Shared巡馆 family mark, 3x5, drawn at columns 0..2.  Identical for every unit.
FAMILY_MARK = [
    "#.#",
    ".#.",
    "###",
    ".#.",
    "#.#",
]

# Unit flourish, drawn at columns 4..6.  Only the local third column (global x6)
# may carry ink so the venue supplement columns (global x4, x5) stay clear.
def flourish(rows_with_ink: list[int]) -> list[str]:
    rows = ["..."] * 5
    for y in rows_with_ink:
        rows[y] = "..#"
    return rows


FLOURISH = {
    "jia": flourish([0, 1, 2, 3, 4]),
    "yi": flourish([1, 2, 3]),
    "bing": flourish([0, 2, 4]),
    # The ghost mark uses *different primitive names* but its sampled four
    # columns are identical to jia; only the unread flourish differs.
    "ghost": flourish([0, 4]),
}

UNIT_CHARS = {"jia": "嘉", "yi": "乙", "bing": "丙", "ghost": "幻"}


def _pack(*, package_id: str, name: str, tag: str, unit_label: str) -> dict[str, Any]:
    return {
        "schema": "grid-font-pack/1",
        "id": package_id,
        "name": name,
        "version": "1.0.0",
        "fallback": "?",
        "glyphs": {
            # The shared巡馆 family glyph is submitted under a tag-specific
            # primitive name even though its pixels are identical.
            "甲": {"primitive": f"{tag}_family", "advance": 4},
            UNIT_CHARS[tag]: {"primitive": f"{tag}_flourish", "advance": 4},
            "?": {"primitive": f"{tag}_ask", "advance": 4},
        },
        "primitives": {
            f"{tag}_family": squares(FAMILY_MARK),
            f"{tag}_flourish": squares(FLOURISH[tag]),
            f"{tag}_ask": squares(["###", "..#", ".#.", "...", ".#."]),
        },
        # Plain-data metadata only; nothing here is executed.
        "badge_unit": {"holder_label": unit_label},
    }


def build() -> dict[str, dict[str, Any]]:
    return {
        "unit_jia.json": _pack(
            package_id="unit-jia", name="甲单位徽样包", tag="jia", unit_label="甲单位"
        ),
        "unit_yi.json": _pack(
            package_id="unit-yi", name="乙单位徽样包", tag="yi", unit_label="乙单位"
        ),
        "unit_bing.json": _pack(
            package_id="unit-bing", name="丙单位徽样包", tag="bing", unit_label="丙单位"
        ),
        "unit_ghost.json": _pack(
            package_id="unit-ghost", name="幻名单位徽样包", tag="ghost", unit_label="幻名单位"
        ),
    }


def main() -> None:
    out_dir = Path(__file__).resolve().parents[1] / "packages"
    out_dir.mkdir(exist_ok=True)
    for filename, pack in build().items():
        path = out_dir / filename
        path.write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"wrote {path} ({path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
