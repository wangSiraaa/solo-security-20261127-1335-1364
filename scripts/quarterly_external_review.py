#!/usr/bin/env python3
"""Independent reviewer for a quarterly arrangement bundle.

This file is intentionally self-contained apart from the engine module shipped
inside the same deliverable tree.  It copies an exported bundle into a fresh
temporary directory, rebuilds the case purely from the sealed JSON documents
and re-runs the arbitration, proving a stranger library reaches the same
verdict without touching the originating registry's working state.

Usage:
    python3 scripts/quarterly_external_review.py <bundle-dir> [--json]
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quarterlib.season import review_bundle  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--json", action="store_true",
                        help="emit the machine-readable report only")
    args = parser.parse_args()

    if not (args.bundle / "case.json").exists():
        parser.error(f"not a quarterly bundle (no case.json): {args.bundle}")

    with tempfile.TemporaryDirectory(prefix="quarterly-review-") as tmp:
        staging = Path(tmp) / args.bundle.name
        shutil.copytree(args.bundle, staging)
        report = review_bundle(staging)

    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        return 0

    print(f"复查案件: {report.case_id} ({report.season})")
    print(f"独立重裁状态: {report.status}")
    print(f"生效封件: {json.dumps(report.effective_docs, ensure_ascii=False)}")
    if report.defects:
        print(f"证据缺陷: {json.dumps(report.defects, ensure_ascii=False)}")
    if report.objections:
        for obj in report.objections:
            print(f"有效异议 ({obj.owner},{obj.seat}) 依据 "
                  f"{obj.owner_doc_id}+{obj.seat_doc_id}")
    else:
        print("有效异议: 无")
    print(f"稳定全配 {len(report.stable_matchings)} 个；"
          f"满足开柜限制 {len(report.feasible_matchings)} 个")
    if report.chosen:
        print(f"可签方案: {json.dumps(report.chosen, ensure_ascii=False)} "
              f"字典序键={report.lex_key}")
    print(f"说明: {report.note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
