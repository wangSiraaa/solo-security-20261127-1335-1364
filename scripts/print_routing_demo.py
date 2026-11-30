#!/usr/bin/env python3
"""Run the print-destination audit story and save a factual transcript.

Narrative covered:

1. Trial / rollback / same-generation swap: a dispatch table is only honored
   after the exact generation that carries it has actually booted; a written
   or trial-switched table is never backed early.
2. One button sends a copy to a parity queue; odd->P, even->P and Q.
3. Count 2 is held because Q is not an approved room for blue tickets; the
   counter records are kept, not cleared.
4. Same-generation replacement: even->P only lets count 2 through; then the
   same components with P routed to an outside room hold every positive count.
5. Operations review: from the imported table and a job, name the one landing
   that decided settlement.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from demo_lib import Recorder  # noqa: E402

STATE = ROOT / "state" / "print-routing"
OUT = ROOT / "records" / "print-routing.md"
ORDER_OU = "orders/M1-gen6-ou.json"
ORDER_FIXED = "orders/M1-gen6-fixed.json"
GRAPH_OU = "packages/gen6-ou/files/config/dispatch.json"


def load_state(state_dir: Path) -> dict:
    return json.loads((state_dir / "controller-state.json").read_text(encoding="utf-8"))


def main() -> int:
    rec = Recorder(
        "打印去向审查：试启/回退/同代换包、奇偶分送、落点获准与签领点",
        "本记录由 `scripts/print_routing_demo.py` 实际执行生成；票样与纸盒均为虚构的本地模拟。",
    )
    shutil.rmtree(STATE, ignore_errors=True)

    rec.run(["init", "--force"], state_dir=STATE, note="同一起点：甲机 6 代已成功试启，6 代转送表随之生效")
    rec.run(["dispatch", "M1"], state_dir=STATE, note="甲机实际生效的转送表（仅因成功启动而生效）")

    # 1. Trial/rollback: install to M2 but do not boot -> not in force.
    rec.run(["install", "orders/M2-gen6.json"], state_dir=STATE, note="乙机写槽并切到试启槽，但尚未开机")
    rec.run(["dispatch", "M2"], state_dir=STATE, note="尚未启动：乙机没有生效转送表，不能打印")
    rec.run(["boot", "M2", "--result", "pass", "--note", "乙机第一次试启合格"], state_dir=STATE)
    rec.run(["dispatch", "M2"], state_dir=STATE, note="成功开机后，乙机 6 代转送表才生效")

    # 2. Blue odd vs even on M1 (odd -> P, even -> P and Q).
    rec.run(["print", "inputs/job-blue-odd-1.json"], state_dir=STATE, note="蓝票 1 份（奇数）只去 P，获准并出收条")
    rec.run(["print", "inputs/job-blue-even-2.json"], state_dir=STATE, note="蓝票 2 份（偶数）落到后台 Q，落点未获准，拒绝且不清账")
    state = load_state(STATE)
    rec.check("奇数份作业成功出纸", state["print_jobs"]["JOB-BLUE-ODD-1"]["passed"] is True)
    rec.check("偶数份作业因 Q 未获准被拒", state["print_jobs"]["JOB-BLUE-EVEN-2"]["outcome"] == "rejected_unapproved_room")
    rec.check("被拒作业仍保留可查记录", "JOB-BLUE-EVEN-2" in state["print_jobs"])
    rec.check("被拒作业没有扣纸", state["print_desk"]["paper_drawers"].get("Q", {}).get("sheets", 100) == 100)

    # 3. Same-generation replacement: corrected even->P only.
    rec.run(["install", ORDER_FIXED], state_dir=STATE, note="同代更正包：偶数份也只去 P")
    rec.run(["boot", "M1", "--result", "pass", "--note", "同代更正包试启合格"], state_dir=STATE, note="更正表随成功启动生效")
    rec.run(["dispatch", "M1"], state_dir=STATE)
    fixed_even = load_state(STATE)
    rec.run(
        ["print", "--machine", "M1", "--job-id", "JOB-FIXED-EVEN-2", "--ticket-kind", "BLUE-6", "--count", "2"],
        state_dir=STATE,
        note="更正后偶数份可办：只到 P",
    )
    state = load_state(STATE)
    rec.check("更正后偶数份作业成功", state["print_jobs"]["JOB-FIXED-EVEN-2"]["passed"] is True)
    rec.check("更正后落点只有 P", state["print_jobs"]["JOB-FIXED-EVEN-2"]["reachable_trays"] == ["P"])

    # 4. Same components, P routed to an outside room: every positive count held.
    rec.run(["install", ORDER_OU], state_dir=STATE, note="再保留这套组件，只把 P 交给外包室")
    rec.run(["boot", "M1", "--result", "pass", "--note", "外包版试启合格"], state_dir=STATE)
    for count in (1, 2):
        rec.run(
            ["print", "--machine", "M1", "--job-id", f"JOB-OU-{count}", "--ticket-kind", "BLUE-6", "--count", str(count)],
            state_dir=STATE,
            note=f"外包版 {count} 份：落点 P 在外包室，任何正数份都暂存",
        )
    state = load_state(STATE)
    for count in (1, 2):
        job = state["print_jobs"][f"JOB-OU-{count}"]
        rec.check(f"外包版 {count} 份被暂存", job["outcome"] == "rejected_unapproved_room")

    # 5. Operations review: old cutover log + imported table + job.
    review = rec.run(
        ["audit", "M1", "--job-id", "JOB-OU-2", "--graph", GRAPH_OU],
        state_dir=STATE,
        expect=0,
        note="运维复查：从导入的新表与作业找出影响签结的那一处落点",
    )
    state = load_state(STATE)
    rec.check("审查命令返回 0", review.returncode == 0)
    decisive = state["print_jobs"]["JOB-OU-2"]["unapproved_trays"][0]
    rec.check("影响签结的落点可定位", decisive["tray"] == "P" and decisive["room"] == "outsource")

    # 6. Deny early endorsement of a table not yet booted: reset and check M3.
    rec.run(["install", "orders/M3-gen6.json"], state_dir=STATE, note="丙机写槽并切换，但还没开机")
    early = rec.run(
        ["print", "--machine", "M3", "--job-id", "JOB-M3-EARLY", "--ticket-kind", "BLUE-6", "--count", "1"],
        state_dir=STATE,
        expect=2,
        note="还没成功启动的新表不能提前背书",
    )
    rec.check("未启动的表被拒绝打印", early.returncode == 2)

    rec.write(OUT)
    print(f"print-routing transcript written: {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
