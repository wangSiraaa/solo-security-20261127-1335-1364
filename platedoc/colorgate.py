"""Colour-discrimination (辨色) gate.

The edition marks answer *which edition a piece came from*.  This module answers
a different, independent question that a classroom asks:

    "On a plain projector, can the student still separate the two grey cells of
     this teaching pair -- and may we therefore issue the colour-discrimination
     exercise (or must we block it and hand the teacher remediation)?"

Two facts are deliberately kept apart (the brief is explicit about this):

  * **contour / outline** ("轮廓"): the shape of a colour-teaching patch.  The
    same outline recurs in adjacent class prints, but *the same outline does NOT
    imply the same sample colour* -- so a pair is identified by its colour /
    grey-level relation, never by its outline alone.
  * **sample colour relation** ("样色", the grey levels of the two cells): this
    is the content that has to survive projection.

Pipeline
--------
  derive_pairs(spec, cut_ledger)        -- publisher side: from the SIGNED
      original plate geometry + the existing cut pieces' ORIGINAL coordinates,
      enumerate every *true* pair, its two true cells, the legal sampling rects,
      its canonical grey levels, the required order, the minimum displayed gap,
      and the adjacent candidate windows that share the outline but not the
      colour.
  build_certificate(...)                -- per approved viewing config, declare
      order-preservation + difference bounds (保序 / 差值界限).
  evaluate_method1(...)                 -- issuance-time bounds, usable only if
      an on-site survey proves the calibration configuration truly covers the
      test region AND the current session state.
  evaluate_method2(...)                 -- publisher ships the precise approved
      reference + criterion; the classroom checks the mathematical relation
      with ONE valid actual read record, binding it to this device/session.
  Both paths return a ticket: a qualified positive task ("issued") OR a
  teacher-checkable remediation status.  Both BLOCK a pair squeezed to the same
  grey.  A wrong sample window can never be substituted for the true one, and
  an existing positive ticket is never revoked by a bad substitute.

Pure standard library; every value written to JSON is a plain int/bool/str.
"""

from .content import DEFAULT_PROTECTED_RECTS, DEFAULT_PROTECTED_COLOURS

GRAY_W = (0.299, 0.587, 0.114)          # luminance weights (Rec. 601)
SAMPLE_INSET = 6                        # px inset from a patch border
DEFAULT_OBLIGATION_GAP = 20             # displayed gap a pair must keep
MAX_GRAY = 255


# ---------------------------------------------------------------------------
# grey levels / rectangles
# ---------------------------------------------------------------------------
def gray(rgb):
    """Canonical grey level of an RGB colour (rounded luminance)."""
    r, g, b = rgb[0], rgb[1], rgb[2]
    return int(round(GRAY_W[0] * r + GRAY_W[1] * g + GRAY_W[2] * b))


def clamp_gray(v):
    return int(max(0, min(MAX_GRAY, int(round(v)))))


def _norm(rect):
    x0, y0, x1, y1 = (int(v) for v in rect)
    return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]


def rect_area(rect):
    x0, y0, x1, y1 = rect
    return max(0, x1 - x0) * max(0, y1 - y0)


def rect_contains(outer, inner):
    ox0, oy0, ox1, oy1 = _norm(outer)
    ix0, iy0, ix1, iy1 = _norm(inner)
    return ox0 <= ix0 and oy0 <= iy0 and ix1 <= ox1 and iy1 <= oy1


def rect_overlap(a, b):
    ax0, ay0, ax1, ay1 = _norm(a)
    bx0, by0, bx1, by1 = _norm(b)
    return not (ax1 <= bx0 or bx1 <= ax0 or ay1 <= by0 or by1 <= ay0)


def rect_equal(a, b, tol=2):
    a = _norm(a)
    b = _norm(b)
    return all(abs(a[i] - b[i]) <= tol for i in range(4))


def _inset(rect, k=SAMPLE_INSET):
    x0, y0, x1, y1 = rect
    return [x0 + k, y0 + k, x1 - k, y1 - k] if (x1 - x0 > 2 * k and
                                               y1 - y0 > 2 * k) else list(rect)


# ---------------------------------------------------------------------------
# pair derivation from the signed original geometry
# ---------------------------------------------------------------------------
def _order_tag(a_gray, b_gray):
    return "a<b" if a_gray < b_gray else ("a>b" if a_gray > b_gray else "equal")


def _make_pair(pair_id, a_rect, b_rect, a_gray, b_gray, required_gap,
               candidate_windows, origin):
    full = [min(a_rect[0], b_rect[0]), min(a_rect[1], b_rect[1]),
            max(a_rect[2], b_rect[2]), max(a_rect[3], b_rect[3])]
    return {
        "pair_id": pair_id,
        "origin": origin,
        "cells": {"a": _norm(a_rect), "b": _norm(b_rect)},
        "region": _norm(full),
        "canonical": {"a_gray": int(a_gray), "b_gray": int(b_gray)},
        "order": _order_tag(a_gray, b_gray),
        "required_gap": int(required_gap),
        "legal_samples": {"a": _inset(a_rect), "b": _inset(b_rect)},
        "candidate_windows": candidate_windows,
        "authorized": {"a": True, "b": True},
        "cut_ok": None,
    }


def derive_pairs(spec, cut_ledger=None):
    """Enumerate every TRUE colour-discrimination pair.

    A protected rectangle is drawn as a 2x2 patch: the top row is one subtle
    pair (cols 0/1) and the bottom row is another (cols 2/3).  Each row is a
    true pair.  Pairs are identified by colour/grey relation, never by outline.
    The cut ledger (original coordinates of already-cut pieces) only *confirms*
    each pair's region is genuinely present in the source stock; it never
    redefines the geometry.
    """
    rects = [tuple(r) for r in (spec.get("protected_rects")
                                or DEFAULT_PROTECTED_RECTS)]
    cols = [tuple(c) for c in (spec.get("protected_colours")
                               or DEFAULT_PROTECTED_COLOURS)]
    ca, cb, cc, cd = cols[0], cols[1], cols[2], cols[3]
    overrides = spec.get("discrimination_overrides") or {}

    pairs = []
    for ri, (x0, y0, x1, y1) in enumerate(rects):
        mx, my = (x0 + x1) // 2, (y0 + y1) // 2
        # top row: warm pair; bottom row: teal pair.
        rows = [
            ("top", [x0, y0, mx, my], [mx, y0, x1, my], ca, cb,
             [x0, my, mx, y1], cc, cd),      # sibling: bottom row colours
            ("bottom", [x0, my, mx, y1], [mx, my, x1, y1], cc, cd,
             [x0, y0, mx, my], ca, cb),
        ]
        for tag, a_rect, b_rect, a_rgb, b_rgb, sib_rect, sib_a, sib_b in rows:
            pid = "pair_r%d_%s" % (ri, tag)
            ov = overrides.get(pid, {})
            a_gray = int(ov.get("a_gray", gray(a_rgb)))
            b_gray = int(ov.get("b_gray", gray(b_rgb)))
            gap = abs(a_gray - b_gray)
            req = int(ov.get("required_gap", DEFAULT_OBLIGATION_GAP))
            # adjacent candidate windows: same outline, other colours.
            cands = [{
                "label": "%s_sibling" % pid,
                "rect": _norm(sib_rect),
                "a_gray": gray(sib_a), "b_gray": gray(sib_b),
                "why": "same outline, different sample colour",
            }]
            p = _make_pair(pid, a_rect, b_rect, a_gray, b_gray, req,
                           cands, origin="protected_rect_%d" % ri)
            # publisher may withdraw a reference cell's authorisation
            if ov.get("withdraw_a"):
                p["authorized"]["a"] = False
            if ov.get("withdraw_b"):
                p["authorized"]["b"] = False
            pairs.append(p)

    # extra regions brought in through the original proofing entry
    for j, reg in enumerate(spec.get("extra_regions") or []):
        a_rect = reg["a_rect"]; b_rect = reg["b_rect"]
        a_gray = int(reg["a_gray"]); b_gray = int(reg["b_gray"])
        gap = abs(a_gray - b_gray)
        req = int(reg.get("required_gap", DEFAULT_OBLIGATION_GAP))
        cands = [{"label": c.get("label", "candidate_%d" % k),
                  "rect": _norm(c["rect"]),
                  "a_gray": int(c["a_gray"]), "b_gray": int(c["b_gray"]),
                  "why": c.get("why", "adjacent candidate window")}
                 for k, c in enumerate(reg.get("candidate_windows") or [])]
        pid = reg.get("pair_id", "extra_%d" % j)
        p = _make_pair(pid, a_rect, b_rect, a_gray, b_gray, req, cands,
                       origin="extra_region_%d" % j)
        pairs.append(p)

    _apply_cut_coverage(pairs, cut_ledger)
    return pairs


def _apply_cut_coverage(pairs, cut_ledger):
    """Mark, per pair, whether some existing cut piece's ORIGINAL rect covers
    the true region.  This is the publisher's cross-check against the actual
    stock coordinates, not a redefinition of the geometry."""
    rects = []
    if cut_ledger:
        for piece in cut_ledger.get("pieces", []):
            if piece.get("rect"):
                rects.append(_norm(piece["rect"]))
    for p in pairs:
        if not rects:
            p["cut_ok"] = None            # no ledger: not asserted
            continue
        p["cut_ok"] = any(rect_contains(r, p["region"]) for r in rects)


def find_pair(pairs, pair_id):
    for p in pairs:
        if p["pair_id"] == pair_id:
            return p
    return None


# ---------------------------------------------------------------------------
# display mapping + bound evaluation
# ---------------------------------------------------------------------------
def map_gray(g, config):
    """Map a canonical grey level through a viewing config to displayed grey.

    A config is a dict.  It may give an explicit measured ``display_map``
    (``{str(gray): displayed}``), a hard ``collapse_to`` value, or a linear
    ``gain``/``offset``.  Real projectors are non-linear, so the explicit map is
    the general form.
    """
    dm = config.get("display_map")
    if dm is not None and str(g) in {str(k) for k in dm}:
        for k, v in dm.items():
            if str(k) == str(g):
                return clamp_gray(v)
    if config.get("collapse_to") is not None:
        return clamp_gray(config["collapse_to"])
    return clamp_gray(config.get("gain", 1.0) * g + config.get("offset", 0))


def check_display(pair, da, db):
    """Apply the pair's obligation to a pair of *displayed* grey levels."""
    da, db = int(da), int(db)
    order = pair["order"]
    if da == db:
        # the two cells were squeezed to the same grey: no order to keep
        return {"ok": False, "reason_code": "same_gray",
                "reason": "both cells display as the same grey %d (squeezed "
                          "flat)" % da,
                "displayed_a": da, "displayed_b": db, "gap": 0,
                "order_ok": False}
    if order == "a<b":
        order_ok = da < db
    elif order == "a>b":
        order_ok = da > db
    else:
        order_ok = False
    gap = abs(da - db)
    if not order_ok:
        return {"ok": False, "reason_code": "order_reversed",
                "reason": "displayed order != original order (%s)" % order,
                "displayed_a": da, "displayed_b": db, "gap": gap,
                "order_ok": False}
    if gap < pair["required_gap"]:
        return {"ok": False, "reason_code": "same_gray",
                "reason": "displayed gap %d < required %d (cells squeezed)"
                          % (gap, pair["required_gap"]),
                "displayed_a": da, "displayed_b": db, "gap": gap,
                "order_ok": True}
    return {"ok": True, "reason_code": "ok", "reason": "order kept, gap ok",
            "displayed_a": da, "displayed_b": db, "gap": gap,
            "order_ok": True}


def config_bound(pair, config):
    """Issuance-time bound of a pair under one approved viewing config."""
    da = map_gray(pair["canonical"]["a_gray"], config)
    db = map_gray(pair["canonical"]["b_gray"], config)
    res = check_display(pair, da, db)
    return {
        "config_id": config["config_id"],
        "version": config.get("version", "v1"),
        "displayed_a": da, "displayed_b": db,
        "gap": res["gap"], "order_ok": res["order_ok"],
        "min_gap": pair["required_gap"],
        "approved": bool(config.get("approved", True)),
        "usable": bool(config.get("approved", True) and res["ok"]),
        "reason_code": res["reason_code"],
    }


def build_certificate(pairs, configs, meta=None):
    """Public discrimination certificate: true pairs + per-config bounds."""
    cert_pairs = []
    for p in pairs:
        cert_pairs.append({
            "pair_id": p["pair_id"],
            "origin": p["origin"],
            "region": list(p["region"]),
            "cells": {k: list(v) for k, v in p["cells"].items()},
            "legal_samples": {k: list(v)
                              for k, v in p["legal_samples"].items()},
            "canonical": dict(p["canonical"]),
            "order": p["order"],
            "required_gap": p["required_gap"],
            "candidate_windows": [dict(c) for c in p["candidate_windows"]],
            "cut_ok": p["cut_ok"],
            "authorized": dict(p["authorized"]),
            "bounds": [config_bound(p, c) for c in configs],
        })
    return {
        "format": "platedoc-discrimination-cert-v1",
        "note": "pair identity is colour/grey relation, NOT outline; same "
                "outline in adjacent prints does not imply same sample colour",
        "policy": {"order": "displayed order must match original order",
                   "gap": "displayed gap >= required_gap per pair",
                   "sample_inset_px": SAMPLE_INSET},
        "approved_configs": [
            {"config_id": c["config_id"], "version": c.get("version", "v1"),
             "approved": bool(c.get("approved", True))}
            for c in configs],
        "pairs": cert_pairs,
        "meta": meta or {},
    }


# ---------------------------------------------------------------------------
# read-record ledger: one record may not stand in for a different session
# ---------------------------------------------------------------------------
class ReadLedger:
    """Remembers which nonce was spent in which session/device.

    A single valid actual-read record may guarantee only the session it was
    taken in.  Replaying it for another session (different session_id/device)
    is refused -- "cannot use the same screenshot for a different showing".
    """

    def __init__(self, data=None):
        self.spent = dict(data or {})

    def bind(self, nonce, session_id, device_id):
        if not nonce:
            return False, "read_missing_nonce"
        prev = self.spent.get(nonce)
        if prev is not None and (prev["session_id"] != session_id or
                                 prev["device_id"] != device_id):
            return False, "read_reused_across_sessions"
        self.spent[nonce] = {"session_id": session_id, "device_id": device_id}
        return True, "ok"

    def to_dict(self):
        return dict(self.spent)


# ---------------------------------------------------------------------------
# session evaluation -> ticket
# ---------------------------------------------------------------------------
def _ticket(status, reason_code, reason, pair, student_id, method,
            check=None, courseware=None, evidence=None):
    check = check or {}
    return {
        "status": status,
        "reason_code": reason_code,
        "reason": reason,
        "pair_id": pair["pair_id"] if pair else None,
        "student_id": student_id,
        "method": method,
        "displayed": {"a": check.get("displayed_a"),
                      "b": check.get("displayed_b")},
        "gap": check.get("gap"),
        "order_ok": check.get("order_ok"),
        "required_gap": pair["required_gap"] if pair else None,
        "courseware": courseware,
        "evidence": evidence or {},
    }


def _remediation(ticket):
    """Teacher-checkable remediation status derived from a blocked ticket."""
    return {
        "needs_remedial": ticket["status"] == "blocked",
        "status": "remediation_required" if ticket["status"] == "blocked"
                  else "clear",
        "reason_code": ticket["reason_code"],
        "required_gap": ticket["required_gap"],
        "observed_gap": ticket["gap"],
        "order_ok": ticket["order_ok"],
        "pair_id": ticket["pair_id"],
        "student_id": ticket["student_id"],
        "action": {
            "order_reversed": "fix viewing-config orientation / re-calibrate",
            "same_gray": "re-calibrate or change viewing profile; do not "
                         "issue the pair on this device",
            "reference_withdrawn": "publisher withdrew an authorised cell; "
                                   "use a still-authorised pair",
            "wrong_window": "re-measure the TRUE pair window; a passing "
                            "measurement from an adjacent window cannot "
                            "substitute",
            "calibration_not_covering": "re-run joint calibration covering "
                                        "the test region this session",
            "calibration_stale": "calibration is from another session",
            "version_mismatch": "on-site version != approved config version",
            "no_read": "take one valid actual read this session",
            "read_reused_across_sessions": "take a fresh read for this "
                                           "session; do not replay",
        }.get(ticket["reason_code"], "request a new sample / re-check"),
    }


def _courseware(pair, session):
    return {
        "pair_id": pair["pair_id"],
        "region": list(pair["region"]),
        "cells": {k: list(v) for k, v in pair["cells"].items()},
        "legal_samples": {k: list(v) for k, v in pair["legal_samples"].items()},
        "canonical_order": pair["order"],
        "required_gap": pair["required_gap"],
        "authorized_for_session": session.get("session_id") if session else None,
        "note": "approved for THIS device/session only; query returns the "
                "actual approved courseware, not the issuance list",
    }


def evaluate_method1(pair, cert_bounds, config, survey, session,
                     student_id=None):
    """Issuance-time bounds.  Usable only if the on-site survey proves the
    calibration configuration covers the true region AND this session."""
    session = session or {}
    # authorisation of the reference cells
    if not (pair["authorized"]["a"] and pair["authorized"]["b"]):
        t = _ticket("blocked", "reference_withdrawn",
                    "an authorised reference cell was withdrawn by the "
                    "publisher", pair, student_id, 1)
        return _with_remediation(t)
    if not config.get("approved", True):
        return _with_remediation(_ticket(
            "blocked", "config_not_approved",
            "viewing config %s is not publisher-approved"
            % config.get("config_id"), pair, student_id, 1))
    bound = None
    for b in cert_bounds:
        if b["config_id"] == config.get("config_id"):
            bound = b
            break
    if bound is None:
        return _with_remediation(_ticket(
            "blocked", "config_not_approved",
            "no issuance-time bound for config %s" % config.get("config_id"),
            pair, student_id, 1))

    # survey must prove: actual version matches, coverage covers the region,
    # and it was taken for the SAME session (current session state).
    sv = survey or {}
    if not sv:
        return _with_remediation(_ticket(
            "blocked", "calibration_not_covering",
            "no on-site calibration survey; issuance-time bound cannot be "
            "relied on", pair, student_id, 1))
    if sv.get("config_id") != config.get("config_id") or \
            sv.get("config_version", "v1") != bound["version"]:
        return _with_remediation(_ticket(
            "blocked", "version_mismatch",
            "on-site config/version != the approved bound", pair, student_id,
            1))
    if not rect_contains(sv.get("coverage_rect", [0, 0, 0, 0]), pair["region"]):
        return _with_remediation(_ticket(
            "blocked", "calibration_not_covering",
            "calibration coverage does not include the true region",
            pair, student_id, 1))
    if sv.get("session_id") != session.get("session_id") or \
            sv.get("device_id") != session.get("device_id"):
        return _with_remediation(_ticket(
            "blocked", "calibration_stale",
            "calibration was not taken for this session/device", pair,
            student_id, 1))

    # rely on the bound (this is the "existing bound" path)
    chk = {"displayed_a": bound["displayed_a"],
           "displayed_b": bound["displayed_b"],
           "gap": bound["gap"], "order_ok": bound["order_ok"]}
    res = check_display(pair, bound["displayed_a"], bound["displayed_b"])
    if not res["ok"]:
        t = _ticket("blocked", res["reason_code"], res["reason"], pair,
                    student_id, 1, res,
                    evidence={"bound": bound, "survey": sv})
        return _with_remediation(t)
    t = _ticket("issued", "ok", "issued from approved bounds",
                pair, student_id, 1, res,
                courseware=_courseware(pair, session),
                evidence={"bound": bound, "survey": sv})
    return _with_remediation(t)


def evaluate_method2(pair, reference, read, session, ledger,
                     student_id=None):
    """Delegated precise reference + ONE valid actual read record.

    Only guarantees the actual device in *this* session; the read's nonce is
    bound to the session so it cannot be replayed elsewhere.
    """
    session = session or {}
    if not (pair["authorized"]["a"] and pair["authorized"]["b"]):
        return _with_remediation(_ticket(
            "blocked", "reference_withdrawn",
            "an authorised reference cell was withdrawn by the publisher",
            pair, student_id, 2))
    if not read:
        return _with_remediation(_ticket(
            "blocked", "no_read", "no actual read record", pair, student_id, 2))
    if not read.get("valid", False):
        return _with_remediation(_ticket(
            "blocked", "invalid_read", "read record is not marked valid",
            pair, student_id, 2))
    if read.get("pair_id") != pair["pair_id"]:
        return _with_remediation(_ticket(
            "blocked", "wrong_pair",
            "read is for a different pair", pair, student_id, 2))

    # --- wrong-window guard: the read must come from the TRUE region -------
    sample_rect = read.get("sample_rect")
    true_ok = sample_rect is not None and (
        rect_contains(pair["region"], sample_rect) or
        rect_contains(sample_rect, pair["region"]))
    if not true_ok:
        for c in pair["candidate_windows"]:
            if sample_rect is not None and rect_overlap(c["rect"], sample_rect):
                return _with_remediation(_ticket(
                    "blocked", "wrong_window",
                    "sample came from an adjacent candidate window (same "
                    "outline, different colour); a passing measurement there "
                    "cannot substitute for the true pair", pair, student_id, 2,
                    evidence={"sample_rect": sample_rect,
                              "candidate": c}))
        return _with_remediation(_ticket(
            "blocked", "wrong_window",
            "sample rect is not inside the true pair region", pair, student_id,
            2, evidence={"sample_rect": sample_rect}))

    # --- session / device binding -----------------------------------------
    if read.get("session_id") != session.get("session_id") or \
            read.get("device_id") != session.get("device_id"):
        return _with_remediation(_ticket(
            "blocked", "read_reused_across_sessions",
            "read belongs to another session/device", pair, student_id, 2))
    if read.get("config_id") != session.get("config_id"):
        return _with_remediation(_ticket(
            "blocked", "version_mismatch",
            "read config != current session config", pair, student_id, 2))
    ok, why = ledger.bind(read.get("nonce"), session.get("session_id"),
                          session.get("device_id"))
    if not ok:
        return _with_remediation(_ticket(
            "blocked", why, "read nonce cannot be reused across sessions",
            pair, student_id, 2))

    # --- mathematical relation against the approved reference -------------
    ref_a = int(reference["a_gray"])
    ref_b = int(reference["b_gray"])
    da = int(read["measured_a"]); db = int(read["measured_b"])
    res = check_display(pair, da, db)
    # relation: displayed order must equal the reference order, and the
    # displayed gap must preserve at least required_gap.
    ref_order = _order_tag(ref_a, ref_b)
    rel_ok = (pair["order"] == ref_order) and res["ok"]
    if not rel_ok:
        if not res["ok"]:
            t = _ticket("blocked", res["reason_code"], res["reason"], pair,
                        student_id, 2, res,
                        evidence={"reference": reference, "read": read})
        else:
            t = _ticket("blocked", "relation_mismatch",
                        "displayed relation inconsistent with approved "
                        "reference", pair, student_id, 2, res,
                        evidence={"reference": reference, "read": read})
        return _with_remediation(t)
    t = _ticket("issued", "ok", "issued from reference + one valid actual read",
                pair, student_id, 2, res,
                courseware=_courseware(pair, session),
                evidence={"reference": reference,
                          "read": {k: read.get(k) for k in
                                   ("session_id", "device_id", "config_id",
                                    "nonce", "measured_a", "measured_b",
                                    "sample_rect")}})
    return _with_remediation(t)


def _with_remediation(ticket):
    ticket = dict(ticket)
    ticket["remediation"] = _remediation(ticket)
    return ticket


# ---------------------------------------------------------------------------
# ticketing ledger (keeps positive tickets; tracks remediation for teacher)
# ---------------------------------------------------------------------------
class TicketLedger:
    def __init__(self, tickets=None):
        # student_id -> ticket (the authoritative current ticket)
        self.tickets = dict(tickets or {})
        self.history = []

    def record(self, ticket):
        sid = ticket.get("student_id")
        self.history.append(ticket)
        prev = self.tickets.get(sid)
        if ticket["status"] == "issued":
            # a qualified pass supersedes an earlier state
            self.tickets[sid] = ticket
        else:
            # ---- preserve a positive ticket (正单) against a bad substitute
            if prev is not None and prev.get("status") == "issued":
                # keep the issued ticket; note the refused substitution
                kept = dict(prev)
                kept["substitution_refused"] = {
                    "reason_code": ticket["reason_code"],
                    "reason": ticket["reason"],
                    "attempt_pair_id": ticket.get("pair_id"),
                }
                self.tickets[sid] = kept
            else:
                self.tickets[sid] = ticket
        return self.tickets[sid]

    def student_courseware(self, student_id):
        """Student query: the ACTUAL approved courseware for this student, or
        a teacher-checkable status -- never merely the issuance list."""
        t = self.tickets.get(student_id)
        if t is None:
            return {"student_id": student_id, "status": "no_ticket",
                    "courseware": None}
        if t.get("status") == "issued" and t.get("courseware"):
            return {"student_id": student_id, "status": "issued",
                    "courseware": t["courseware"],
                    "pair_id": t["pair_id"], "method": t.get("method"),
                    "substitution_refused": t.get("substitution_refused")}
        return {"student_id": student_id, "status": "remediation",
                "remediation": t.get("remediation"),
                "pair_id": t.get("pair_id")}

    def teacher_remediation(self):
        out = []
        for sid, t in sorted(self.tickets.items()):
            if t.get("status") == "issued":
                continue
            out.append({"student_id": sid,
                        "remediation": t.get("remediation")})
        return out

    def to_dict(self):
        return {"tickets": self.tickets}
