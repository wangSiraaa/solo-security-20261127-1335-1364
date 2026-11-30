#!/usr/bin/env python3
"""lesson_verify.py -- 证据复核入口 for a classroom teaching artifact.

An offline receiver holds ONE complete artifact (a directory: artifact.json +
its PNG pages + the figure) and no access to the print room.  This verifies,
from real pixels only:

  * the publication-order signature and that the artifact's note is the note
    this order binds (old near-synonym -> rejected);
  * the locked edition is recovered from the figure's own edition marks;
  * the use-image region is recovered from those pixels (rotation / multi-page
    cutting included);
  * the figure and warning are truly co-visible on one page (a spilled warning
    -> NOT deliverable, even when the figure is clear).

Optionally cross-checks against the publication record now in force
(--in-force-order): if the record changed, the artifact cannot claim its
original result.

    python3 lesson_verify.py --artifact out/lesson_issue/artifact
"""
import argparse
import os
import sys

from platedoc import symbol, lesson
from platedoc.iohelp import load_json, save_json, ensure_dir


def main(argv=None):
    ap = argparse.ArgumentParser(description="classroom artifact evidence review")
    ap.add_argument("--artifact", required=True,
                    help="artifact directory (contains artifact.json)")
    ap.add_argument("--in-force-order", default=None,
                    help="publication order JSON now in force (optional)")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    art = load_json(os.path.join(args.artifact, "artifact.json"))
    in_force = None
    if args.in_force_order:
        in_force = load_json(args.in_force_order)
    res = lesson.verify_artifact(art, args.artifact, in_force_order=in_force)

    report = {"artifact": args.artifact, "ok": res["ok"],
              "co_visible": res["co_visible"],
              "co_visible_page": res.get("co_visible_page"),
              "edition_match": res.get("edition_match"),
              "region_recovered": res.get("region_recovered"),
              "blue_symbol_pixels": res.get("blue_symbol_pixels"),
              "reasons": res.get("reasons", []),
              "verdict": ("deliverable" if res["ok"] else
                          "NOT deliverable (warning not co-visible)" if
                          not res.get("co_visible") else "rejected")}
    out = args.out or args.artifact
    save_json(os.path.join(ensure_dir(out), "verify_report.json"), report)

    print("复核完成 / review complete")
    print("  verdict:", report["verdict"])
    print("  co-visible:", report["co_visible"],
          "on page:", report["co_visible_page"])
    print("  edition recovered:", report["edition_match"],
          "| region:", report["region_recovered"])
    for r in report["reasons"]:
        print("  -", r)
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    raise SystemExit(main())
