#!/usr/bin/env python3
"""card_issue.py -- 双面卡发行制样入口 (double-sided card issuance).

Publishes ONE normal, publishable card-design run:

  * a publisher-signed card-design manifest (signed design plates per
    composition / edition / question type),
  * the public card spec (master rects, paper relation, credential block),
  * the approved design plate PNGs the binder cuts from (front ruler / back
    practice grid), with per-face hashes,
  * a small design list for the binder and the receiver.

    python3 card_issue.py --out out/cards

This mirrors issued.py but for the DOUBLE-SIDED card product; it reuses the
same pure-Python PNG / Ed25519 / mark machinery.
"""
import argparse
import os
import sys

from platedoc import cards, cardface
from platedoc.iohelp import save_json, ensure_dir

PUBLISHER_SEED = bytes.fromhex(
    "5e11ad0000000000000000000000000000000000000000000000000000a11e5e")


def main(argv=None):
    ap = argparse.ArgumentParser(description="双面卡发行制样入口 (card issuance)")
    ap.add_argument("--out", default="out/cards")
    ap.add_argument("--comps", default="0")
    ap.add_argument("--editions", default="0,1")
    ap.add_argument("--qtypes", default="0,1",
                    help="back-face question types: 0=angle,1=shape")
    args = ap.parse_args(argv)

    comps = [int(x) for x in args.comps.split(",") if x != ""]
    editions = [int(x) for x in args.editions.split(",") if x != ""]
    qtypes = [int(x) for x in args.qtypes.split(",") if x != ""]

    out = ensure_dir(args.out)
    entries = [{"comp": c, "edition": e, "qtype": q}
               for c in comps for e in editions for q in qtypes]
    built = cards.build_issuance(entries, PUBLISHER_SEED, out_dir=out)
    manifest = built["manifest"]

    if not cards.verify_manifest(manifest, built["signature_hex"]):
        print("FATAL: manifest signature self-check failed")
        return 3

    # human-readable binder instructions (kept OUTSIDE the plates)
    lines = [
        "双面卡裁切指令 / CARD CUT INSTRUCTIONS",
        "=" * 64,
        "公开卡式: card_spec (card_manifest.json) ; 已签图版: designs",
        "",
        "每张实体卡 = 一张纸的两面:",
        "  正面(front)=色尺; 背面(back)=练习格; 题型 angle / shape 两种。",
        "",
        "母样切区(正面): %s" % (manifest["card_spec"]["master_rect"],),
        "母样切区(背面): %s  (纸关系 %s)" % (
            manifest["card_spec"]["back_master_rect"],
            manifest["card_spec"]["paper_relation"]),
        "互认凭件保留格: 正面 block %s / 背面 block %s  (comp %d)" % (
            manifest["card_spec"]["cred_block_front"],
            manifest["card_spec"]["cred_block_back"],
            manifest["card_spec"]["cred_comp"]),
        "",
        "允许变换: 直角旋转 0/90/180/270°; 最近邻整倍放大 1/2/3x;"
        " 低位色阶归并(每通道>=2bit)。交付普通无损 PNG，去附加字段。",
        "",
    ]
    for did in sorted(manifest["designs"]):
        d = manifest["designs"][did]
        lines.append("-" * 64)
        lines.append("设计 %s  comp=%d edition=%d 题型=%s"
                     % (did, d["comp"], d["edition"],
                        cardface.QTYPE_NAME[d["qtype"]]))
        lines.append("  正面版: %s  sha256=%s"
                     % (d["front_plate"], d["front_plate_sha256"][:16]))
        lines.append("  背面版: %s  sha256=%s"
                     % (d["back_plate"], d["back_plate_sha256"][:16]))
    with open(os.path.join(out, "CARD_CUT_INSTRUCTIONS.txt"), "w",
              encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    save_json(os.path.join(out, "CARD_ISSUE_REPORT.json"), {
        "designs": len(manifest["designs"]),
        "comps": comps, "editions": editions, "qtypes": qtypes,
        "manifest_verified": True,
        "public_key": built["public_key_hex"],
        "card_spec": manifest["card_spec"],
        "notes": [
            "Each card = ONE sheet, two faces (front ruler / back practice).",
            "Only a per-sheet credential or a witness clip can prove two"
            " photographs are the two faces of one sheet.",
            "Credential payload: serial(16) | side(1) | qtype(1).",
        ],
    })

    print("双面卡发行完成 / card issuance complete")
    print("  out:", out, "| designs:", len(manifest["designs"]),
          "| signed:", built["public_key_hex"][:16] + "...")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    raise SystemExit(main())
