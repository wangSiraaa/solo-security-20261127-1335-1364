"""Orientation witnesses (定向见证) planted in the modifiable edge band.

A witness is a small right-triangle of three anchor-colour cells

    red(0,0)   green(3,0)
    blue(0,3)

whose *handedness* survives any right-angle rotation but flips under a
mirror.  Because the sheet is transparent and may be loaded either face up,
the observed sign of (G-R) x (B-R) tells the bench which face is towards the
camera -- pixel evidence, not a note in the publication.

Witnesses live in the edge band (准改边, the modifiable outer blocks) at
registered, edition-dependent blocks that

  * never coincide with this edition's mark blocks,
  * never touch or neighbour a protected colour patch (辨色块不可动),
  * use 3-cell (12 px) arms, so the edition-mark detector (7-cell arms)
    never mistakes a witness for a mark, and vice versa.

The reader normally looks at the *registered* position (predicted through
the seat transform); `read_witnesses` also provides a global read used by
the tests and by supplementary-observation handling.
"""
from .common import (ANCHOR_TL, ANCHOR_TR, ANCHOR_BL, BLOCK, GRID_COLS,
                     GRID_ROWS)
from .layout import protected_block_set
from . import detect

ARM_PX = 12                     # 3 cells of 4 px
MOTIF_PX = ARM_PX + 4           # 16 px motif inside its 32 px block
_CELL = 4
_MOTIF = ((0, 0, "R"), (ARM_PX, 0, "G"), (0, ARM_PX, "B"))
_COLOUR = {"R": ANCHOR_TL, "G": ANCHOR_TR, "B": ANCHOR_BL}


def render_motif():
    """16x16 px motif (None = transparent, keep underlying artwork)."""
    img = [[None] * MOTIF_PX for _ in range(MOTIF_PX)]
    for dx, dy, tag in _MOTIF:
        c = _COLOUR[tag]
        for y in range(dy, dy + _CELL):
            for x in range(dx, dx + _CELL):
                img[y][x] = c
    return img


def edge_band_blocks():
    out = []
    for br in range(GRID_ROWS):
        for bc in range(GRID_COLS):
            if bc == 0 or br == 0 or bc == GRID_COLS - 1 or br == GRID_ROWS - 1:
                out.append((bc, br))
    return out


def _edge_of(bc, br):
    if br == 0:
        return "top"
    if br == GRID_ROWS - 1:
        return "bottom"
    if bc == 0:
        return "left"
    return "right"


def witness_sites(comp, edition, mark_blocks, protected_rects, n=2):
    """Deterministic registered witness blocks for one layout.

    Edge-band blocks that are neither this edition's mark blocks nor within
    one block of a protected patch.  Ordered by a stable hash so the choice
    is reproducible; the two sites are preferred on distinct edges.
    """
    blocked = protected_block_set(protected_rects, margin_blocks=1)
    marks = {tuple(b) for b in mark_blocks}
    cand = [b for b in edge_band_blocks()
            if b not in blocked and b not in marks]
    cand.sort(key=lambda b: ((b[0] * 7 + b[1] * 13 + comp * 3 + edition * 5)
                             % 97, b[1], b[0]))
    sites = []
    used_edges = set()
    for pref_same in (False, True):
        for (bc, br) in cand:
            if len(sites) >= n:
                break
            edge = _edge_of(bc, br)
            if not pref_same and edge in used_edges:
                continue
            if any(s["block"] == [bc, br] for s in sites):
                continue
            x0, y0 = bc * BLOCK, br * BLOCK
            sites.append({
                "id": "W%d" % len(sites),
                "block": [bc, br],
                "edge": edge,
                "region": [x0, y0, x0 + BLOCK, y0 + BLOCK],
                # centroid of the red anchor cell in original coordinates
                "r_anchor": [x0 + _CELL // 2, y0 + _CELL // 2],
                "front_sign": 1,
            })
            used_edges.add(edge)
        if len(sites) >= n:
            break
    return sites


def plant_witnesses(img, sites):
    """Stamp witness motifs into a plate image (in place)."""
    motif = render_motif()
    for s in sites:
        x0, y0 = s["block"][0] * BLOCK, s["block"][1] * BLOCK
        for dy in range(MOTIF_PX):
            row = img.pixels[y0 + dy]
            mrow = motif[dy]
            for dx in range(MOTIF_PX):
                c = mrow[dx]
                if c is not None:
                    row[x0 + dx] = c
    return img


def _chirality(r, g, b):
    """Sign of (G-R) x (B-R): +1 matches the planted (front) orientation."""
    cross = ((g[0] - r[0]) * (b[1] - r[1]) -
             (g[1] - r[1]) * (b[0] - r[0]))
    if cross > 0:
        return 1
    if cross < 0:
        return -1
    return 0


def read_witnesses(img, arm_lo=8, arm_hi=16, cos_max=0.35):
    """Find witness triangles anywhere in `img` (scale-1 readers).

    Arms must be ~ARM_PX long and perpendicular; edition marks (28 px arms)
    are outside this window.  Returns a list of dicts with centroid,
    chirality sign and the anchor centroids.
    """
    sets = detect._collect_anchor_pixels(img)
    reds = detect._components(sets["R"])
    greens = detect._components(sets["G"])
    blues = detect._components(sets["B"])
    out = []
    for r in reds:
        rc = r["centroid"]
        for g in greens:
            gc = g["centroid"]
            dg = ((gc[0] - rc[0]) ** 2 + (gc[1] - rc[1]) ** 2) ** 0.5
            if not (arm_lo <= dg <= arm_hi):
                continue
            for b in blues:
                bc_ = b["centroid"]
                db = ((bc_[0] - rc[0]) ** 2 + (bc_[1] - rc[1]) ** 2) ** 0.5
                if not (arm_lo <= db <= arm_hi):
                    continue
                dot = ((gc[0] - rc[0]) * (bc_[0] - rc[0]) +
                       (gc[1] - rc[1]) * (bc_[1] - rc[1]))
                if abs(dot) / (dg * db) > cos_max:
                    continue
                out.append({
                    "centroid": [rc[0], rc[1]],
                    "sign": _chirality(rc, gc, bc_),
                    "arm_px": round((dg + db) / 2.0, 2),
                    "red": list(rc), "green": list(gc), "blue": list(bc_),
                })
    return out


def read_witness_near(img, point, radius=20.0):
    """The witness triangle whose red anchor is nearest `point`, if close."""
    best, best_d = None, radius
    for w in read_witnesses(img):
        d = ((w["red"][0] - point[0]) ** 2 + (w["red"][1] - point[1]) ** 2) ** 0.5
        if d <= best_d:
            best, best_d = w, d
    return best
