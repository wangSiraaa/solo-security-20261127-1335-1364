"""Cumulative illumination ledger for proof prints (试印本光照承诺).

A *physical object* (物件) is one tangible proof print cut from an approved
edition plate.  The studio registers it with:

  * an independent piece number (件号),
  * its original-plate mapping (原版映射: comp/edition + the range it was cut
    from), and
  * a per-piece verification grid (随件的检定网格) whose cells carry the
    custodian's illumination *limits* (准额/上限).

Several physical objects may be printed from the same plate (same edition),
yet each owns a **separate** ledger: consumption follows the object, never the
plate.

Receipts of sessions that actually lit cells are recorded in **original-grid
cell coordinates**, so re-bagging, re-framing or moving to another hall always
re-credits the old consumption ("认回旧耗").  The illuminator gives masks in
the *current framed orthogonal orientation*; each lit framed cell is mapped
back to an original cell through the framing rotation (recovered from the
pixel-verified affine) before quota is charged.

Two independent quota views are kept:

  * ``build_ledger``  the auditable per-cell statement handed to the curator:
    limit / settled consumption / remaining.  It deliberately does **not**
    set aside quota for sessions that are scheduled but not yet lit
    ("底单不替当前尚未开灯的排场占额").
  * scheduling uses ``available = limit - settled - reserved`` so that two
    halls borrowing the same object at once can never double-book the last
    remainder of a cell.

Everything is pure standard-library Python and stores plain JSON.
"""
import json
import math
import os

from . import detect, layout, verifylib
from .common import BLOCK
from .pngcodec import read_png
from .iohelp import load_json, save_json

REGISTRY_FORMAT = "platedoc-light-registry-v1"
TOL_ORIG_PX = 4          # tolerance for matching a located range to the registry


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _ck(ci, cj):
    return "%d,%d" % (ci, cj)


def _parse_ck(key):
    a, b = key.split(",")
    return int(a), int(b)


def new_registry(issuance=None):
    reg = {"format": REGISTRY_FORMAT, "objects": {}}
    if issuance is not None:
        reg["issuance"] = issuance
    return reg


def load_registry(path):
    reg = load_json(path)
    if reg.get("format") != REGISTRY_FORMAT:
        raise ValueError("not a lighting registry: %s" % path)
    return reg


def save_registry(path, reg):
    save_json(path, reg)


def get_object(reg, piece_no):
    obj = reg["objects"].get(piece_no)
    if obj is None:
        raise KeyError("unknown piece number: %s" % piece_no)
    return obj


# ---------------------------------------------------------------------------
# orientation: framed cell -> original cell
# ---------------------------------------------------------------------------
def orientation_from_affine(A):
    """Recover k in {0,1,2,3} (clockwise quarter turns of the framed piece)
    from the piece->original affine ``A``.

    For a piece that is the original rotated clockwise k times and scaled by
    ``s``, ``A = s * R(-k*90)``.  The angle of A's first column is therefore
    ``-k*90``.
    """
    if A is None:
        return None
    ang = math.degrees(math.atan2(A[1][0], A[0][0]))
    k = int(round(-ang / 90.0)) % 4
    # residual: how close A is to a pure rotation+uniform scale
    s = math.hypot(A[0][0], A[1][0])
    if s < 1e-6:
        return None
    cand = [[math.cos(math.radians(-k * 90)), -math.sin(math.radians(-k * 90))],
            [math.sin(math.radians(-k * 90)), math.cos(math.radians(-k * 90))]]
    err = max(abs(A[i][j] / s - cand[i][j]) for i in range(2) for j in range(2))
    if err > 0.12:            # not an orthogonal (rotated) framing
        return None
    return k


def frame_dims(k, cols, rows):
    """Framed grid dimensions for orientation k of a (cols x rows) original."""
    return (rows, cols) if (k % 2) else (cols, rows)


def frame_cell_to_original(fi, fj, k, cols, rows):
    """Map a framed-grid cell to the original-grid cell it physically covers.

    Derived from clockwise rotate90 (piece pixels (x,y) -> (h-1-y, x)); this is
    exactly the permutation the pixel-derived affine reproduces.
    """
    k %= 4
    if k == 0:
        ci, cj = fi, fj
    elif k == 1:
        ci, cj = fj, rows - 1 - fi
    elif k == 2:
        ci, cj = cols - 1 - fi, rows - 1 - fj
    else:
        ci, cj = cols - 1 - fj, fi
    return ci, cj


def original_cell_to_frame(ci, cj, k, cols, rows):
    """Inverse of :func:`frame_cell_to_original` (for building demo masks)."""
    k %= 4
    if k == 0:
        return ci, cj
    if k == 1:
        return rows - 1 - cj, ci
    if k == 2:
        return cols - 1 - ci, rows - 1 - cj
    return cj, cols - 1 - ci


# ---------------------------------------------------------------------------
# registration
# ---------------------------------------------------------------------------
def register_object(reg, piece_no, comp, edition, original_range,
                    cols, rows, cell_px, limits, note=""):
    """Register one physical object with its plate mapping and verification
    grid.

    limits maps (ci, cj) -> integer illumination limit.  ``cell_px`` is
    (cw, ch) in original-plate pixels; it lets the framed-cell mapping be
    cross-checked against the pixel affine.
    """
    if piece_no in reg["objects"]:
        raise ValueError("piece number already registered: %s" % piece_no)
    if cols < 1 or rows < 1:
        raise ValueError("grid must be at least 1x1")
    cw, ch = cell_px
    if isinstance(limits, dict):
        lim = {_ck(ci, cj): int(v) for (ci, cj), v in limits.items()}
    else:                                   # list of (ci,cj,limit)
        lim = {_ck(ci, cj): int(v) for (ci, cj, v) in limits}
    for key in lim:
        ci, cj = _parse_ck(key)
        if not (0 <= ci < cols and 0 <= cj < rows):
            raise ValueError("limit cell %s outside %dx%d grid"
                             % (key, cols, rows))
    obj = {
        "piece_no": piece_no,
        "plate": {"comp": comp, "edition": edition},
        "original_range": [int(v) for v in original_range],
        "grid": {"cols": cols, "rows": rows, "cell_px": [cw, ch]},
        "limits": lim,
        "receipts": [],              # settled, ORIGINAL-cell coords
        "reservations": {},          # active freezes (quota set aside)
        "framings": [],              # received framed views
        "session_log": [],
        "note": note,
    }
    reg["objects"][piece_no] = obj
    return obj


def post_receipt(reg, piece_no, session_id, cell, amount, hall="(imported)",
                 ts=None, kind="settled"):
    """Post one already-lit receipt onto the object's original grid.

    Used when re-receiving an object: past, confirmed-lit sessions are written
    back as settled consumption in original-cell coordinates, so any framing
    still recognises them.
    """
    obj = get_object(reg, piece_no)
    ci, cj = cell
    if not _cell_ok(obj, ci, cj):
        raise ValueError("receipt cell %s outside grid" % ((ci, cj),))
    obj["receipts"].append({
        "session_id": session_id, "cell": [ci, cj], "amount": int(amount),
        "hall": hall, "ts": ts, "kind": kind,
    })
    return obj["receipts"][-1]


def repost_framed_receipts(reg, piece_no, framed_receipts, k_prev, hall,
                           ts=None):
    """Re-post receipts that were recorded under a *previous* framing.

    ``framed_receipts`` is a list of ``{"session_id", "frame": (fi, fj),
    "amount"}`` captured while the object hung in orientation ``k_prev``.
    Each is mapped through that framing back onto the object's original grid,
    so a re-bag / re-frame / hall move still recognises the old consumption.
    Returns the list of posted original-grid receipts.
    """
    obj = get_object(reg, piece_no)
    cols, rows = obj["grid"]["cols"], obj["grid"]["rows"]
    posted = []
    for r in framed_receipts:
        fi, fj = r["frame"]
        ci, cj = frame_cell_to_original(fi, fj, k_prev, cols, rows)
        posted.append(post_receipt(reg, piece_no, r["session_id"], (ci, cj),
                                   r["amount"], hall=hall, ts=ts))
    return posted


# ---------------------------------------------------------------------------
# quota accounting
# ---------------------------------------------------------------------------
def _cell_ok(obj, ci, cj):
    g = obj["grid"]
    return 0 <= ci < g["cols"] and 0 <= cj < g["rows"]


def cell_limit(obj, cell):
    return int(obj["limits"].get(_ck(*cell), 0))


def cell_settled(obj, cell):
    k = _ck(*cell)
    return sum(r["amount"] for r in obj["receipts"] if _ck(*r["cell"]) == k)


def cell_reserved(obj, cell, exclude_rid=None):
    k = _ck(*cell)
    total = 0
    for rid, r in obj["reservations"].items():
        if rid == exclude_rid:
            continue
        total += r["cells"].get(k, 0)
    return total


def cell_available(obj, cell, exclude_rid=None):
    """Quota a *new* session may still claim on this cell."""
    return (cell_limit(obj, cell) - cell_settled(obj, cell)
            - cell_reserved(obj, cell, exclude_rid=exclude_rid))


def build_ledger(reg, piece_no):
    """The auditable per-cell statement (底单).

    Reports limit / settled consumption / remaining per original cell.
    Remaining is ``limit - settled`` and deliberately ignores active
    reservations: the statement does not set aside quota for sessions that have
    not actually been lit.
    """
    obj = get_object(reg, piece_no)
    g = obj["grid"]
    keyed_receipts = {}
    for r in obj["receipts"]:
        keyed_receipts.setdefault(_ck(*r["cell"]), []).append(
            {"session_id": r["session_id"], "amount": r["amount"],
             "hall": r.get("hall"), "ts": r.get("ts")})
    cells = []
    for cj in range(g["rows"]):
        for ci in range(g["cols"]):
            limit = cell_limit(obj, (ci, cj))
            used = cell_settled(obj, (ci, cj))
            reserved = cell_reserved(obj, (ci, cj))
            cells.append({
                "cell": [ci, cj],
                "limit": limit,
                "settled": used,
                "remaining": limit - used,
                "receipts": keyed_receipts.get(_ck(ci, cj), []),
                "reserved_not_charged": reserved,
                "available_to_schedule": limit - used - reserved,
            })
    return {
        "piece_no": piece_no,
        "plate": dict(obj["plate"]),
        "original_range": list(obj["original_range"]),
        "grid": dict(g),
        "cells": cells,
        "note": "remaining = limit - settled; scheduled-but-unlit quota is "
                "listed separately and is not charged on this statement",
    }


# ---------------------------------------------------------------------------
# scheduling / settling / withdrawal
# ---------------------------------------------------------------------------
def schedule_session(reg, piece_no, session_id, mask_cells, k,
                     dose_per_beat, beats, hall, framing_id=None,
                     commit=True):
    """Try to schedule one illumination session.

    ``mask_cells`` are LIT cells in the *current framed orientation*; each is
    mapped to its original cell via ``k``.  Each lit original cell is charged
    ``dose_per_beat * beats`` (whole beats only).  The whole session is
    approved only if every lit original cell's resulting cumulative amount
    stays within its registered limit.

    With ``commit`` the approval atomically freezes the quota (a reservation);
    with ``commit=False`` it is only a dry evaluation (used for rehearsals and
    rejection demos).
    """
    obj = get_object(reg, piece_no)
    g = obj["grid"]
    cols, rows = g["cols"], g["rows"]
    if not isinstance(beats, int) or beats < 1:
        return _reject(session_id, "beats must be a positive integer (whole "
                        "beats only)")
    if not isinstance(dose_per_beat, int) or dose_per_beat < 1:
        return _reject(session_id, "dose must be a positive integer")
    if k is None or k not in (0, 1, 2, 3):
        return _reject(session_id, "framing orientation could not be "
                        "determined (原位不确定)")
    amount = dose_per_beat * beats

    fcols, frows = frame_dims(k, cols, rows)
    # accumulate amount per original cell (a session may light several cells)
    charge = {}
    lit_map = []
    for cell in mask_cells:
        fi, fj = cell
        if not (0 <= fi < fcols and 0 <= fj < frows):
            return _reject(session_id, "mask cell %s outside framed %dx%d grid"
                           % ((fi, fj), fcols, frows))
        ci, cj = frame_cell_to_original(fi, fj, k, cols, rows)
        if not _cell_ok(obj, ci, cj):
            return _reject(session_id, "lit frame cell %s has no determinate "
                           "original position" % ((fi, fj),))
        charge[_ck(ci, cj)] = charge.get(_ck(ci, cj), 0) + amount
        lit_map.append({"frame": [fi, fj], "original": [ci, cj],
                        "amount": amount})
    if not charge:
        return _reject(session_id, "empty mask (nothing lit)")

    # quota gate: every lit original cell must stay within its limit
    violations = []
    for key, amt in sorted(charge.items()):
        ci, cj = _parse_ck(key)
        avail = cell_available(obj, (ci, cj))
        lim = cell_limit(obj, (ci, cj))
        used = cell_settled(obj, (ci, cj))
        if amt > avail:
            violations.append({
                "cell": [ci, cj], "limit": lim, "settled": used,
                "reserved": cell_reserved(obj, (ci, cj)),
                "this_session": amt, "available": avail,
                "over_by": amt - avail,
            })
    if violations:
        return _reject(session_id, "cumulative illumination would exceed the "
                        "registered limit on %d cell(s)" % len(violations),
                        violations=violations, charge=charge, lit_map=lit_map,
                        k=k)

    decision = {
        "ok": True, "session_id": session_id, "piece_no": piece_no,
        "hall": hall, "orientation_k": k,
        "orientation_deg": k * 90,
        "dose_per_beat": dose_per_beat, "beats": beats,
        "amount_per_cell": amount, "committed": bool(commit),
        "lit": lit_map, "charge": charge, "framing_id": framing_id,
    }
    if commit:
        rid = session_id
        obj["reservations"][rid] = {
            "session_id": session_id, "hall": hall, "cells": dict(charge),
            "dose_per_beat": dose_per_beat, "beats": beats, "k": k,
            "mask_cells": [list(c) for c in mask_cells],
            "framing_id": framing_id,
        }
        obj["session_log"].append({"event": "reserve", "session_id": session_id,
                                   "hall": hall, "cells": dict(charge),
                                   "k": k})
        decision["reservation_id"] = rid
        decision["ledger_after"] = build_ledger(reg, piece_no)
    return decision


def _reject(session_id, reason, violations=None, charge=None, lit_map=None,
            k=None):
    return {"ok": False, "session_id": session_id, "reason": reason,
            "violations": violations or [], "charge": charge or {},
            "lit": lit_map or [], "committed": False,
            "orientation_k": k,
            "orientation_deg": (k * 90) if k is not None else None}


def settle_session(reg, piece_no, reservation_id, actual_cells=None,
                   ts=None, receipt_sink=None):
    """Settle an actual-lighting receipt for a reservation.

    ``actual_cells`` maps "ci,cj" (or (ci,cj) tuples) -> actually-lit amount.
    Unused frozen quota is returned (撤场退余量).  The settled amounts become
    true per-cell dose receipts on the object's original grid.
    """
    obj = get_object(reg, piece_no)
    res = obj["reservations"].get(reservation_id)
    if res is None:
        raise KeyError("no active reservation %s on %s"
                       % (reservation_id, piece_no))
    reserved = dict(res["cells"])
    if actual_cells is None:
        actual = dict(reserved)
    else:
        actual = {}
        for cell, amt in actual_cells.items():
            key = cell if isinstance(cell, str) else _ck(*cell)
            if int(amt) > reserved.get(key, 0):
                raise ValueError("actual %d on %s exceeds reserved %d"
                                 % (int(amt), key, reserved.get(key, 0)))
            if int(amt) > 0:
                actual[key] = int(amt)
    returned = {}
    receipts = []
    for key, amt in actual.items():
        ci, cj = _parse_ck(key)
        if amt > cell_available(obj, (ci, cj), exclude_rid=reservation_id):
            raise ValueError("settling %d on %s would exceed limit" % (amt, key))
        post_receipt(reg, piece_no, reservation_id, (ci, cj), amt,
                     hall=res["hall"], ts=ts, kind="settled")
        receipts.append({"cell": [ci, cj], "amount": amt})
    for key, amt in reserved.items():
        returned[key] = amt - actual.get(key, 0)
    del obj["reservations"][reservation_id]
    obj["session_log"].append({"event": "settle", "session_id": reservation_id,
                               "hall": res["hall"], "actual": actual,
                               "returned": returned})
    receipt = {
        "session_id": reservation_id, "piece_no": piece_no, "hall": res["hall"],
        "orientation_k": res["k"], "dose_per_beat": res["dose_per_beat"],
        "beats": res["beats"], "receipts": receipts, "returned": returned,
        "ts": ts,
    }
    if receipt_sink is not None:
        receipt_sink.append(receipt)
    return {"ok": True, "receipt": receipt,
            "ledger_after": build_ledger(reg, piece_no)}


def withdraw_session(reg, piece_no, reservation_id):
    """Withdraw a scheduled session; all frozen quota is returned."""
    obj = get_object(reg, piece_no)
    res = obj["reservations"].pop(reservation_id, None)
    if res is None:
        raise KeyError("no active reservation %s on %s"
                       % (reservation_id, piece_no))
    obj["session_log"].append({"event": "withdraw",
                               "session_id": reservation_id,
                               "hall": res["hall"],
                               "returned": dict(res["cells"])})
    return {"ok": True, "returned": dict(res["cells"]),
            "ledger_after": build_ledger(reg, piece_no)}


# ---------------------------------------------------------------------------
# receiving an object: label evidence + pixel evidence
# ---------------------------------------------------------------------------
def _solve_framing(img, manifest, comp, edition):
    findings = detect.detect_marks(img)
    valid = [f for f in findings if f["crc_ok"] and f["corner_ok"]
             and f["comp"] == comp and f["edition"] == edition]
    tiles = layout.manifest_tiles(manifest, comp, edition)
    lay = {"cell": BLOCK,
           "marks": [{"tile": t, "block": b} for t, b in tiles.items()]}
    return detect.solve_piece_to_original(valid, lay), len(valid)


def _range_matches(a, b, tol=TOL_ORIG_PX):
    return all(abs(int(a[i]) - int(b[i])) <= tol for i in range(4))


def receive(reg, piece_no, piece_path, label, manifest, spec, ts=None,
            framing_id=None, prior_framed_receipts=None):
    """Receive (收件) a framed object and reconcile label vs pixel evidence.

    ``label`` is the trustworthy reader's offline record, e.g.
    ``{"piece_no": "OBJ-1", "comp": 0, "edition": 1, "reader": "HEAD-01"}``.

    ``prior_framed_receipts`` optionally carries sessions recorded under an
    earlier framing (``{"session_id", "frame": (fi,fj), "amount", "k"}``);
    when the object is accepted and the recorded framing matches the verified
    orientation, those receipts are re-posted onto the original grid.

    Returns a report with ``status`` in {"received", "withheld"} plus the
    per-cell ledger.  Receiving is withheld ("扣件补核") when any evidence is
    missing, the label conflicts with the pixel evidence, or the cell's
    original position cannot be determined.
    """
    obj = get_object(reg, piece_no)
    reasons = []
    report = {
        "piece_no": piece_no, "status": None, "reasons": reasons,
        "label": label, "pixel": None, "framing_id": framing_id,
    }

    if isinstance(piece_path, str):
        with open(piece_path, "rb") as fh:
            piece_bytes = fh.read()
        img = read_png(piece_path)
    else:
        img = piece_path
        piece_bytes = None
    analysis = verifylib.analyse_piece(img, manifest, spec, piece_id=piece_no)
    report["pixel"] = {
        "verdict": analysis["verdict"],
        "marks_valid": analysis["marks_valid"],
        "attribution": analysis["attribution"],
        "original_range": analysis.get("original_range"),
    }

    # (1) both evidences must be present
    if not label:
        reasons.append("missing physical-label evidence (读头无记录)")
    if analysis["verdict"] != "attributed" or not analysis.get("original_range"):
        reasons.append("pixel evidence insufficient to fix edition and range "
                       "(%s)" % analysis["verdict"])
    if reasons:
        report["status"] = "withheld"
        report["ledger"] = build_ledger(reg, piece_no)
        return report

    conf = analysis["attribution"][0]
    pix_comp, pix_edition = conf["comp"], conf["edition"]
    pix_range = analysis["original_range"]

    # (2) label vs pixel must agree (piece_no / comp / edition)
    if str(label.get("piece_no")) != str(piece_no):
        reasons.append("label piece_no %r != filed piece_no %r"
                       % (label.get("piece_no"), piece_no))
    if label.get("comp") is not None and int(label["comp"]) != pix_comp:
        reasons.append("label comp %s conflicts with pixels %d"
                       % (label["comp"], pix_comp))
    if label.get("edition") is not None and int(label["edition"]) != pix_edition:
        reasons.append("label edition %s conflicts with pixels %d"
                       % (label["edition"], pix_edition))

    # (3) the pixels must be this registered object's plate + original range
    if (pix_comp, pix_edition) != (obj["plate"]["comp"], obj["plate"]["edition"]):
        reasons.append("pixels say c%d-e%d but object is registered as c%d-e%d"
                       % (pix_comp, pix_edition,
                          obj["plate"]["comp"], obj["plate"]["edition"]))
    if not _range_matches(pix_range, obj["original_range"]):
        reasons.append("located range %s does not match registered range %s"
                       % (pix_range, obj["original_range"]))

    # (4) orientation / original-cell position must be determinate
    (A, b, info), n_used = _solve_framing(img, manifest, pix_comp, pix_edition)
    k = orientation_from_affine(A)
    report["pixel"]["orientation_k"] = k
    report["pixel"]["affine"] = info
    if k is None:
        reasons.append("framing orientation not determinable from pixels, so "
                       "the original position of each cell is unknown "
                       "(原位不确定)")

    if reasons:
        report["status"] = "withheld"
        report["ledger"] = build_ledger(reg, piece_no)
        return report

    # ---- accepted: record the framing, re-post settled receipts, ledger ----
    from .common import sha256_hex
    digest = sha256_hex(piece_bytes) if piece_bytes is not None else None
    fid = framing_id or ("F%d" % (len(obj["framings"]) + 1))
    obj["framings"].append({
        "framing_id": fid, "k": k, "orientation_deg": k * 90,
        "A": info.get("A"), "n_marks_used": n_used,
        "piece_sha256": digest, "ts": ts, "piece_size": [img.width, img.height],
    })
    posted = []
    if prior_framed_receipts:
        for r in prior_framed_receipts:
            k_prev = r.get("k", k)
            posted.extend(repost_framed_receipts(
                reg, piece_no, [r], k_prev, hall=r.get("hall", "(re-posted)"),
                ts=ts))
    report["status"] = "received"
    report["framing_id"] = fid
    report["orientation_k"] = k
    report["reposted_receipts"] = [
        {"session_id": p["session_id"], "cell": p["cell"],
         "amount": p["amount"]} for p in posted]
    report["ledger"] = build_ledger(reg, piece_no)
    report["note"] = ("past lit receipts re-posted onto the original grid; "
                      "framing changes do not move consumption")
    return report


# ---------------------------------------------------------------------------
# curator-facing exports
# ---------------------------------------------------------------------------
def session_sheet(reg, sessions):
    """Externally-retrievable session sheet (场次单) for the curator."""
    from .common import sha256_hex
    rows = []
    for s in sessions:
        rows.append({
            "session_id": s["session_id"],
            "piece_no": s.get("piece_no"),
            "hall": s.get("hall"),
            "orientation_k": s.get("orientation_k"),
            "orientation_deg": (s.get("orientation_k") * 90
                                if s.get("orientation_k") is not None else None),
            "dose_per_beat": s.get("dose_per_beat"),
            "beats": s.get("beats"),
            "amount_per_cell": s.get("amount_per_cell"),
            "decision": "approved" if s.get("ok") else "rejected",
            "reason": s.get("reason"),
            "charge": s.get("charge"),
            "lit": s.get("lit"),
        })
    body = {"format": "platedoc-session-sheet-v1", "sessions": rows}
    body["digest"] = sha256_hex(json.dumps(rows, sort_keys=True,
                                           separators=(",", ":")).encode())
    return body


def dose_receipts(receipts):
    """True per-cell dose receipts (逐格剂量回执), retrievable by session id."""
    from .common import sha256_hex
    out = {"format": "platedoc-dose-receipts-v1", "receipts": []}
    for r in receipts:
        entry = dict(r)
        entry["digest"] = sha256_hex(json.dumps(
            {k: v for k, v in r.items()}, sort_keys=True,
            separators=(",", ":")).encode())
        out["receipts"].append(entry)
    return out
