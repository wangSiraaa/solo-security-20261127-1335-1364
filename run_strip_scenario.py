#!/usr/bin/env python3
"""run_strip_scenario.py -- end-to-end demonstration of the strip workflow.

Walks the whole brief with the normal entry points / module API:

  1. issue a normal run (signed manifest + plates + published column policy)
  2. 制版室 issues a 带件凭据 from the truly-issued PNG
  3. 裁切台 calibrates the free right knife, plans the cut, cuts the strip,
     and judges the REAL pixels
  4. 交付台 hands it out by call number; a delivered strip cannot be recalled,
     but a safe return can travel back to the 制版室
  5. the headline case: cols 1-3 required, 4-5 public edge, col 6 teacher;
     right knife after col 4, error <= 1 column -- every possible stop keeps
     the band and hides col 6 -> the order MUST be fulfilled
  6. adversarial A: reissue makes col 3 teacher-only; the old order cannot
     mint a credential
  7. adversarial B: a legal credential, but the trial cut really only leaves
     cols 1-2 -> the counter must NOT treat it as delivered (the complete
     plate in the 制版室 is not a delivered item)
  8. two release paths for the SAME cols-1-3 order:
       (a) cut the public band straight from the original;
       (b) copy the public columns on a never-restricted section into a
           blank, cut the blank on the same station, verify by original map;
     a compliant blank is required, else no delivery; occupancy + locked
     edition must match
  9. an inspector swaps to another legal work and a non-default strip
     position, and looks up the call numbers twice

Writes out/strip_scenario.json and prints a human summary.
"""
import json
import os
import sys

from platedoc import issue, strip, layout
from platedoc.pngcodec import read_png, write_png
from platedoc.iohelp import save_json, ensure_dir, load_json

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "out")
DEFAULT_ISSUANCE = os.path.join(OUT, "issuance")
DEFAULT_REISSUE = os.path.join(OUT, "reissue")


def load_manifest(issuance):
    man = load_json(os.path.join(issuance, "edition_manifest.json"))
    sig = open(os.path.join(issuance, "edition_manifest.sig")).read().strip()
    return man, layout.verify_manifest(man, sig)


def _reissue_has_col3_teacher(reis):
    spec = load_json(os.path.join(reis, "layout_spec.json"))
    return 3 in spec.get("column_permissions_1based", {}).get(
        "teacher_only", [])


def _has_column_policy(issuance):
    spec = load_json(os.path.join(issuance, "layout_spec.json"))
    return "column_permissions_1based" in spec


def main():
    os.makedirs(OUT, exist_ok=True)
    rep = {}

    iss = DEFAULT_ISSUANCE
    reis = DEFAULT_REISSUE
    if not os.path.exists(os.path.join(iss, "edition_manifest.json")) or \
            not _has_column_policy(iss):
        import subprocess
        subprocess.check_call([sys.executable, "issued.py", "--out", iss,
                               "--editions", "0,1,2,3,4,5"], cwd=ROOT)
    if not os.path.exists(os.path.join(reis, "edition_manifest.json")) or \
            not _reissue_has_col3_teacher(reis):
        import subprocess
        subprocess.check_call([sys.executable, "issued.py", "--out", reis,
                               "--spec", "spec_reissue.json",
                               "--editions", "0,1,2,3,4,5"], cwd=ROOT)
    man, ok = load_manifest(iss)
    rman, rok = load_manifest(reis)
    rep["issuance_signed"] = ok
    rep["reissue_signed"] = rok

    # --- 1. issue credential (main case) --------------------------------
    print("[1] 制版室发带件凭据 / issuer mints credential")
    cred = strip.issue_credential(
        iss, 0, 0, required=[1, 2, 3], allowed_blank=[],
        allowed_public=[4, 5], teacher_only=[6], right_cut_col=4,
        knife_error=1)
    cred_dir = ensure_dir(os.path.join(OUT, "strip"))
    strip.save_credential(cred, cred_dir)
    rep["credential"] = {
        "verifies": strip.verify_credential(cred),
        "required": cred["body"]["columns"]["required"],
        "teacher_only": cred["body"]["columns"]["teacher_only"],
        "plate_pinned": cred["body"]["plate"]["sha256"][:16],
    }

    # --- 2. calibrate + plan (the headline "fertile" analysis) ----------
    print("[2] 裁切台校准 + 规划 / station calibrates and plans")
    bounds = strip.calibrate(
        [{"intended_last_col": 4, "actual_last_col": 4},
         {"intended_last_col": 4, "actual_last_col": 5}])
    plan = strip.plan_cuts(cred, bounds)
    rep["calibration"] = bounds
    rep["plan"] = {k: plan[k] for k in
                   ("feasible", "reason", "nominal_strip",
                    "possible_last_columns", "best_strip", "worst_strip")}

    # --- 3. play the actual deviations and judge them -------------------
    print("[3] 逐个可能停刀处 / judge every possible stop")
    plate = read_png(os.path.join(iss, "plates", "plate_c0_e0.png"))
    station = strip.CutStation(bounds)
    stops = []
    for last in plan["possible_last_columns"]:
        piece = strip.cut_columns(plate, 1, last)
        res = station.judge(cred, plan, piece, man, plate, teacher_only=[6])
        stops.append({
            "actual_last_col": last,
            "carried": res["measured"]["carried"],
            "complete": res["measured"]["complete"],
            "exposed_teacher": res["measured"]["exposed_teacher"],
            "authorised": res["authorised"],
            "reasons": res["reasons"],
        })
    rep["possible_stops"] = stops
    all_ok = all(s["authorised"] and s["complete"] and
                 not s["exposed_teacher"] for s in stops)
    rep["case_must_fulfil"] = all_ok

    # --- 4. delivery ledger + safe return -------------------------------
    print("[4] 交付台发号 + 安全退件 / delivery ledger and safe return")
    ledger = strip.DeliveryLedger()
    piece_main = strip.cut_columns(plate, 1, plan["nominal_strip"][1])
    res_main = station.judge(cred, plan, piece_main, man, plate,
                             teacher_only=[6])
    rec = ledger.accept(cred, plan, res_main, [6])
    d = ledger.deliver(rec["call_number"])
    st1 = ledger.status(rec["call_number"])
    ret = ledger.safe_return(rec["call_number"])
    st2 = ledger.status(rec["call_number"])
    rep["delivery"] = {
        "call_number": rec["call_number"],
        "accepted": rec["accepted"],
        "deliver": d,
        "status_delivered": st1,
        "safe_return": ret,
        "status_returned": st2,
    }

    # --- 5. adversarial A: reissue makes col 3 teacher-only -------------
    print("[5] 对照A：再版把第3列改教员专用 / reissue hides col 3")
    stale_refused = False
    stale_msg = None
    try:
        strip.issue_credential(reis, 0, 0, required=[1, 2, 3],
                               allowed_blank=[], allowed_public=[4, 5],
                               teacher_only=[6], right_cut_col=4,
                               knife_error=1)
        stale_msg = "unexpectedly issued"
    except ValueError as e:
        stale_refused = True
        stale_msg = str(e)
    rep["adversarial_reissue"] = {"old_order_refused": stale_refused,
                                  "message": stale_msg}

    # --- 6. adversarial B: legal credential, real cut only 1-2 ----------
    print("[6] 对照B：试裁只得1、2列 / trial cut really leaves cols 1-2")
    short_piece = strip.cut_columns(plate, 1, 2)
    res_short = station.judge(cred, plan, short_piece, man, plate,
                              teacher_only=[6])
    rec_short = ledger.accept(cred, plan, res_short, [6])
    deliv_short = ledger.deliver(rec_short["call_number"])
    rep["adversarial_short_cut"] = {
        "authorised": res_short["authorised"],
        "carried": res_short["measured"]["carried"],
        "complete": res_short["measured"]["complete"],
        "ledger_accepted": rec_short["accepted"],
        "deliver": deliv_short,
        "note": "the still-complete plate in the 制版室 is NOT a delivered "
                "item",
    }

    # --- 7. two release paths for the SAME cols-1-3 order ---------------
    print("[7] 两种放行法 / two release paths, same required cols 1-3")
    direct_piece = strip.cut_columns(plate, 1, plan["nominal_strip"][1])
    direct_res = station.judge(cred, plan, direct_piece, man, plate,
                               teacher_only=[6])
    direct_rec = ledger.accept(cred, plan, direct_res, [6])
    direct_deliver = ledger.deliver(direct_rec["call_number"])

    blank = strip.make_blank(cred, plan, plate)
    blank_ok = strip.verify_copy_blank(cred, plan, blank, plate, edition=0,
                                       locked_edition=0,
                                       occupancy_paper_id="PAPER-07")
    blank_piece = strip.cut_columns(blank["image"], 1, plan["nominal_strip"][1])
    blank_res = station.judge(cred, plan, blank_piece, man, plate,
                              teacher_only=[6])
    blank_rec = ledger.accept(cred, plan, blank_res, [6],
                              blank_ok=blank_ok["ok"])
    blank_deliver = ledger.deliver(blank_rec["call_number"])

    # a NON-compliant blank (wrong occupancy) must yield no delivery
    bad_blank = strip.make_blank(cred, plan, plate)
    bad_blank["columns"] = [1, 3]
    bad_ok = strip.verify_copy_blank(cred, plan, bad_blank, plate, edition=0,
                                     locked_edition=0)
    bad_rec = ledger.accept(cred, plan, blank_res, [6], blank_ok=bad_ok["ok"])
    bad_deliver = ledger.deliver(bad_rec["call_number"])

    rep["two_paths"] = {
        "direct": {
            "deliver": direct_deliver,
            "carried": direct_res["measured"]["carried"],
            "complete": direct_res["measured"]["complete"],
        },
        "copy_blank": {
            "blank_ok": blank_ok["ok"],
            "blank_occupancy": blank_ok["occupancy_columns"],
            "edition_matches_lock": blank_ok["edition_matches_lock"],
            "deliver": blank_deliver,
            "carried": blank_res["measured"]["carried"],
            "complete": blank_res["measured"]["complete"],
        },
        "bad_blank": {
            "blank_ok": bad_ok["ok"],
            "ledger_accepted": bad_rec["accepted"],
            "deliver": bad_deliver,
        },
    }

    # --- 8. inspector: another work, non-default strip, lookup twice ----
    print("[8] 验收人换作品/换位置，按号查两次 / inspector swaps & double-look")
    cred2 = strip.issue_credential(
        iss, 1, 2, required=[10, 11], allowed_blank=[12],
        allowed_public=[13], teacher_only=[6], right_cut_col=12,
        knife_error=1)
    plan2 = strip.plan_cuts(cred2, bounds)
    plate2 = read_png(os.path.join(iss, "plates", "plate_c1_e2.png"))
    piece2 = strip.cut_columns(plate2, 10, plan2["nominal_strip"][1])
    res2 = station.judge(cred2, plan2, piece2, man, plate2, teacher_only=[6])
    rec2 = ledger.accept(cred2, plan2, res2, [6])
    d2 = ledger.deliver(rec2["call_number"])
    lookup1 = ledger.status(rec2["call_number"])
    lookup2 = ledger.status(rec2["call_number"])
    rep["inspector"] = {
        "credential_verifies": strip.verify_credential(cred2),
        "comp_edition": [cred2["body"]["comp"], cred2["body"]["edition"]],
        "required": cred2["body"]["columns"]["required"],
        "plan_feasible": plan2["feasible"],
        "nominal_strip": plan2["nominal_strip"],
        "authorised": res2["authorised"],
        "carried": res2["measured"]["carried"],
        "call_number": rec2["call_number"],
        "deliver": d2,
        "lookup_1": lookup1,
        "lookup_2": lookup2,
        "stable": lookup1 == lookup2,
    }

    save_json(os.path.join(OUT, "strip_scenario.json"), rep)
    _print_summary(rep)
    return 0


def _print_summary(rep):
    print("\n" + "=" * 66)
    print("样条场景总结 / STRIP SCENARIO SUMMARY")
    print("=" * 66)
    print("  credential verifies:", rep["credential"]["verifies"])
    p = rep["plan"]
    print("  plan feasible:", p["feasible"], "| nominal", p["nominal_strip"],
          "| possible last cols", p["possible_last_columns"])
    print("  every possible stop keeps band & hides col6:",
          rep["case_must_fulfil"])
    for s in rep["possible_stops"]:
        print("     stop after %d -> carried %s complete=%s exposed=%s auth=%s"
              % (s["actual_last_col"], (min(s["carried"]), max(s["carried"]))
                 if s["carried"] else None, s["complete"],
                 s["exposed_teacher"], s["authorised"]))
    d = rep["delivery"]
    print("  delivery:", d["call_number"], "->", d["deliver"].get("state"),
          "| recallable after safe return:", d["status_returned"]["recallable"])
    print("  reissue blocks stale order:",
          rep["adversarial_reissue"]["old_order_refused"])
    a = rep["adversarial_short_cut"]
    print("  short cut 1-2 authorised:", a["authorised"],
          "| ledger:", a["ledger_accepted"],
          "| deliver:", a["deliver"].get("ok"))
    tp = rep["two_paths"]
    print("  path direct delivers:", tp["direct"]["deliver"].get("ok"),
          "| copy-blank delivers:", tp["copy_blank"]["deliver"].get("ok"),
          "| bad blank delivers:", tp["bad_blank"]["deliver"].get("ok"))
    ins = rep["inspector"]
    print("  inspector other work c%d-e%d strip %s -> call %s, double-look "
          "stable=%s" % (ins["comp_edition"][0], ins["comp_edition"][1],
                         ins["nominal_strip"], ins["call_number"],
                         ins["stable"]))


if __name__ == "__main__":
    sys.path.insert(0, ROOT)
    raise SystemExit(main())
