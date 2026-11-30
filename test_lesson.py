#!/usr/bin/env python3
"""Self-checking tests for the classroom symbol+warning delivery subsystem
(platedoc.symbol / platedoc.lesson).  No external deps.

    python3 test_lesson.py
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from platedoc import symbol, lesson
from platedoc.pngcodec import read_png
from platedoc.iohelp import load_json

FAILED = []


def check(name, cond, detail=""):
    print("[%s] %s %s" % ("ok" if cond else "FAIL", name, detail))
    if not cond:
        FAILED.append(name)


def _order():
    built = symbol.build_publication_order([{"comp": 0, "edition": 0}],
                                           b"\x11" * 32)
    return built["order"], built["signature_hex"]


def test_order_binding():
    order, sig = _order()
    check("publication order verifies", symbol.verify_order(order, sig))
    # tampering the note breaks the signature
    bad = json.loads(json.dumps(order))
    bad["editions"]["c0_e0"]["warning_text"] += "!"
    check("tampered note rejected", not symbol.verify_order(bad, sig))
    auth = order["editions"]["c0_e0"]["warning_text"]
    old = symbol.old_near_synonym(0, 0)
    check("old note differs from authorised note", auth != old)
    check("old note is a mere near-synonym (混同 vs 混淆)",
          "混同" in auth and "混淆" in old)


def test_co_visible_delivery():
    order, sig = _order()
    d = tempfile.mkdtemp()
    a = lesson.build_artifact(d, 1, order, sig, "out/issuance", "c0_e0",
                              columns=4, rows=12)
    v = lesson.verify_artifact(a, d)
    check("4-col wide screen: figure+warning co-visible", v["co_visible"]
          and v["ok"])
    check("co-visible artifact recovers locked edition from pixels",
          v["edition_match"])
    check("co-visible artifact recovers use-image region",
          v["region_recovered"] is not None)
    check("blue symbol present in figure pixels", v["blue_symbol_pixels"] > 200)


def test_warning_spill_not_deliverable():
    order, sig = _order()
    d = tempfile.mkdtemp()
    a = lesson.build_artifact(d, 2, order, sig, "out/issuance", "c0_e0",
                              columns=3, rows=12)
    v = lesson.verify_artifact(a, d)
    p1 = read_png(os.path.join(d, a["pages"][0]["png"]))
    check("base 3-col layout does not claim co-visibility",
          not a["layout"]["co_visible"])
    check("figure clear page still NOT deliverable (warning spilled)",
          (not v["ok"]) and (not v["co_visible"]))
    check("honest output exposes only the figure on page 1",
          a["pages"][0]["warning_bbox"] is None
          and a["pages"][0]["figure_bbox"] is not None)
    check("warning actually lives on a second page",
          len(a["pages"]) == 2 and a["pages"][1]["warning_bbox"] is not None
          and a["pages"][1]["figure_bbox"] is None)


def test_legal_relayout_gate():
    order, sig = _order()
    # at 3 columns the base spills, but a shrink re-layout *does* fit
    text = order["editions"]["c0_e0"]["warning_text"]
    base = lesson.compute_layout(text, 3, 12)
    lay, rel = lesson.plan_layout(text, 3, 12)
    check("at 3 cols the honest base spills", not base["fit"])
    check("a legal re-layout exists at 3x12", lay["fit"] and rel["applied"])
    check("re-layout records a shrink (version-preserving)", rel["shrink"] >= 1)

    out = tempfile.mkdtemp()
    sess = lesson.new_session("out/issuance", roster=["s"])
    sess["_out"] = out
    lesson.add_lesson(sess, 3, order, sig, "c0_e0", columns=3, rows=12)
    # honest base exposes figure only
    base_art = lesson.build_artifact(out, 3, order, sig, "out/issuance",
                                     "c0_e0", columns=3, rows=12)
    bv = lesson.verify_artifact(base_art, out)
    check("at 3x12 the honest base is not deliverable", not bv["ok"])
    r = lesson.claim(sess, "s", 3, out)
    check("claim only delivers after the legal re-layout actually succeeds",
          r["ok"] and r["relayout"]["applied"])
    check("re-layout result is truly co-visible",
          r["verify"]["co_visible"])
    check("lesson is marked taught only after success", 3 in sess["taught"])

    # a screen where no legal re-layout fits -> never delivered / taught
    out2 = tempfile.mkdtemp()
    sess2 = lesson.new_session("out/issuance", roster=["s"])
    sess2["_out"] = out2
    lesson.add_lesson(sess2, 4, order, sig, "c0_e0", columns=4, rows=8)
    check("4x8 has no legal re-layout",
          not lesson.plan_layout(text, 4, 8)[0]["fit"])
    r2 = lesson.claim(sess2, "s", 4, out2)
    check("impossible screen stays pending (not delivered)",
          (not r2["ok"]) and r2["status"] == "pending_relayout")
    check("impossible screen is NOT reported taught",
          len(sess2["taught"]) == 0)


def test_changed_record_refused():
    order, sig = _order()
    old = symbol.build_old_order([{"comp": 0, "edition": 0}], b"\x22" * 32)
    out = tempfile.mkdtemp()
    sess = lesson.new_session("out/issuance", roster=["s"])
    sess["_out"] = out
    lesson.add_lesson(sess, 7, order, sig, "c0_e0", columns=4, rows=12)
    ok1 = lesson.claim(sess, "s", 7, out)
    check("baseline claim succeeds", ok1["ok"])
    # change only the record to the old near-synonym
    lesson.set_publication_record(sess, 7, old["order"],
                                  old["signature_hex"])
    r2 = lesson.claim(sess, "s", 7, out)
    check("swapping note to old near-synonym + changing record -> refused",
          (not r2["ok"]) and r2["status"] == "refused")
    # retrieving the earlier delivered artifact still works
    ret = lesson.retrieve(sess, "s", 7)
    check("previously issued figure still retrievable", ret["ok"])
    check("retrieved artifact carries the authorised note",
          ret["artifact"]["warning_text"]
          == order["editions"]["c0_e0"]["warning_text"])
    # restore -> delivery works again
    lesson.restore_publication_record(sess, 7)
    r3 = lesson.claim(sess, "s", 7, out)
    check("restoring the compliant record restores claim", r3["ok"])


def test_offline_artifact_is_self_contained():
    order, sig = _order()
    d = tempfile.mkdtemp()
    a = lesson.build_artifact(d, 1, order, sig, "out/issuance", "c0_e0",
                              columns=4, rows=12)
    art = load_json(os.path.join(d, "artifact.json"))
    check("artifact embeds the signed order + signature",
          art["order"] is not None and bool(art["order_sig"]))
    check("artifact locks edition + use-image region",
          art["locked"]["edition"] == 0
          and art["locked"]["use_image_region"] is not None)
    v = lesson.verify_artifact(art, d)
    check("offline verify succeeds from the artifact alone", v["ok"])
    # the old near-synonym cannot be substituted into the artifact
    bad = json.loads(json.dumps(art))
    bad["warning_text"] = symbol.old_near_synonym(0, 0)
    vb = lesson.verify_artifact(bad, d)
    check("old near-synonym note in artifact is rejected",
          not vb["ok"] and any("near-synonym" in x for x in vb["reasons"]))


def test_locked_block_and_separate():
    order, sig = _order()
    d = tempfile.mkdtemp()
    lb = lesson.locked_block_artifact(d, 1, order, sig, "out/issuance",
                                      "c0_e0", screen_columns=4,
                                      screen_rows=12)
    check("locked block fits the actual 4x12 screen",
          lb["block"]["fits_screen"]
          and lesson.verify_artifact(lb, d)["ok"])
    d2 = tempfile.mkdtemp()
    lb2 = lesson.locked_block_artifact(d2, 2, order, sig, "out/issuance",
                                       "c0_e0", screen_columns=4,
                                       screen_rows=6)
    check("locked block too tall for a 4x6 screen is flagged",
          not lb2["block"]["fits_screen"])

    d3 = tempfile.mkdtemp()
    combo = lesson.separate_pieces(d3, 3, order, sig, "out/issuance", "c0_e0",
                                   columns=4, rows=12)
    vc = lesson.verify_combo(combo, d3)
    check("separate pieces preserve originals + in-edition relationship",
          vc["ok"] and vc["checks"]["in_edition_relationship"]
          and vc["checks"]["figure_region_recovered"])
    check("pre-print check covers every real piece and the co-visible range",
          all(k in vc["checks"] for k in ("figure_is_locked_edition",
                                          "warning_piece_is_authorised_text",
                                          "co_visible_now")))
    d4 = tempfile.mkdtemp()
    combo2 = lesson.separate_pieces(d4, 4, order, sig, "out/issuance",
                                    "c0_e0", columns=4, rows=8)
    vc2 = lesson.verify_combo(combo2, d4)
    check("small local layout reports not-co-visible now",
          not vc2["checks"]["co_visible_now"])


def test_drawn_symbol_and_dual_window():
    entries = [{"comp": 0, "edition": 0}]
    store = tempfile.mkdtemp()
    info = lesson.ingest_drawn_symbol(store, b"\x66" * 32, entries)
    check("hand-drawn symbol registers a real artwork hash",
          len(info["artwork_sha256"]) == 64)
    check("receiver verifies the drawing by recomputed hash",
          lesson.verify_drawn(info["png"], info)["ok"])
    # a different drawing fails the hash check
    other = os.path.join(store, "other.png")
    img = symbol.draw_hand_symbol()
    img.pixels[0][0] = (0, 0, 0)
    symbol_img_bytes = symbol._png_bytes(img)
    with open(other, "wb") as f:
        f.write(symbol_img_bytes)
    check("a tampered drawing fails the hash check",
          not lesson.verify_drawn(other, info)["ok"])

    order = info["order"]
    out = tempfile.mkdtemp()
    sess = lesson.new_session("out/issuance", roster=["s"])
    sess["_out"] = out
    lesson.add_lesson(sess, 30, order, info["sig"], "c0_e0", columns=4,
                      rows=12)
    r = lesson.claim_drawn(sess, "s", 30, out, info)
    check("drawn symbol + note claimed as a lesson", r["ok"])

    out2 = tempfile.mkdtemp()
    dw = lesson.dual_window_lesson(out2, 20, order, info["sig"],
                                   "out/issuance", qualifications={"c0_e0": "A"},
                                   columns=4, rows=12)
    check("dual-window lesson deliverable", dw["plan"][
        "all_windows_deliverable"])
    sess2 = lesson.new_session("out/issuance", roster=["s"])
    sess2["_out"] = out2
    lesson.add_dual_lesson(sess2, 20, dw)
    cd = lesson.claim_dual_window(sess2, "s", 20, out2)
    check("dual-window lesson claimed by lesson number", cd["ok"]
          and cd["lesson_no"] == 20)


def test_roster_and_rotation():
    order, sig = _order()
    out = tempfile.mkdtemp()
    sess = lesson.new_session("out/issuance", roster=["s"])
    sess["_out"] = out
    lesson.add_lesson(sess, 1, order, sig, "c0_e0", columns=4, rows=12)
    r = lesson.claim(sess, "stranger", 1, out)
    check("unregistered student cannot claim", not r["ok"]
          and r["status"] == "refused")
    # rotation swaps visible columns/rows on the actual screen
    rot = lesson.compute_layout(order["editions"]["c0_e0"]["warning_text"],
                                columns=8, rows=7, rotation=1)
    check("rotation swaps the visible columns/rows", rot["columns"] == 7
          and rot["rows"] == 8)
    r2 = lesson.claim(sess, "s", 1, out)
    check("registered student claims by lesson number", r2["ok"])


def main():
    test_order_binding()
    test_co_visible_delivery()
    test_warning_spill_not_deliverable()
    test_legal_relayout_gate()
    test_changed_record_refused()
    test_offline_artifact_is_self_contained()
    test_locked_block_and_separate()
    test_drawn_symbol_and_dual_window()
    test_roster_and_rotation()
    print("\n" + ("ALL LESSON TESTS PASSED" if not FAILED
                  else "FAILURES: %s" % FAILED))
    return 0 if not FAILED else 1


if __name__ == "__main__":
    raise SystemExit(main())
