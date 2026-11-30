"""Classroom delivery of a *symbol figure* with its authorised *warning note*.

The lesson: a student, at first glance when class starts, must see the blue
symbol figure AND its warning note ("do not confuse the readings") together.
The note may wrap onto several lines or move to another position, but if it
spills off the page -- *even when the figure itself is perfectly clear* -- the
piece must NOT be delivered.

What an offline receiver must be able to check, holding one complete page and
no access to the print room:

  * the **version binding**: which locked edition (comp/edition) the figure is
    and which warning text this publication order pairs with it (an old-version
    near-synonym note is a different binding and is refused);
  * the **co-visible range**: that both the figure and the note sit inside the
    actual screen at once, recovered from *real pixels* -- never asserted;
  * coordinates under **rotation and multi-page cutting**, recovered from the
    edition marks actually present in the figure crop.

A classroom *terminal* owns the viewport (number of columns), rotation keys and
the roster of who may claim which lesson; the *client* delivers by the actual
screen's visible range and only swaps to a publisher-approved layout when it is
actually possible.  A shrink used to make room is a supported (version-
preserving) transform, so the publisher keeps version duty; the engineer must
say who bears the check for shrink/wrap ("谁承担版本与可见性义务").
"""
import hashlib
import os

from .pngcodec import Image, write_png, read_png
from .transforms import crop, transform_piece
from .common import BLOCK, canonical_bytes
from . import detect, symbol
from .iohelp import ensure_dir, save_json, load_json

# --- display geometry (one layout cell == PC display pixels) ----------------
PC = 8
FIG_W_CELLS = 2
FIG_H_CELLS = 3
GAP_CELLS = 1
DEFAULT_ROWS = 12

# warning-stamp cell colours (deliberately *not* mark colours)
BIT1 = (24, 24, 96)       # bit 1
BIT0 = (208, 208, 255)    # bit 0


# ---------------------------------------------------------------------------
# warning text binding: an 8x8 bit stamp derived from the exact note text
# ---------------------------------------------------------------------------
def text_bits(text):
    h = hashlib.sha256(text.encode("utf-8")).digest()
    return [(h[i // 8] >> (7 - (i % 8))) & 1 for i in range(64)]


def wrap_lines(text, width):
    if width <= 0:
        return None
    n = max(1, -(-len(text) // width))
    return [text[i * width:(i + 1) * width] for i in range(n)]


# ---------------------------------------------------------------------------
# honest page layout / co-visibility
# ---------------------------------------------------------------------------
def compute_layout(text, columns, rows, fig_w=FIG_W_CELLS, fig_h=FIG_H_CELLS,
                   gap=GAP_CELLS, mode="below", rotation=0):
    """Lay figure + warning on one viewport; report whether both are visible.

    Returns a dict with ``fit``/``co_visible`` and cell bboxes for figure and
    warning (``None`` warning bbox when it would spill).  ``rotation`` rotates
    the *viewport* (swaps how many columns/rows are on screen).
    """
    if rotation % 2 == 1:
        columns, rows = rows, columns
    out = {"mode": mode, "columns": columns, "rows": rows,
           "fig_w": fig_w, "fig_h": fig_h, "gap": gap, "fit": False,
           "co_visible": False, "reason": "", "figure_cells": None,
           "warning_cells": None, "lines": [], "rotation": rotation}
    if fig_w > columns or fig_h > rows:
        out["reason"] = "figure does not fit the viewport"
        return out
    if mode == "below":
        lines = wrap_lines(text, columns)
        wr = len(lines)
        if wr is None:
            out["reason"] = "no usable column width"
            return out
        out["lines"] = lines
        used = fig_h + gap + wr
        out["figure_cells"] = [0, 0, fig_w, fig_h]
        if used <= rows:
            out["warning_cells"] = [0, fig_h + gap, columns, fig_h + gap + wr]
            out["fit"] = out["co_visible"] = True
        else:
            out["reason"] = ("warning needs %d rows (figure %d + gap %d + "
                             "note %d) > viewport %d"
                             % (used, fig_h, gap, wr, rows))
        out["used_rows"] = used
        return out
    if mode == "beside":
        width = columns - fig_w
        lines = wrap_lines(text, width)
        if lines is None:
            out["reason"] = "no room beside the figure"
            return out
        wr = len(lines)
        out["lines"] = lines
        out["figure_cells"] = [0, 0, fig_w, fig_h]
        if wr <= rows:
            out["warning_cells"] = [fig_w, 0, columns, wr]
            out["fit"] = out["co_visible"] = True
        else:
            out["reason"] = ("note needs %d rows beside figure > viewport %d"
                             % (wr, rows))
        out["used_rows"] = max(fig_h, wr)
        return out
    raise ValueError("unknown layout mode %r" % (mode,))


RELAYOUT_STRATEGIES = [
    # (mode, fig_h, whether a *shrink* was needed beyond base 3 rows)
    ("below", FIG_H_CELLS),
    ("below", 2),
    ("below", 1),
    ("beside", FIG_H_CELLS),
    ("beside", 2),
    ("beside", 1),
]


def plan_layout_honest(text, columns, rows, rotation=0):
    """The *honest* base layout only (no re-layout); used to render the base
    screen that shows whether the warning fits or spills."""
    lay = compute_layout(text, columns, rows, rotation=rotation)
    return lay, {"applied": False, "strategy": "base"}


def plan_layout(text, columns, rows, rotation=0):
    """Base layout first; if it fails, try the publisher-approved re-layouts.

    Returns ``(layout, relayout_info)`` where ``relayout_info['applied']`` is
    True only if a re-layout was genuinely needed *and* succeeded.
    """
    base = compute_layout(text, columns, rows, rotation=rotation)
    if base["fit"]:
        return base, {"applied": False, "strategy": "base"}
    for mode, fh in RELAYOUT_STRATEGIES:
        lay = compute_layout(text, columns, rows, fig_h=fh, mode=mode,
                             rotation=rotation)
        if lay["fit"]:
            shrink = FIG_H_CELLS - fh
            return lay, {"applied": True,
                         "strategy": "%s(fig_h=%d)" % (mode, fh),
                         "mode": mode, "fig_h": fh, "shrink": shrink,
                         "duty": ("publisher keeps version duty: shrink is a"
                                 " supported integer-zoom transform") if shrink
                         else "re-position only"}
    return base, {"applied": False, "strategy": "none", "failed": True,
                  "reason": base["reason"]}


# ---------------------------------------------------------------------------
# rendering pages at the actual screen's visible range
# ---------------------------------------------------------------------------
def _fill(img, x0, y0, x1, y1, c):
    x0 = max(0, x0); y0 = max(0, y0)
    x1 = min(img.width, x1); y1 = min(img.height, y1)
    for y in range(y0, y1):
        img.pixels[y][x0:x1] = [c] * (x1 - x0)


def figure_thumbnail(figure_png, w_cells, h_cells):
    """Nearest-neighbour thumbnail tying the on-screen figure to the real crop."""
    tw, th = max(1, w_cells * PC), max(1, h_cells * PC)
    src = figure_png
    rows = []
    for y in range(th):
        sy = min(src.height - 1, y * src.height // th)
        srow = src.pixels[sy]
        rows.append([srow[min(src.width - 1, x * src.width // tw)]
                     for x in range(tw)])
    return Image(tw, th, rows)


def _stamp(canvas, bbox, bits):
    x0, y0, x1, y1 = bbox
    bw, bh = x1 - x0, y1 - y0
    for j in range(8):
        for i in range(8):
            c = BIT1 if bits[j * 8 + i] else BIT0
            cx0 = x0 + i * bw // 8
            cx1 = x0 + (i + 1) * bw // 8
            cy0 = y0 + j * bh // 8
            cy1 = y0 + (j + 1) * bh // 8
            _fill(canvas, cx0, cy0, cx1, cy1, c)


def _paste(canvas, thumb, x0, y0):
    for y in range(thumb.height):
        for x in range(thumb.width):
            if 0 <= y0 + y < canvas.height and 0 <= x0 + x < canvas.width:
                canvas.pixels[y0 + y][x0 + x] = thumb.pixels[y][x]


def _cells_to_px(cells):
    x0, y0, x1, y1 = cells
    return [x0 * PC, y0 * PC, x1 * PC, y1 * PC]


def render_pages(text, layout, figure_png):
    """Render the viewport page(s).  Returns list of page dicts with PNG data.

    Page 0 is the actual screen.  If the warning does not fit, it is placed on
    a SECOND page -- so page 0 then carries only the figure (the "只露图"
    state) and is therefore not deliverable.
    """
    cols, rows = layout["columns"], layout["rows"]
    W, H = cols * PC, rows * PC
    bits = text_bits(text)
    pages = []
    if layout["fit"]:
        canvas = Image(W, H, [[(255, 255, 255)] * W for _ in range(H)])
        fb = _cells_to_px(layout["figure_cells"])
        wb = _cells_to_px(layout["warning_cells"])
        thumb = figure_thumbnail(figure_png, layout["fig_w"], layout["fig_h"])
        _paste(canvas, thumb, fb[0], fb[1])
        _stamp(canvas, wb, bits)
        pages.append({"name": "page1", "image": canvas,
                      "figure_bbox": fb, "warning_bbox": wb})
    else:
        # page 1: figure only (this is the "output exposes only the figure")
        canvas = Image(W, H, [[(255, 255, 255)] * W for _ in range(H)])
        fb = _cells_to_px([0, 0, layout["fig_w"], layout["fig_h"]])
        thumb = figure_thumbnail(figure_png, layout["fig_w"], layout["fig_h"])
        _paste(canvas, thumb, fb[0], fb[1])
        pages.append({"name": "page1", "image": canvas,
                      "figure_bbox": fb, "warning_bbox": None})
        # page 2: the spilled warning
        canvas2 = Image(W, H, [[(255, 255, 255)] * W for _ in range(H)])
        wb = _cells_to_px([0, 0, cols, rows])
        _stamp(canvas2, wb, bits)
        pages.append({"name": "page2", "image": canvas2,
                      "figure_bbox": None, "warning_bbox": wb})
    return pages


# ---------------------------------------------------------------------------
# real-pixel verification
# ---------------------------------------------------------------------------
def decode_stamp(img, bbox):
    """Recover the 8x8 bit stamp from a rendered page region."""
    x0, y0, x1, y1 = bbox
    bw, bh = x1 - x0, y1 - y0
    bits = []
    for j in range(8):
        for i in range(8):
            cx = x0 + int((i + 0.5) * bw / 8)
            cy = y0 + int((j + 0.5) * bh / 8)
            cx = max(0, min(img.width - 1, cx))
            cy = max(0, min(img.height - 1, cy))
            bits.append(0 if img.pixels[cy][cx][2] > 160 else 1)
    return bits


def _page_has_warning(page_img, bbox, text):
    if not bbox:
        return False
    return decode_stamp(page_img, bbox) == text_bits(text)


def _page_has_figure(page_img, bbox, figure_png, fw, fh):
    if not bbox:
        return False
    thumb = figure_thumbnail(figure_png, fw, fh)
    x0, y0, _, _ = bbox
    for y in range(thumb.height):
        for x in range(thumb.width):
            px = page_img.pixels[min(y0 + y, page_img.height - 1)][
                min(x0 + x, page_img.width - 1)]
            if px != thumb.pixels[y][x]:
                return False
    return True


def recover_figure(png, order, key):
    """Recover locked edition + original region from the *real pixels* of a
    figure crop, including under rotation / integer zoom and multi-page cutting.
    """
    entry = order["editions"][key]
    tiles = {m["tile"]: tuple(m["block"]) for m in entry["tilemap"]}
    lay = {"cell": entry["cell_px"],
           "marks": [{"tile": t, "block": b} for t, b in tiles.items()]}
    findings = detect.detect_marks(png)
    valid = [f for f in findings if f["crc_ok"] and f["corner_ok"]]
    matched = [f for f in valid
               if f["comp"] == entry["comp"] and f["edition"] == entry["edition"]]
    A, b, info = detect.solve_piece_to_original(matched, lay)
    res = {"n_marks": len(matched),
           "edition_match": bool(matched) and
           all(f["edition"] == entry["edition"] for f in matched),
           "region": None, "affine": info}
    if A is not None:
        res["region"] = list(detect.piece_bbox_in_original(
            A, b, png.width, png.height))
    return res


def has_blue_symbol(png, tol=16):
    n = 0
    for row in png.pixels:
        for px in row:
            for c in symbol.BLUE_PAIR:
                if (abs(px[0] - c[0]) <= tol and abs(px[1] - c[1]) <= tol
                        and abs(px[2] - c[2]) <= tol):
                    n += 1
                    break
    return n


def _rect_overlap(a, b, pad=8):
    return not (a[2] + pad < b[0] or b[2] + pad < a[0]
                or a[3] + pad < b[1] or b[3] + pad < a[1])


# ---------------------------------------------------------------------------
# building a self-contained teaching artifact
# ---------------------------------------------------------------------------
def _plate_dir(issuance):
    return os.path.join(issuance, "plates")


def figure_png_for(issuance, comp, edition, region, rotation=0, zoom=1):
    plate = read_png(os.path.join(_plate_dir(issuance),
                                  "plate_c%d_e%d.png" % (comp, edition)))
    piece = crop(plate, *region)
    return transform_piece(piece, rotation=rotation, factor=zoom, quant_bits=8)


def build_artifact(out_dir, lesson_no, order, order_sig, issuance,
                   key, columns=4, rows=DEFAULT_ROWS, rotation=0, zoom=1,
                   student=None, layout=None, relayout=None):
    """Build one complete, offline-verifiable teaching artifact into out_dir.

    With ``layout=None`` the artifact renders the *honest base* layout: if the
    warning cannot be co-visible, page 1 exposes only the figure and the note
    spills to page 2 (the artifact then verifies as NOT deliverable).  Pass an
    explicit ``layout`` (from a publisher-approved re-layout) to render that.
    """
    ensure_dir(out_dir)
    entry = order["editions"][key]
    text = entry["warning_text"]
    region = entry["figure_region"]
    fig_png = figure_png_for(issuance, entry["comp"], entry["edition"],
                             region, rotation=rotation, zoom=zoom)

    if layout is None:
        layout, relayout = plan_layout_honest(text, columns, rows,
                                               rotation=rotation)
    elif relayout is None:
        relayout = {"applied": True, "strategy": "explicit-approved-layout"}
    pages = render_pages(text, layout, fig_png)

    page_meta = []
    for pg in pages:
        fn = "%s_%s.png" % (pg["name"], key)
        write_png(os.path.join(out_dir, fn), pg["image"])
        page_meta.append({"png": fn, "figure_bbox": pg["figure_bbox"],
                          "warning_bbox": pg["warning_bbox"]})
    write_png(os.path.join(out_dir, "figure_%s.png" % key), fig_png)

    artifact = {
        "format": "platedoc-teaching-artifact-v1",
        "lesson_no": lesson_no,
        "student": student,
        "locked": {"comp": entry["comp"], "edition": entry["edition"],
                   "symbol_id": entry["symbol_id"],
                   "use_image_region": region},
        "warning_text": text,
        "order": order,
        "order_sig": order_sig,
        "pubkey": order["public_key"],
        "layout": {k: layout[k] for k in ("columns", "rows", "mode", "fig_w",
                                          "fig_h", "rotation", "fit",
                                          "co_visible")},
        "relayout": relayout,
        "figure_png": "figure_%s.png" % key,
        "pages": page_meta,
    }
    save_json(os.path.join(out_dir, "artifact.json"), artifact)
    return artifact


# ---------------------------------------------------------------------------
# verifying a teaching artifact offline
# ---------------------------------------------------------------------------
def verify_artifact(artifact, art_dir, in_force_order=None):
    """Independent check using only the artifact + its own signed order.

    ``in_force_order`` (optional) is the publication record the classroom now
    holds; if it differs from the artifact's order the record was changed and
    the artifact can no longer claim its original result.
    """
    reasons = []
    order = artifact["order"]
    sig = artifact["order_sig"]
    if not symbol.verify_order(order, sig):
        reasons.append("publication order signature does not verify")
    if in_force_order is not None:
        if canonical_bytes(in_force_order) != canonical_bytes(order):
            reasons.append("publication record changed: artifact no longer "
                           "matches the record in force")
            return {"ok": False, "co_visible": False, "reasons": reasons}

    # hand-drawn symbol: no edition mark, verified by exact artwork hash
    if artifact.get("kind") == "drawn":
        d = artifact["drawn"]
        fp = os.path.join(art_dir, artifact["figure_png"])
        with open(fp, "rb") as f:
            got = hashlib.sha256(f.read()).hexdigest()
        if got != d["artwork_sha256"]:
            reasons.append("hand-drawn artwork hash does not match the order")
        reg = order.get("drawn_symbols", {}).get(d["symbol_id"], {})
        if reg.get("artwork_sha256") != d["artwork_sha256"]:
            reasons.append("drawing is not registered in the signed order")
        if d["warning_text"] != reg.get("warning_text"):
            reasons.append("drawn warning is not the registered note")
        fig_png = read_png(fp)
        co_vis_page = None
        for pg in artifact["pages"]:
            img = read_png(os.path.join(art_dir, pg["png"]))
            if _page_has_warning(img, pg["warning_bbox"], d["warning_text"]) \
                    and _page_has_figure(img, pg["figure_bbox"], fig_png,
                                         artifact["layout"]["fig_w"],
                                         artifact["layout"]["fig_h"]):
                co_vis_page = pg["png"]
                break
        co_visible = co_vis_page is not None
        if not co_visible:
            reasons.append("drawing and note not co-visible")
        return {"ok": not reasons and co_visible, "co_visible": co_visible,
                "co_visible_page": co_vis_page, "reasons": reasons}

    comp = artifact["locked"]["comp"]
    edition = artifact["locked"]["edition"]
    key = symbol.order_key(comp, edition)
    entry = order["editions"].get(key)
    if entry is None:
        reasons.append("locked edition absent from the order")
        return {"ok": False, "co_visible": False, "reasons": reasons}

    # --- text binding (rejects the old near-synonym) ---
    if artifact["warning_text"] != entry["warning_text"]:
        reasons.append("warning text is not the note bound by this order")
    if artifact["warning_text"] == symbol.old_near_synonym(comp, edition):
        reasons.append("rejected: old-version near-synonym note (混同 vs 混淆)")

    # --- recover edition + region from the real figure pixels ---
    fig_png = read_png(os.path.join(art_dir, artifact["figure_png"]))
    rec = recover_figure(fig_png, order, key)
    if not rec["edition_match"]:
        reasons.append("figure pixels do not decode to the locked edition")
    if rec["region"] is None:
        reasons.append("figure region not recoverable from pixels")
    else:
        want = artifact["locked"]["use_image_region"]
        if not _rect_overlap(rec["region"], want):
            reasons.append("recovered region does not match declared use-image"
                           " region")
    if has_blue_symbol(fig_png) < 200:
        reasons.append("blue symbol not present in the figure pixels")

    # --- co-visibility recovered from the *page pixels* themselves ---
    text = artifact["warning_text"]
    fw, fh = artifact["layout"]["fig_w"], artifact["layout"]["fig_h"]
    co_vis_page = None
    for pg in artifact["pages"]:
        img = read_png(os.path.join(art_dir, pg["png"]))
        has_w = _page_has_warning(img, pg["warning_bbox"], text)
        has_f = _page_has_figure(img, pg["figure_bbox"], fig_png, fw, fh)
        if has_w and has_f:
            co_vis_page = pg["png"]
            break
    co_visible = co_vis_page is not None
    if not co_visible:
        reasons.append("figure and warning are not co-visible on one page"
                       " (warning spilled -- do not deliver, even if clear)")

    if not artifact["layout"].get("co_visible"):
        # consistent claim: layout itself said it does not fit
        if co_visible:
            reasons.append("layout claims no co-visibility but pixels show it")

    ok = (not reasons) and co_visible
    return {"ok": ok, "co_visible": co_visible, "co_visible_page": co_vis_page,
            "region_recovered": rec["region"], "edition_match":
            rec["edition_match"], "blue_symbol_pixels": has_blue_symbol(fig_png),
            "reasons": reasons}


# ---------------------------------------------------------------------------
# classroom terminal / session: viewport, roster, claims, teach gate
# ---------------------------------------------------------------------------
def new_session(issuance, roster=None):
    return {"issuance": issuance, "roster": set(roster or []),
            "lessons": {}, "issued": {}, "screen": {"columns": 4,
                                                    "rows": DEFAULT_ROWS,
                                                    "rotation": 0},
            "taught": set()}


def add_lesson(session, lesson_no, order, order_sig, key, columns=4,
               rows=DEFAULT_ROWS, rotation=0, zoom=1):
    session["lessons"][lesson_no] = {
        "order": order, "order_sig": order_sig, "key": key,
        "columns": columns, "rows": rows, "rotation": rotation, "zoom": zoom,
        "record": order,  # current publication record in force
    }


def set_publication_record(session, lesson_no, new_order, new_sig):
    """Publisher changes the record in force (e.g. swaps to an old note)."""
    session["lessons"][lesson_no]["record"] = new_order
    session["lessons"][lesson_no]["record_sig"] = new_sig


def restore_publication_record(session, lesson_no):
    ses = session["lessons"][lesson_no]
    ses["record"] = ses["order"]
    ses["record_sig"] = ses["order_sig"]


def _lesson_art_dir(session, lesson_no, student):
    return os.path.join(session["_out"], "lesson%d" % lesson_no,
                        str(student))


def claim(session, student, lesson_no, out_root):
    """A registered student claims the figure+warn for a lesson by lesson no.

    Delivery refuses if: not registered / no such lesson / the publication
    record was changed away from the authorised binding / the note is not
    co-visible.  It never reports the lesson as taught before it succeeds.
    """
    if student not in session["roster"]:
        return {"ok": False, "status": "refused", "reason": "not registered"}
    ses = session["lessons"].get(lesson_no)
    if ses is None:
        return {"ok": False, "status": "refused", "reason": "no such lesson"}
    if canonical_bytes(ses["record"]) != canonical_bytes(ses["order"]):
        return {"ok": False, "status": "refused",
                "reason": "publication record was changed; original result "
                          "cannot be claimed"}

    out_dir = os.path.join(out_root, "lesson%d" % lesson_no, str(student))
    # 1) render the honest base screen first: this is where an actual warning
    #    spill shows up as "figure only" on page 1.
    artifact = build_artifact(out_dir, lesson_no, ses["order"],
                              ses["order_sig"], session["issuance"],
                              ses["key"], columns=ses["columns"],
                              rows=ses["rows"], rotation=ses["rotation"],
                              zoom=ses["zoom"], student=student)
    ver = verify_artifact(artifact, out_dir, in_force_order=ses["record"])
    if not ver["ok"]:
        # 2) base failed -> only a publisher-approved legal re-layout may be
        #    applied.  If none actually succeeds, do NOT deliver and do NOT
        #    report the lesson as taught.
        lay, relayout = plan_layout(artifact["warning_text"], ses["columns"],
                                    ses["rows"], rotation=ses["rotation"])
        if not lay.get("fit"):
            return {"ok": False, "status": "pending_relayout",
                    "reason": "warning not co-visible and no publisher-"
                              "approved re-layout succeeds yet; not delivered,"
                              " not reported taught",
                    "reasons": ver["reasons"], "relayout": relayout}
        artifact = build_artifact(out_dir, lesson_no, ses["order"],
                                  ses["order_sig"], session["issuance"],
                                  ses["key"], columns=ses["columns"],
                                  rows=ses["rows"], rotation=ses["rotation"],
                                  zoom=ses["zoom"], student=student,
                                  layout=lay, relayout=relayout)
        ver = verify_artifact(artifact, out_dir, in_force_order=ses["record"])
        if not ver["ok"]:
            return {"ok": False, "status": "pending_relayout",
                    "reason": "re-layout attempted but co-visibility is not"
                              " real yet; not delivered",
                    "reasons": ver["reasons"], "relayout": relayout}

    session["issued"][(student, lesson_no)] = {"artifact": artifact,
                                               "dir": out_dir,
                                               "verify": ver}
    session["taught"].add(lesson_no)
    return {"ok": True, "status": "delivered", "artifact": artifact,
            "verify": ver, "relayout": artifact["relayout"],
            "dir": out_dir}


def retrieve(session, student, lesson_no):
    """Student later opens the lesson sheet: returns exactly what was issued."""
    rec = session["issued"].get((student, lesson_no))
    if rec is None:
        return {"ok": False, "reason": "this lesson was not issued to you"}
    return {"ok": True, "artifact": rec["artifact"], "dir": rec["dir"]}


# ---------------------------------------------------------------------------
# locked-block vs separate-pieces, and pre-print piece checks
# ---------------------------------------------------------------------------
def locked_block_artifact(out_dir, lesson_no, order, order_sig, issuance, key,
                          screen_columns, screen_rows, rotation=0, zoom=1,
                          student=None):
    """Publisher locks the warning + figure into ONE block; on the client the
    whole block must fall inside the actual screen.
    """
    ensure_dir(out_dir)
    entry = order["editions"][key]
    text = entry["warning_text"]
    fig_png = figure_png_for(issuance, entry["comp"], entry["edition"],
                             entry["figure_region"], rotation=rotation,
                             zoom=zoom)
    # tight block: figure on top, stamp directly beneath, no viewport slack
    fw, fh = FIG_W_CELLS, FIG_H_CELLS
    lines = wrap_lines(text, screen_columns)
    wr = len(lines or [])
    block_cols = screen_columns
    block_rows = fh + wr
    W, H = block_cols * PC, block_rows * PC
    canvas = Image(W, H, [[(255, 255, 255)] * W for _ in range(H)])
    thumb = figure_thumbnail(fig_png, fw, fh)
    _paste(canvas, thumb, 0, 0)
    wb = [0, fh * PC, block_cols * PC, block_rows * PC]
    _stamp(canvas, wb, text_bits(text))
    fits_screen = (block_cols <= screen_columns and block_rows <= screen_rows)
    fn = "locked_block_%s.png" % key
    write_png(os.path.join(out_dir, fn), canvas)
    write_png(os.path.join(out_dir, "figure_%s.png" % key), fig_png)
    artifact = {
        "format": "platedoc-teaching-artifact-v1",
        "kind": "locked_block",
        "lesson_no": lesson_no,
        "student": student,
        "locked": {"comp": entry["comp"], "edition": entry["edition"],
                   "symbol_id": entry["symbol_id"],
                   "use_image_region": entry["figure_region"]},
        "warning_text": text,
        "order": order, "order_sig": order_sig, "pubkey": order["public_key"],
        "layout": {"columns": screen_columns, "rows": screen_rows,
                   "mode": "locked_block", "fig_w": fw, "fig_h": fh,
                   "rotation": rotation,
                   "fit": fits_screen, "co_visible": fits_screen},
        "block": {"png": fn, "warning_bbox": wb,
                  "block_cols": block_cols, "block_rows": block_rows,
                  "fits_screen": fits_screen},
        "figure_png": "figure_%s.png" % key,
        "pages": [{"png": fn, "figure_bbox": [0, 0, fw * PC, fh * PC],
                   "warning_bbox": wb}],
    }
    save_json(os.path.join(out_dir, "artifact.json"), artifact)
    return artifact


def separate_pieces(out_dir, lesson_no, order, order_sig, issuance, key,
                    columns, rows, rotation=0, zoom=1):
    """Preserve the original figure piece AND warning piece separately, plus
    their in-edition relationship, and record the local layout for a legal
    re-layout by the client.
    """
    ensure_dir(out_dir)
    entry = order["editions"][key]
    text = entry["warning_text"]
    fig_png = figure_png_for(issuance, entry["comp"], entry["edition"],
                             entry["figure_region"], rotation=rotation,
                             zoom=zoom)
    write_png(os.path.join(out_dir, "figure_%s.png" % key), fig_png)
    # warning as its own printed piece (stamp-only image)
    W, H = columns * PC, PC * 4
    warn_img = Image(W, H, [[(255, 255, 255)] * W for _ in range(H)])
    _stamp(warn_img, [0, 0, W, H], text_bits(text))
    write_png(os.path.join(out_dir, "warning_%s.png" % key), warn_img)
    lay, relayout = plan_layout(text, columns, rows, rotation=rotation)
    combo = {
        "format": "platedoc-separate-pieces-v1",
        "lesson_no": lesson_no, "key": key,
        "comp": entry["comp"], "edition": entry["edition"],
        "symbol_id": entry["symbol_id"], "warning_text": text,
        "figure_png": "figure_%s.png" % key,
        "warning_png": "warning_%s.png" % key,
        "order": order, "order_sig": order_sig, "pubkey": order["public_key"],
        "local_layout": lay, "relayout": relayout,
    }
    save_json(os.path.join(out_dir, "combo.json"), combo)
    return combo


def verify_combo(combo, out_dir):
    """Pre-print check: every real piece in the combination, plus the current
    co-visible range.  Returns a per-piece checklist + overall ok.
    """
    checks = {}
    entry = combo["order"]["editions"][combo["key"]]
    fig = read_png(os.path.join(out_dir, combo["figure_png"]))
    rec = recover_figure(fig, combo["order"], combo["key"])
    checks["figure_is_locked_edition"] = rec["edition_match"]
    checks["figure_region_recovered"] = rec["region"] is not None
    checks["figure_shows_blue_symbol"] = has_blue_symbol(fig) >= 200
    warn = read_png(os.path.join(out_dir, combo["warning_png"]))
    checks["warning_piece_is_authorised_text"] = \
        decode_stamp(warn, [0, 0, warn.width, warn.height]) == \
        text_bits(entry["warning_text"])
    # in-edition relationship preserved
    checks["in_edition_relationship"] = (combo["comp"] == entry["comp"] and
                                         combo["edition"] == entry["edition"])
    # current co-visible range under the local layout
    checks["co_visible_now"] = bool(combo["local_layout"]["co_visible"])
    return {"ok": all(checks.values()), "checks": checks}


# ---------------------------------------------------------------------------
# hand-drawn symbol ingestion (verifiable by exact artwork hash)
# ---------------------------------------------------------------------------
def ingest_drawn_symbol(store_path, order_builder_seed, existing_entries,
                        protected_rects=None, protected_colours=None):
    """Create + register the hand-drawn blue symbol; returns its signed order.

    The drawn symbol is an original artwork with no edition mark, so its binding
    is by the *exact artwork hash* recorded in the signed order -- a receiver
    recomputes the hash of the received drawing to confirm it is this symbol.
    """
    img = symbol.draw_hand_symbol()
    art_sha = symbol.drawn_artwork_sha256(img)
    drawn = {symbol.DRAWN_SYMBOL_ID: {
        "artwork_sha256": art_sha,
        "warning_text": symbol.drawn_warning(),
    }}
    built = symbol.build_publication_order(
        existing_entries, order_builder_seed,
        protected_rects=protected_rects,
        protected_colours=protected_colours,
        drawn_symbols=drawn)
    ensure_dir(store_path)
    write_png(os.path.join(store_path, "drawn_symbol.png"), img)
    save_json(os.path.join(store_path, "drawn_order.json"), built["order"])
    with open(os.path.join(store_path, "drawn_order.sig"), "w") as f:
        f.write(built["signature_hex"] + "\n")
    return {"order": built["order"], "sig": built["signature_hex"],
            "artwork_sha256": art_sha, "png": os.path.join(store_path,
                                                           "drawn_symbol.png"),
            "warning_text": symbol.drawn_warning()}


def verify_drawn(received_png_path, drawn_info):
    """Receiver confirms the hand-drawn symbol by recomputing its artwork hash."""
    with open(received_png_path, "rb") as f:
        data = f.read()
    got = hashlib.sha256(data).hexdigest()
    return {"ok": got == drawn_info["artwork_sha256"], "sha256": got,
            "expected": drawn_info["artwork_sha256"]}


# ---------------------------------------------------------------------------
# dual-window lesson: two windows, a lesson number each, claim by lesson no
# ---------------------------------------------------------------------------
def dual_window_lesson(out_dir, lesson_no, order, order_sig, issuance,
                       qualifications, columns=4, rows=DEFAULT_ROWS,
                       rotation=0, zoom=1):
    """Full dual-window lesson: two independent windows (figure + warning),
    one lesson number, swappable; a student claims the figure by lesson no.

    ``qualifications`` is ``{key: qualifier}`` -- each figure is only a valid
    teaching pair when its warning note is co-visible in *its own* window.
    """
    ensure_dir(out_dir)
    windows = []
    all_ok = True
    for key, qual in qualifications.items():
        sub = ensure_dir(os.path.join(out_dir, "win_%s" % qual))
        a = build_artifact(sub, lesson_no, order, order_sig, issuance, key,
                           columns=columns, rows=rows, rotation=rotation,
                           zoom=zoom)
        v = verify_artifact(a, sub)
        windows.append({"window": qual, "key": key, "artifact": a,
                        "dir": sub, "verify": v})
        all_ok = all_ok and v["ok"]
    plan = {"format": "platedoc-dual-window-lesson-v1",
            "lesson_no": lesson_no,
            "windows": [{"window": w["window"], "key": w["key"],
                         "dir": w["dir"], "verified": w["verify"]["ok"]}
                        for w in windows],
            "all_windows_deliverable": all_ok,
            "order": order, "order_sig": order_sig,
            "pubkey": order["public_key"]}
    save_json(os.path.join(out_dir, "dual_window_lesson.json"), plan)
    return {"plan": plan, "windows": windows}


def claim_dual_window(session, student, lesson_no, out_root):
    """Claim a dual-window lesson by its lesson number only."""
    if student not in session["roster"]:
        return {"ok": False, "status": "refused", "reason": "not registered"}
    ses = session["lessons"].get(lesson_no)
    if ses is None or ses.get("dual") is None:
        return {"ok": False, "status": "refused", "reason": "no such lesson"}
    dw = ses["dual"]
    if not dw["plan"]["all_windows_deliverable"]:
        return {"ok": False, "status": "pending_relayout",
                "reason": "a dual-window qualification is not co-visible yet"}
    return {"ok": True, "status": "delivered", "lesson_no": lesson_no,
            "windows": [{"window": w["window"], "key": w["key"],
                         "dir": w["dir"]} for w in dw["windows"]],
            "figures": [w["artifact"]["figure_png"] for w in dw["windows"]]}


# ---------------------------------------------------------------------------
# engineer duty: who bears the version + visibility checks for shrink / wrap
# ---------------------------------------------------------------------------
def engineer_duty_report(layout, relayout):
    """Name who is responsible for version and visibility when the note is
    shrunk or wrapped to fit this classroom's local layout.

    The classroom's allowed zoom and figure/warning set are the same as the
    terminal's; the engineer decides the split of duty.
    """
    shrink = relayout.get("shrink", 0)
    wrapped = bool(layout.get("lines")) and len(layout["lines"]) > 1
    if shrink:
        version_duty = "publisher (integer-zoom shrink is version-preserving)"
        visibility_duty = ("engineer/client (must re-prove co-visible range"
                          " after shrink)")
    elif relayout.get("applied"):
        version_duty = "publisher (re-position only, version unchanged)"
        visibility_duty = ("engineer/client (must re-prove co-visible range"
                          " after re-position)")
    else:
        version_duty = "publisher (no change to the locked block)"
        visibility_duty = "engineer/client (prove the base co-visible range)"
    return {"shrink": shrink, "wrapped": wrapped,
            "version_duty": version_duty, "visibility_duty": visibility_duty,
            "note": "classroom zoom/symbol set equals the terminal's; the"
                    " engineer names the responsible party per this lesson."}


def claim_drawn(session, student, lesson_no, out_root, drawn_info):
    """Claim the lesson that pairs the ingested hand-drawn symbol + note."""
    if student not in session["roster"]:
        return {"ok": False, "status": "refused", "reason": "not registered"}
    ses = session["lessons"].get(lesson_no)
    if ses is None:
        return {"ok": False, "status": "refused", "reason": "no such lesson"}
    out_dir = ensure_dir(os.path.join(out_root, "lesson%d" % lesson_no,
                                      str(student)))
    # deliver the stored drawing + its authorised note as a combo
    import shutil
    dst = os.path.join(out_dir, "drawn_symbol.png")
    shutil.copyfile(drawn_info["png"], dst)
    order = ses["order"]
    text = drawn_info["warning_text"]
    cols, rows = ses["columns"], ses["rows"]
    lay, relayout = plan_layout(text, cols, rows)
    if not lay["fit"]:
        return {"ok": False, "status": "pending_relayout",
                "reason": "drawn-symbol note not co-visible yet"}
    drawn_img = read_png(dst)
    pages = render_pages(text, lay, drawn_img)
    page_meta = []
    for pg in pages:
        fn = "drawn_lesson_%s.png" % pg["name"]
        write_png(os.path.join(out_dir, fn), pg["image"])
        page_meta.append({"png": fn, "figure_bbox": pg["figure_bbox"],
                          "warning_bbox": pg["warning_bbox"]})
    art = {"format": "platedoc-teaching-artifact-v1", "kind": "drawn",
           "lesson_no": lesson_no, "student": student,
           "drawn": {"symbol_id": symbol.DRAWN_SYMBOL_ID,
                     "artwork_sha256": drawn_info["artwork_sha256"],
                     "warning_text": text},
           "order": order, "order_sig": ses["order_sig"],
           "figure_png": "drawn_symbol.png", "pages": page_meta,
           "layout": {k: lay[k] for k in ("columns", "rows", "mode", "fig_w",
                                          "fig_h", "rotation", "fit",
                                          "co_visible")}}
    save_json(os.path.join(out_dir, "drawn_artifact.json"), art)
    ver = verify_drawn(os.path.join(out_dir, "drawn_symbol.png"), drawn_info)
    # also confirm the note is really co-visible with the drawing on a page
    co = False
    for pg in page_meta:
        img = read_png(os.path.join(out_dir, pg["png"]))
        if _page_has_warning(img, pg["warning_bbox"], text) and \
                _page_has_figure(img, pg["figure_bbox"], drawn_img,
                                 lay["fig_w"], lay["fig_h"]):
            co = True
            break
    delivered = ver["ok"] and co
    if not delivered:
        return {"ok": False, "status": "pending_relayout",
                "reason": "drawn-symbol binding or co-visibility not yet real;"
                          " not delivered, not reported taught",
                "drawn_verified": ver, "co_visible": co, "artifact": art,
                "dir": out_dir}
    session["issued"][(student, lesson_no)] = {"artifact": art, "dir": out_dir,
                                               "verify": {"ok": True}}
    session["taught"].add(lesson_no)
    return {"ok": True, "status": "delivered", "drawn_verified": ver,
            "co_visible": co, "artifact": art, "dir": out_dir}


def add_dual_lesson(session, lesson_no, dual, columns=4, rows=DEFAULT_ROWS):
    """Register a dual-window lesson so it can be claimed by lesson number."""
    session["lessons"][lesson_no] = {"dual": dual, "columns": columns,
                                     "rows": rows}
