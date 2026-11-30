"""Card issuance, scanning and same-sheet pairing (教学卡发行 / 扫描 / 同纸配对).

The original toolkit could localise two individually-legal cut pieces but could
not say whether two photographs were the two faces of ONE physical sheet.  This
module adds that missing capability:

  * `build_issuance`  -- publish a SIGNED card-design manifest (已签图版) plus
    the design plates the binder cuts from, and the per-face plate hashes.
  * `make_scan`       -- simulate a photograph of one card face (rotation,
    nearest-neighbour zoom, low-bit colour merge, stripped to bare pixels).
  * `pair_and_verify` -- decide whether a set of scans is the two faces of one
    physical sheet, using the per-sheet credential (or a witness clip) plus
    the signed design plates.  It NEVER invents a pairing: same-edition faces
    from *different* sheets, duplicate sides, or unrelated photos are reported
    as `unpaired_evidence` / `ambiguous`, not silently joined.
  * `verify_ticket`   -- a per-card ticket is bound to a design revision; after a
    reissue that redirects the back to another question type an OLD ticket no
    longer verifies.
"""
import os
import json

from . import cardface, detect, ed25519
from .pngcodec import write_png
from .transforms import rotate_k, scale_nn, quantize
from .common import BLOCK, canonical_bytes, sha256_hex
from .iohelp import save_json, ensure_dir

# --- design issuance --------------------------------------------------------
def _design_id(comp, edition, qtype):
    return "c%d_e%d_q%d" % (comp, edition, qtype)


def build_issuance(entries, key_seed, out_dir=None, issued="2026-11-30",
                   protected_rects=None, protected_colours=None,
                   seed=20260101):
    """Build a signed card-design issuance.

    ``entries``: [{'comp':c,'edition':e,'qtype':q}, ...].  When ``out_dir`` is
    given the design plates and manifest are written there.

    Returns a dict with manifest / signature / pubkey / plates (in-memory Images
    when out_dir is None, else their paths) / design_id index.
    """
    rects = (cardface.DEFAULT_PROTECTED_RECTS if protected_rects is None
             else protected_rects)
    colours = (cardface.DEFAULT_PROTECTED_COLOURS if protected_colours is None
               else protected_colours)
    seed_bytes, pub = ed25519.keygen(key_seed)
    designs = {}
    plates = {}
    plate_dir = None
    if out_dir:
        plate_dir = ensure_dir(os.path.join(out_dir, "plates"))

    for e in entries:
        comp, edition, qtype = e["comp"], e["edition"], e["qtype"]
        did = _design_id(comp, edition, qtype)
        fimg, fmeta = cardface.render_design_face(
            comp, edition, cardface.SIDE_FRONT, qtype, rects, colours, seed)
        bimg, bmeta = cardface.render_design_face(
            comp, edition, cardface.SIDE_BACK, qtype, rects, colours, seed)
        fpath = "front_%s.png" % did
        bpath = "back_%s.png" % did
        if plate_dir:
            write_png(os.path.join(plate_dir, fpath), fimg)
            write_png(os.path.join(plate_dir, bpath), bimg)
            fhash = _file_sha256(os.path.join(plate_dir, fpath))
            bhash = _file_sha256(os.path.join(plate_dir, bpath))
        else:
            fhash = _png_sha256(fimg)
            bhash = _png_sha256(bimg)
        designs[did] = {
            "design_id": did, "comp": comp, "edition": edition,
            "qtype": qtype,
            "front_plate": fpath, "back_plate": bpath,
            "front_plate_sha256": fhash, "back_plate_sha256": bhash,
            "front_rect": list(cardface.MASTER_RECT),
            "back_rect": list(cardface.BACK_MASTER_RECT),
            "paper_relation": cardface.PAPER_RELATION,
            "cred_block_front": list(cardface.CRED_BLOCK_FRONT),
            "cred_block_back": list(cardface.CRED_BLOCK_BACK),
            "cred_comp": cardface.SERIAL_COMP,
        }
        plates[(comp, edition, cardface.SIDE_FRONT, qtype)] = fimg
        plates[(comp, edition, cardface.SIDE_BACK, qtype)] = bimg

    manifest = {
        "format": "platedoc-card-manifest-v1",
        "issued": issued,
        "publisher": "教学纹样发行社 (fictional)",
        "public_key": pub.hex(),
        "card_spec": cardface.spec_block(rects, colours),
        "designs": designs,
    }
    body = canonical_bytes(manifest)
    sig = ed25519.sign(seed_bytes, pub, body)
    result = {"manifest": manifest, "body": body,
              "signature_hex": sig.hex(), "public_key_hex": pub.hex(),
              "plates": plates, "designs": designs}
    if out_dir:
        save_json(os.path.join(out_dir, "card_manifest.json"), manifest)
        with open(os.path.join(out_dir, "card_manifest.sig"), "w") as f:
            f.write(sig.hex() + "\n")
        with open(os.path.join(out_dir, "publisher_pubkey.hex"), "w") as f:
            f.write(pub.hex() + "\n")
        result["out_dir"] = out_dir
    return result


def verify_manifest(manifest, signature_hex):
    pub = bytes.fromhex(manifest["public_key"])
    body = canonical_bytes(manifest)
    try:
        return ed25519.verify(pub, body, bytes.fromhex(signature_hex))
    except Exception:
        return False


def load_issuance(path):
    manifest = json.load(open(os.path.join(path, "card_manifest.json"),
                              encoding="utf-8"))
    sig = open(os.path.join(path, "card_manifest.sig")).read().strip()
    return manifest, sig, verify_manifest(manifest, sig)


def design_plate_path(issuance_dir, design, side):
    name = design["front_plate"] if side == cardface.SIDE_FRONT \
        else design["back_plate"]
    return os.path.join(issuance_dir, "plates", name)


def design_for(manifest, comp, edition, qtype):
    return manifest["designs"].get(_design_id(comp, edition, qtype))


def designs_for_edition(manifest, comp, edition):
    return [d for d in manifest["designs"].values()
            if d["comp"] == comp and d["edition"] == edition]


# --- scanning ---------------------------------------------------------------
def make_scan(face_img, rotation=0, factor=1, quant_bits=8, out_path=None):
    """Simulate a photograph of one face; returns a bare-pixel Image."""
    img = rotate_k(face_img, rotation)
    img = scale_nn(img, factor)
    if quant_bits < 8:
        img = quantize(img, quant_bits)
    if out_path:
        write_png(out_path, img)
    return img


# --- per-face analysis ------------------------------------------------------
def analyse_face(img, manifest, spec=None):
    """Decode a single face photograph.

    Returns edition attribution, source localisation, credential, side and the
    recovered credential platen block (the paper-relation anchor).  Bare pixels
    only.
    """
    findings = detect.detect_marks(img)
    valid = [f for f in findings if f["crc_ok"] and f["corner_ok"]]
    cred = cardface.decode_credential(findings)
    real = [f for f in valid if f["comp"] != cardface.SERIAL_COMP]

    pairs = {}
    for f in real:
        pairs.setdefault((f["comp"], f["edition"]), []).append(f)

    rects = spec_rects(manifest)
    attribution = None
    affine = None
    for (comp, edition), fs in pairs.items():
        if not designs_for_edition(manifest, comp, edition):
            continue
        blocks_list = cardface.card_mark_blocks(comp, edition, rects)
        blocks = {i: b for i, b in enumerate(blocks_list)}
        lay = {"cell": BLOCK,
               "marks": [{"tile": t, "block": b} for t, b in blocks.items()]}
        fs_ok = [f for f in fs if f["tile"] in blocks]
        A, b, info = detect.solve_piece_to_original(fs_ok, lay)
        loc = None
        if A is not None:
            bbox = detect.piece_bbox_in_original(A, b, img.width, img.height)
            loc = {"bbox_original": bbox, "affine": info}
            affine = (A, b)
        attribution = {"comp": comp, "edition": edition,
                       "n_marks": len(fs_ok), "localisation": loc}
        break

    out = {
        "size": [img.width, img.height],
        "marks_detected": len(findings),
        "marks_valid": len(valid),
        "credential": cred,
        "attribution": attribution,
        "affine": affine,
        "recovered_cred_block": None,
    }
    if cred is not None:
        out["serial"] = cred["serial"]
        out["side"] = cred["side"]
        out["qtype"] = cred["qtype"]
        if affine is not None:
            out["recovered_cred_block"] = _recover_cred_block(cred, affine)
    return out


def _recover_cred_block(cred, affine):
    """Map the credential's red centroid (piece px) back to a design-plate
    block via the face affine.

    The credential red anchor centroid sits at the centre of cell (0,0), i.e.
    ``(block*BLOCK + MARK_CELL/2, block*BLOCK + MARK_CELL/2)`` in original
    coordinates; rounding to the nearest block keeps a sub-pixel residual from
    straddling a block boundary under zoom / colour merge.
    """
    from .common import MARK_CELL
    A, b = affine
    px, py = cred["piece_red"]
    ox = A[0][0] * px + A[0][1] * py + b[0]
    oy = A[1][0] * px + A[1][1] * py + b[1]
    half = MARK_CELL / 2.0
    return (int(round((ox - half) / BLOCK)), int(round((oy - half) / BLOCK)))


def spec_rects(manifest):
    return [tuple(r) for r in manifest["card_spec"]["protected_rects"]]


# --- pairing ----------------------------------------------------------------
def _scan_facts(scan, manifest):
    """Analyse one scan record (dict with 'img' or 'png')."""
    img = scan.get("img")
    if img is None:
        from .pngcodec import read_png
        img = read_png(scan["png"])
    facts = analyse_face(img, manifest)
    facts["scan_id"] = scan.get("scan_id")
    facts["img"] = img
    return facts


def pair_and_verify(scans, manifest, bag_order=None, witness=None,
                    tol_pos=2):
    """Decide whether ``scans`` are the two faces of ONE physical sheet.

    ``scans``     : list of {'scan_id', 'img'|'png'}
    ``manifest``  : signed card-design manifest (must already be verified)
    ``bag_order`` : optional {'comp','edition','qtype'} the bag expects
    ``witness``   : optional witness certificate (serial-less clip mode)

    Returns a result dict with a single `status` and detailed reasons.  It never
    fabricates a pairing.
    """
    facts = [_scan_facts(s, manifest) for s in scans]
    result = {
        "n_scans": len(facts),
        "faces": [],
        "paired": False,
        "same_sheet": False,
        "same_edition": False,
        "status": "unpaired_evidence",
        "reasons": [],
        "design_id": None,
    }
    for f in facts:
        result["faces"].append({
            "scan_id": f["scan_id"],
            "side": f.get("side"),
            "serial": f.get("serial"),
            "qtype": f.get("qtype"),
            "edition": (f["attribution"] or {}).get("edition"),
            "comp": (f["attribution"] or {}).get("comp"),
            "credential": f["credential"] is not None,
            "attributed": f["attribution"] is not None,
        })

    # split by decoded side
    fronts = [f for f in facts if f.get("side") == cardface.SIDE_FRONT
              and f.get("credential")]
    backs = [f for f in facts if f.get("side") == cardface.SIDE_BACK
             and f.get("credential")]

    if len(facts) != 2:
        result["status"] = "ambiguous"
        result["reasons"].append("expected exactly two face scans, got %d"
                                 % len(facts))
        return result
    if len(fronts) != 1 or len(backs) != 1:
        if len(fronts) == 2 or len(backs) == 2:
            result["status"] = "unpaired_evidence"
            result["reasons"].append(
                "duplicate side scanned (front=%d, back=%d); one physical"
                " sheet has one front and one back" % (len(fronts), len(backs)))
        else:
            result["status"] = "unpaired_evidence"
            result["reasons"].append(
                "no readable per-face credential to fix front/back")
        return result

    fr, bk = fronts[0], backs[0]

    # both faces must be attributable to a signed edition
    if fr["attribution"] is None or bk["attribution"] is None:
        result["status"] = "unpaired_evidence"
        result["reasons"].append("a face is not attributable to any signed"
                                 " design (cut/rescan needed)")
        return result

    same_edition = (fr["attribution"]["comp"] == bk["attribution"]["comp"]
                    and fr["attribution"]["edition"]
                    == bk["attribution"]["edition"])
    result["same_edition"] = same_edition
    if not same_edition:
        result["status"] = "unpaired_evidence"
        result["reasons"].append("the two faces are from different editions")
        # side/edition details already recorded
        result["front"] = _face_brief(fr)
        result["back"] = _face_brief(bk)
        return result

    comp = fr["attribution"]["comp"]
    edition = fr["attribution"]["edition"]

    # qtype must agree between the two faces
    if fr["qtype"] != bk["qtype"]:
        result["status"] = "unpaired_evidence"
        result["reasons"].append("front/back disagree on question type")
        result["front"] = _face_brief(fr)
        result["back"] = _face_brief(bk)
        return result

    qtype = fr["qtype"]
    design = design_for(manifest, comp, edition, qtype)
    if design is None:
        result["status"] = "design_mismatch"
        result["reasons"].append(
            "edition c%d-e%d / qtype %d is not in the current signed issuance"
            % (comp, edition, qtype))
        result["front"] = _face_brief(fr)
        result["back"] = _face_brief(bk)
        return result
    result["design_id"] = design["design_id"]

    # --- same-sheet proof (physical sheet identity) ------------------------
    if fr["serial"] != 0 or bk["serial"] != 0:
        # printed mutual-recognition credential mode
        if fr["serial"] != bk["serial"]:
            result["status"] = "unpaired_evidence"
            result["reasons"].append(
                "different printed serials (%d vs %d): same edition, but a"
                " different physical sheet" % (fr["serial"], bk["serial"]))
            result["front"] = _face_brief(fr)
            result["back"] = _face_brief(bk)
            return result
        result["credential_match"] = True
        result["mode"] = "credential"
        result["serial"] = fr["serial"]
    else:
        # serial-less: require a valid witness clip certificate
        from . import witness as witness_mod
        ok, wreason = witness_mod.validate(
            witness, bag_order=bag_order, design_id=design["design_id"])
        if not ok:
            result["status"] = "unpaired_evidence"
            result["reasons"].append("no printed serial and witness clip"
                                     " invalid: " + wreason)
            result["front"] = _face_brief(fr)
            result["back"] = _face_brief(bk)
            return result
        result["credential_match"] = True
        result["mode"] = "witness"
        result["serial"] = 0
        result["witness"] = witness.get("clip_id")

    # --- paper relation + master source position ---------------------------
    rel_ok, rel_reasons = check_paper_relation(fr, bk, design, manifest,
                                               tol_pos=tol_pos)
    result["paper_relation"] = rel_ok
    result["reasons"].extend(rel_reasons)
    if not rel_ok:
        result["status"] = "unpaired_evidence"
        result["front"] = _face_brief(fr)
        result["back"] = _face_brief(bk)
        return result

    # --- bag order ----------------------------------------------------------
    if bag_order is not None:
        want = (bag_order["comp"], bag_order["edition"], bag_order["qtype"])
        got = (comp, edition, qtype)
        if want != got:
            result["status"] = "wrong_variant"
            result["reasons"].append(
                "bag order wants c%d-e%d-q%d but card is c%d-e%d-q%d"
                % (want + got))
            result["front"] = _face_brief(fr)
            result["back"] = _face_brief(bk)
            return result

    result["paired"] = True
    result["same_sheet"] = True
    result["status"] = "paired"
    result["comp"] = comp
    result["edition"] = edition
    result["qtype"] = qtype
    result["front"] = _face_brief(fr)
    result["back"] = _face_brief(bk)
    return result


def _face_brief(f):
    return {
        "scan_id": f["scan_id"],
        "side": f.get("side"),
        "serial": f.get("serial"),
        "qtype": f.get("qtype"),
        "comp": (f["attribution"] or {}).get("comp"),
        "edition": (f["attribution"] or {}).get("edition"),
        "localisation": (f["attribution"] or {}).get("localisation"),
    }


def check_paper_relation(fr, bk, design, manifest, tol_pos=2):
    """Verify (a) each face sits at its approved master source position and
    (b) the two faces share the agreed press-time paper relation.

    The agreement is a genuine *mirror duplex* ("mirror_x"): the credential is
    printed on the approved edge of each face, and the BACK credential block is
    the horizontal mirror of the FRONT one on the platen.  After localising each
    face back to its own design plate, the recovered credential platen block
    must equal the published block for THAT side, the two blocks must be each
    other's mirror, and each located master region must equal the published
    master rect.  A re-crop, a skipped face, or a piece cut from the wrong
    region fails this even if its marks still decode.
    """
    reasons = []
    front_block = tuple(design["cred_block_front"])
    back_block = tuple(design["cred_block_back"])
    ok = True
    # the published paper relation must itself be a horizontal mirror
    if back_block != (cardface.GRID_COLS - 1 - front_block[0], front_block[1]):
        ok = False
        reasons.append("published credential blocks are not a mirror pair:"
                       " %s vs %s" % (list(front_block), list(back_block)))
    for tag, f, rect, want in (("front", fr, design["front_rect"], front_block),
                               ("back", bk, design["back_rect"], back_block)):
        loc = (f["attribution"] or {}).get("localisation")
        if not loc:
            ok = False
            reasons.append("%s face could not be localised to its design plate"
                           % tag)
            continue
        bbox = loc["bbox_original"]
        err = max(abs(bbox[0] - rect[0]), abs(bbox[1] - rect[1]),
                  abs(bbox[2] - rect[2]), abs(bbox[3] - rect[3]))
        if err > tol_pos:
            ok = False
            reasons.append("%s face source region %s is not the approved"
                           " master rect %s" % (tag, bbox, rect))
        rec = f.get("recovered_cred_block")
        if rec is None or tuple(rec) != want:
            ok = False
            reasons.append("%s credential platen block %s != agreed %s"
                           % (tag, rec, list(want)))
    return ok, reasons


# --- ticket verification ----------------------------------------------------
def issue_ticket(binding, manifest):
    """Build a per-card ticket from a verified binding record.

    ``binding`` = {'bag_id','design_id','serial','mode','session_id', ...}.
    The ticket is bound to the design's *current* plate hashes (design revision).
    """
    design = manifest["designs"].get(binding["design_id"])
    if design is None:
        raise ValueError("unknown design on current issuance: %s"
                         % binding["design_id"])
    return {
        "format": "platedoc-card-ticket-v1",
        "ticket_id": binding.get("ticket_id") or
                     "tkt_%s_%s" % (binding["bag_id"], binding["design_id"]),
        "bag_id": binding["bag_id"],
        "design_id": binding["design_id"],
        "comp": design["comp"], "edition": design["edition"],
        "qtype": design["qtype"],
        "serial": binding.get("serial", 0),
        "mode": binding.get("mode", "credential"),
        "front_plate_sha256": design["front_plate_sha256"],
        "back_plate_sha256": design["back_plate_sha256"],
        "session_id": binding.get("session_id"),
    }


def verify_ticket(ticket, manifest):
    """A ticket verifies only against the design revision it was issued for.

    After a reissue redirects an edition's back to another question type, the
    old ticket's design_id / back-plate hash no longer matches -> rejected.
    """
    if not ticket or ticket.get("format") != "platedoc-card-ticket-v1":
        return False, "not a card ticket"
    design = manifest["designs"].get(ticket["design_id"])
    if design is None:
        return False, ("design %s is no longer in the current signed issuance"
                       % ticket["design_id"])
    if design["qtype"] != ticket["qtype"]:
        return False, ("ticket qtype %d != current design qtype %d"
                       % (ticket["qtype"], design["qtype"]))
    if design["back_plate_sha256"] != ticket["back_plate_sha256"]:
        return False, ("back-plate hash changed: ticket is stale (reissue"
                       " redirected the back)")
    if design["front_plate_sha256"] != ticket["front_plate_sha256"]:
        return False, "front-plate hash changed: ticket is stale"
    return True, "ok"


# --- small helpers ----------------------------------------------------------
def _file_sha256(path):
    return sha256_hex(open(path, "rb").read())


def _png_bytes(img):
    import tempfile
    fd, p = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        write_png(p, img)
        return open(p, "rb").read()
    finally:
        os.unlink(p)


def _png_sha256(img):
    return sha256_hex(_png_bytes(img))
