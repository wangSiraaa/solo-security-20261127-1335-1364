#!/usr/bin/env python3
"""field.py -- 现场确认入口 (on-site confirmation entry point).

The classroom installer (课室安装员) confirms one experiment order (实验开单)
against live evidence read from the actually loaded sheet.  He knows only
today's bench, which hole holds the measurement head, the course bookings
and the occupied positions; the face and the seat are proved from the
received pixels, never from the publication's left/right notes or the
photo's own labels.

    python3 field.py --issuance out/issuance [--issuance out/backonly] \
        --bench bench.json --order order.json --field field.png \
        [--edge edge.png] [--load load_event.json] \
        --out out/session [--state bench_state.json]

Outputs (in --out):
  result.json           confirmed | refused | needs_more_observation
  session_receipt.json  the signed class receipt (课时回单), when confirmed
  bench_state.json      updated occupied positions, when confirmed
"""
import argparse
import os
import sys

from platedoc import bench
from platedoc.pngcodec import read_png
from platedoc.iohelp import save_json, ensure_dir, load_json


def main(argv=None):
    ap = argparse.ArgumentParser(description="现场确认入口 (field confirmation)")
    ap.add_argument("--issuance", action="append", required=True,
                    help="issuance dir with signed manifest + usage "
                         "registration (repeatable)")
    ap.add_argument("--bench", required=True, help="bench/day config JSON")
    ap.add_argument("--order", required=True, help="experiment order JSON")
    ap.add_argument("--field", required=True, help="field image PNG (live "
                                                  "partial view of the loaded sheet)")
    ap.add_argument("--edge", default=None,
                    help="optional edge piece PNG (scheme A: orientation "
                         "witness, locked to same sheet + installation)")
    ap.add_argument("--load", default=None,
                    help="load event JSON (scheme B: clip reading, fixture "
                         "orientation, clip open/close state)")
    ap.add_argument("--state", default=None,
                    help="bench state JSON to resume occupied positions")
    ap.add_argument("--out", default="out/session")
    args = ap.parse_args(argv)

    out = ensure_dir(args.out)
    runs = [bench.load_run(d) for d in args.issuance]
    bench_cfg = load_json(args.bench)
    if args.state and os.path.exists(args.state):
        state = load_json(args.state)
        bench_cfg["occupied"] = state.get("occupied",
                                          bench_cfg.get("occupied", []))
        bench_cfg["current_installation"] = state.get(
            "current_installation", bench_cfg.get("current_installation"))
    order = load_json(args.order)
    field_img = read_png(args.field)
    edge_img = read_png(args.edge) if args.edge else None
    load_event = load_json(args.load) if args.load else None

    res = bench.confirm_order(field_img, order, bench_cfg, runs,
                              load_event=load_event, edge_img=edge_img)

    if res["result"] == "confirmed":
        receipt = res["receipt"]
        save_json(os.path.join(out, "session_receipt.json"), receipt)
        state = {"bench_id": bench_cfg["bench_id"],
                 "current_installation": bench_cfg.get("current_installation"),
                 "occupied": sorted(set(
                     list(bench_cfg.get("occupied", [])) +
                     [order.get("slot")]))}
        save_json(os.path.join(out, "bench_state.json"), state)
        print("确认开单 / order confirmed")
        print("  receipt:", receipt["receipt_id"], "| layout:",
              receipt["layout"], "| face:", receipt["face"])
        vh = receipt["virtual_head"]
        print("  虚拟测量头 virtual head: hole %s fixture %s -> original %s"
              % (vh["hole"], vh["fixture_xy"], vh["original_xy"]))
        print("  原区域 zone: %s (%s) rect %s"
              % (receipt["zone"]["name"], receipt["zone"]["role"],
                 receipt["zone"]["rect"]))
    elif res["result"] == "needs_more_observation":
        print("需补观测 / more observation required")
        for r in res.get("observation_request", []):
            print("  - [%s] %s" % (r["kind"], r["detail"]))
    else:
        print("拒绝开单 / order refused:", "; ".join(res["reasons"]))
        if res.get("detail"):
            print("  ", res["detail"])

    save_json(os.path.join(out, "result.json"), res)
    return 0 if res["result"] == "confirmed" else 1


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    raise SystemExit(main())
