#!/usr/bin/env python3
"""封存柜盘点叙事 demo：重放六个情形，再以独立验证进程交付验收。

Run with:  python3 inventory_demo.py
仅用标准库与公开测试封条器密钥；验证在另一个进程里只读落盘事实。
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from duty_tape.inventory.plans import evaluate_mixer_route, evaluate_split_route
from duty_tape.inventory.scenarios import build_all
from duty_tape.sealer import TestSealer

ROOT = Path(__file__).resolve().parent


def print_header(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def main() -> None:
    work = Path(tempfile.mkdtemp(prefix="inventory-demo-"))
    print(f"demo 工作目录: {work}")
    sealer = TestSealer()
    scenarios = build_all(work, sealer)

    for scenario in scenarios:
        print_header(scenario.title)
        print(f"[情形] {scenario.name}，路线: {scenario.route}")
        for ledger in scenario.ledgers.values():
            chain = ledger.verify_chain()
            print(f"  观察哈希链事件数={chain['events']}，链合法={chain['valid']}")
            observed = sorted({e["subject"] for e in ledger.events() if "subject" in e})
            for subject in observed:
                view = ledger.load_view(subject)
                print(
                    f"  主体 {subject}: 观察 {len(view.observations)} 条，"
                    f"事件={sorted(set(view.event_types()))}"
                )
        if scenario.name == "S3-single-carrier":
            ledger = scenario.ledgers["east"]
            view = ledger.load_view("only")
            split = evaluate_split_route([view])
            mixer = evaluate_mixer_route(view)
            print(f"  双簿路线可签? {split['signable']}（理由: {'; '.join(split['reasons']) or '无'}）")
            print(
                f"  换袋路线可签? {mixer['signable']}，"
                f"可行的人柜映射数={mixer['distinct_feasible_maps']}"
            )
        if scenario.name == "S4-distinct-weight":
            ledger = scenario.ledgers["east"]
            mixer = evaluate_mixer_route(ledger.load_view("a1"))
            split = evaluate_split_route([ledger.load_view("a1"), ledger.load_view("b1")])
            print(f"  换袋路线可签? {mixer['signable']}（可行映射数={mixer['distinct_feasible_maps']}）")
            print(f"  分段路线可签? {split['signable']}")
        for key, value in scenario.exceptions.items():
            print(f"  被拦下的操作 {key}: {value}")
        for note in scenario.notes:
            print(f"  说明: {note}")

    print_header("独立验证进程（读取各主体自有视图、真实到柜回条与履约结果）")
    report_path = work / "verifier-report.json"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "duty_tape.inventory.verifier",
            "--root",
            str(work),
            "--out",
            str(report_path),
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    print(proc.stdout)
    if proc.returncode != 0:
        print(proc.stderr, file=sys.stderr)
        raise SystemExit("验证进程报告失败")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    print(f"整体通过: {report['passed']}；报告: {report_path}")
    print("\n所有盘点情形重放与独立验收完成。运行 `python3 -m unittest discover -s tests -v`。")


if __name__ == "__main__":
    main()
