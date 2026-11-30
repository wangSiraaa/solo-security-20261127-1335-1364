#!/usr/bin/env python3
"""card_scan.py -- 装订工制卡 + 拍两面入口 (binder cuts a card, photographs both faces).

Emulates the binder (装订工) who:

  1. cuts a real double-sided master card from the signed design plates, using
     the approved master rect (front) and the mirrored back rect (agreed paper
     relation), and stamps the per-sheet credential on the reserved edge block
     of BOTH faces,
  2. photographs each face as an ordinary image tool would (rotation,
     nearest-neighbour zoom, low-bit colour merge), stripping filenames and
     ancillary metadata so the scans are bare pixels.

Deliverables:
  out/card/card_front.png      bare-pixel front scan
  out/card/card_back.png       bare-pixel back scan
  out/card/scan_sheet.json     {"scans":[{scan_id,png}...]}  (no provenance)
  out/card/card_master.json    binder record (kept OUTSIDE the scans)

    python3 card_scan.py --issuance out/cards --out out/card \
        --design c0_e0_q1 --serial 0x1234
"""
import argparse
import os
import sys

from platedoc import cards, cardface
from platedoc.common import sha256_hex
from platedoc.iohelp import ensure_dir, save_json, load_json


def _load_design(issuance, design_id):
    manifest = load_json(os.path.join(issuance, "card_manifest.json"))
    if design_id not in manifest["designs"]:
        raise SystemExit("unknown design %s (have %s)"
                         % (design_id, sorted(manifest["designs"])))
    return manifest, manifest["designs"][design_id]


def main(argv=None):
    ap = argparse.ArgumentParser(description="装订工制卡 + 拍两面")
    ap.add_argument("--issuance", default="out/cards")
    ap.add_argument("--out", default="out/card")
    ap.add_argument("--design", default="c0_e0_q1",
                    help="design id: c<comp>_e<edition>_q<qtype>")
    ap.add_argument("--serial", default="0x1234",
                    help="per-sheet serial (0 => witness-clip mode)")
    ap.add_argument("--front-rot", type=int, default=1)
    ap.add_argument("--front-scale", type=int, default=2)
    ap.add_argument("--front-bits", type=int, default=4)
    ap.add_argument("--back-rot", type=int, default=2)
    ap.add_argument("--back-scale", type=int, default=1)
    ap.add_argument("--back-bits", type=int, default=8)
    args = ap.parse_args(argv)

    serial = int(args.serial, 0)
    out = ensure_dir(args.out)
    manifest, design = _load_design(args.issuance, args.design)
    comp, edition, qtype = design["comp"], design["edition"], design["qtype"]

    from platedoc.pngcodec import read_png
    fplate = read_png(cards.design_plate_path(args.issuance, design,
                                              cardface.SIDE_FRONT))
    bplate = read_png(cards.design_plate_path(args.issuance, design,
                                              cardface.SIDE_BACK))

    # cut the approved master rects
    fx0, fy0, fx1, fy1 = design["front_rect"]
    bx0, by0, bx1, by1 = design["back_rect"]
    front = fplate.crop(fx0, fy0, fx1, fy1)
    back = bplate.crop(bx0, by0, bx1, by1)
    # stamp the per-sheet credential on both faces (local edge block)
    cardface.stamp_credential_at(
        front, cardface.local_cred_block(design["front_rect"],
                                         cardface.SIDE_FRONT),
        serial, cardface.SIDE_FRONT, qtype)
    cardface.stamp_credential_at(
        back, cardface.local_cred_block(design["back_rect"],
                                        cardface.SIDE_BACK),
        serial, cardface.SIDE_BACK, qtype)

    # photograph each face (bare pixels)
    sfront = cards.make_scan(front, rotation=args.front_rot,
                             factor=args.front_scale,
                             quant_bits=args.front_bits)
    sback = cards.make_scan(back, rotation=args.back_rot,
                            factor=args.back_scale, quant_bits=args.back_bits)

    fpath = os.path.join(out, "card_front.png")
    bpath = os.path.join(out, "card_back.png")
    from platedoc.pngcodec import write_png
    write_png(fpath, sfront)
    write_png(bpath, sback)

    scan_sheet = {
        "format": "platedoc-card-scan-sheet-v1",
        "note": "scans are bare pixels; provenance intentionally omitted",
        "scans": [{"scan_id": "front", "png": "card_front.png"},
                  {"scan_id": "back", "png": "card_back.png"}],
    }
    save_json(os.path.join(out, "scan_sheet.json"), scan_sheet)

    master = {
        "design_id": design["design_id"],
        "comp": comp, "edition": edition, "qtype": qtype,
        "serial": serial,
        "front_rect": design["front_rect"],
        "back_rect": design["back_rect"],
        "paper_relation": design["paper_relation"],
        "front_scan_sha256": sha256_hex(open(fpath, "rb").read()),
        "back_scan_sha256": sha256_hex(open(bpath, "rb").read()),
        "front_transform": {"rot90": args.front_rot, "scale": args.front_scale,
                            "bits": args.front_bits},
        "back_transform": {"rot90": args.back_rot, "scale": args.back_scale,
                           "bits": args.back_bits},
    }
    save_json(os.path.join(out, "card_master.json"), master)

    print("制卡完成 / card cut & scanned")
    print("  design:", design["design_id"], "| serial:", hex(serial),
          "| qtype:", cardface.QTYPE_NAME[qtype])
    print("  scans: front=%s back=%s" % (scan_sheet["scans"][0]["png"],
                                         scan_sheet["scans"][1]["png"]))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    raise SystemExit(main())
