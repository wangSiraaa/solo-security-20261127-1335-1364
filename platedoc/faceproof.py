"""Front/back (正反面) determination from live pixel evidence.

Neither the left/right notes in the publication nor a label attached to the
photo may testify on their own (版面公布的左右关系或照片自身的标识不能独自作证).
Face is decided only by evidence read from the received pixels, cross-checked
against the signed usage registration:

  * edition-mark geometry -- the marks are deliberately dihedral-invariant:
    a photo of the BACK, even turned a right angle, still reads the edition
    (背面照片再转个直角仍可能读出版次).  But the recovered piece->original
    affine is orientation-reversing exactly when the sheet is back-up, so
    sign(det A) names the face -- reading the edition right does NOT mean
    the head is connected right (版次认对却不等于测量头接对);
  * orientation witnesses (定向见证) -- the registered edge triangles'
    handedness;
  * protected-patch chirality -- the cyclic order of the four fixed teaching
    colours (read-only use of the 辨色块; they are never modified);
  * the binding clip (装订夹) reading recorded at load time (scheme B).

All sources must agree; a conflict refuses the order.
"""
from . import detect, layout
from .common import BLOCK
from .verifylib import localise_protected
from .content import DEFAULT_PROTECTED_COLOURS, DEFAULT_PROTECTED_RECTS


# ---------------------------------------------------------------------------
# edition attribution that keeps the full affine (A, b)
# ---------------------------------------------------------------------------
def attribute_with_map(img, manifests):
    """Decode marks and verify them against signed manifests.

    `manifests`: list of (run_id, manifest).  Returns a list of hits
    [{run, comp, edition, A, b, n_marks, residual}] -- one per run whose
    signed registry confirms the decoded tiles.  Returns the string
    "ambiguous" if marks of more than one edition are present, None if no
    mark verifies.
    """
    findings = detect.detect_marks(img)
    valid = [f for f in findings if f["crc_ok"] and f["corner_ok"]]
    pairs = {}
    for f in valid:
        pairs.setdefault((f["comp"], f["edition"]), []).append(f)
    if len(pairs) > 1:
        return "ambiguous"
    hits = []
    for (comp, edition), fs in pairs.items():
        for run_id, man in manifests:
            try:
                tiles = layout.manifest_tiles(man, comp, edition)
            except KeyError:
                continue
            verified = [f for f in fs if f["tile"] in tiles]
            if not verified:
                continue
            lay = {"cell": BLOCK,
                   "marks": [{"tile": t, "block": b}
                             for t, b in tiles.items()]}
            A, b, info = detect.solve_piece_to_original(verified, lay)
            if A is None:
                continue
            hits.append({"run": run_id, "comp": comp, "edition": edition,
                         "A": A, "b": list(b), "n_marks": len(verified),
                         "residual": info["max_residual_px"]})
    return hits or None


def affine_face(A):
    """Face named by the recovered piece->original affine's handedness."""
    det = A[0][0] * A[1][1] - A[0][1] * A[1][0]
    if det > 0:
        return "front"
    if det < 0:
        return "back"
    return None


def analyse_field(img, manifests):
    """Attribute the sheet and name the face from the affine handedness.

    Returns {"face":..., "hits":[...]} or None / "ambiguous".
    """
    hits = attribute_with_map(img, manifests)
    if hits == "ambiguous" or hits is None:
        return hits
    face = affine_face(hits[0]["A"])
    if face is None:
        return None
    return {"face": face, "hits": hits}


# ---------------------------------------------------------------------------
# protected-patch chirality (read-only use of the fixed teaching colours)
# ---------------------------------------------------------------------------
def _quadrant_colours(img, bbox):
    x0, y0, x1, y1 = bbox
    mx, my = (x0 + x1) // 2, (y0 + y1) // 2
    pts = [((x0 + mx) // 2, (y0 + my) // 2), ((mx + x1) // 2, (y0 + my) // 2),
           ((x0 + mx) // 2, (my + y1) // 2), ((mx + x1) // 2, (my + y1) // 2)]
    return [img.pixels[cy][cx] for (cx, cy) in pts]


def _nearest_quadrant(px, cols, tol=10):
    best, bd = None, tol + 1
    for i, c in enumerate(cols):
        d = max(abs(px[0] - c[0]), abs(px[1] - c[1]), abs(px[2] - c[2]))
        if d < bd:
            best, bd = i, d
    return best


def _rot_quadrants(q, k):
    tl, tr, bl, br = q
    for _ in range(k % 4):
        tl, tr, bl, br = bl, tl, br, tr
    return (tl, tr, bl, br)


def protected_chirality(img, spec):
    """Face from the cyclic order of the four fixed protected colours.

    Rotations cycle the quadrant order; a mirror reverses it.  Returns
    {"face": ..., "rotation_deg": ...} or None when no protected patch is
    visible.
    """
    cols = [tuple(c) for c in (spec.get("protected_colours")
                               or DEFAULT_PROTECTED_COLOURS)]
    loc = localise_protected(img, spec)
    if not loc:
        return None
    quad = _quadrant_colours(img, loc["detected_patch_px"])
    idx = tuple(_nearest_quadrant(px, cols) for px in quad)
    if any(i is None for i in idx):
        return None
    base = (0, 1, 2, 3)             # TL,TR,BL,BR as painted (front view)
    mirrored = (1, 0, 3, 2)         # left-right mirror of the patch
    for k in range(4):
        if idx == _rot_quadrants(base, k):
            return {"face": "front", "rotation_deg": k * 90}
    for k in range(4):
        if idx == _rot_quadrants(mirrored, k):
            return {"face": "back", "rotation_deg": k * 90}
    return None


# ---------------------------------------------------------------------------
# binding clip (scheme B): the load-time reading interpreted via registration
# ---------------------------------------------------------------------------
def clip_vote(load_event, clip_descriptor):
    """Face named by the clip reading, or None if the reading is unknown."""
    if not load_event or not clip_descriptor:
        return None
    reading = load_event.get("clip_reading")
    if reading == clip_descriptor.get("front_reading"):
        return "front"
    if reading == clip_descriptor.get("back_reading"):
        return "back"
    return None


def fuse_votes(votes):
    """votes: list of (source, 'front'|'back').  All must agree.

    Returns (face, detail) where face is 'front' | 'back' | None | 'conflict'.
    """
    faces = {f for (_, f) in votes if f}
    if not votes or not faces:
        return None, votes
    if len(faces) > 1:
        return "conflict", votes
    return faces.pop(), votes
