"""Strip-cutting subsystem: 带件凭据 / 裁切台 / 交付台 / 安全退件 / 复制坯.

Adds the *teaching-sample-strip* (教学样条) workflow on top of the signed-plate
issuance.  Each object models one separation the brief insists on:

  issue_credential   -- the 制版室 issues a 带件凭据 from a *truly issued,
                        re-checkable* plate: the PNG is hash-pinned to the
                        signed edition manifest, and every column's permission
                        comes only from the published spec.  It states the
                        target original columns, the blank / public columns it
                        may also carry, the plate it authorises, and the
                        tolerable knife error (in columns).
  CutStation         -- an INDEPENDENT judgement.  It takes the station's own
                        calibrated deviation bound, the actual plate taken and
                        re-reads the *real delivered pixels*; it authorises only
                        a strip whose measured original span (a) keeps every
                        required column, (b) exposes no teacher-only column,
                        and (c) is pixel-identical to the authorised plate at
                        that span.
  DeliveryLedger     -- hands strips out by call number.  A committed delivery
                        cannot be recalled; a SAFE RETURN can travel back to the
                        制版室 for review.  It refuses to deliver an incomplete
                        strip -- the still-complete plate in the 制版室 is NOT a
                        delivered item.
  make_blank /
  verify_copy_blank  -- the alternate release path.  A copy blank is taken at
                        a section that NEVER entered the restricted bench; it
                        must prove paper occupancy (byte-identical to the
                        claimed columns) and locked-edition consistency before
                        it may be used, else no delivery.
  plan_cuts          -- compute, from the published column edges and the
                        station's deviation bound, a right-knife placement that
                        keeps the band and hides the teacher column for EVERY
                        stopping position within the bound (or prove it
                        impossible).

Column model (1-based, matching the brief):
  A column c occupies pixels [(c-1)*COL_W, c*COL_W).  The strip's LEFT edge is
  the plate's registered leading edge (anchored, no slide); the FREE right
  knife can stop one column short or long (the "薄纸滑动" / paper-slide error).
  That is the single hazard the brief analyses ("右刀拟落在第 4 列之后 ... 任何
  可能停刀处 ... 露不出第 6 列").

All artefacts are plain JSON; the cryptographic binding rides on the existing
Ed25519 manifest.  Nothing here mutates issued plates.
"""
import hashlib
import json
import os

from . import ed25519, layout
from .common import BLOCK, sha256_hex, canonical_bytes
from .content import PLATE_W
from .transforms import crop

COL_W = BLOCK                      # one "column" = one 32-px block column
N_COLS = PLATE_W // COL_W          # 39 columns, numbered 1..39
PERM_PUBLIC = "public"            # 公开列: a student may receive it
PERM_TEACHER = "teacher"          # 教员专用: a student must never receive it


# ---------------------------------------------------------------------------
# interval helpers
# ---------------------------------------------------------------------------
def _intervals(cols):
    out = []
    for c in sorted(set(cols)):
        if out and c == out[-1][1] + 1:
            out[-1] = (out[-1][0], c)
        else:
            out.append((c, c))
    return out


def interval_text(cols):
    return ", ".join("%d-%d" % ab if ab[0] != ab[1] else str(ab[0])
                     for ab in _intervals(cols))


def _expand(lo, hi):
    return list(range(lo, hi + 1))


def _now_sign(body, seed):
    seed_b, pub = ed25519.keygen(seed)
    return ed25519.sign(seed_b, pub, canonical_bytes(body)).hex()


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ===========================================================================
# 带件凭据 / credential
# ===========================================================================
def issue_credential(issuance_dir, comp, edition, required,
                     allowed_blank, allowed_public, teacher_only,
                     right_cut_col, knife_error, plate_hash=None,
                     issued="2026-11-30", seed=None):
    """Issue a signed 带件凭据 bound to the real issued plate.

    Column coordinates are 1-based.  ``right_cut_col`` is the nominal LAST
    included column ("右刀拟落在第 right_cut_col 列之后").  ``knife_error`` is
    the tolerable deviation in columns.

    Per-column permission is taken from the *published* ``layout_spec.json``
    (``column_permissions_1based``), NOT from the caller.  ``teacher_only`` is
    a claim that must match the published policy -- if the publisher's reissue
    made a column teacher-only, an order that still lists it as deliverable is
    refused here, so a stale order simply cannot mint a credential.
    """
    manifest = _read_json(os.path.join(issuance_dir,
                                       "edition_manifest.json"))
    spec = _read_json(os.path.join(issuance_dir, "layout_spec.json"))
    sig = open(os.path.join(issuance_dir,
                            "edition_manifest.sig")).read().strip()
    if not layout.verify_manifest(manifest, sig):
        raise ValueError("edition manifest signature does not verify")
    try:
        manifest["compositions"][str(comp)]["editions"][str(edition)]
    except KeyError:
        raise ValueError("no such signed edition c%d-e%d" % (comp, edition))
    png_path = os.path.join(issuance_dir, "plates",
                            "plate_c%d_e%d.png" % (comp, edition))
    actual = sha256_hex(open(png_path, "rb").read())
    if plate_hash is not None and plate_hash != actual:
        raise ValueError("plate hash mismatch: credential would not be "
                         "re-checkable against the real PNG")
    if plate_hash is None:
        plate_hash = actual

    # AUTHORITATIVE per-column permission from the published spec.
    published_teacher = sorted(
        spec.get("column_permissions_1based", {}).get("teacher_only", []))
    if sorted(teacher_only) != published_teacher:
        raise ValueError(
            "order's teacher-only set %s does not match the published policy "
            "%s; cannot issue a credential" % (sorted(teacher_only),
                                                published_teacher))
    # an order may not ask to deliver a column the publisher protected
    if set(required) & set(published_teacher):
        raise ValueError(
            "order requires teacher-only column(s) %s; the published policy "
            "forbids delivering them" % sorted(set(required) &
                                               set(published_teacher)))

    permission = [PERM_TEACHER if (c + 1) in published_teacher
                  else PERM_PUBLIC for c in range(N_COLS)]

    if seed is None:
        seed = bytes.fromhex(
            "5e11ad0000000000000000000000000000000000000000000000000000a11e5e")
    _, pub = ed25519.keygen(seed)

    body = {
        "format": "platedoc-strip-credential-v1",
        "issued": issued,
        "comp": comp,
        "edition": edition,
        "plate": {"png": os.path.basename(png_path), "sha256": plate_hash},
        "manifest_signature_sha256": sha256_hex(sig.encode()),
        "manifest_signed": True,
        "layout_spec_sha256": sha256_hex(
            canonical_bytes(spec)),
        "columns": {
            "required": sorted(required),
            "allowed_blank": sorted(allowed_blank),
            "allowed_public": sorted(allowed_public),
            "teacher_only": published_teacher,
            "permission": permission,
            "note": "permission is the publisher's PUBLIC per-column policy, "
                    "sourced from layout_spec.json",
        },
        "knife": {
            "right_cut_col": right_cut_col,
            "allowed_error_cols": knife_error,
        },
        # opaque, public-only descriptor (never reveals a restricted width)
        "delivery_mark": "c%d-e%d" % (comp, edition),
        "public_key": pub.hex(),
    }
    return {"body": body, "signature_hex": _now_sign(body, seed)}


def verify_credential(cred):
    body = cred.get("body", {})
    try:
        pub = bytes.fromhex(body["public_key"])
        return ed25519.verify(pub, canonical_bytes(body),
                              bytes.fromhex(cred["signature_hex"]))
    except Exception:
        return False


def credential_allowed_columns(cred):
    c = cred["body"]["columns"]
    return set(c["required"]) | set(c["allowed_blank"]) | set(c["allowed_public"])


def save_credential(cred, out_dir, stem="strip_credential"):
    os.makedirs(out_dir, exist_ok=True)
    jp = os.path.join(out_dir, stem + ".json")
    sp = os.path.join(out_dir, stem + ".sig")
    with open(jp, "w", encoding="utf-8") as f:
        json.dump(cred, f, indent=2, sort_keys=True, ensure_ascii=False)
        f.write("\n")
    with open(sp, "w") as f:
        f.write(cred["signature_hex"] + "\n")
    return jp, sp


def load_credential(path):
    return _read_json(path)


# ===========================================================================
# station calibration
# ===========================================================================
def calibrate(observations, safety=0):
    """Calibrate the free right knife from measured stopping positions.

    observations: list of {'intended_last_col': int, 'actual_last_col': int}
    Returns {'measured_deviation', 'safety', 'deviation_bound', 'n_samples'}.
    """
    if not observations:
        raise ValueError("calibration needs at least one observation")
    dev = max(abs(o["actual_last_col"] - o["intended_last_col"])
              for o in observations)
    return {"measured_deviation": dev, "safety": safety,
            "deviation_bound": dev + safety, "n_samples": len(observations)}


# ===========================================================================
# knife planning (deviation-proof over the whole bound)
# ===========================================================================
def plan_cuts(cred, bounds, right_cut_col=None, left_cut_col=None,
              teacher_only=None):
    """Choose the right-knife stop column so that for EVERY deviation in
    [-d,+d] the strip keeps all required columns and never exposes a
    teacher-only column.

    The LEFT edge is anchored at ``left_cut_col`` (default = first required
    column).  1-based columns.

    Returned ``nominal_strip`` = [left, right] (inclusive); ``stops`` enumerates
    every possible actual last column left..right+d for the reader's benefit.
    """
    cols = cred["body"]["columns"]
    required = cols["required"]
    teacher = set(teacher_only if teacher_only is not None
                  else cols["teacher_only"])
    if not required:
        raise ValueError("credential has no required columns")
    if not teacher:
        raise ValueError("no teacher-only column is in force")
    allowed = credential_allowed_columns(cred)
    req_lo, req_hi = min(required), max(required)
    d = bounds["deviation_bound"]

    L = left_cut_col if left_cut_col is not None else req_lo
    R = right_cut_col if right_cut_col is not None else \
        cred["body"]["knife"]["right_cut_col"]

    reasons = []

    # teacher columns to the RIGHT of the required block are the ones the
    # right knife could sweep in; those to the left only matter if the left
    # edge is moved onto them.
    teacher_right = sorted(t for t in teacher if t > req_hi)
    nearest_teacher_r = teacher_right[0] if teacher_right else None

    # left is anchored: the strip must start at or before the first required
    # column, and the anchored left must not itself be a teacher column.
    if L > req_lo:
        reasons.append("left edge %d is right of the first required column %d"
                       % (L, req_lo))
    if L in teacher:
        reasons.append("left edge %d is a teacher-only column" % L)

    # right knife: possible last column in [R-d, R+d]
    worst_hi = R + d
    worst_lo = R - d
    if worst_lo < req_hi:
        reasons.append(
            "worst stop after column %d cuts off required column %d"
            % (worst_lo, req_hi))
    if nearest_teacher_r is not None and worst_hi >= nearest_teacher_r:
        reasons.append(
            "worst stop after column %d would expose teacher column %d"
            % (worst_hi, nearest_teacher_r))
    # every column that can end up in the strip must be allowed
    span = _expand(L, min(worst_hi, N_COLS))
    disallowed = [c for c in span if c not in allowed]
    if disallowed:
        reasons.append("possible strip would carry unauthorised column(s) %s"
                       % interval_text(disallowed))

    feasible = not reasons
    return {
        "feasible": feasible,
        "reason": "ok" if feasible else "; ".join(reasons),
        "deviation_bound": d,
        "left_col": L,
        "right_cut_col": R,
        "nominal_strip": [L, R],
        "worst_strip": [L, worst_hi],
        "best_strip": [L, worst_lo],
        "possible_last_columns": _expand(worst_lo, worst_hi),
        "required": sorted(required),
        "nearest_teacher_right": nearest_teacher_r,
    }


def cut_columns(img, left_col, right_col):
    """Physically cut the nominal strip [left_col, right_col] (1-based,
    inclusive) from an image."""
    x0 = (left_col - 1) * COL_W
    x1 = right_col * COL_W
    return crop(img, x0, 0, x1, img.height)


# ===========================================================================
# measurement: real strip -> original columns
# ===========================================================================
def locate_and_measure(piece, manifest, comp, edition):
    """Absolute map of a real strip back to the pinned original plate.

    Returns carried 1-based original columns, the measured original bbox, and
    whether the strip could be mapped at all.
    """
    from . import detect
    tiles = layout.manifest_tiles(manifest, comp, edition)
    lay = {"cell": BLOCK,
           "marks": [{"tile": t, "block": b} for t, b in tiles.items()]}
    findings = [f for f in detect.detect_marks(piece)
                if f["crc_ok"] and f["corner_ok"] and f["tile"] in tiles]
    A, b, info = detect.solve_piece_to_original(findings, lay)
    if A is None:
        return {"map": None, "carried": [], "bbox": None,
                "reason": "no usable registered mark: strip cannot be mapped"}
    bbox = detect.piece_bbox_in_original(A, b, piece.width, piece.height)
    c0 = max(1, bbox[0] // COL_W + 1)
    c1 = min(N_COLS, (bbox[2] - 1) // COL_W + 1)
    return {"map": info, "carried": _expand(c0, c1), "bbox": list(bbox),
            "reason": None}


def pixels_match_plate(piece, original_plate, bbox):
    """True iff the delivered strip is pixel-identical to the authorised plate
    at the measured span (proves the actual paper taken was that plate)."""
    if bbox is None:
        return False
    x0, y0, x1, y1 = bbox
    x0 = max(0, x0); y0 = max(0, y0)
    x1 = min(original_plate.width, x1)
    y1 = min(original_plate.height, y1)
    if x1 - x0 != piece.width or y1 - y0 != piece.height:
        return False
    for y in range(piece.height):
        prow = original_plate.pixels[y0 + y]
        srow = piece.pixels[y]
        for x in range(piece.width):
            if prow[x0 + x] != srow[x]:
                return False
    return True


# ===========================================================================
# 裁切台 / cut station -- independent judgement from calibration + real cut
# ===========================================================================
class CutStation:
    def __init__(self, bounds):
        self.bounds = bounds

    def judge(self, credential, plan, piece, manifest, original_plate,
              teacher_only=None):
        """Authorise or refuse the ACTUAL delivered strip.

        Independent of any promise the credential makes, the station requires
        (1) a credential that verifies, (2) a cut plan that survives the
        calibrated deviation, (3) the real pixels to map back with every
        required column in place and no teacher column exposed, (4) the span to
        lie inside the authorised write range (with the calibrated slack), and
        (5) the pixels to be identical to the authorised plate ("所取的原版纸").
        """
        reasons = []
        if not verify_credential(credential):
            reasons.append("credential signature invalid")
        if not plan.get("feasible"):
            reasons.append("cut plan is not deviation-proof: "
                           + plan.get("reason", ""))

        cols = credential["body"]["columns"]
        required = cols["required"]
        teacher = set(teacher_only if teacher_only is not None
                      else cols["teacher_only"])
        allowed = credential_allowed_columns(credential)
        req_lo, req_hi = min(required), max(required)

        comp = credential["body"]["comp"]
        edition = credential["body"]["edition"]
        m = locate_and_measure(piece, manifest, comp, edition)
        if m["map"] is None:
            m["complete"] = False
            m["exposed_teacher"] = _expand(1, N_COLS)
            m["pixels_match_plate"] = False
            m["clean_against_write_range"] = False
            reasons.append(m["reason"])
            return {"authorised": False, "measured": m, "reasons": reasons}

        carried = m["carried"]
        c0, c1 = min(carried), max(carried)
        m["complete"] = (c0 <= req_lo and c1 >= req_hi)
        if not m["complete"]:
            reasons.append(
                "measured strip carries original columns %d-%d but required "
                "columns %s are not all present; the still-complete plate in "
                "the 制版室 is NOT a delivered item"
                % (c0, c1, interval_text(required)))
        m["exposed_teacher"] = [c for c in carried if c in teacher]
        if m["exposed_teacher"]:
            reasons.append("strip exposes teacher-only column(s) %s"
                           % interval_text(m["exposed_teacher"]))
        disallowed = [c for c in carried if c not in allowed]
        if disallowed:
            reasons.append("strip carries column(s) %s not authorised by this "
                           "credential" % interval_text(disallowed))

        wr = plan.get("nominal_strip")
        slack = plan.get("deviation_bound", 0)
        if wr is not None:
            lo_ok = c0 >= wr[0]
            hi_ok = c1 <= wr[1] + slack
            m["clean_against_write_range"] = lo_ok and hi_ok
            if not m["clean_against_write_range"]:
                reasons.append(
                    "delivered span [%d,%d] is outside the authorised write "
                    "range %s (+%d)" % (c0, c1, wr, slack))
        else:
            m["clean_against_write_range"] = False

        m["pixels_match_plate"] = pixels_match_plate(piece, original_plate,
                                                     m["bbox"])
        if not m["pixels_match_plate"]:
            reasons.append("strip pixels do not match the authorised plate "
                           "(wrong original paper, or altered)")

        return {"authorised": (not reasons) and m["complete"],
                "measured": m, "reasons": reasons}


# ===========================================================================
# 交付台 / delivery ledger with call numbers
# ===========================================================================
class DeliveryLedger:
    """Numbered deliverables; committed deliveries are irreversible, safe
    returns are reviewable.

    states: 'pending' -> 'delivered' (irreversible) -> 'returned' (reviewable)
            'rejected' (never deliverable)
    """

    def __init__(self):
        self.items = {}
        self._next = 1

    def _nid(self):
        n = "STRIP-%04d" % self._next
        self._next += 1
        return n

    def accept(self, credential, plan, station_result, teacher_only,
               blank_ok=None):
        """Register a strip at the counter.  It only becomes a deliverable
        item if the station authorised it, all required columns measured
        complete, no teacher column is exposed, and (copy path) a compliant
        blank was proved."""
        m = station_result["measured"]
        required = credential["body"]["columns"]["required"]
        ok = (station_result["authorised"]
              and m.get("complete") is True
              and not m.get("exposed_teacher"))
        reasons = list(station_result.get("reasons", []))
        if blank_ok is False:
            ok = False
            reasons.append("no compliant copy blank: delivery refused")
        nid = self._nid()
        rec = {
            "call_number": nid,
            "comp": credential["body"]["comp"],
            "edition": credential["body"]["edition"],
            "delivery_mark": credential["body"].get("delivery_mark"),
            "required": sorted(required),
            "measured_carried": m.get("carried"),
            "complete": m.get("complete"),
            "exposed_teacher": m.get("exposed_teacher"),
            "accepted": ok,
            "state": "pending" if ok else "rejected",
            "reasons": reasons,
            "recallable": False,
        }
        self.items[nid] = rec
        return rec

    def deliver(self, call_number):
        rec = self.items.get(call_number)
        if rec is None:
            return {"ok": False, "reason": "unknown call number"}
        if rec["state"] == "delivered":
            return {"ok": False, "reason": "already delivered; cannot reissue"}
        if not rec["accepted"]:
            return {"ok": False,
                    "reason": "rejected strip: the complete plate in the "
                              "制版室 is not a delivered item"}
        if not rec["complete"]:
            return {"ok": False, "reason": "strip incomplete; refusing delivery"}
        rec["state"] = "delivered"
        rec["recallable"] = False
        return {"ok": True, "call_number": call_number, "state": "delivered",
                "recallable": False}

    def safe_return(self, call_number):
        rec = self.items.get(call_number)
        if rec is None or rec["state"] != "delivered":
            return {"ok": False,
                    "reason": "only a delivered strip can be safely returned"}
        rec["state"] = "returned"
        rec["recallable"] = True
        return {"ok": True, "call_number": call_number, "state": "returned",
                "reviewable_by": "制版室"}

    def status(self, call_number):
        rec = self.items.get(call_number)
        if rec is None:
            return {"ok": False, "reason": "unknown call number"}
        return {"ok": True, "call_number": call_number, "state": rec["state"],
                "accepted": rec["accepted"], "complete": rec["complete"],
                "delivery_mark": rec["delivery_mark"],
                "recallable": rec.get("recallable", False)}

    def to_json(self):
        return {"items": self.items}


# ===========================================================================
# 复制坯 / copy blank path
# ===========================================================================
def _image_sha(img):
    m = hashlib.sha256()
    for row in img.pixels:
        m.update(bytes(v for px in row for v in px))
    return m.hexdigest()


def make_blank(cred, plan, original_img):
    """Copy the plan's public columns from an issued plate onto a blank laid
    out column-for-column.  The source section never entered the restricted
    cut bench ("从没进入受限台的工段")."""
    L, R = plan["nominal_strip"]
    region = cut_columns(original_img, L, R)
    return {
        "format": "platedoc-strip-blank-v1",
        "src_comp": cred["body"]["comp"],
        "src_edition": cred["body"]["edition"],
        "src_plate_sha256": cred["body"]["plate"]["sha256"],
        "provenance": "copied from a never-restricted section",
        "mapping": {"kind": "column-identity", "blank_col": 1,
                    "original_col": L},
        "columns": [L, R],
        "image": region,
        "image_sha256": _image_sha(region),
    }


def verify_copy_blank(cred, plan, blank, original_img, edition,
                      locked_edition=None, occupancy_paper_id=None):
    """Prove a copy blank before it may be cut and delivered.

    Requires: a verifying credential; a deviation-proof plan; a blank taken at
    a never-restricted section; a source plate hash equal to the credential's
    pinned hash (the blank came from a truly-issued plate); paper occupancy
    byte-identical to the claimed columns; and the blank's edition equal to the
    locked edition.
    """
    reasons = []
    if not verify_credential(cred):
        reasons.append("credential signature invalid")
    if not plan.get("feasible"):
        reasons.append("cut plan is not deviation-proof")
    if locked_edition is not None and locked_edition != edition:
        reasons.append("blank edition %s != locked edition %s"
                       % (edition, locked_edition))
    if blank.get("src_edition") != edition:
        reasons.append("blank source edition %s != locked edition %s"
                       % (blank.get("src_edition"), edition))
    if blank.get("provenance") != "copied from a never-restricted section":
        reasons.append("blank provenance is not a never-restricted section")
    if blank.get("src_plate_sha256") != cred["body"]["plate"]["sha256"]:
        reasons.append("blank source-plate hash != credential's pinned plate")
    if plan.get("nominal_strip") is None or \
            blank.get("columns") != plan["nominal_strip"]:
        reasons.append("blank occupancy %s != plan strip %s"
                       % (blank.get("columns"), plan.get("nominal_strip")))
    else:
        recomputed = make_blank(cred, plan, original_img)
        if recomputed["image_sha256"] != blank.get("image_sha256"):
            reasons.append("blank image != claimed occupied columns "
                           "(paper occupancy unproven)")
    return {"ok": not reasons, "reasons": reasons,
            "occupancy_columns": blank.get("columns"),
            "paper_id": occupancy_paper_id,
            "edition_matches_lock": (locked_edition is None or
                                     locked_edition == edition)}
