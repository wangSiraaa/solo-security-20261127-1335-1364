#!/usr/bin/env python3
"""lesson_issue.py -- 发行制样入口 for symbol+warning teaching artifacts.

Issues the signed **publication order** (本次出版单) that binds, per edition,
the blue symbol figure, its authorised warning note, and the use-image region;
optionally also builds a self-contained teaching artifact for a given classroom
viewport (columns / rows / rotation), or a hand-drawn-symbol registration.

    # sign the order and build one artifact at 4 columns x 12 rows
    python3 lesson_issue.py --out out/lesson_issue --editions 0 \
        --manager-cols 4 --manager-rows 12

    # also register a hand-drawn symbol into the order
    python3 lesson_issue.py --out out/lesson_issue --editions 0 --drawn
"""
import argparse
import os
import sys

from platedoc import symbol, lesson
from platedoc.iohelp import save_json, ensure_dir

SEED = b"\x11" * 32


def main(argv=None):
    ap = argparse.ArgumentParser(description="symbol+warning issuance")
    ap.add_argument("--out", default="out/lesson_issue")
    ap.add_argument("--comps", default="0")
    ap.add_argument("--editions", default="0")
    ap.add_argument("--columns", type=int, default=4)
    ap.add_argument("--rows", type=int, default=12)
    ap.add_argument("--rotation", type=int, default=0)
    ap.add_argument("--seed", default="11")
    ap.add_argument("--drawn", action="store_true",
                    help="also ingest a hand-drawn symbol into the order")
    args = ap.parse_args(argv)

    out = ensure_dir(args.out)
    seed = bytes.fromhex(args.seed.zfill(64))
    comps = [int(x) for x in args.comps.split(",") if x != ""]
    editions = [int(x) for x in args.editions.split(",") if x != ""]
    entries = [{"comp": c, "edition": e} for c in comps for e in editions]

    if args.drawn:
        drawn = lesson.ingest_drawn_symbol(out, seed, entries)
        order, sig = drawn["order"], drawn["sig"]
    else:
        built = symbol.build_publication_order(entries, seed)
        order, sig = built["order"], built["signature_hex"]

    save_json(os.path.join(out, "publication_order.json"), order)
    with open(os.path.join(out, "publication_order.sig"), "w") as f:
        f.write(sig + "\n")

    key = symbol.order_key(comps[0], editions[0])
    issuance = os.path.join("out", "issuance")
    art = lesson.build_artifact(
        ensure_dir(os.path.join(out, "artifact")), 1, order, sig, issuance,
        key, columns=args.columns, rows=args.rows, rotation=args.rotation)
    ver = lesson.verify_artifact(art, os.path.join(out, "artifact"))
    lay, rel = lesson.plan_layout(order["editions"][key]["warning_text"],
                                  args.columns, args.rows, args.rotation)

    print("发行完成 / issuance complete")
    print("  order:", os.path.join(out, "publication_order.json"),
          "| signed:", symbol.verify_order(order, sig))
    print("  editions:", list(order["editions"].keys()))
    if args.drawn:
        print("  drawn symbol sha256:", drawn["artwork_sha256"][:16] + "...")
    print("  figure:", order["editions"][key]["figure_region"])
    print("  note:", order["editions"][key]["warning_text"])
    print("  base co-visible:", art["layout"]["co_visible"],
          "| legal re-layout:", rel.get("strategy"))
    print("  artifact verify ok:", ver["ok"],
          "| co-visible:", ver["co_visible"])
    save_json(os.path.join(out, "issuance_report.json"),
              {"signed": symbol.verify_order(order, sig),
               "editions": list(order["editions"]),
               "figure_region": order["editions"][key]["figure_region"],
               "warning_text": order["editions"][key]["warning_text"],
               "base_co_visible": art["layout"]["co_visible"],
               "relayout": rel, "artifact_verify": ver})
    return 0 if ver["ok"] else 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    raise SystemExit(main())
