#!/usr/bin/env python3
"""Self-checking test suite for the double-sided card feature (no external deps).

    python3 test_cards.py

Covers the brief's acceptance points:

  * both faces of one physical sheet -> `paired`, stocked once;
  * same edition but different printed serial (different sheets) -> unpaired;
  * back shot twice (duplicate side) -> unpaired;
  * faces from two different editions -> unpaired;
  * reissue redirects an edition's back; old ticket fails, original passes;
  * temporary clerk scoped to another bag -> not authorized, bag pending;
  * serial-less witness clip: good passes; opened / auto-continued after an
    interruption / mid-handover are all rejected;
  * off-master re-crop refused;
  * reversed scan order still pairs front/back correctly;
  * two question types both exist and are distinguished.
"""
import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from platedoc import cards, cardface, receiving, witness

FAILED = []
SEED = bytes.fromhex(
    "5e11ad0000000000000000000000000000000000000000000000000000a11e5e")


def check(name, cond, detail=""):
    print("[%s] %s %s" % ("ok" if cond else "FAIL", name, detail))
    if not cond:
        FAILED.append(name)


def _entries(editions=(0, 1), qtypes=(cardface.QTYPE_ANGLE,
                                     cardface.QTYPE_SHAPE)):
    return [{"comp": 0, "edition": e, "qtype": q}
            for e in editions for q in qtypes]


def _master(comp, edition, qtype, serial, front=None, back=None):
    f, b, _ = cardface.cut_master_card(comp, edition, qtype, serial)
    sf = cards.make_scan(f, **(front or {}))
    sb = cards.make_scan(b, **(back or {}))
    return {"front": sf, "back": sb}


def _scans(pair, order=("front", "back")):
    return [{"scan_id": o, "img": pair[o]} for o in order]


# ---------------------------------------------------------------------------
def test_credential_codec():
    for serial, side, qtype in [(0, 0, 0), (0xFFFF, 1, 1), (0x1234, 0, 1),
                               (1, 1, 0), (0, 1, 0)]:
        payload = cardface.encode_credential(serial, side, qtype)
        comp, ed, tile = cardface.cred_tile_args(payload)
        # inverse
        back = ((ed & 0x3F) << 12) | (tile & 0xFFF)
        serial2 = (back >> 2) & 0xFFFF
        side2 = (back >> 1) & 1
        qtype2 = back & 1
        ok = (comp == cardface.SERIAL_COMP and serial2 == serial
              and side2 == side and qtype2 == qtype)
        check("credential codec %04x/%d/%d" % (serial, side, qtype), ok)


def test_paper_relation_geometry():
    # back master rect must be the mirror of the front, and the credential
    # block must lie inside both and off every protected patch
    fr = cardface.MASTER_RECT
    br = cardface.BACK_MASTER_RECT
    mirror_ok = cardface.mirror_rect(fr) == br
    check("back master rect is the mirrored front", mirror_ok, str(br))
    cb = cardface.CRED_BLOCK_FRONT
    cbb = cardface.CRED_BLOCK_BACK
    inside_front = fr[0] // cardface.BLOCK <= cb[0] <= (fr[2] // cardface.BLOCK - 1) \
        and fr[1] // cardface.BLOCK <= cb[1] <= (fr[3] // cardface.BLOCK - 1)
    inside_back = br[0] // cardface.BLOCK <= cbb[0] <= (br[2] // cardface.BLOCK - 1) \
        and br[1] // cardface.BLOCK <= cbb[1] <= (br[3] // cardface.BLOCK - 1)
    check("front credential block inside front master rect", inside_front,
          "front=%s" % inside_front)
    check("back credential block inside back master rect", inside_back,
          "back=%s" % inside_back)
    check("credential blocks are a horizontal mirror pair",
          cbb == (cardface.GRID_COLS - 1 - cb[0], cb[1]),
          "%s vs %s" % (cb, cbb))
    from platedoc import layout
    from platedoc.content import DEFAULT_PROTECTED_RECTS
    blocked = layout.protected_block_set(DEFAULT_PROTECTED_RECTS, 1)
    check("credential blocks clear of protected patches",
          cb not in blocked and cbb not in blocked)


def test_face_design_distinct():
    fimg, _ = cardface.render_design_face(0, 0, cardface.SIDE_FRONT,
                                          cardface.QTYPE_ANGLE)
    bimg, _ = cardface.render_design_face(0, 0, cardface.SIDE_BACK,
                                          cardface.QTYPE_ANGLE)
    # front vs back faces differ (ruler vs practice grid)
    diff = sum(1 for y in range(0, 704, 17) for x in range(0, 1248, 17)
               if fimg.pixels[y][x] != bimg.pixels[y][x])
    check("front and back design faces differ", diff > 200, "diff=%d" % diff)
    # two question types differ on the back
    ba, _ = cardface.render_design_face(0, 0, cardface.SIDE_BACK,
                                        cardface.QTYPE_ANGLE)
    bb, _ = cardface.render_design_face(0, 0, cardface.SIDE_BACK,
                                        cardface.QTYPE_SHAPE)
    qdiff = sum(1 for y in range(0, 992, 9) for x in range(0, 1248, 9)
                if ba.pixels[y][x] != bb.pixels[y][x])
    check("two question types differ on the back", qdiff > 10,
          "qdiff=%d" % qdiff)


def test_manifest_signature():
    iss = cards.build_issuance(_entries(), SEED)
    man = iss["manifest"]
    check("card manifest verifies",
          cards.verify_manifest(man, iss["signature_hex"]))
    tampered = json.loads(json.dumps(man))
    did = sorted(tampered["designs"])[0]
    tampered["designs"][did]["edition"] = 99
    check("tampered card manifest rejected",
          not cards.verify_manifest(tampered, iss["signature_hex"]))
    # determinism of plate hashes
    iss2 = cards.build_issuance(_entries(), SEED)
    same = all(iss["designs"][d]["front_plate_sha256"]
               == iss2["designs"][d]["front_plate_sha256"]
               and iss["designs"][d]["back_plate_sha256"]
               == iss2["designs"][d]["back_plate_sha256"]
               for d in iss["designs"])
    check("card plate hashes are deterministic", same)


def test_legit_pair_stocked():
    man = cards.build_issuance(_entries(), SEED)["manifest"]
    pair = _master(0, 0, cardface.QTYPE_SHAPE, 0x1234,
                   front={"rotation": 1, "factor": 2, "quant_bits": 4},
                   back={"rotation": 2, "factor": 1, "quant_bits": 8})
    r = cards.pair_and_verify(_scans(pair), man)
    check("legit one sheet -> paired", r["status"] == "paired", r["status"])
    check("legit one sheet -> same_sheet", r["same_sheet"])
    check("legit one sheet -> design c0_e0_q1",
          r["design_id"] == "c0_e0_q1", str(r.get("design_id")))
    # receiving stocks it once
    inv = receiving.Inventory()
    room = receiving.ReceiveRoom(man, inv)
    bag = receiving.make_bag("bagA", {"comp": 0, "edition": 0,
                                      "qtype": cardface.QTYPE_SHAPE},
                             _scans(pair), received_at=100)
    res = room.receive(bag, {"holder": "clerkA", "scope": {"bagA"}}, now=100)
    check("legit receive -> stocked once",
          res["status"] == "stocked" and res["committed"]
          and inv.is_stocked("bagA"))
    # a receiver cannot stock the SAME bag twice (already committed)
    n_before = len(inv.stock)
    room.receive(bag, {"holder": "clerkA", "scope": {"bagA"}}, now=101)
    check("restocking the same bag keeps one stock entry",
          len(inv.stock) == n_before)


def test_reversed_order():
    man = cards.build_issuance(_entries(), SEED)["manifest"]
    pair = _master(0, 0, cardface.QTYPE_SHAPE, 0x2222,
                   front={"rotation": 3, "factor": 1},
                   back={"rotation": 2, "factor": 3, "quant_bits": 3})
    r = cards.pair_and_verify(_scans(pair, order=("back", "front")), man)
    check("reversed scan order still pairs", r["status"] == "paired",
          r["status"])
    check("reversed order resolves front/back correctly",
          r["front"]["scan_id"] == "front" and r["back"]["scan_id"] == "back")


def test_other_sheet_same_edition():
    man = cards.build_issuance(_entries(), SEED)["manifest"]
    a = _master(0, 0, cardface.QTYPE_SHAPE, 0x1234)
    b = _master(0, 0, cardface.QTYPE_SHAPE, 0x9999)   # same edition, other sheet
    r = cards.pair_and_verify(
        [{"scan_id": "fa", "img": a["front"]},
         {"scan_id": "bb", "img": b["back"]}], man)
    check("same-edition other-sheet -> unpaired",
          not r["paired"] and r["status"] == "unpaired_evidence", r["status"])
    check("other-sheet names the serial mismatch",
          any("serial" in x for x in r["reasons"]))


def test_duplicate_side():
    man = cards.build_issuance(_entries(), SEED)["manifest"]
    a = _master(0, 0, cardface.QTYPE_SHAPE, 0x1234)
    # back shot twice (the brief: "乙卡背面也常被多拍一遍")
    r = cards.pair_and_verify(
        [{"scan_id": "b1", "img": a["back"]},
         {"scan_id": "b2", "img": a["back"]}], man)
    check("duplicate back -> unpaired",
          not r["paired"] and r["status"] == "unpaired_evidence", r["status"])
    check("duplicate side names duplicate",
          any("duplicate" in x for x in r["reasons"]))


def test_different_editions():
    man = cards.build_issuance(_entries(), SEED)["manifest"]
    a = _master(0, 0, cardface.QTYPE_SHAPE, 0x1234)
    b = _master(0, 1, cardface.QTYPE_SHAPE, 0x1234)   # edition 1, same serial
    r = cards.pair_and_verify(
        [{"scan_id": "fa", "img": a["front"]},
         {"scan_id": "bb", "img": b["back"]}], man)
    check("different editions -> unpaired",
          not r["paired"] and r["status"] == "unpaired_evidence", r["status"])


def test_qtype_mismatch():
    man = cards.build_issuance(_entries(), SEED)["manifest"]
    a = _master(0, 0, cardface.QTYPE_ANGLE, 0x1234)
    b = _master(0, 0, cardface.QTYPE_SHAPE, 0x1234)
    r = cards.pair_and_verify(
        [{"scan_id": "fa", "img": a["front"]},
         {"scan_id": "bb", "img": b["back"]}], man)
    check("qtype mismatch -> unpaired",
          not r["paired"] and r["status"] == "unpaired_evidence", r["status"])


def test_off_master_crop():
    man = cards.build_issuance(_entries(), SEED)["manifest"]
    f, b, _ = cardface.cut_master_card(0, 0, cardface.QTYPE_SHAPE, 0x1234)
    off = None
    # re-crop the full front design at a different (non-master) rect
    fimg, _ = cardface.render_design_face(0, 0, cardface.SIDE_FRONT,
                                          cardface.QTYPE_SHAPE)
    off = fimg.crop(320, 256, 800, 736)
    cardface.stamp_credential_at(
        off, cardface.local_cred_block((320, 256, 800, 736),
                                       cardface.SIDE_FRONT),
        0x1234, cardface.SIDE_FRONT, cardface.QTYPE_SHAPE)
    r = cards.pair_and_verify(
        [{"scan_id": "fo", "img": off},
         {"scan_id": "b", "img": cards.make_scan(b)}], man)
    check("off-master re-crop -> unpaired",
          not r["paired"] and r["status"] == "unpaired_evidence", r["status"])
    check("off-master names source-region mismatch",
          any("master rect" in x or "source region" in x for x in r["reasons"]))


def test_witness_clip():
    man = cards.build_issuance(_entries(), SEED)["manifest"]
    pair = _master(0, 0, cardface.QTYPE_ANGLE, 0)   # serial 0 -> witness mode
    base = witness.make_clip("clip1", "sess1", "c0_e0_q0", "bagC",
                             [{"side": 0, "order": 1, "observer": "a", "t": 10},
                              {"side": 1, "order": 2, "observer": "b", "t": 20}])
    r = cards.pair_and_verify(_scans(pair), man, witness=base)
    check("witness good -> paired", r["status"] == "paired", r["status"])
    cases = {
        "opened": dict(base, clip_opened=True),
        "auto-continue": dict(base, interrupted=True,
                              continued_after_interrupt=True),
        "mid-handover": dict(base, handover={"to_at": 15}),
        "unsealed": dict(base, sealed_at_start=False),
        "wrong-design": dict(base, design_id="c0_e1_q0"),
        "out-of-order": dict(base, observations=[
            {"side": 1, "order": 1, "observer": "a", "t": 10},
            {"side": 0, "order": 2, "observer": "b", "t": 20}]),
    }
    for name, cert in cases.items():
        r = cards.pair_and_verify(_scans(pair), man, witness=cert)
        check("witness %s rejected" % name,
              not r["paired"] and r["status"] == "unpaired_evidence",
              r["status"])
    # serial-less WITHOUT a witness must not pair
    r = cards.pair_and_verify(_scans(pair), man)
    check("serial-less without witness -> unpaired",
          not r["paired"], r["status"])
    # and through the receiving room: witness stocks, no witness stays pending
    inv = receiving.Inventory()
    room = receiving.ReceiveRoom(man, inv)
    bag = receiving.make_bag("bagC", {"comp": 0, "edition": 0,
                                      "qtype": cardface.QTYPE_ANGLE},
                             _scans(pair), witness=base, received_at=100)
    res = room.receive(bag, {"holder": "clerkC", "scope": {"bagC"}}, now=100)
    check("witness bag stocked once", res["committed"])
    inv2 = receiving.Inventory()
    room2 = receiving.ReceiveRoom(man, inv2)
    res = room2.receive(
        receiving.make_bag("bagC", {"comp": 0, "edition": 0,
                                    "qtype": cardface.QTYPE_ANGLE},
                           _scans(pair), received_at=100),
        {"holder": "clerkC", "scope": {"bagC"}}, now=100)
    check("serial-less bag without witness stays pending",
          not res["committed"] and "bagC" in inv2.pending)


def test_reissue_ticket_stale():
    man = cards.build_issuance(_entries(), SEED)["manifest"]
    pair = _master(0, 0, cardface.QTYPE_SHAPE, 0x1234)
    inv = receiving.Inventory()
    room = receiving.ReceiveRoom(man, inv)
    res = room.receive(
        receiving.make_bag("bagA", {"comp": 0, "edition": 0,
                                    "qtype": cardface.QTYPE_SHAPE},
                           _scans(pair), received_at=100),
        {"holder": "clerkA", "scope": {"bagA"}}, now=100)
    ticket = res["ticket"]
    check("ticket valid on original", cards.verify_ticket(ticket, man)[0])
    # reissue: redirect edition 0's back to q0 only (drop c0_e0_q1)
    entries2 = [{"comp": 0, "edition": 0, "qtype": cardface.QTYPE_ANGLE},
                {"comp": 0, "edition": 1, "qtype": cardface.QTYPE_ANGLE},
                {"comp": 0, "edition": 1, "qtype": cardface.QTYPE_SHAPE}]
    man2 = cards.build_issuance(entries2, SEED)["manifest"]
    ok, why = cards.verify_ticket(ticket, man2)
    check("old ticket fails after reissue", not ok, why)
    # restoring the original plates makes the old ticket verify again
    check("old ticket ok on restored original",
          cards.verify_ticket(ticket, man)[0])


def test_authorization_scope():
    man = cards.build_issuance(_entries(), SEED)["manifest"]
    pair = _master(0, 0, cardface.QTYPE_SHAPE, 0x1234)
    scans = _scans(pair)
    # temp clerk only authorized for bagB -> bagA stays pending
    inv = receiving.Inventory()
    room = receiving.ReceiveRoom(man, inv)
    res = room.receive(
        receiving.make_bag("bagA", {"comp": 0, "edition": 0,
                                    "qtype": cardface.QTYPE_SHAPE},
                           scans, received_at=100),
        {"holder": "tempClerk", "scope": {"bagB"}}, now=100)
    check("temp clerk other-bag -> not_authorized",
          res["status"] == "not_authorized" and not res["committed"])
    check("temp clerk leaves bag in pending column",
          "bagA" in inv.pending and not inv.is_stocked("bagA"))
    # delegate with a valid duty certificate can receive
    cert = receiving.duty_certificate("delegate1", ["bagA"], 50, 200,
                                      delegator="clerkA")
    inv2 = receiving.Inventory()
    room2 = receiving.ReceiveRoom(man, inv2)
    res = room2.receive(
        receiving.make_bag("bagA", {"comp": 0, "edition": 0,
                                    "qtype": cardface.QTYPE_SHAPE},
                           scans, duty=cert, received_at=100),
        {"holder": "delegate1", "scope": {"bagA"}, "delegate": True}, now=100)
    check("delegate with valid duty cert -> stocked", res["committed"])
    # expired duty certificate is refused
    res = room2.receive(
        receiving.make_bag("bagA", {"comp": 0, "edition": 0,
                                    "qtype": cardface.QTYPE_SHAPE},
                           scans, duty=cert, received_at=500),
        {"holder": "delegate1", "scope": {"bagA"}, "delegate": True}, now=500)
    check("expired duty cert -> not_authorized",
          res["status"] == "not_authorized" and not res["committed"])


def test_wrong_bag_order():
    man = cards.build_issuance(_entries(), SEED)["manifest"]
    pair = _master(0, 0, cardface.QTYPE_SHAPE, 0x1234)
    inv = receiving.Inventory()
    room = receiving.ReceiveRoom(man, inv)
    # bag wants edition 1 but the card is edition 0
    res = room.receive(
        receiving.make_bag("bagA", {"comp": 0, "edition": 1,
                                    "qtype": cardface.QTYPE_SHAPE},
                           _scans(pair), received_at=100),
        {"holder": "clerkA", "scope": {"bagA"}}, now=100)
    check("wrong bag order -> wrong_variant, not stocked",
          res["status"] == "wrong_variant" and not res["committed"])
    # qtype '*' order accepts the actual qtype
    res = room.receive(
        receiving.make_bag("bagA", {"comp": 0, "edition": 0, "qtype": None},
                           _scans(pair), received_at=100),
        {"holder": "clerkA", "scope": {"bagA"}}, now=100)
    check("qtype-any bag order accepts actual qtype", res["committed"])


def test_inspection_failed():
    man = cards.build_issuance(_entries(), SEED)["manifest"]
    pair = _master(0, 0, cardface.QTYPE_SHAPE, 0x1234)
    inv = receiving.Inventory()
    room = receiving.ReceiveRoom(man, inv)
    bag = receiving.make_bag("bagA", {"comp": 0, "edition": 0,
                                      "qtype": cardface.QTYPE_SHAPE},
                             _scans(pair), received_at=100)
    bag["inspection"] = "failed"
    res = room.receive(bag, {"holder": "clerkA", "scope": {"bagA"}}, now=100)
    check("inspection failed -> not stocked",
          res["status"] == "inspection_failed" and not res["committed"])


def test_entrypoints():
    here = os.path.dirname(os.path.abspath(__file__))
    with tempfile.TemporaryDirectory() as d:
        cards_dir = os.path.join(d, "cards")
        card_dir = os.path.join(d, "card")
        recv_dir = os.path.join(d, "recv")
        subprocess.check_call([sys.executable, "card_issue.py", "--out",
                               cards_dir, "--editions", "0"],
                              cwd=here, stdout=subprocess.DEVNULL)
        subprocess.check_call([sys.executable, "card_scan.py", "--issuance",
                               cards_dir, "--out", card_dir, "--design",
                               "c0_e0_q1"], cwd=here,
                              stdout=subprocess.DEVNULL)
        subprocess.check_call([sys.executable, "card_receive.py", "--issuance",
                               cards_dir, "--scan-sheet",
                               os.path.join(card_dir, "scan_sheet.json"),
                               "--out", recv_dir, "--bag", "bagA", "--want",
                               "c0:0:1", "--receiver", "clerkA",
                               "--receiver-scope", "bagA"], cwd=here,
                              stdout=subprocess.DEVNULL)
        rep = json.load(open(os.path.join(recv_dir, "receiving_report.json")))
        check("entry points: card stocked via CLIs",
              rep["result"]["status"] == "stocked"
              and rep["receipt"]["ticket"]["design_id"] == "c0_e0_q1")
        check("entry points: manifest signature valid",
              rep["manifest_signature_valid"])
        # temp clerk path exits non-zero and stays pending
        rc = subprocess.call([sys.executable, "card_receive.py", "--issuance",
                              cards_dir, "--scan-sheet",
                              os.path.join(card_dir, "scan_sheet.json"),
                              "--out", recv_dir, "--bag", "bagA", "--want",
                              "c0:0:1", "--receiver", "tempClerk",
                              "--receiver-scope", "bagB"], cwd=here,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        rep = json.load(open(os.path.join(recv_dir, "receiving_report.json")))
        check("entry points: temp clerk refused (exit!=0, pending)",
              rc != 0 and rep["result"]["status"] == "not_authorized"
              and "bagA" in rep["inventory"]["pending"])


def main():
    test_credential_codec()
    test_paper_relation_geometry()
    test_face_design_distinct()
    test_manifest_signature()
    test_legit_pair_stocked()
    test_reversed_order()
    test_other_sheet_same_edition()
    test_duplicate_side()
    test_different_editions()
    test_qtype_mismatch()
    test_off_master_crop()
    test_witness_clip()
    test_reissue_ticket_stale()
    test_authorization_scope()
    test_wrong_bag_order()
    test_inspection_failed()
    test_entrypoints()
    print("\n" + ("ALL CARD TESTS PASSED" if not FAILED
                  else "FAILURES: %s" % FAILED))
    return 0 if not FAILED else 1


if __name__ == "__main__":
    raise SystemExit(main())
