"""Symbol figures and their authorised warning notes ("警注/警语").

A *symbol figure* is the little blue (teal) colour-discrimination patch used in
the fictional chemistry colour-identification lesson.  Beside it must sit a
warning note -- "do not confuse the readings" (不要混同读数) -- because the two
teal cells are only a few levels apart and a reader who ignores the warning
will merge the readings.

The note is per-edition and may be delivered as its own printed piece; it may
*reflow* (wrap onto more lines) and may *move* to a different position.  Which
note goes with which figure, and where the figure may be cut, is recorded in a
publisher-signed **publication order** (本次出版单) -- never carried over from a
previous lesson.  An old-version *near-synonym* note ("混淆" for "混同") is a
different binding and must be refused even though it reads the same.

This module only builds the signed order and the figure crop geometry.  Page
layout / co-visibility / delivery live in ``lesson.py``.
"""
from . import layout
from .common import BLOCK, sha256_hex, canonical_bytes
from .content import (PLATE_W, PLATE_H, DEFAULT_PROTECTED_RECTS,
                      DEFAULT_PROTECTED_COLOURS)
from . import ed25519

SYMBOL_ID = "blue-pair-v1"          # the printed blue symbol figure
DRAWN_SYMBOL_ID = "hand-blue-v1"    # the hand-drawn symbol ingested later

# The blue symbol is the teal pair quadrant of a protected patch.
BLUE_PAIR = [(72, 156, 180), (76, 160, 184)]


def authorised_warning(comp, edition):
    """The note THIS publication order binds to (comp, edition)."""
    return "蓝标图[c%d-e%d]：读数只取蓝格，切勿混同相邻读数。" % (comp, edition)


def old_near_synonym(comp, edition):
    """A plausible *old-version* note: same meaning, different binding.

    Differs from the authorised text only by 混同 -> 混淆; it is NOT the note
    in force for this order and must never be accepted as if it were.
    """
    return "蓝标图[c%d-e%d]：读数只取蓝格，切勿混淆相邻读数。" % (comp, edition)


def build_old_order(entries, seed, issued="2026-11-30",
                    protected_rects=None, protected_colours=None):
    """Build a *record-changing* order that binds the OLD near-synonym note.

    Used by the adversarial step: the publisher record is swapped to this, and
    the authorised claim must then fail because the in-force record changed.
    """
    from .content import DEFAULT_PROTECTED_RECTS as _R, \
        DEFAULT_PROTECTED_COLOURS as _C
    rects = list(_R if protected_rects is None else protected_rects)
    cols = list(_C if protected_colours is None else protected_colours)
    seed, pub = ed25519.keygen(seed)
    editions = {}
    for e in sorted(entries, key=lambda x: (x["comp"], x["edition"])):
        comp, edition = e["comp"], e["edition"]
        editions["c%d_e%d" % (comp, edition)] = {
            "symbol_id": SYMBOL_ID, "kind": "printed", "comp": comp,
            "edition": edition,
            "warning_text": old_near_synonym(comp, edition),
            "figure_region": figure_region(comp, edition, rects),
            "cell_px": BLOCK, "tilemap": _tilemap(comp, edition, rects),
        }
    order = {
        "format": "platedoc-publication-order-v1", "issued": issued,
        "publisher": "教学纹样发行社 (fictional)",
        "public_key": pub.hex(), "symbol_id": SYMBOL_ID,
        "protected_rects": [list(r) for r in rects],
        "protected_colours": [list(c) for c in cols],
        "editions": editions, "drawn_symbols": {},
    }
    body = canonical_bytes(order)
    sig = ed25519.sign(seed, pub, body)
    return {"order": order, "signature_hex": sig.hex(),
            "public_key_hex": pub.hex()}


def drawn_warning():
    return "手绘蓝星：读数以蓝尖为准，勿混同邻格。"


def _region_union(a, b, pad=4):
    x0 = min(a[0], b[0]) - pad
    y0 = min(a[1], b[1]) - pad
    x1 = max(a[2], b[2]) + pad
    y1 = max(a[3], b[3]) + pad
    return [max(0, x0), max(0, y0), min(PLATE_W, x1), min(PLATE_H, y1)]


def figure_region(comp, edition, protected_rects=None):
    """A cut of the plate that (a) shows the blue symbol patch and (b) carries
    at least one *complete* edition mark, so the use-image region can be
    recovered from real pixels under rotation / multi-page cutting.
    """
    rects = list(DEFAULT_PROTECTED_RECTS if protected_rects is None
                 else protected_rects)
    px0, py0, px1, py1 = rects[0]
    midx, midy = (px0 + px1) // 2, (py0 + py1) // 2
    # bottom-left (teal / "blue") quadrant of the first protected patch
    sym = [px0 - 8, midy - 8, midx + 8, py1 + 8]
    cx, cy = (sym[0] + sym[2]) // 2, (sym[1] + sym[3]) // 2
    blocks = layout.edition_mark_blocks(comp, edition, rects)
    blocks.sort(key=lambda b: (b[0] * BLOCK - cx) ** 2 +
                (b[1] * BLOCK - cy) ** 2)
    if not blocks:
        return [max(0, sym[0]), max(0, sym[1]),
                min(PLATE_W, sym[2]), min(PLATE_H, sym[3])]
    bc, br = blocks[0]
    mark_rect = [bc * BLOCK, br * BLOCK, (bc + 1) * BLOCK, (br + 1) * BLOCK]
    return _region_union(sym, mark_rect, pad=4)


def _tilemap(comp, edition, protected_rects):
    blocks = layout.edition_mark_blocks(comp, edition, protected_rects)
    return [{"tile": i, "block": [b[0], b[1]]} for i, b in enumerate(blocks)]


def build_publication_order(entries, seed, issued="2026-11-30",
                            protected_rects=None, protected_colours=None,
                            drawn_symbols=None):
    """Sign the binding of {figure, note, use-image region} per edition.

    entries:        [{'comp': c, 'edition': e}, ...]  (printed blue symbols)
    drawn_symbols:  {symbol_id: {'artwork_sha256': h, 'warning': text}, ...}

    Returns dict with ``order``, canonical ``body``, ``signature_hex``,
    ``public_key_hex`` -- exactly what an offline receiver needs.
    """
    rects = list(DEFAULT_PROTECTED_RECTS if protected_rects is None
                 else protected_rects)
    cols = list(DEFAULT_PROTECTED_COLOURS if protected_colours is None
                else protected_colours)
    seed, pub = ed25519.keygen(seed)

    editions = {}
    for e in sorted(entries, key=lambda x: (x["comp"], x["edition"])):
        comp, edition = e["comp"], e["edition"]
        key = "c%d_e%d" % (comp, edition)
        editions[key] = {
            "symbol_id": SYMBOL_ID,
            "kind": "printed",
            "comp": comp,
            "edition": edition,
            "warning_text": authorised_warning(comp, edition),
            "figure_region": figure_region(comp, edition, rects),
            "cell_px": BLOCK,
            "tilemap": _tilemap(comp, edition, rects),
        }

    order = {
        "format": "platedoc-publication-order-v1",
        "issued": issued,
        "publisher": "教学纹样发行社 (fictional)",
        "public_key": pub.hex(),
        "symbol_id": SYMBOL_ID,
        "protected_rects": [list(r) for r in rects],
        "protected_colours": [list(c) for c in cols],
        "editions": editions,
        "drawn_symbols": dict(drawn_symbols or {}),
    }
    body = canonical_bytes(order)
    sig = ed25519.sign(seed, pub, body)
    return {"order": order, "body": body, "signature_hex": sig.hex(),
            "public_key_hex": pub.hex()}


def verify_order(order, signature_hex):
    pub = bytes.fromhex(order["public_key"])
    body = canonical_bytes(order)
    try:
        return ed25519.verify(pub, body, bytes.fromhex(signature_hex))
    except Exception:
        return False


def order_key(comp, edition):
    return "c%d_e%d" % (comp, edition)


def draw_hand_symbol():
    """Render the newly ingested hand-drawn blue symbol (deterministic).

    A bold blue five-point "star" outline on a pale field -- clearly a drawn
    original, carrying no edition mark, so its binding is by exact artwork
    hash (recorded in the signed order) rather than by a decoded mark.
    """
    from .pngcodec import Image
    W = H = 160
    field = (247, 247, 240)
    blue = (44, 92, 176)
    img = Image(W, H, [[field] * W for _ in range(H)])
    cx, cy, R, r = 80, 80, 62, 26
    import math
    pts = []
    for k in range(10):
        rad = R if k % 2 == 0 else r
        a = -math.pi / 2 + k * math.pi / 5
        pts.append((cx + rad * math.cos(a), cy + rad * math.sin(a)))

    def edge(a, b, p):
        (x1, y1), (x2, y2) = a, b
        return ((p[0] - x1) * (y2 - y1) - (p[1] - y1) * (x2 - x1))

    for y in range(H):
        for x in range(W):
            # point-in-star via even-odd crossings of the 10-gon
            inside = False
            j = len(pts) - 1
            for i in range(len(pts)):
                xi, yi = pts[i]
                xj, yj = pts[j]
                if ((yi > y) != (yj > y)) and \
                        (x < (xj - xi) * (y - yi) / (yj - yi + 1e-9) + xi):
                    inside = not inside
                j = i
            if inside:
                # outline only: keep a band near the star edge
                near = False
                for k in range(10):
                    ax, ay = pts[k]
                    bx, by = pts[(k + 1) % 10]
                    dx, dy = bx - ax, by - ay
                    L2 = dx * dx + dy * dy or 1
                    t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / L2))
                    px, py = ax + t * dx, ay + t * dy
                    if (x - px) ** 2 + (y - py) ** 2 <= 12:
                        near = True
                        break
                if near:
                    img.pixels[y][x] = blue
    return img


def drawn_artwork_sha256(img):
    from .pngcodec import write_png
    import io
    buf = io.BytesIO()
    # write_png needs a path; serialise through a temp-free byte route
    data = _png_bytes(img)
    return sha256_hex(data)


def _png_bytes(img):
    """Serialise an Image to PNG bytes without touching the filesystem."""
    import struct
    import zlib
    from .pngcodec import PNG_SIG, _chunk
    raw = bytearray()
    for y in range(img.height):
        raw.append(0)
        for (r, g, b) in img.pixels[y]:
            raw += bytes((r & 0xFF, g & 0xFF, b & 0xFF))
    out = bytearray(PNG_SIG)
    out += _chunk(b"IHDR", struct.pack(">IIBBBBB", img.width, img.height,
                                       8, 2, 0, 0, 0))
    out += _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
    out += _chunk(b"IEND", b"")
    return bytes(out)
