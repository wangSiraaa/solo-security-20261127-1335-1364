"""Command line entry point.

Usage:
    python -m jointregistry.cli demo            # 两路政策跑基础数据全流程
    python -m jointregistry.cli exercises       # 运行全部练习情景并核对预期
    python -m jointregistry.cli manifest --out out/
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .model import Route, Status
from .runner import run_all, run_base_scenario, run_dispatch_exercises

ROOT = Path(__file__).resolve().parent.parent
EXERCISES = ROOT / "exercises" / "exercises.json"


def _print_header(text: str) -> None:
    print("\n" + "=" * 72)
    print(text)
    print("=" * 72)


def cmd_demo(args: argparse.Namespace) -> int:
    for route in (Route.DUAL_WITNESS, Route.INSPECTOR_LOG):
        result = run_base_scenario(ROOT, route, args.out)
        _print_header(f"政策路线：{route.value}（客户选定的一种政策）")
        for d in result["decisions"]:
            print(f"  [{d['status']:9s}] {d['point']} 段{d['segment']} "
                  f"配置={d['profile'] or '-'}  {d['reason']}")
        print("  -- 入场端时间分配（真实时间窗 + 具名结果）--")
        for a in result["dispatch"]["allocations"]:
            target = a["point"] or "未分配"
            print(f"  [{a['status']:9s}] {a['owner']}方 {a['task']} -> "
                  f"{target} {a['slot']} 期={a['period'] or '-'} "
                  f"证={a['cert_serial'] or '-'}  {a['reason']}")
    return 0


def cmd_exercises(args: argparse.Namespace) -> int:
    results = run_all(ROOT, EXERCISES)
    failures = 0
    for r in results:
        mark = "PASS" if r["passed"] else "FAIL"
        print(f"[{mark}] {r['id']}: {r['title']}")
        if not r["passed"]:
            failures += 1
            for err in r["errors"]:
                print(f"        - {err}")
        for d in r["decisions"]:
            print(f"        [{d['status']:9s}] {d['point']} 段{d['segment']} {d['reason']}")

    dispatch_results = run_dispatch_exercises(ROOT, EXERCISES)
    for r in dispatch_results:
        mark = "PASS" if r["passed"] else "FAIL"
        print(f"[{mark}] {r['id']}: {r['title']}")
        if not r["passed"]:
            failures += 1
            for err in r["errors"]:
                print(f"        - {err}")
        for s in r["substitutions"]:
            print(f"        [{'ACCEPT' if s['accepted'] else 'REJECT':6s}] "
                  f"{s['from_point']} -> {s['to_point']} 窗口{s['slot']} {s['reason']}")

    total = len(results) + len(dispatch_results)
    _print_header(f"练习情景合计 {total} 项，失败 {failures} 项")
    return 1 if failures else 0


def cmd_manifest(args: argparse.Namespace) -> int:
    for route in (Route.DUAL_WITNESS, Route.INSPECTOR_LOG):
        run_base_scenario(ROOT, route, args.out)
    print(f"机器可读清单已写入 {Path(args.out).resolve()}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="两路政策端到端演示")
    p_demo.add_argument("--out", default=str(ROOT / "out"))
    p_demo.set_defaults(func=cmd_demo)

    p_ex = sub.add_parser("exercises", help="运行练习情景")
    p_ex.set_defaults(func=cmd_exercises)

    p_man = sub.add_parser("manifest", help="只生成机器可读清单")
    p_man.add_argument("--out", default=str(ROOT / "out"))
    p_man.set_defaults(func=cmd_manifest)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
