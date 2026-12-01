"""Canonical claim regions + rotation/scale-invariant region identification.

The pre-class claim system lets one *anonymous* visitor pass claim fixed pieces
(练习图块) of the approved plates.  Two restricted pieces A and B form a pair
that is only revealed together at the actual class; a neutral piece C is always
claimable.  Whatever machine a piece is viewed on, however the page is
reloaded, or however the piece is turned by a right angle, the claim must be
accounted against the SAME canonical original region -- never against a file,
a session, or an orientation.

This module turns a received piece (bare pixels) into that canonical region
identity using only the public layout spec + the publisher-signed manifest (for
the marked restricted pieces) and the public protected geometry (for the
neutral piece).  It reuses the existing verifier engine (:mod:`verifylib`), so
the identification inherits its rotation / integer-zoom invariance.
"""
from . import verifylib

# Canonical claim regions, in ORIGINAL-plate pixel coordinates.
#   A, B  -> mark-rich permitted areas (the restricted pair).
#   C     -> the first protected colour patch (the neutral piece).
# These are disjoint from one another.  C deliberately coincides with protected
# rect 0 so that a C crop carries the fixed colour patch and no edition mark.
CLAIM_REGION_RECTS = {
    "A": (384, 64, 672, 320),
    "B": (704, 64, 992, 320),
    "C": (96, 96, 320, 256),
}


def _area(r):
    return max(0, r[2] - r[0]) * max(0, r[3] - r[1])


def _overlap(r1, r2):
    iw = max(0, min(r1[2], r2[2]) - max(r1[0], r2[0]))
    ih = max(0, min(r1[3], r2[3]) - max(r1[1], r2[1]))
    return iw * ih


def _rotation_from_affine(aff):
    import math
    A = aff["A"]
    deg = math.degrees(math.atan2(A[1][0], A[0][0]))
    return int(round(deg)) % 360


def _rotation_from_protected(loc):
    return int(loc.get("rotation_deg", 0)) % 360


def classify_piece(img, manifest, spec, region_rects=None, min_member=0.5):
    """Return the canonical claim-region identity of a received piece.

    The piece is identified by the *canonical original range* the verifier
    locates (rotation/zoom invariant).  For every claim region we compute

      * ``region_coverage`` -- fraction of the region the piece reveals, and
      * ``piece_membership`` -- fraction of the piece that lies inside it,

    and call the piece a *member* of a region when at least half of the piece
    lies inside it.  A small partial crop of A is therefore still identified as
    A, exactly as a full A crop is -- the claim unit is the canonical region,
    not the bytes on screen.

    Returns a dict (see ``_empty``) with ``member_regions`` sorted, plus the
    edition proof (when marked) and the measured rotation/scale for the
    out-of-band view-region material.
    """
    region_rects = region_rects or CLAIM_REGION_RECTS
    res = verifylib.analyse_piece(img, manifest, spec)

    range_ = res.get("original_range")
    rotation = None
    scale = None
    edition = None
    protected = bool(res.get("protected_overlap"))

    if res.get("attribution"):
        conf = res["attribution"][0]
        edition = (conf["comp"], conf["edition"])
        loc = conf.get("localisation") or {}
        aff = loc.get("affine")
        if aff:
            rotation = _rotation_from_affine(aff)
            scale = loc.get("scale_piece_to_orig")
        if range_ is None and loc.get("bbox_original"):
            range_ = loc["bbox_original"]
    if range_ is None and protected:
        # neutral piece: the protected colour patch is public geometry, so it
        # can still be located (rotation invariant) even without any mark.
        loc = verifylib.localise_protected(img, spec)
        if loc:
            range_ = loc["original_range"]
            rotation = _rotation_from_protected(loc)

    out = {
        "identifiable": range_ is not None,
        "canonical_range": list(range_) if range_ else None,
        "edition": {"comp": edition[0], "edition": edition[1]}
        if edition else None,
        "rotation_deg": rotation,
        "scale": scale,
        "protected": protected,
        "member_regions": [],
        "region_coverage": {},
        "piece_membership": {},
        "marks_valid": res.get("marks_valid", 0),
        "verdict": res.get("verdict"),
    }
    if range_ is None:
        return out

    pa = _area(range_)
    for rid, rect in region_rects.items():
        ra = _area(rect)
        ov = _overlap(range_, rect)
        out["region_coverage"][rid] = round(ov / ra, 4) if ra else 0.0
        out["piece_membership"][rid] = round(ov / pa, 4) if pa else 0.0
    out["member_regions"] = sorted(
        rid for rid, f in out["piece_membership"].items() if f >= min_member)
    return out
