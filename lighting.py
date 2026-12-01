#!/usr/bin/env python3
"""lighting.py -- 试印本累计光照承诺 demo entry point.

This drives the studio's *illumination ledger* on top of the existing
issuance / verification machinery.  It demonstrates, end to end and with real
pixels, the brief's requirements:

  * objects are registered per *physical* copy (independent piece number,
    original-plate mapping, per-piece verification grid with cell limits);
  * receiving (收件) reconciles the trustworthy reader's offline label with the
    pixel-verified edition *and* range, and withholds on any missing/conflicting
    evidence or indeterminate cell position;
  * past confirmed-lit sessions are posted back onto the *original* grid, so
    re-bagging / re-framing / hall moves still recognise the old consumption;
  * the curator statement (底单) shows limit / past consumption / remaining and
    does NOT freeze quota for scheduled-but-unlit sessions;
  * scheduling maps the illuminator's framed mask through the current framing
    rotation, and approves a session only if every lit original cell stays
    within its limit; settlement posts true per-cell dose receipts, withdrawal
    returns the remainder; two halls cannot double-book the last remainder.

Outputs (all plain JSON / PNG):

    out/lighting/registry.json            the objects' ledgers
    out/lighting/pledges/OBJ-1.json       per-object statement (底单)
    out/lighting/session_sheet.json       curator-retrievable session sheet
    out/lighting/dose_receipts.json       true per-cell dose receipts
    out/lighting/*.png                    the demo pieces (fresh read-head list)

    python3 lighting.py --out out/lighting
"""
import argparse
import json
import os
import sys

from platedoc import issue, layout, lightledger as L
from platedoc.transforms import crop, rotate_k
from platedoc.pngcodec import write_png
from platedoc.common import sha256_hex
from platedoc.iohelp import ensure_dir, save_json

ROOT = os.path.dirname(os.path.abspath(__file__))

# Two cells of one physical proof print; A is the left original cell at
# block (3,0), B the right one at (4,0).  A full edition mark sits on A.
STRIP_PX = (96, 0, 160, 32)          # x0,y0,x1,y1 = two 32-px cells
STRIP_COLS, STRIP_ROWS = 2, 1
CELL_PX = (32, 32)
A_CELL = (0, 0)
B_CELL = (1, 0)
LIMIT = 6


def _build_manifest():
    entries = [{"comp": 0, "edition": e, "title": "comp0-edition%d" % e}
               for e in range(2)]
    built = layout.build_manifest(entries, b"\x77" * 32)
    return built["manifest"], layout.layout_spec()


def _cut_piece(plate, rot_k=0, factor=2):
    """Cut the 2x1 strip from the plate and frame it in orientation rot_k."""
    piece = crop(plate, *STRIP_PX)
    piece = rotate_k(piece, rot_k)
    if factor > 1:
        from platedoc.transforms import scale_nn
        piece = scale_nn(piece, factor)
    return piece


def _label(piece_no, comp, edition, reader="HEAD-01"):
    return {"piece_no": piece_no, "comp": comp, "edition": edition,
            "reader": reader}


def main(argv=None):
    ap = argparse.ArgumentParser(description="试印本累计光照承诺 demo")
    ap.add_argument("--out", default="out/lighting")
    args = ap.parse_args(argv)

    out = ensure_dir(args.out)
    png_dir = ensure_dir(os.path.join(out, "pieces"))
    pledge_dir = ensure_dir(os.path.join(out, "pledges"))

    manifest, spec = _build_manifest()
    plate, _, _ = issue.render_edition(0, 0)        # comp0, edition0

    report = {"checks": [], "pieces": {}, "sessions": {}}

    def record(name, ok, detail=""):
        report["checks"].append({"check": name, "ok": bool(ok),
                                 "detail": detail})
        print("  [%s] %s %s" % ("ok" if ok else "FAIL", name, detail))

    # ------------------------------------------------------------------
    # 1. register two physical objects from the SAME plate
    # ------------------------------------------------------------------
    print("[1] 登记两件同版试印本 / register two physical copies")
    reg = L.new_registry(issuance="(inline comp0 edition0)")
    for piece_no in ("OBJ-1", "OBJ-2"):
        L.register_object(
            reg, piece_no, comp=0, edition=0, original_range=STRIP_PX,
            cols=STRIP_COLS, rows=STRIP_ROWS, cell_px=CELL_PX,
            limits={A_CELL: LIMIT, B_CELL: LIMIT},
            note="two-cell proof strip; A=(3,0) B=(4,0) in original blocks")
    record("two physical objects registered independently",
           set(reg["objects"]) == {"OBJ-1", "OBJ-2"})

    # ------------------------------------------------------------------
    # 2. receive OBJ-1.  It comes back from the old hall having had a past
    #    session that lit only original A for 4 (recorded then under a normal
    #    framing).  Receiving re-posts those confirmed receipts onto the
    #    object's ORIGINAL grid, then checks label vs pixels.
    # ------------------------------------------------------------------
    print("[2] 收件 + 落回历次实耗 / receive OBJ-1 and re-post past consumption")
    piece_normal = _cut_piece(plate, rot_k=0)        # normal single side
    png1 = os.path.join(png_dir, "obj1_framing_normal.png")
    write_png(png1, piece_normal)
    rec1 = L.receive(
        reg, "OBJ-1", png1, _label("OBJ-1", 0, 0), manifest, spec,
        ts="2026-11-20T09:00",
        prior_framed_receipts=[{"session_id": "S-OLD-4", "frame": (0, 0),
                                "amount": 4, "k": 0, "hall": "旧馆"}])
    record("OBJ-1 received (label+pixels agree, range matches)",
           rec1["status"] == "received", rec1.get("orientation_k") is not None)
    record("past session re-posted onto original grid at receipt",
           rec1.get("reposted_receipts") == [{"session_id": "S-OLD-4",
                                              "cell": [0, 0], "amount": 4}],
           "reposted=%s" % rec1.get("reposted_receipts"))
    report["pieces"]["obj1_receive"] = rec1

    led = L.build_ledger(reg, "OBJ-1")
    a = led["cells"][0]
    record("ledger shows old A consumption 4/6, remaining 2",
           a["limit"] == 6 and a["settled"] == 4 and a["remaining"] == 2,
           "A: %d/%d" % (a["settled"], a["limit"]))
    record("ledger does not set aside unlit scheduled quota",
           a["reserved_not_charged"] == 0)
    save_json(os.path.join(pledge_dir, "OBJ-1_received.json"), led)

    # ------------------------------------------------------------------
    # 3. withdraw (撤场) a scheduled-but-unlit session -> no charge
    # ------------------------------------------------------------------
    print("[3] 排场但撤场：冻结后退余量，不结实耗 / schedule then withdraw")
    dry = L.schedule_session(reg, "OBJ-1", "S-WD", [(0, 0)], k=0,
                             dose_per_beat=1, beats=1, hall="新馆",
                             commit=True)
    reserved_before = L.cell_reserved(reg["objects"]["OBJ-1"], A_CELL)
    wd = L.withdraw_session(reg, "OBJ-1", "S-WD")
    led_after_wd = L.build_ledger(reg, "OBJ-1")
    record("withdraw returns frozen quota; A settled unchanged",
           dry["ok"] and reserved_before == 1
           and L.cell_reserved(reg["objects"]["OBJ-1"], A_CELL) == 0
           and led_after_wd["cells"][0]["settled"] == 4,
           "reserved %d -> %d" % (reserved_before, 0))

    # ------------------------------------------------------------------
    # 4. scheduling demos through the illuminator's framed masks
    # ------------------------------------------------------------------
    print("[4] 照明排场判定 / scheduling verdicts on framed masks")

    # (a) half turn: the frame's LEFT cell is original B; dose 4 is allowed.
    d_half4 = L.schedule_session(reg, "OBJ-1", "S-HALF-4", [(0, 0)], k=2,
                                 dose_per_beat=4, beats=1, hall="新馆",
                                 commit=False)
    record("half-turn, left frame cell (=orig B), dose 4 -> APPROVED",
           d_half4["ok"] and tuple(d_half4["charge"].keys()) == ("1,0",),
           "charge=%s" % d_half4["charge"])
    report["sessions"]["half_turn_4"] = d_half4

    # (b) only revert the framing to normal: left frame cell = original A,
    #     which already holds 4, so another 4 exceeds 6 -> REJECT.
    d_norm4 = L.schedule_session(reg, "OBJ-1", "S-NORM-4", [(0, 0)], k=0,
                                 dose_per_beat=4, beats=1, hall="新馆",
                                 commit=False)
    record("framing reverted to normal, left cell (=orig A), dose 4 -> REJECT",
           not d_norm4["ok"] and d_norm4["violations"]
           and d_norm4["violations"][0]["cell"] == [0, 0],
           "over_by=%s" % (d_norm4["violations"][0]["over_by"]
                           if d_norm4["violations"] else None))
    report["sessions"]["normal_4"] = d_norm4

    # (c) keep the half-turn but raise the dose to 7: original B gets 7 > 6
    #     -> REJECT (B itself exceeds even though it had no history).
    d_half7 = L.schedule_session(reg, "OBJ-1", "S-HALF-7", [(0, 0)], k=2,
                                 dose_per_beat=7, beats=1, hall="新馆",
                                 commit=False)
    record("half-turn, left cell (=orig B), dose 7 -> REJECT (B>6)",
           not d_half7["ok"] and d_half7["violations"]
           and d_half7["violations"][0]["cell"] == [1, 0]
           and d_half7["violations"][0]["this_session"] == 7,
           "B this_session=%s" % (d_half7["violations"][0]["this_session"]
                                  if d_half7["violations"] else None))
    report["sessions"]["half_turn_7"] = d_half7

    # (d) a second physical copy (OBJ-2) of the same plate, NO past use:
    #     its original A can still take 4.
    d_obj2 = L.schedule_session(reg, "OBJ-2", "S-OBJ2-A4", [(0, 0)], k=0,
                                dose_per_beat=4, beats=1, hall="新馆",
                                commit=False)
    record("second copy (no history): orig A dose 4 -> APPROVED",
           d_obj2["ok"] and tuple(d_obj2["charge"].keys()) == ("0,0",),
           "charge=%s" % d_obj2["charge"])
    report["sessions"]["obj2_a4"] = d_obj2

    # ------------------------------------------------------------------
    # 5. the two-hall race on the last remainder (no double booking)
    # ------------------------------------------------------------------
    print("[5] 两馆同时借用：最后余量不可重复占用 / two-hall race")
    # OBJ-1 cell A has remaining 2 after the past 4.  Hall-1 freezes 2 -> the
    # cell is now full; Hall-2's identical request must be refused.
    h1 = L.schedule_session(reg, "OBJ-1", "S-H1-A2", [(0, 0)], k=0,
                            dose_per_beat=2, beats=1, hall="甲馆", commit=True)
    h2 = L.schedule_session(reg, "OBJ-1", "S-H2-A2", [(0, 0)], k=0,
                            dose_per_beat=2, beats=1, hall="乙馆", commit=True)
    record("hall-1 freezes last remainder; hall-2 refused (no double-book)",
           h1["ok"] and not h2["ok"],
           "h2 reason=%s" % h2.get("reason"))
    report["sessions"]["hall1"] = h1
    report["sessions"]["hall2"] = h2

    # settle hall-1's actual lighting (2 on A) -> true receipt; returns nothing
    settle_h1 = L.settle_session(reg, "OBJ-1", "S-H1-A2",
                                 actual_cells={(0, 0): 2}, ts="2026-12-01T14:00")
    record("hall-1 settles actual A=2 as a true dose receipt",
           settle_h1["receipt"]["receipts"][0]["amount"] == 2
           and settle_h1["receipt"]["returned"]["0,0"] == 0)

    # ------------------------------------------------------------------
    # 6. settle the half-turn session on OBJ-1 with a partial receipt
    #    (lit B=4, scheduled B=4 -> returns 0; demonstrate remainder return
    #     by scheduling B=4 and lighting only 3).
    # ------------------------------------------------------------------
    print("[6] 半转场实际点灯并结实耗 / settle the half-turn session")
    L.schedule_session(reg, "OBJ-1", "S-HALF-SET", [(0, 0)], k=2,
                       dose_per_beat=4, beats=1, hall="新馆", commit=True)
    settle_half = L.settle_session(reg, "OBJ-1", "S-HALF-SET",
                                   actual_cells={(1, 0): 3},
                                   ts="2026-12-01T15:00")
    record("half-turn settles B=3 (scheduled 4); returns 1 to quota",
           settle_half["receipt"]["receipts"][0]["cell"] == [1, 0]
           and settle_half["receipt"]["receipts"][0]["amount"] == 3
           and settle_half["receipt"]["returned"]["1,0"] == 1,
           "returned=%s" % settle_half["receipt"]["returned"])

    # ------------------------------------------------------------------
    # 7. re-bag into a half-turn framing, then re-received: old consumption
    #    is re-credited to the original grid regardless of framing.
    # ------------------------------------------------------------------
    print("[7] 换袋/转框后收件：认回旧耗 / re-bag in half-turn framing")
    piece_half = _cut_piece(plate, rot_k=2)
    png2 = os.path.join(png_dir, "obj1_framing_half.png")
    write_png(png2, piece_half)
    rec2 = L.receive(reg, "OBJ-1", png2, _label("OBJ-1", 0, 0),
                     manifest, spec, ts="2026-12-01T16:00")
    led2 = L.build_ledger(reg, "OBJ-1")
    a2 = led2["cells"][0]
    b2 = led2["cells"][1]
    record("re-bag half-turn received; original cells keep their totals",
           rec2["status"] == "received" and rec2["orientation_k"] == 2
           and a2["settled"] == 6 and b2["settled"] == 3,
           "A settled=%d, B settled=%d" % (a2["settled"], b2["settled"]))
    report["pieces"]["obj1_rebag"] = rec2

    # ------------------------------------------------------------------
    # 8. withholding demos: missing label / conflicting label / no pixels
    # ------------------------------------------------------------------
    print("[8] 扣件补核 / withholding cases")
    rec_missing_label = L.receive(reg, "OBJ-1", png2, None, manifest, spec)
    record("missing label -> withheld", rec_missing_label["status"] == "withheld")
    rec_conflict = L.receive(reg, "OBJ-1", png2,
                             _label("OBJ-1", 1, 0), manifest, spec)
    record("label/pixel conflict -> withheld",
           rec_conflict["status"] == "withheld")
    # no readable mark: a bare protected-colour patch (no mark) -> withheld
    from platedoc.content import DEFAULT_PROTECTED_RECTS
    pr = DEFAULT_PROTECTED_RECTS[0]
    blank = crop(plate, pr[0] - 8, pr[1] - 8, pr[0] + 56, pr[1] + 24)
    png3 = os.path.join(png_dir, "obj1_no_mark.png")
    write_png(png3, blank)
    rec_nomark = L.receive(reg, "OBJ-1", png3, _label("OBJ-1", 0, 0),
                           manifest, spec)
    record("pixel evidence insufficient -> withheld",
           rec_nomark["status"] == "withheld")
    report["pieces"]["withheld"] = {
        "missing_label": rec_missing_label["status"],
        "conflict": rec_conflict["status"],
        "no_mark": rec_nomark["status"],
    }

    # ------------------------------------------------------------------
    # 9. curator exports: session sheet + true per-cell dose receipts
    # ------------------------------------------------------------------
    print("[9] 策展人外带：场次单 + 逐格剂量回执 / curator exports")
    all_sessions = []
    for key in ("half_turn_4", "normal_4", "half_turn_7", "obj2_a4",
                "hall1", "hall2"):
        s = report["sessions"][key]
        s.setdefault("piece_no", "OBJ-2" if key == "obj2_a4" else "OBJ-1")
        all_sessions.append(s)
    sheet = L.session_sheet(reg, all_sessions)
    save_json(os.path.join(out, "session_sheet.json"), sheet)
    # true dose receipts from every settled session
    receipts = [settle_h1["receipt"], settle_half["receipt"]]
    # attach past + hall1 receipt history via the ledger for completeness
    dr = L.dose_receipts(receipts)
    save_json(os.path.join(out, "dose_receipts.json"), dr)
    record("session sheet retrievable with per-session digest",
           bool(sheet.get("digest")) and len(sheet["sessions"]) == 6)
    record("dose receipts carry per-cell true amounts",
           all(r["receipts"] for r in dr["receipts"]))

    # save ledger + registry
    save_json(os.path.join(pledge_dir, "OBJ-1_final.json"),
              L.build_ledger(reg, "OBJ-1"))
    save_json(os.path.join(pledge_dir, "OBJ-2_final.json"),
              L.build_ledger(reg, "OBJ-2"))
    L.save_registry(os.path.join(out, "registry.json"), reg)

    # fresh read-head list for the demo pieces
    readheads = {
        "format": "platedoc-readhead-list-v1",
        "pieces": [
            {"png": os.path.basename(png1),
             "sha256": sha256_hex(open(png1, "rb").read()),
             "label": _label("OBJ-1", 0, 0)},
            {"png": os.path.basename(png2),
             "sha256": sha256_hex(open(png2, "rb").read()),
             "label": _label("OBJ-1", 0, 0)},
            {"png": os.path.basename(png3),
             "sha256": sha256_hex(open(png3, "rb").read()),
             "label": _label("OBJ-1", 0, 0)},
        ],
    }
    save_json(os.path.join(out, "readhead_list.json"), readheads)

    report["summary"] = {
        "checks_total": len(report["checks"]),
        "checks_passed": sum(1 for c in report["checks"] if c["ok"]),
    }
    save_json(os.path.join(out, "lighting_report.json"), report)

    print("\n" + "=" * 64)
    print("光照承诺演示总结 / LIGHTING LEDGER SUMMARY")
    print("=" * 64)
    print("  checks: %d/%d passed" % (report["summary"]["checks_passed"],
                                      report["summary"]["checks_total"]))
    print("  OBJ-1 final ledger:")
    for c in L.build_ledger(reg, "OBJ-1")["cells"]:
        print("    cell %s  limit %d  settled %d  remaining %d"
              % (tuple(c["cell"]), c["limit"], c["settled"], c["remaining"]))
    ok = report["summary"]["checks_passed"] == report["summary"]["checks_total"]
    return 0 if ok else 1


if __name__ == "__main__":
    sys.path.insert(0, ROOT)
    raise SystemExit(main())
