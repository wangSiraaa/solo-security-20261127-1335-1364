"""Double-sided teaching cards: face design plates + per-sheet credentials.

A teaching card (教学卡) is ONE physical sheet of paper printed on both faces:

  * front face (正面) -- a colour-ruler teaching plate ("色尺"),
  * back  face (背面) -- a practice-grid teaching plate ("练习格").

Both faces are cut from signed design plates (已签图版).  Within a
composition/edition the artwork is identical, so the visible image can never
prove that two photographs are the two faces of one sheet -- only a physical
per-sheet credential (or a witness clip, see `witness.py`) can.

This module provides:

  * the approved master cut regions and the agreed press paper relation,
  * a card-specific mark layout that reserves one block for the credential,
  * face *design* rendering (front ruler / back practice grid, two question
    types) -- the clean, signed plate the binder cuts from,
  * a per-sheet credential stamped on the reserved block, encoded as an
    ordinary edition mark on reserved composition 15, so the existing
    rotation/scale-invariant mark detector reads it unchanged.

Credential payload (18 bits):

    serial(16) | side(1) | question_type(1)

``serial == 0`` means "no printed serial" -> the witness-clip mode is required
instead of the printed mutual-recognition credential.
"""
from .content import (PLATE_W, PLATE_H, DEFAULT_PROTECTED_RECTS,
                      DEFAULT_PROTECTED_COLOURS, build_plate, draw_protected)
from .common import BLOCK, MARK_STRIDE, pick_colours
from . import layout
from .mark import render_tile

# --- geometry ---------------------------------------------------------------
# Approved master cut region on the FRONT plate ("实发母样" front).
MASTER_RECT = (256, 192, 896, 832)                     # 640 x 640 px
GRID_COLS = PLATE_W // BLOCK
GRID_ROWS = PLATE_H // BLOCK

# Reserved credential block on the FRONT design plate.  It sits on an approved
# EDGE ("批准的两面边缘") of the front master rect and clear of every protected
# patch.  The BACK credential block is its mirror under the agreed paper
# relation, so the two faces share a genuine duplex registration.
CRED_BLOCK = (12, 8)                       # front design-plate block
CRED_BLOCK_FRONT = CRED_BLOCK
CRED_BLOCK_BACK = (GRID_COLS - 1 - CRED_BLOCK[0], CRED_BLOCK[1])   # (26, 8)

# Both blocks are excluded from the edition-mark lattice on BOTH faces, so the
# front and back design plates carry an IDENTICAL set of edition marks (only
# the credential differs per side).
RESERVED_BLOCKS = (CRED_BLOCK_FRONT, CRED_BLOCK_BACK)

# Reserved composition id used only by the credential mark (never a real
# edition).  The existing decoder understands comp 0..15.
SERIAL_COMP = 15

# Back-face question types (both exist across the run -- "两种题型都存在").
QTYPE_ANGLE = 0      # 寸格四角: standard corner
QTYPE_SHAPE = 1      # one corner square recoloured
QTYPE_NAME = {QTYPE_ANGLE: "angle", QTYPE_SHAPE: "shape"}

SIDE_FRONT, SIDE_BACK = 0, 1
SIDE_NAME = {SIDE_FRONT: "front", SIDE_BACK: "back"}

PAPER_RELATION = "mirror_x"


def mirror_rect(rect, width=PLATE_W):
    """The verso of a rect under the agreed horizontal-flip paper relation."""
    x0, y0, x1, y1 = rect
    return (width - x1, y0, width - x0, y1)


# The back master region is the mirrored print of the front master region.
BACK_MASTER_RECT = mirror_rect(MASTER_RECT)


# --- card mark layout -------------------------------------------------------
def _in_bounds(bc, br):
    if bc < 0 or br < 0:
        return False
    return ((bc + 1) * BLOCK <= PLATE_W and (br + 1) * BLOCK <= PLATE_H)


def card_mark_blocks(comp, edition, rects=None, reserved=RESERVED_BLOCKS):
    """Edition-mark blocks for a card plate.

    Same 3-block lattice phase as the standard layout, MINUS the protected
    neighbourhood AND MINUS every reserved credential block.  Both faces use
    the same reserved set, so their edition-mark maps are identical.
    """
    rects = DEFAULT_PROTECTED_RECTS if rects is None else rects
    blocked = layout.protected_block_set(rects, margin_blocks=1)
    for rb in reserved:
        blocked.add(tuple(rb))
    n_phase = MARK_STRIDE * MARK_STRIDE
    phase = (edition + comp * 2) % n_phase
    ax, ay = phase % MARK_STRIDE, phase // MARK_STRIDE
    blocks = []
    for br in range(ay, GRID_ROWS, MARK_STRIDE):
        for bc in range(ax, GRID_COLS, MARK_STRIDE):
            if _in_bounds(bc, br) and (bc, br) not in blocked:
                blocks.append((bc, br))
    blocks.sort(key=lambda t: (t[1], t[0]))
    return blocks


def cred_block_for(side):
    """The reserved credential block on the design plate for a given side."""
    return CRED_BLOCK_FRONT if side == SIDE_FRONT else CRED_BLOCK_BACK


# --- credential codec -------------------------------------------------------
def encode_credential(serial, side, qtype):
    """Pack (serial, side, qtype) into an 18-bit payload."""
    if not (0 <= serial <= 0xFFFF):
        raise ValueError("serial out of range")
    return ((serial & 0xFFFF) << 2) | ((side & 1) << 1) | (qtype & 1)


def cred_tile_args(payload):
    """Translate an 18-bit credential payload into mark (comp, edition, tile)."""
    return SERIAL_COMP, (payload >> 12) & 0x3F, payload & 0xFFF


def decode_credential(findings):
    """From ``detect_marks`` findings, return the credential (or None).

    Only a CRC-valid, corner-valid mark with the reserved composition counts;
    the first such finding wins (there is exactly one credential per face).
    """
    for f in findings:
        if f.get("comp") == SERIAL_COMP and f.get("crc_ok") \
                and f.get("corner_ok"):
            payload = ((f["edition"] & 0x3F) << 12) | (f["tile"] & 0xFFF)
            return {
                "serial": (payload >> 2) & 0xFFFF,
                "side": (payload >> 1) & 1,
                "qtype": payload & 1,
                "payload": payload,
                "piece_red": [f["red"][0], f["red"][1]],
                "orthogonality": f.get("orthogonality"),
            }
    return None


# --- face design rendering --------------------------------------------------
def _rect_hit(x, y, rects):
    for (x0, y0, x1, y1) in rects:
        if x0 <= x < x1 and y0 <= y < y1:
            return True
    return False


def _draw_ruler(img, cc, rects):
    """Front face: a colour-ruler strip of teaching swatches near the top edge."""
    swatches = pick_colours(10, used=list(cc.values()), sep=24)
    y0, y1 = 16, 72
    x = 16
    i = 0
    while x < PLATE_W - 16:
        w = 48
        c = swatches[i % len(swatches)]
        for y in range(y0, y1):
            row = img.pixels[y]
            for xx in range(x, min(x + w, PLATE_W - 16)):
                if not _rect_hit(xx, y, rects):
                    row[xx] = c
        x += w + 4
        i += 1


def _draw_practice_grid(img, cc, rects, qtype):
    """Back face: a practice grid (练习格) with two question types.

    QTYPE_ANGLE keeps every corner square; QTYPE_SHAPE recolours one corner
    (clear of the protected patches) so the two question types are visibly
    different while sharing geometry.
    """
    gx0, gy0, gx1, gy1 = 160, 160, 1088, 832
    line = cc["line"]
    cell = 64
    for y in range(gy0, gy1 + 1, cell):
        row = img.pixels[y]
        for xx in range(gx0, gx1):
            if not _rect_hit(xx, y, rects):
                row[xx] = line
    for x in range(gx0, gx1 + 1, cell):
        for yy in range(gy0, gy1):
            if not _rect_hit(x, yy, rects):
                img.pixels[yy][x] = line
    if qtype == QTYPE_SHAPE:
        # change one corner square, inside the BACK master rect and clear of
        # every protected patch (so the cut card visibly differs by one corner)
        cell_i, cell_j = _qtype_corner_cell(gx0, gy0, rects, cell, gy1)
        cx, cy = gx0 + cell_i * cell, gy0 + cell_j * cell
        colour = cc["disc"]
        for y in range(cy + 4, cy + cell - 4):
            row = img.pixels[y]
            for x in range(cx + 4, cx + cell - 4):
                if not _rect_hit(x, y, rects):
                    row[x] = colour


def _qtype_corner_cell(gx0, gy0, rects, cell=64, gy1=832):
    """Pick a practice-grid cell to recolour for QTYPE_SHAPE.

    The cell must sit wholly inside the BACK master rect (so the change survives
    the cut) and clear of every protected patch.  Returns (i, j).
    """
    bx0, by0, bx1, by1 = BACK_MASTER_RECT
    best = None
    for j in range(0, (gy1 - gy0) // cell + 1):
        for i in range(0, (PLATE_W - gx0) // cell + 1):
            cx, cy = gx0 + i * cell, gy0 + j * cell
            if cx < bx0 or cy < by0 or cx + cell > bx1 or cy + cell > by1:
                continue
            if _rect_hit(cx + 2, cy + 2, rects) or \
                    _rect_hit(cx + cell - 2, cy + cell - 2, rects):
                continue
            score = (cy, -cx)         # prefer lower, then more-left
            if best is None or score > best[0]:
                best = (score, i, j)
    if best is None:
        return (1, 1)
    return (best[1], best[2])


def _stamp_tile(img, block, comp, edition, tile):
    tl = render_tile(comp, edition, tile)
    x0, y0 = block[0] * BLOCK, block[1] * BLOCK
    for j in range(BLOCK):
        row = img.pixels[y0 + j]
        trow = tl[j]
        for i in range(BLOCK):
            row[x0 + i] = trow[i]


def _build_face_base(comp, edition, side, qtype, rects, colours, seed):
    img, palette = build_plate(comp, rects, colours, seed)
    if side == SIDE_FRONT:
        _draw_ruler(img, palette, rects)
    else:
        _draw_practice_grid(img, palette, rects, qtype)
    # teaching overlays must never alter a protected colour patch: repaint them
    draw_protected(img, rects, colours)
    blocks = card_mark_blocks(comp, edition, rects)
    for tile, (bc, br) in enumerate(blocks):
        _stamp_tile(img, (bc, br), comp, edition, tile)
    return img, palette, blocks


def render_design_face(comp, edition, side, qtype,
                       protected_rects=None, protected_colours=None,
                       seed=20260101):
    """Render a clean *design* face plate (edition marks, NO credential).

    This is the approved plate ("已签图版") the binder cuts from; its bytes are
    reproducible and its hash is published by the issuance step.
    """
    rects = DEFAULT_PROTECTED_RECTS if protected_rects is None else protected_rects
    colours = (DEFAULT_PROTECTED_COLOURS if protected_colours is None
               else protected_colours)
    img, palette, blocks = _build_face_base(comp, edition, side, qtype,
                                             rects, colours, seed)
    meta = {
        "comp": comp, "edition": edition, "side": side,
        "side_name": SIDE_NAME[side], "qtype": qtype, "serial": 0,
        "cred_block": list(cred_block_for(side)),
        "mark_blocks": [[bc, br] for (bc, br) in blocks],
        "palette": {k: list(v) for k, v in palette.items()},
    }
    return img, meta


def stamp_credential(img, serial, side, qtype):
    """Stamp the per-sheet credential mark onto this side's reserved block."""
    payload = encode_credential(serial, side, qtype)
    _stamp_tile(img, cred_block_for(side), *cred_tile_args(payload))
    return img


def local_cred_block(rect, side):
    """The reserved credential block expressed in a face cropped at `rect`.

    Both master rect origins are whole block multiples, so this is integral.
    """
    x0, y0 = rect[0], rect[1]
    assert x0 % BLOCK == 0 and y0 % BLOCK == 0, "master rect must be block-aligned"
    block = cred_block_for(side)
    return (block[0] - x0 // BLOCK, block[1] - y0 // BLOCK)


def stamp_credential_at(img, block, serial, side, qtype):
    """Stamp the credential at an explicit (already cropped) block position."""
    payload = encode_credential(serial, side, qtype)
    _stamp_tile(img, block, *cred_tile_args(payload))
    return img


def render_face(comp, edition, side, qtype, serial,
                protected_rects=None, protected_colours=None, seed=20260101):
    """Render one full face plate carrying edition marks + a per-sheet credential."""
    img, meta = render_design_face(comp, edition, side, qtype,
                                   protected_rects, protected_colours, seed)
    stamp_credential(img, serial, side, qtype)
    meta["serial"] = serial
    return img, meta


def cut_master_card(comp, edition, qtype, serial,
                    protected_rects=None, protected_colours=None,
                    seed=20260101):
    """Physically cut one master double-sided card.

    The front face is the approved master rect of the front plate; the back
    face is the mirrored region of the back plate (agreed paper relation).
    Returns (front_img, back_img, meta).
    """
    fimg, fmeta = render_face(comp, edition, SIDE_FRONT, qtype, serial,
                              protected_rects, protected_colours, seed)
    bimg, bmeta = render_face(comp, edition, SIDE_BACK, qtype, serial,
                              protected_rects, protected_colours, seed)
    x0, y0, x1, y1 = MASTER_RECT
    front = fimg.crop(x0, y0, x1, y1)
    bx0, by0, bx1, by1 = BACK_MASTER_RECT
    back = bimg.crop(bx0, by0, bx1, by1)
    meta = {
        "comp": comp, "edition": edition, "qtype": qtype, "serial": serial,
        "front_rect": list(MASTER_RECT),
        "back_rect": list(BACK_MASTER_RECT),
        "paper_relation": PAPER_RELATION,
        "front_meta": fmeta, "back_meta": bmeta,
    }
    return front, back, meta


def spec_block(protected_rects=None, protected_colours=None):
    """The public card spec block (geometry + credential parameters)."""
    rects = DEFAULT_PROTECTED_RECTS if protected_rects is None else protected_rects
    colours = (DEFAULT_PROTECTED_COLOURS if protected_colours is None
               else protected_colours)
    return {
        "format": "platedoc-card-spec-v1",
        "master_rect": list(MASTER_RECT),
        "back_master_rect": list(BACK_MASTER_RECT),
        "paper_relation": PAPER_RELATION,
        "cred_block_front": list(CRED_BLOCK_FRONT),
        "cred_block_back": list(CRED_BLOCK_BACK),
        "cred_comp": SERIAL_COMP,
        "qtypes": {"angle": QTYPE_ANGLE, "shape": QTYPE_SHAPE},
        "protected_rects": [list(r) for r in rects],
        "protected_colours": [list(c) for c in colours],
        "face_px": [MASTER_RECT[2] - MASTER_RECT[0],
                    MASTER_RECT[3] - MASTER_RECT[1]],
    }
