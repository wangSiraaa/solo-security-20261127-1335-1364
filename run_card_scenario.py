#!/usr/bin/env python3
"""run_card_scenario.py -- end-to-end demonstration of the double-sided card flow.

Steps (all through the normal entry points, no special hooks):

  1. issue a signed card-design run (front ruler / back practice, two qtypes)
  2. binder cuts ONE real master card and photographs both faces
  3. receiving room proves the two scans are ONE physical sheet and stocks it
  4. adversarial A: same edition, DIFFERENT printed serial (different sheets)
  5. adversarial B: the back shot twice / a re-shot face (duplicate side)
  6. adversarial C: faces from two different editions
  7. reissue: publisher redirects one edition's back to another question type;
     the school order is unchanged, but an old ticket no longer verifies
  8. temporary clerk scoped to ANOTHER bag is refused; the bag stays pending
  9. serial-less card: witness clip proves same sheet; opened clip / interrupted
     auto-continue / mid-session handover are all rejected
 10. off-master re-crop is refused (source region is not the approved master)

Writes out/card_scenario_report.json and prints a human summary.
"""
import json
import os
import sys

from platedoc import cards, cardface, receiving, witness
from platedoc.iohelp import save_json, ensure_dir


ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "out")
SEED = bytes.fromhex(
    "5e11ad0000000000000000000000000000000000000000000000000000a11e5e")


def _entries(editions=(0, 1), qtypes=(cardface.QTYPE_ANGLE,
                                     cardface.QTYPE_SHAPE)):
    return [{"comp": 0, "edition": e, "qtype": q}
            for e in editions for q in qtypes]


def _master(comp, edition, qtype, serial, transforms=None):
    f, b, _ = cardface.cut_master_card(comp, edition, qtype, serial)
    t = transforms or {}
    sf = cards.make_scan(f, **t.get("front", {}))
    sb = cards.make_scan(b, **t.get("back", {}))
    return {"front": sf, "back": sb}, (f, b)


def _scans(pair, ids=("front", "back")):
    return [{"scan_id": ids[0], "img": pair["front"]},
            {"scan_id": ids[1], "img": pair["back"]}]


def main():
    report = {}
    ensure_dir(OUT)

    # ---- 1. issue -------------------------------------------------------
    print("[1] 发行制样 / issuing signed card-design run")
    iss = cards.build_issuance(_entries(), SEED, out_dir=os.path.join(OUT, "cards"))
    man = iss["manifest"]
    report["issuance"] = {
        "designs": sorted(man["designs"]),
        "signature_valid": cards.verify_manifest(man, iss["signature_hex"]),
        "public_key": iss["public_key_hex"],
    }

    # ---- 2. binder cuts one master card + photographs both faces --------
    print("[2] 装订工制一张双面卡并拍两面 / binder cuts & scans one card")
    pair, _ = _master(0, 0, cardface.QTYPE_SHAPE, 0x1234,
                      transforms={"front": {"rotation": 1, "factor": 2,
                                            "quant_bits": 4},
                                  "back": {"rotation": 2, "factor": 1,
                                           "quant_bits": 8}})
    report["binder"] = {"design": "c0_e0_q1", "serial": 0x1234}

    # ---- 3. receive + stock --------------------------------------------
    print("[3] 收货室验同一张实纸后点库 / receive, prove one sheet, stock")
    inv = receiving.Inventory()
    room = receiving.ReceiveRoom(man, inv)
    bag = receiving.make_bag("bagA", {"comp": 0, "edition": 0,
                                      "qtype": cardface.QTYPE_SHAPE},
                             _scans(pair), received_at=100)
    res = room.receive(bag, {"holder": "clerkA", "scope": {"bagA"}}, now=100)
    report["receive"] = {
        "status": res["status"], "committed": res["committed"],
        "design": res.get("ticket", {}).get("design_id"),
        "stocked": inv.is_stocked("bagA"),
    }

    # ---- 4. different serial (different physical sheet) ----------------
    print("[4] 对照A：同版不同印张 / same edition, different serial")
    pair2, _ = _master(0, 0, cardface.QTYPE_SHAPE, 0x9999)
    r = cards.pair_and_verify(
        [{"scan_id": "f", "img": pair["front"]},
         {"scan_id": "b", "img": pair2["back"]}], man)
    report["diff_serial"] = _brief(r)

    # ---- 5. back shot twice --------------------------------------------
    print("[5] 对照B：背面被多拍一遍 / back shot twice (duplicate side)")
    r = cards.pair_and_verify(
        [{"scan_id": "b1", "img": pair["back"]},
         {"scan_id": "b2", "img": pair["back"]}], man)
    report["duplicate_side"] = _brief(r)

    # ---- 6. different editions -----------------------------------------
    print("[6] 对照C：两面来自不同版次 / faces from two editions")
    pair3, _ = _master(0, 1, cardface.QTYPE_SHAPE, 0x1234)
    r = cards.pair_and_verify(
        [{"scan_id": "f", "img": pair["front"]},
         {"scan_id": "b", "img": pair3["back"]}], man)
    report["diff_edition"] = _brief(r)

    # ---- 7. reissue redirects the back; old ticket goes stale -----------
    print("[7] 再版：改背面题型，旧票失效 / reissue redirects back; old ticket stale")
    old_ticket = res["ticket"]
    entries2 = [{"comp": 0, "edition": 0, "qtype": cardface.QTYPE_ANGLE},
                {"comp": 0, "edition": 1, "qtype": cardface.QTYPE_ANGLE},
                {"comp": 0, "edition": 1, "qtype": cardface.QTYPE_SHAPE}]
    man2 = cards.build_issuance(entries2, SEED)["manifest"]
    ok_old, why_old = cards.verify_ticket(old_ticket, man2)
    ok_orig, _ = cards.verify_ticket(old_ticket, man)
    report["reissue"] = {
        "old_ticket_valid_on_reissue": ok_old, "reason": why_old,
        "old_ticket_valid_on_original": ok_orig,
        "school_order_unchanged": True,
    }

    # ---- 8. temporary clerk scoped to another bag -----------------------
    print("[8] 临时库员只获准处理另一袋 / temp clerk scoped to another bag")
    inv8 = receiving.Inventory()
    room8 = receiving.ReceiveRoom(man, inv8)
    res8 = room8.receive(
        receiving.make_bag("bagA", {"comp": 0, "edition": 0,
                                    "qtype": cardface.QTYPE_SHAPE},
                           _scans(pair), received_at=100),
        {"holder": "tempClerk", "scope": {"bagB"}}, now=100)
    report["temp_clerk"] = {
        "status": res8["status"], "committed": res8["committed"],
        "pending": sorted(inv8.pending),
    }

    # ---- 9. serial-less card via witness clip --------------------------
    print("[9] 无流水号：双面见证夹 / serial-less card via witness clip")
    pair0, _ = _master(0, 0, cardface.QTYPE_ANGLE, 0)
    clip = witness.make_clip("clip1", "sess1", "c0_e0_q0", "bagC",
                             [{"side": 0, "order": 1, "observer": "framer",
                               "t": 10},
                              {"side": 1, "order": 2, "observer": "receiver",
                               "t": 20}])
    r_ok = cards.pair_and_verify(_scans(pair0), man, witness=clip)
    r_open = cards.pair_and_verify(
        _scans(pair0), man,
        witness=dict(clip, clip_opened=True))
    r_int = cards.pair_and_verify(
        _scans(pair0), man,
        witness=dict(clip, interrupted=True, continued_after_interrupt=True))
    r_ho = cards.pair_and_verify(
        _scans(pair0), man, witness=dict(clip, handover={"to_at": 15}))
    report["witness"] = {
        "good": r_ok["status"],
        "opened": r_open["status"],
        "auto_continue": r_int["status"],
        "mid_handover": r_ho["status"],
    }

    # ---- 10. off-master re-crop is refused -----------------------------
    print("[10] 对照D：非母样切区 / off-master re-crop")
    fimg, _ = cardface.render_design_face(0, 0, cardface.SIDE_FRONT,
                                          cardface.QTYPE_SHAPE)
    off = fimg.crop(320, 256, 800, 736)
    cardface.stamp_credential_at(
        off, cardface.local_cred_block((320, 256, 800, 736),
                                       cardface.SIDE_FRONT),
        0x1234, cardface.SIDE_FRONT, cardface.QTYPE_SHAPE)
    r = cards.pair_and_verify(
        [{"scan_id": "fo", "img": off},
         {"scan_id": "b", "img": pair["back"]}], man)
    report["off_master"] = _brief(r)

    save_json(os.path.join(OUT, "card_scenario_report.json"), report)
    _print_summary(report)
    return 0


def _brief(r):
    return {"status": r["status"], "paired": r["paired"],
            "reasons": r["reasons"]}


def _print_summary(report):
    print("\n" + "=" * 64)
    print("双面卡场景总结 / CARD SCENARIO SUMMARY")
    print("=" * 64)
    print("  issuance signed:", report["issuance"]["signature_valid"],
          "| designs:", len(report["issuance"]["designs"]))
    rc = report["receive"]
    print("  receive+stock:", rc["status"], "| stocked:", rc["stocked"],
          "| design:", rc["design"])
    for k, label in (("diff_serial", "same-edition/other-sheet"),
                     ("duplicate_side", "duplicate-side"),
                     ("diff_edition", "diff-edition"),
                     ("off_master", "off-master")):
        print("  %-22s -> %s" % (label, report[k]["status"]))
    rd = report["reissue"]
    print("  reissue: old ticket valid on new:", rd["old_ticket_valid_on_reissue"],
          "| on original:", rd["old_ticket_valid_on_original"])
    rt = report["temp_clerk"]
    print("  temp clerk other-bag:", rt["status"], "| pending:", rt["pending"])
    rw = report["witness"]
    print("  witness good:", rw["good"], "| opened:", rw["opened"],
          "| auto-continue:", rw["auto_continue"],
          "| mid-handover:", rw["mid_handover"])


if __name__ == "__main__":
    sys.path.insert(0, ROOT)
    raise SystemExit(main())
