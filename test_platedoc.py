#!/usr/bin/env python3
"""Self-checking test suite for PlateDoc (no external deps).

    python3 test_platedoc.py
"""
import json
import os
import random
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from platedoc import pngcodec, ed25519, mark, detect, content, layout, issue, \
    verifylib
from platedoc import zones, witness, faceproof, usereg, bench
from platedoc.pngcodec import Image, read_png, write_png
from platedoc.transforms import crop, transform_piece, rotate_k, scale_nn, \
    quantize, flip_lr
from platedoc.common import BLOCK, MARK_K, MARK_CELL, crc16, linf
from platedoc.iohelp import protected_colour_guard

FAILED = []


def check(name, cond, detail=""):
    status = "ok" if cond else "FAIL"
    print("[%s] %s %s" % (status, name, detail))
    if not cond:
        FAILED.append(name)


# ---------------------------------------------------------------------------
def test_codec():
    img = Image(37, 23, [[(x * 7 % 256, y * 9 % 256, (x + y) % 256)
                          for x in range(37)] for y in range(23)])
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "t.png")
        write_png(p, img)
        back = read_png(p)
        same = all(img.pixels[y][x] == back.pixels[y][x]
                   for y in range(23) for x in range(37))
        check("codec round-trip (exact RGB)", same and back.width == 37)
        # chunk audit
        data = open(p, "rb").read()
        pos, chunks = 8, []
        while pos < len(data):
            (ln,) = struct.unpack(">I", data[pos:pos + 4])
            ct = data[pos + 4:pos + 8].decode()
            chunks.append(ct)
            pos += 12 + ln
            if ct == "IEND":
                break
        check("codec writes only IHDR/IDAT/IEND", chunks == ["IHDR", "IDAT",
                                                             "IEND"], str(chunks))
    # read a libpng/palette/interlace image if ImageMagick present
    try:
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "g.png")
            subprocess.check_call(["convert", "-size", "31x17",
                                   "gradient:red-blue", "-interlace", "PNG", p],
                                  stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
            g = read_png(p)
            check("codec reads Adam7 interlaced PNG", g.width == 31
                  and g.height == 17)
    except (FileNotFoundError, subprocess.CalledProcessError):
        print("[skip] ImageMagick not available")


def test_ed25519():
    check("Ed25519 RFC8032 vector", ed25519.selftest())


def test_manifest_signature():
    entries = [{"comp": 0, "edition": e, "title": "x"} for e in range(3)]
    built = layout.build_manifest(entries, b"\x11" * 32)
    check("manifest verifies", layout.verify_manifest(built["manifest"],
                                                      built["signature_hex"]))
    tampered = json.loads(json.dumps(built["manifest"]))
    tampered["compositions"]["0"]["editions"]["0"]["mark_count"] += 1
    check("tampered manifest rejected",
          not layout.verify_manifest(tampered, built["signature_hex"]))


def test_mark_invariance():
    tiles = [(0, 0, 1), (0, 1, 5), (1, 2, 17), (2, 3, 40), (1, 0, 2)]
    W, H = 3 * 120, 2 * 120
    img = Image(W, H, [[(255, 255, 255)] * W for _ in range(H)])
    layout_marks = []
    for i, (c, e, t) in enumerate(tiles):
        col, row = i % 3, i // 3
        bx, by = 20 + col * 120, 20 + row * 120
        tl = mark.render_tile(c, e, t)
        for j in range(len(tl)):
            for k in range(len(tl[j])):
                img.pixels[by + j][bx + k] = tl[j][k]
        layout_marks.append({"tile": t, "edition": e, "comp": c,
                             "block": ((bx - 20) // BLOCK + 0,
                                       (by - 20) // BLOCK + 0)})
    allok = True
    for rot in range(4):
        for fac in (1, 2, 3):
            for qb in (8, 4, 3, 2):
                p = transform_piece(img, rot, fac, qb)
                fs = detect.detect_marks(p)
                got = sorted((f["comp"], f["edition"], f["tile"])
                             for f in fs if f["crc_ok"])
                if got != sorted(tiles):
                    allok = False
    check("mark decode invariant: 4 rot x 3 scale x {8,4,3,2} bits", allok)


def test_mark_below_floor():
    """1-bit merging collapses the 3 anchors -> must not claim false reads."""
    img = Image(200, 200, [[(255, 255, 255)] * 200 for _ in range(200)])
    tl = mark.render_tile(0, 1, 1)
    for j in range(len(tl)):
        for k in range(len(tl[j])):
            img.pixels[20 + j][20 + k] = tl[j][k]
    p = quantize(img, 1)
    fs = detect.detect_marks(p)
    check("1-bit colour merge -> no false attribution",
          all(not f["crc_ok"] for f in fs) or len(fs) == 0)


def test_localisation():
    img, placed, _ = issue.render_edition(1, 2)
    rect = (300, 260, 780, 700)
    piece = crop(img, *rect)
    reg = [tuple(m["block"]) for m in placed]
    lay = {"cell": BLOCK, "marks": [{"tile": i, "block": b}
                                    for i, b in enumerate(reg)]}
    worst = 0
    for rot in range(4):
        for fac in (1, 2):
            for qb in (8, 4, 2):
                p = transform_piece(piece, rot, fac, qb)
                fs = detect.detect_marks(p)
                A, b, info = detect.solve_piece_to_original(fs, lay)
                if A is None:
                    worst = 999
                    continue
                bbox = detect.piece_bbox_in_original(A, b, p.width, p.height)
                err = max(abs(bbox[i] - rect[i]) for i in range(4))
                worst = max(worst, err)
    check("piece localisation exact across transforms", worst <= 1,
          "max_px_err=%d" % worst)


def test_geometry_recurrence():
    """Within a composition, editions are identical except their marks."""
    comp = 0
    a, _ = content.build_plate(comp)
    b, _ = content.build_plate(comp)
    # same geometry+palette: build_plate is edition-independent now
    same = all(a.pixels[y][x] == b.pixels[y][x]
               for y in range(0, a.height, 40)
               for x in range(0, a.width, 40))
    check("same composition renders identically (dup artwork)", same)
    # different composition differs
    c, _ = content.build_plate(1)
    diff = sum(1 for y in range(0, a.height, 40) for x in range(0, a.width, 40)
               if a.pixels[y][x] != c.pixels[y][x])
    check("different composition differs", diff > 100, "diff=%d" % diff)


def test_editions_position_disjoint():
    man_built = layout.build_manifest(
        [{"comp": 0, "edition": e, "title": ""} for e in range(6)],
        b"\x22" * 32)
    m = man_built["manifest"]
    sets = [set(layout.manifest_tiles(m, 0, e).values()) for e in range(6)]
    disjoint = all(not (sets[i] & sets[j])
                   for i in range(6) for j in range(i + 1, 6))
    check("editions of a composition have disjoint mark positions", disjoint)


def test_no_mark_on_protected():
    ok = True
    for rect in content.DEFAULT_PROTECTED_RECTS:
        pass
    for comp in (0, 1, 2):
        for ed in range(4):
            blocks = layout.edition_mark_blocks(comp, ed)
            for (bc, br) in blocks:
                x0, y0 = bc * BLOCK, br * BLOCK
                for (px0, py0, px1, py1) in content.DEFAULT_PROTECTED_RECTS:
                    if not (x0 + BLOCK <= px0 or px1 <= x0 or
                            y0 + BLOCK <= py0 or py1 <= y0):
                        ok = False
    check("no edition mark placed on/near a protected patch", ok)


def test_anti_guess_and_protected():
    built = layout.build_manifest(
        [{"comp": c, "edition": e, "title": ""}
         for c in (0, 1, 2) for e in range(4)], b"\x33" * 32)
    man = built["manifest"]
    spec = layout.layout_spec()
    # protected piece: undecidable, no edition named, gives guidance
    img, placed, _ = issue.render_edition(0, 1)
    px0, py0, px1, py1 = content.DEFAULT_PROTECTED_RECTS[0]
    piece = crop(img, px0 - 24, py0 - 24, px1 + 24, py1 + 24)
    r = verifylib.analyse_piece(piece, man, spec)
    check("protected piece undecidable + needs another sample",
          r["verdict"] == "undecidable" and r["needs_another_sample"])
    check("protected piece names no edition", r["attribution"] == [])
    check("protected piece gives approximate range",
          r.get("approximate_range") is not None)
    check("protected piece names discriminating blocks",
          bool(r.get("discriminating_blocks")))


def test_masking_never_guesses():
    built = layout.build_manifest(
        [{"comp": 0, "edition": e, "title": ""} for e in range(4)],
        b"\x44" * 32)
    man = built["manifest"]
    spec = layout.layout_spec()
    img, placed, _ = issue.render_edition(0, 0)
    rect = (448, 464, 736, 720)
    base = crop(img, *rect)
    covered = [(bc, br) for bc, br in (tuple(m["block"]) for m in placed)
               if rect[0] <= bc * BLOCK and rect[1] <= br * BLOCK
               and (bc + 1) * BLOCK <= rect[2] and (br + 1) * BLOCK <= rect[3]]
    guesses = 0
    flips = 0
    for n in range(len(covered) + 1):
        m2 = [row[:] for row in base.pixels]
        for k in range(n):
            bc, br = covered[k]
            mx, my = bc * BLOCK - rect[0], br * BLOCK - rect[1]
            bg = base.pixels[max(0, my - 2)][max(0, mx - 2)]
            for yy in range(my, my + BLOCK):
                for xx in range(mx, mx + BLOCK):
                    if 0 <= yy < base.height and 0 <= xx < base.width:
                        m2[yy][xx] = bg
        im = Image(base.width, base.height, m2)
        r = verifylib.analyse_piece(im, man, spec)
        if r["marks_valid"] == 0 and r["attribution"]:
            guesses += 1
        if n == len(covered) and r["verdict"] == "undecidable":
            flips += 1
    check("masking never guesses an edition without marks", guesses == 0)
    check("fully masked -> undecidable", flips == 1)


def test_reissue_protected_values():
    rects = [tuple(r) for r in json.load(open(
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "spec_reissue.json")))["protected_rects"]]
    colours = [tuple(c) for c in json.load(open(
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "spec_reissue.json")))["protected_colours"]]
    img, placed, _ = issue.render_edition(0, 0, protected_rects=rects,
                                          protected_colours=colours)
    allowed = set(colours) | {(128, 128, 128)}
    clean = True
    old = [(196, 140, 92), (200, 144, 96), (72, 156, 180), (76, 160, 184)]
    residue = 0
    for (x0, y0, x1, y1) in rects:
        for y in range(y0, y1):
            for x in range(x0, x1):
                px = img.pixels[y][x]
                if px not in allowed:
                    clean = False
                if px in old:
                    residue += 1
    check("reissue holds ONLY new protected values", clean)
    check("reissue has no old-colour residue", residue == 0)


def test_strip_and_verify_via_entrypoints():
    """Full path through issued.py / framer.py / verify.py in a temp dir."""
    here = os.path.dirname(os.path.abspath(__file__))
    with tempfile.TemporaryDirectory() as d:
        iss = os.path.join(d, "iss")
        sw = os.path.join(d, "sw")
        rv = os.path.join(d, "rv")
        subprocess.check_call([sys.executable, "issued.py", "--out", iss,
                               "--editions", "0,1"], cwd=here,
                              stdout=subprocess.DEVNULL)
        subprocess.check_call([sys.executable, "framer.py", "--issuance", iss,
                               "--out", sw], cwd=here,
                              stdout=subprocess.DEVNULL)
        subprocess.check_call([sys.executable, "verify.py", "--issuance", iss,
                               "--sheet", os.path.join(sw, "swap_sheet.json"),
                               "--out", rv, "--reprint"], cwd=here,
                              stdout=subprocess.DEVNULL)
        rep = json.load(open(os.path.join(rv, "review_report.json")))
        verdicts = sorted(p["verdict"] for p in rep["pieces"])
        check("entry points: one attributed + one undecidable",
              verdicts == ["attributed", "undecidable"], str(verdicts))
        att = [p for p in rep["pieces"] if p["verdict"] == "attributed"][0]
        check("entry points: attributed piece has original range",
              att.get("original_range") is not None)
        check("entry points: reprint produced",
              bool(att.get("reprint")))


# ---------------------------------------------------------------------------
# bench / usage-registration tests (正反面与测区)
# ---------------------------------------------------------------------------
def test_zones_and_mirror():
    zs = zones.build_zones()
    measure = [z for z in zs if z["role"] == "measure"]
    observe = [z for z in zs if z["role"] == "observe"]
    check("zone plan: one measure + one mirror observe zone",
          len(measure) == 1 and len(observe) == 1)
    m, o = measure[0], observe[0]
    check("measure zone is 2nd column from binding edge",
          m["column_from_binding"] == 2 and m["rect"][0] == 96)
    check("mirror twin has mirrored orientation (handedness -1)",
          o["frame"]["handedness"] == -1 and m["frame"]["handedness"] == 1)
    check("mirror twin column mirrors about plate centre",
          o["rect"][0] == zones.PLATE_W - m["rect"][2]
          and o["rect"][2] == zones.PLATE_W - m["rect"][0])
    check("front head maps into measure zone",
          zones.zone_at(zs, *zones.map_head("front", [144, 440])) is m)
    check("back head at same hole maps into the mirror observe zone",
          zones.zone_at(zs, *zones.map_head("back", [144, 440])) is o)


def test_witness_roundtrip():
    rects = content.DEFAULT_PROTECTED_RECTS
    blocks = layout.edition_mark_blocks(0, 0, rects)
    sites = witness.witness_sites(0, 0, blocks, rects)
    check("two witness sites registered", len(sites) == 2)
    img, _ = content.build_plate(0)
    witness.plant_witnesses(img, sites)
    ok = True
    for s in sites:
        bx, by = s["block"][0] * 32, s["block"][1] * 32
        x0, y0 = max(0, bx - 16), max(0, by - 16)
        piece = crop(img, x0, y0, min(img.width, bx + 48),
                     min(img.height, by + 48))
        for rot in range(4):
            for fac in (1, 2):
                p = transform_piece(piece, rot, fac, 8)
                ws = witness.read_witnesses(
                    p, arm_lo=8 * fac - 4, arm_hi=16 * fac + 4)
                if len(ws) != 1 or ws[0]["sign"] != 1:
                    ok = False
        m = flip_lr(piece)
        ws = witness.read_witnesses(m)
        if len(ws) != 1 or ws[0]["sign"] != -1:
            ok = False
    check("witness chirality: front across rot/scale, mirrored flips", ok)


def test_witnesses_preserve_protected():
    """不得改动原有辨色块: planting witnesses must not touch protected px."""
    rects = content.DEFAULT_PROTECTED_RECTS
    cols = content.DEFAULT_PROTECTED_COLOURS
    for comp, ed in ((0, 0), (1, 3), (2, 5)):
        blocks = layout.edition_mark_blocks(comp, ed, rects)
        sites = witness.witness_sites(comp, ed, blocks, rects)
        img, placed, _ = issue.render_edition(comp, ed)
        witness.plant_witnesses(img, sites)
        probs = protected_colour_guard(img, rects, cols)
        if probs:
            check("witnesses never touch protected patches (c%de%d)"
                  % (comp, ed), False, str(probs[:1]))
            return
    check("witnesses never touch protected patches", True)


def test_protected_chirality():
    img, _ = content.build_plate(0)
    spec = layout.layout_spec()
    x0, y0, x1, y1 = content.DEFAULT_PROTECTED_RECTS[0]
    piece = crop(img, x0 - 24, y0 - 24, x1 + 24, y1 + 24)
    f = faceproof.protected_chirality(piece, spec)
    b = faceproof.protected_chirality(flip_lr(piece), spec)
    r = faceproof.protected_chirality(rotate_k(piece, 1), spec)
    check("protected patch chirality: front", f and f["face"] == "front")
    check("protected patch chirality: mirrored reads back",
          b and b["face"] == "back")
    check("protected patch chirality: rotation stays front",
          r and r["face"] == "front")


def test_usereg_signature():
    entries = [{"comp": 0, "edition": e, "title": ""} for e in range(2)]
    built = layout.build_manifest(entries, b"\x55" * 32)
    man = built["manifest"]
    lays = [{"comp": 0, "edition": e, "allowed_face": "front",
             "evidence_scheme": "A", "witness_sites": []} for e in range(2)]
    reg = usereg.build_usage_registration(
        lays, man, {"c0_e0": "aa", "c0_e1": "bb"}, b"\x55" * 32)
    ok = usereg.verify_usage_registration(reg["registration"],
                                          reg["signature_hex"], man)
    check("usage registration verifies", ok)
    tampered = json.loads(json.dumps(reg["registration"]))
    tampered["layouts"]["c0_e0"]["allowed_face"] = "back"
    check("tampered registration rejected",
          not usereg.verify_usage_registration(tampered,
                                               reg["signature_hex"], man))
    other = layout.build_manifest(
        [{"comp": 1, "edition": 0, "title": ""}], b"\x55" * 32)["manifest"]
    check("registration bound to its own manifest",
          not usereg.verify_usage_registration(reg["registration"],
                                               reg["signature_hex"], other))


def test_mark_affine_handedness():
    """版次认对不等于测量头接对: marks read on BOTH faces (dihedral
    invariant), but the affine handedness names the face."""
    built = layout.build_manifest(
        [{"comp": 0, "edition": 0, "title": ""}], b"\x66" * 32)
    man = built["manifest"]
    img, placed, _ = issue.render_edition(0, 0)
    piece = crop(img, 448, 464, 736, 720)
    ok = True
    for rot in range(4):
        p = rotate_k(piece, rot)
        r = faceproof.analyse_field(p, [("t", man)])
        ok = ok and r and r["face"] == "front"
        pm = flip_lr(p)
        rm = faceproof.analyse_field(pm, [("t", man)])
        ok = ok and rm and rm["face"] == "back"
        # the edition still reads on the mirrored view (版次认对)
        ok = ok and rm["hits"][0]["edition"] == 0
    check("marks read on both faces; affine handedness names face", ok)


def _bench_runs(tmp):
    """Issue three small runs (front A / back-only / scheme B) in tmp."""
    here = os.path.dirname(os.path.abspath(__file__))
    dirs = {}
    for tag, extra in (("iss", ["--editions", "0,1"]),
                       ("back", ["--editions", "6", "--face", "back"]),
                       ("clipb", ["--editions", "2", "--scheme", "B"])):
        d = os.path.join(tmp, tag)
        subprocess.check_call([sys.executable, "issued.py", "--out", d,
                               "--comps", "0"] + extra, cwd=here,
                              stdout=subprocess.DEVNULL)
        dirs[tag] = d
    return dirs, [bench.load_run(d) for d in dirs.values()]


def _bench_cfg(installation):
    seed, pub = bench.bench_keypair("bench-t")
    bookings = [{"course": "材料课", "slot": s, "layout": lid}
                for s, lid in (("S1", "c0_e0"), ("S2", "c0_e6"),
                               ("S3", "c0_e2"))]
    return {"bench_id": "bench-t", "date": "2026-11-30",
            "holes": {"H_inner": [144, 440], "H_mirror": [1104, 440]},
            "bookings": bookings, "occupied": [],
            "current_installation": installation,
            "bench_pubkey": pub.hex()}


def _order(slot, lid, hole, inst, offset, rot=0):
    return {"course": "材料课", "slot": slot, "layout": lid,
            "head_hole": hole, "installation_id": inst,
            "camera": {"offset": list(offset), "rotation_k": rot}}


def test_bench_acceptance():
    with tempfile.TemporaryDirectory() as tmp:
        dirs, runs = _bench_runs(tmp)
        p = lambda tag, lid: read_png(os.path.join(
            dirs[tag], "plates", "plate_%s.png" % lid))

        # front load, head on blue measure zone -> confirmed + receipt
        img = crop(p("iss", "c0_e0"), 0, 256, 640, 736)
        r = bench.confirm_order(img, _order("S1", "c0_e0", "H_inner",
                                            "i1", (0, 256)),
                                _bench_cfg("i1"), runs)
        ok = r["result"] == "confirmed" and bench.verify_receipt(r["receipt"])
        if ok:
            rc = r["receipt"]
            ok = (rc["virtual_head"]["original_xy"] == [144, 440]
                  and rc["zone"]["role"] == "measure"
                  and rc["face"] == "front")
            meas = bench.run_measurement(p("iss", "c0_e0"), rc)
            ok = ok and meas["samples"] > 0
        check("bench: front load confirmed, receipt + measurement", ok)

        # visually similar back-only reissue must not run under old permission
        img6 = crop(p("back", "c0_e6"), 0, 256, 640, 736)
        r = bench.confirm_order(img6, _order("S1", "c0_e0", "H_inner",
                                             "i1", (0, 256)),
                                _bench_cfg("i1"), runs)
        check("bench: new sheet refused under old booking",
              r["result"] == "refused" and "booking_mismatch" in r["reasons"])
        r = bench.confirm_order(img6, _order("S2", "c0_e6", "H_inner",
                                             "i1", (0, 256)),
                                _bench_cfg("i1"), runs)
        check("bench: back-only sheet loaded front refused",
              r["result"] == "refused" and "face_not_permitted" in r["reasons"])

        # mirror head position refused; back load + mirror hole confirmed
        r = bench.confirm_order(img, _order("S1", "c0_e0", "H_mirror",
                                            "i1", (0, 256)),
                                _bench_cfg("i1"), runs)
        check("bench: mirror hole refused (observe zone)",
              r["result"] == "refused" and "head_on_observe_zone"
              in r["reasons"])
        back_view = crop(flip_lr(p("back", "c0_e6")), 0, 256, 640, 736)
        r = bench.confirm_order(back_view, _order("S2", "c0_e6", "H_mirror",
                                                  "i1", (0, 256)),
                                _bench_cfg("i1"), runs)
        check("bench: back load + mirror hole confirmed",
              r["result"] == "confirmed" and r["receipt"]["face"] == "back"
              and r["receipt"]["virtual_head"]["original_xy"] == [143, 440])

        # rotated partial cut from the issued PNG is accepted
        rot = rotate_k(crop(p("iss", "c0_e0"), 0, 256, 640, 736), 1)
        r = bench.confirm_order(rot, _order("S1", "c0_e0", "H_inner",
                                            "i1", (0, 256), rot=1),
                                _bench_cfg("i1"), runs)
        check("bench: rotated crop confirmed", r["result"] == "confirmed")

        # crop without any face evidence -> explicit observation request
        blank = crop(p("iss", "c0_e0"), 706, 656, 766, 720)
        r = bench.confirm_order(blank, _order("S1", "c0_e0", "H_inner",
                                              "i1", (706, 656)),
                                _bench_cfg("i1"), runs)
        kinds = [q["kind"] for q in r.get("observation_request", [])]
        check("bench: no evidence -> explicit observation request",
              r["result"] == "needs_more_observation"
              and "edition_mark" in kinds and "orientation_witness" in kinds)

        # old whole plate is never the field view
        r = bench.confirm_order(p("iss", "c0_e0"),
                                _order("S1", "c0_e0", "H_inner", "i1", (0, 0)),
                                _bench_cfg("i1"), runs)
        check("bench: stale whole plate refused",
              r["result"] == "refused" and "stale_whole_plate" in r["reasons"])

        # scheme A: edge piece locked to same sheet + same installation
        reg0 = runs[0]["registration"]
        s0 = usereg.layout_entry(reg0, 0, 0)["face_evidence"]["witnesses"][0]
        ex0, ey0 = max(0, s0["block"][0] * 32 - 8), max(0, s0["block"][1] * 32 - 8)
        edge = crop(p("iss", "c0_e0"), ex0, ey0, ex0 + 48, ey0 + 48)
        o = _order("S1", "c0_e0", "H_inner", "i2", (0, 256))
        o["edge_camera"] = {"offset": [ex0, ey0], "rotation_k": 0}
        r = bench.confirm_order(img, o, _bench_cfg("i2"), runs, edge_img=edge)
        check("bench: edge piece locks same sheet + installation",
              r["result"] == "confirmed"
              and bool(r["receipt"]["edge_locked_sites"]))
        o["installation_id"] = "i-OLD"
        r = bench.confirm_order(img, o, _bench_cfg("i2"), runs, edge_img=edge)
        check("bench: stale installation refused",
              r["result"] == "refused" and "stale_installation" in r["reasons"])

        # scheme B: clip + registration give the face; fixture state preserved
        img2 = crop(p("clipb", "c0_e2"), 0, 256, 640, 736)
        load = {"installation_id": "i3", "fixture_orientation_deg": 0,
                "clip_state": "closed", "clip_reading": "notch-left"}
        r = bench.confirm_order(img2, _order("S3", "c0_e2", "H_inner",
                                             "i3", (0, 256)),
                                _bench_cfg("i3"), runs, load_event=load)
        check("bench: scheme B confirmed via clip + registration",
              r["result"] == "confirmed")
        load["clip_state"] = "open"
        r = bench.confirm_order(img2, _order("S3", "c0_e2", "H_inner",
                                             "i3", (0, 256)),
                                _bench_cfg("i3"), runs, load_event=load)
        check("bench: open clip refused",
              r["result"] == "refused" and "clip_not_closed" in r["reasons"])


def main():
    test_codec()
    test_ed25519()
    test_manifest_signature()
    test_mark_invariance()
    test_mark_below_floor()
    test_localisation()
    test_geometry_recurrence()
    test_editions_position_disjoint()
    test_no_mark_on_protected()
    test_anti_guess_and_protected()
    test_masking_never_guesses()
    test_reissue_protected_values()
    test_strip_and_verify_via_entrypoints()
    test_zones_and_mirror()
    test_witness_roundtrip()
    test_witnesses_preserve_protected()
    test_protected_chirality()
    test_usereg_signature()
    test_mark_affine_handedness()
    test_bench_acceptance()
    print("\n" + ("ALL TESTS PASSED" if not FAILED
                  else "FAILURES: %s" % FAILED))
    return 0 if not FAILED else 1


if __name__ == "__main__":
    raise SystemExit(main())
