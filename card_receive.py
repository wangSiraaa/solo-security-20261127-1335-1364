#!/usr/bin/env python3
"""card_receive.py -- 收货室验卡点库入口 (receiving room: prove one sheet, stock).

Receives a bag from the school's delivery: it proves the two face scans are ONE
physical sheet (per-sheet credential or witness clip), checks the bag order,
checks the acting receiver's bag-scoped authorization (and any 值班代收证), and
ONLY then commits the card to inventory ("验过同一张实纸才点库").

    python3 card_receive.py --issuance out/cards \
        --scan-sheet out/card/scan_sheet.json --out out/receiving \
        --bag bagA --want c0:0:1 --receiver clerkA --receiver-scope bagA

A temporary clerk scoped to another bag is refused and the bag stays in the
pending-delivery column.

Inputs (depending on mode):
  --witness-json PATH  witness-clip certificate (serial-less mode)
  --duty-json PATH     receiving-duty certificate (值班代收证) for a delegate
  --inspection pass|fail
"""
import argparse
import os
import sys

from platedoc import cards, cardface, receiving, witness
from platedoc.iohelp import ensure_dir, save_json, load_json
from platedoc.pngcodec import read_png


def _parse_want(s):
    parts = s.split(":")
    comp, edition = int(parts[0].lstrip("c")), int(parts[1].lstrip("e"))
    qtype = None if len(parts) < 3 or parts[2] in ("*", "q*") \
        else int(parts[2].lstrip("q"))
    return {"comp": comp, "edition": edition, "qtype": qtype}


def main(argv=None):
    ap = argparse.ArgumentParser(description="收货室验卡点库")
    ap.add_argument("--issuance", default="out/cards")
    ap.add_argument("--scan-sheet", required=True)
    ap.add_argument("--out", default="out/receiving")
    ap.add_argument("--bag", required=True)
    ap.add_argument("--want", required=True,
                    help="bag order comp:edition[:qtype]  (qtype '*' = any)")
    ap.add_argument("--receiver", required=True)
    ap.add_argument("--receiver-scope", default=None,
                    help="comma-separated bag ids the receiver may handle"
                         " (omit = unrestricted)")
    ap.add_argument("--delegate", action="store_true",
                    help="acting receiver is a delegate (needs duty cert)")
    ap.add_argument("--duty-json", default=None)
    ap.add_argument("--witness-json", default=None)
    ap.add_argument("--inspection", default="passed",
                    choices=["passed", "failed"])
    ap.add_argument("--now", type=int, default=None)
    args = ap.parse_args(argv)

    out = ensure_dir(args.out)
    manifest, sig, verified = cards.load_issuance(args.issuance)
    if not verified:
        print("WARNING: card manifest signature did NOT verify")

    sheet = load_json(args.scan_sheet)
    base = os.path.dirname(args.scan_sheet)
    scans = []
    for s in sheet["scans"]:
        path = s["png"]
        if not os.path.isabs(path):
            path = os.path.join(base, path)
        scans.append({"scan_id": s["scan_id"], "img": read_png(path),
                      "png": path})

    wcert = load_json(args.witness_json) if args.witness_json else None
    duty = load_json(args.duty_json) if args.duty_json else None
    bag = receiving.make_bag(args.bag, _parse_want(args.want), scans,
                             witness=wcert, duty=duty,
                             received_at=args.now)
    bag["inspection"] = args.inspection

    scope = None
    if args.receiver_scope is not None:
        scope = {x for x in args.receiver_scope.split(",") if x}
    receiver = {"holder": args.receiver, "scope": scope,
                "delegate": args.delegate}

    inv = receiving.Inventory()
    room = receiving.ReceiveRoom(manifest, inv)
    res = room.receive(bag, receiver, now=args.now)

    receipt = receiving.bag_receipt(bag, res)
    report = {
        "issuance": args.issuance,
        "manifest_signature_valid": verified,
        "bag_id": args.bag,
        "result": res,
        "receipt": receipt,
        "inventory": inv.snapshot(),
    }
    save_json(os.path.join(out, "receiving_report.json"), report)

    print("收货完成 / receiving complete")
    print("  bag:", args.bag, "| status:", res["status"],
          "| committed:", res["committed"])
    if res["committed"]:
        print("  stocked design:", receipt["ticket"]["design_id"],
              "| qtype:", cardface.QTYPE_NAME[receipt["ticket"]["qtype"]])
    else:
        print("  pending column:", list(inv.pending))
        for r in res["reasons"]:
            print("   -", r)
    return 0 if res["committed"] else 1


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    raise SystemExit(main())
