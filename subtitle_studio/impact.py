"""Impact-range proofs built from real, persistent locked draws.

An impact proof is derived only from a sealed lock (the producer's actual
draw) plus the intended placement and update behaviour on one physical
screen.  Applicants never supply cells:

- empty cells inside the device update footprint are ``cleared_on_update``
  (the device erases them when the region/frame is written);
- empty cells outside the footprint are ``never_written``;
- real substitutions and narrow-line branch outcomes are mapped to actual
  screen coordinates, per glyph.

A declared bounding box may be attached by the applicant, but it is only
recorded and compared against the actual ink; it never replaces the real
draw or the real update behaviour.
"""

from __future__ import annotations

from typing import Any

from .canonical import canonical_hash

GLYPH_ROWS = 5


def bbox_of_cells(cells: list[list[int]]) -> list[int] | None:
    if not cells:
        return None
    xs = [c[0] for c in cells]
    ys = [c[1] for c in cells]
    return [min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1]


def rect_cells(rect: list[int]) -> list[list[int]]:
    x, y, w, h = rect
    return [[x + i, y + j] for j in range(h) for i in range(w)]


def rect_contains(outer: list[int], inner: list[int]) -> bool:
    ox, oy, ow, oh = outer
    ix, iy, iw, ih = inner
    return ox <= ix and oy <= iy and ix + iw <= ox + ow and iy + ih <= oy + oh


def rects_intersect(a: list[int], b: list[int]) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def bbox_covers(declared: list[int], actual: list[int] | None) -> bool:
    """True when the declared bbox covers every actually inked cell."""

    if actual is None:
        return True
    return rect_contains(declared, actual)


def build_impact(
    lock: dict[str, Any],
    *,
    placement: tuple[int, int] | list[int],
    update: str,
    region: list[int] | tuple[int, int, int, int] | None,
    screen: tuple[int, int] | list[int],
) -> dict[str, Any]:
    """Derive the impact-range proof from one sealed lock (the real draw)."""

    canvas = lock["canvas"]
    cw, ch = canvas["width"], canvas["height"]
    px, py = int(placement[0]), int(placement[1])
    sw, sh = int(screen[0]), int(screen[1])
    if not (0 <= px and 0 <= py and px + cw <= sw and py + ch <= sh):
        raise ValueError(
            f"placed canvas {cw}x{ch} at ({px},{py}) does not fit screen {sw}x{sh}"
        )

    if update == "frame":
        region = [0, 0, sw, sh]
    elif update == "region":
        if region is None:
            raise ValueError("a region update needs its update region")
        rx, ry, rw, rh = (int(v) for v in region)
        if not (rx <= px and ry <= py and rx + rw >= px + cw and ry + rh >= py + ch):
            raise ValueError("update region must contain the whole placed canvas")
        if not (0 <= rx and 0 <= ry and rx + rw <= sw and ry + rh <= sh):
            raise ValueError("update region reaches outside the screen")
        region = [rx, ry, rw, rh]
    else:
        raise ValueError("update must be 'region' or 'frame'")

    matrix = canvas["matrix"]
    ink = [[px + x, py + y] for y in range(ch) for x in range(cw) if matrix[y][x]]
    ink_set = {tuple(c) for c in ink}
    footprint = rect_cells(region)
    footprint_set = {tuple(c) for c in footprint}
    cleared = [c for c in footprint if tuple(c) not in ink_set]
    never = [[x, y] for y in range(sh) for x in range(sw) if (x, y) not in footprint_set]

    glyphs = []
    for g in lock["glyph_results"]:
        gx, gy = g["x"] + px, g["y"] + py
        cells = []
        for y in range(gy, min(gy + GLYPH_ROWS, py + ch)):
            for x in range(gx, min(gx + g["advance"], px + cw)):
                if matrix[y - py][x - px]:
                    cells.append([x, y])
        glyphs.append(
            {
                "index": g["index"],
                "requested_char": g["requested_char"],
                "rendered_char": g["rendered_char"],
                "outcome": g["outcome"],
                "screen_origin": [gx, gy],
                "cells": cells,
            }
        )

    impact: dict[str, Any] = {
        "lock_id": lock["lock_id"],
        "package_id": lock["package_id"],
        "package_hash": lock["package_hash"],
        "admission_id": lock["admission_id"],
        "profile": lock["profile"],
        "placement": [px, py],
        "update": update,
        "region": region,
        "screen": [sw, sh],
        "ink_cells": ink,
        "cleared_on_update": cleared,
        "never_written": never,
        "ink_bbox": bbox_of_cells(ink),
        "glyphs": glyphs,
        "condition_decisions": lock["condition_decisions"],
    }
    impact["proof_hash"] = canonical_hash(impact)
    return impact
