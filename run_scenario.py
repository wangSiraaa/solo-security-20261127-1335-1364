#!/usr/bin/env python3
"""run_scenario.py -- end-to-end demonstration of the whole publication flow.

Steps (all using the normal entry points, no special hooks):
  1. issue a normal run (signed manifest + plates)
  2. framer cuts two pieces from two DIFFERENT editions into one swap sheet
  3. verifier reviews the swap sheet (attribution / localisation / need-more)
  4. adversarial A: same piece, only the cut orientation changes -> same result
  5. adversarial B: same piece with discriminating marks progressively masked
  6. reissue: change ONLY the protected scope; new print must hold new values
  7. reissue review: old piece vs new piece conclusions are compared

Writes out/scenario_report.json and prints a human summary.
"""
import json
import os
import subprocess
import sys

from platedoc import issue, verifylib, layout, colorgate
from platedoc.pngcodec import read_png, write_png, Image
from platedoc.transforms import crop, transform_piece, rotate_k
from platedoc.common import BLOCK, sha256_hex
from platedoc.content import validate_protected_colours
from platedoc.iohelp import save_json, ensure_dir, load_json, protected_colour_guard

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "out")


def sh(cmd):
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("command failed: %s\n%s\n%s"
                           % (" ".join(cmd), r.stdout, r.stderr))
    return r.stdout


def analyse(img, man, spec):
    return verifylib.analyse_piece(img, man, spec)


def load_run(dirpath):
    man = load_json(os.path.join(dirpath, "edition_manifest.json"))
    spec = load_json(os.path.join(dirpath, "layout_spec.json"))
    sig = open(os.path.join(dirpath, "edition_manifest.sig")).read().strip()
    return man, spec, layout.verify_manifest(man, sig)


def main():
    report = {}
    os.makedirs(OUT, exist_ok=True)

    # ---- 1. issue -------------------------------------------------------
    print("[1] 发行制样 / issuing normal run")
    sh([sys.executable, "issued.py", "--out", "out/issuance",
        "--editions", "0,1,2,3,4,5"])
    man, spec, ok = load_run(os.path.join(OUT, "issuance"))
    report["issuance"] = {"signature_valid": ok,
                          "public_key": man["public_key"]}

    # ---- 2. framer ------------------------------------------------------
    print("[2] 装帧师裁两版实发 PNG / framer cuts two editions")
    sh([sys.executable, "framer.py", "--issuance", "out/issuance",
        "--out", "out/swap"])
    sheet = load_json(os.path.join(OUT, "swap", "swap_sheet.json"))
    notes = open(os.path.join(OUT, "swap", "framer_notes.txt"),
                 encoding="utf-8").read()
    report["framer"] = {"sheet": sheet, "notes": notes.splitlines()[1:]}

    # ---- 3. verifier ----------------------------------------------------
    print("[3] 复核席 / inspector reviews the swap sheet")
    sh([sys.executable, "verify.py", "--issuance", "out/issuance",
        "--sheet", "out/swap/swap_sheet.json", "--out", "out/review",
        "--reprint"])
    rev = load_json(os.path.join(OUT, "review", "review_report.json"))
    report["review"] = rev["summary"]
    report["review_pieces"] = [
        {"id": p["piece_id"], "verdict": p["verdict"],
         "edition": (p["attribution"][0]["edition"] if p["attribution"] else None),
         "comp": (p["attribution"][0]["comp"] if p["attribution"] else None),
         "original_range": p.get("original_range"),
         "needs_another_sample": p["needs_another_sample"],
         "notes": p["notes"]}
        for p in rev["pieces"]]
    report["reprint_verified"] = _check_reprint(rev, man)

    # ---- 4. adversarial A: orientation only ----------------------------
    print("[4] 对照A：仅换裁切方向 / orientation-only comparison")
    report["orientation"] = _orientation_test(man, spec)

    # ---- 5. adversarial B: mask discriminating marks --------------------
    print("[5] 对照B：遮去区分信息 / mask discriminating marks")
    report["masking"] = _masking_test(man, spec)

    # ---- 6. reissue (change only protected scope) ----------------------
    print("[6] 再版：仅改保护范围 / reissue changes only protected scope")
    sh([sys.executable, "issued.py", "--out", "out/reissue",
        "--spec", "spec_reissue.json", "--editions", "0,1,2,3,4,5"])
    rman, rspec, rok = load_run(os.path.join(OUT, "reissue"))
    report["reissue"] = _reissue_check(rspec, rok)

    # ---- 7. reissue review: new print holds new values -----------------
    print("[7] 新印样复核 / review new print holds new colour values")
    report["reissue_print"] = _reissue_print_check(rspec)

    # ---- 8. colour-discrimination gate ----------------------------------
    print("[8] 辨色课门 / colour-discrimination gate")
    report["colour_gate"] = _colour_gate_demo()

    save_json(os.path.join(OUT, "scenario_report.json"), report)
    _print_summary(report)
    return 0


def _check_reprint(rev, man):
    """Re-printed crop must match the original plate crop exactly."""
    for p in rev["pieces"]:
        if p["verdict"] != "attributed" or not p.get("reprint"):
            continue
        conf = p["attribution"][0]
        src = read_png(os.path.join(OUT, "issuance", "plates",
                                    "plate_c%d_e%d.png" % (conf["comp"],
                                                           conf["edition"])))
        rp = read_png(p["reprint"]["path"])
        x0, y0, x1, y1 = p["original_range"]
        diff = sum(1 for y in range(rp.height) for x in range(rp.width)
                   if rp.pixels[y][x] != src.pixels[y0 + y][x0 + x])
        return {"piece": p["piece_id"], "pixel_diff_vs_original": diff,
                "ok": diff == 0}
    return None


def _orientation_test(man, spec):
    img, placed, _ = issue.render_edition(0, 0)
    blocks = [tuple(m["block"]) for m in placed]
    rect = (448, 464, 736, 720)
    base = crop(img, *rect)
    out = []
    for rot in range(4):
        p = rotate_k(base, rot)
        r = analyse(p, man, spec)
        out.append({
            "rotation_deg": rot * 90,
            "verdict": r["verdict"],
            "edition": r["attribution"][0]["edition"] if r["attribution"] else None,
            "original_range": r.get("original_range"),
        })
    same = len({(o["edition"], tuple(o["original_range"] or ()))
                for o in out}) == 1
    return {"runs": out, "consistent": same}


def _masking_test(man, spec):
    img, placed, _ = issue.render_edition(0, 0)
    rect = (448, 464, 736, 720)
    base = crop(img, *rect)
    blocks = [tuple(m["block"]) for m in placed]
    covered = [(bc, br) for bc, br in blocks
               if rect[0] <= bc * BLOCK and rect[1] <= br * BLOCK
               and (bc + 1) * BLOCK <= rect[2] and (br + 1) * BLOCK <= rect[3]]
    out = []
    for n_mask in range(0, len(covered) + 1):
        m2 = [row[:] for row in base.pixels]
        for k in range(n_mask):
            bc, br = covered[k]
            mx, my = bc * BLOCK - rect[0], br * BLOCK - rect[1]
            bg = base.pixels[max(0, my - 2)][max(0, mx - 2)]
            for yy in range(my, my + BLOCK):
                for xx in range(mx, mx + BLOCK):
                    if 0 <= yy < base.height and 0 <= xx < base.width:
                        m2[yy][xx] = bg
        im = Image(base.width, base.height, m2)
        r = analyse(im, man, spec)
        out.append({
            "marks_masked": n_mask,
            "verdict": r["verdict"],
            "edition": r["attribution"][0]["edition"] if r["attribution"] else None,
            "evidence": r["distinct_content_evidence"],
            "valid_marks": r["marks_valid"],
        })
    never_guess = all(o["edition"] is not None for o in out
                      if o["valid_marks"] > 0) and \
        all(o["edition"] is None for o in out if o["valid_marks"] == 0)
    return {"runs": out, "never_guesses": never_guess}


def _reissue_check(spec, ok):
    rects = [tuple(r) for r in spec["protected_rects"]]
    cols = [tuple(c) for c in spec["protected_colours"]]
    safe, bad, why = validate_protected_colours(cols)
    img = read_png(os.path.join(OUT, "reissue", "plates", "plate_c0_e0.png"))
    probs = protected_colour_guard(img, rects, cols)
    old = [(196, 140, 92), (200, 144, 96), (72, 156, 180), (76, 160, 184)]
    old_hits = 0
    for (x0, y0, x1, y1) in rects:
        for y in range(y0, y1, 3):
            for x in range(x0, x1, 3):
                if img.pixels[y][x] in old:
                    old_hits += 1
    return {"signature_valid": ok, "protected_colours_safe": safe,
            "guard_problems": probs, "old_colour_residue": old_hits}


def _reissue_print_check(rspec):
    """Cut a new print piece from the protected region; new colours must hold."""
    cols = [tuple(c) for c in rspec["protected_colours"]]
    rman = load_json(os.path.join(OUT, "reissue", "edition_manifest.json"))
    img = read_png(os.path.join(OUT, "reissue", "plates", "plate_c0_e1.png"))
    x0, y0, x1, y1 = rspec["protected_rects"][0]
    piece = transform_piece(crop(img, x0 - 24, y0 - 24, x1 + 24, y1 + 24),
                            rotation=1, factor=2, quant_bits=8)
    # new print piece: contains new protected colours, no edition mark
    r = analyse(piece, rman, rspec)
    new_hits = 0
    for y in range(0, piece.height, 2):
        for x in range(0, piece.width, 2):
            if piece.pixels[y][x] in cols:
                new_hits += 1
    return {"piece_verdict": r["verdict"],
            "protected_overlap_detected": r["protected_overlap"],
            "new_colour_pixels": new_hits,
            "needs_another_sample": r["needs_another_sample"]}


def _colour_gate_demo():
    """Exercise the colour-discrimination gate through its real flows.

    Shows, in order: a qualified issue; the same pair blocked when the
    display is crushed to one grey; a passing-but-wrong-window measurement
    refused; a withdrawn cell blocking the course; a replayed read refused;
    and a positive ticket surviving a bad substitute.
    """
    cert = load_json(os.path.join(OUT, "issuance",
                                  "discrimination_certificate.json"))
    pairs = cert["pairs"]
    pair = colorgate.find_pair(pairs, "pair_r0_top")
    ref = {"a_gray": pair["canonical"]["a_gray"],
           "b_gray": pair["canonical"]["b_gray"]}
    sess = {"session_id": "S1", "device_id": "devA", "config_id": "plain"}
    led = colorgate.ReadLedger()
    tl = colorgate.TicketLedger()
    a_rect = pair["legal_samples"]["a"]

    def read(nonce, a, b, cfg="plain", sid="S1", dev="devA", rect=None):
        return {"valid": True, "pair_id": pair["pair_id"], "session_id": sid,
                "device_id": dev, "config_id": cfg, "nonce": nonce,
                "measured_a": a, "measured_b": b,
                "sample_rect": rect or a_rect}

    out = {}
    # (1) registered plain projector shows 70/100 -> issue
    t = colorgate.evaluate_method2(pair, ref, read("n1", 70, 100), sess, led,
                                   "stu_ok")
    tl.record(t)
    out["issued_plain_70_100"] = {"status": t["status"],
                                  "displayed": [70, 100]}
    # (2) same pair, screen pushed to 80/80 -> block (same grey)
    sess_crush = {"session_id": "S1", "device_id": "devA",
                  "config_id": "crush"}
    t = colorgate.evaluate_method2(
        pair, ref, read("n2", 80, 80, cfg="crush"), sess_crush, led,
        "stu_flat")
    out["blocked_same_gray_80_80"] = {"status": t["status"],
                                      "reason": t["reason_code"]}
    # (3) a 70/100 read taken from the sibling (same outline) -> block
    t = colorgate.evaluate_method2(
        pair, ref, read("n3", 70, 100,
                        rect=pair["candidate_windows"][0]["rect"]),
        sess, led, "stu_wrong")
    out["blocked_wrong_window"] = {"status": t["status"],
                                   "reason": t["reason_code"]}
    # (4) replayed nonce in another session/device -> block
    t = colorgate.evaluate_method2(pair, ref, read("n1", 70, 100, sid="S9",
                                                   dev="devB"),
                                   {"session_id": "S9", "device_id": "devB",
                                    "config_id": "plain"}, led, "stu_replay")
    out["blocked_replayed_read"] = {"status": t["status"],
                                    "reason": t["reason_code"]}
    # (5) publisher withdraws the b cell -> block even with a perfect read
    wspec = dict(load_json(os.path.join(OUT, "issuance", "layout_spec.json")),
                 discrimination_overrides={"pair_r0_top": {"withdraw_b": True}})
    wp = colorgate.find_pair(colorgate.derive_pairs(wspec), "pair_r0_top")
    t = colorgate.evaluate_method2(wp, ref, read("n5", 70, 100),
                                   sess, colorgate.ReadLedger(),
                                   "stu_withdraw")
    out["blocked_reference_withdrawn"] = {"status": t["status"],
                                          "reason": t["reason_code"]}
    # (6) a bad substitute for stu_ok must NOT revoke the positive ticket
    t = colorgate.evaluate_method2(
        pair, ref, read("n6", 80, 80, cfg="crush"), sess_crush,
        colorgate.ReadLedger(), "stu_ok")
    kept = tl.record(t)
    cw = tl.student_courseware("stu_ok")
    out["positive_ticket_preserved"] = {
        "still_issued": cw["status"] == "issued",
        "substitution_refused": cw.get("substitution_refused", {})
        .get("reason_code")}
    # (7) method 1: bound only with a covering, same-session survey
    cp = colorgate.find_pair(cert["pairs"], "pair_r0_top")
    cfg = {"config_id": "plain_projector", "version": "v1", "approved": True}
    s_ok = {"config_id": "plain_projector", "config_version": "v1",
            "session_id": "S1", "device_id": "devA",
            "coverage_rect": [0, 0, 400, 400]}
    m1 = colorgate.evaluate_method1(pair, cp["bounds"], cfg, s_ok,
                                    {"session_id": "S1", "device_id": "devA",
                                     "config_id": "plain_projector"}, "stu_m1")
    s_bad = dict(s_ok, coverage_rect=[900, 700, 1200, 960])
    m1b = colorgate.evaluate_method1(pair, cp["bounds"], cfg, s_bad,
                                     {"session_id": "S1", "device_id": "devA",
                                      "config_id": "plain_projector"},
                                     "stu_m1b")
    out["method1"] = {"covering_survey_status": m1["status"],
                      "non_covering_survey_status": m1b["status"]}
    out["brief_literal_example"] = _brief_literal_example()
    return out


def _brief_literal_example():
    """The brief's worked example, realised literally through the gate.

    甲格灰度 64 / 乙格灰度 96; the registered class projector outputs 70 / 100.
    Real gap >= 20 and order kept -> issue.  Then:
      * only 乙's authorisation is withdrawn, projector unchanged -> cannot
        issue;
      * reuse the original but re-point the on-site config to 80/80 -> cannot
        issue on the old passing values.
    """
    pair = {"pair_id": "brief_64_96", "order": "a<b", "required_gap": 20,
            "canonical": {"a_gray": 64, "b_gray": 96},
            "authorized": {"a": True, "b": True},
            "region": [100, 100, 300, 200],
            "cells": {"a": [100, 100, 200, 200], "b": [200, 100, 300, 200]},
            "legal_samples": {"a": [106, 106, 194, 194],
                              "b": [206, 106, 294, 194]},
            "candidate_windows": []}
    ref = {"a_gray": 64, "b_gray": 96}
    sess = {"session_id": "B1", "device_id": "reg-class", "config_id": "plain"}
    read = {"valid": True, "pair_id": "brief_64_96", "session_id": "B1",
            "device_id": "reg-class", "config_id": "plain", "nonce": "nb1",
            "measured_a": 70, "measured_b": 100,
            "sample_rect": [106, 106, 194, 194]}
    out = {}
    t = colorgate.evaluate_method2(pair, ref, read, sess,
                                   colorgate.ReadLedger(), "brief_stu")
    out["issue_64_96_as_70_100"] = {"status": t["status"],
                                    "displayed": t["displayed"],
                                    "gap": t["gap"]}
    # withdraw only 乙, projector unchanged
    wp = dict(pair, authorized={"a": True, "b": False})
    tw = colorgate.evaluate_method2(wp, ref, read, sess,
                                    colorgate.ReadLedger(), "brief_stu")
    out["withdraw_b_projector_unchanged"] = {"status": tw["status"],
                                             "reason": tw["reason_code"]}
    # reuse original, on-site config squeezed to 80/80
    sess_flat = dict(sess, config_id="crush")
    rf = dict(read, nonce="nb2", config_id="crush", measured_a=80,
              measured_b=80)
    tf = colorgate.evaluate_method2(pair, ref, rf, sess_flat,
                                    colorgate.ReadLedger(), "brief_stu2")
    out["reuse_original_config_80_80"] = {"status": tf["status"],
                                          "reason": tf["reason_code"]}
    return out


def _print_summary(report):
    print("\n" + "=" * 64)
    print("场景总结 / SCENARIO SUMMARY")
    print("=" * 64)
    rp = report["review_pieces"]
    for p in rp:
        tag = ("版次 c%d-e%d" % (p["comp"], p["edition"])
               if p["edition"] is not None else "无法定版(需补样)")
        rng = ("定位 %s" % (p["original_range"],)) if p["original_range"] else ""
        print("  %-8s -> %-10s %s %s" % (p["id"], p["verdict"], tag, rng))
    print("  reprint pixel-exact:", report["reprint_verified"])
    print("  orientation-only consistent:", report["orientation"]["consistent"])
    print("  masking never guesses:", report["masking"]["never_guesses"])
    r = report["reissue"]
    print("  reissue holds new values:", not r["guard_problems"],
          "| old residue:", r["old_colour_residue"])
    rp2 = report["reissue_print"]
    print("  new print protected detected:", rp2["protected_overlap_detected"],
          "| new-colour px:", rp2["new_colour_pixels"])
    cg = report["colour_gate"]
    print("  辨色门 / colour gate:")
    print("    plain 70/100 issue:", cg["issued_plain_70_100"]["status"])
    print("    80/80 blocked:", cg["blocked_same_gray_80_80"]["reason"])
    print("    wrong-window blocked:", cg["blocked_wrong_window"]["reason"])
    print("    replayed read blocked:", cg["blocked_replayed_read"]["reason"])
    print("    withdrawn ref blocked:",
          cg["blocked_reference_withdrawn"]["reason"])
    print("    positive ticket preserved:",
          cg["positive_ticket_preserved"]["still_issued"],
          "| substitution refused:",
          cg["positive_ticket_preserved"]["substitution_refused"])
    print("    method1 covering / not-covering:",
          cg["method1"]["covering_survey_status"], "/",
          cg["method1"]["non_covering_survey_status"])
    bl = cg["brief_literal_example"]
    print("    brief 64/96 -> 70/100:",
          bl["issue_64_96_as_70_100"]["status"],
          "| withdraw 乙:",
          bl["withdraw_b_projector_unchanged"]["reason"],
          "| reuse+80/80:",
          bl["reuse_original_config_80_80"]["reason"])


if __name__ == "__main__":
    sys.path.insert(0, ROOT)
    raise SystemExit(main())
