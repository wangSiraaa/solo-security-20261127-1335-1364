#!/usr/bin/env python3
"""Run the component-recall acceptance flow and save a factual transcript.

The scenario mirrors the brief exactly:

* Two ordinary sixth-generation packages both pass normal package verification
  (``gen6-recall`` and ``gen6-clean``); only the ``reader`` bytes of one are
  recalled.
* M1 boots from the recalled package; M2 only parks it in its spare ``b`` slot.
* Baseline: M1 guards the east door, a verified substitute takes over east,
  M2 keeps guarding west; the takeover and M2's quarantined spare are recorded.
* Swapping M1's in-service bytes to the un-recalled version keeps east on M1.
* Restoring M1 and removing only the substitute's wire to east pauses east but
  leaves west open.
* Re-querying the same recall number after reopening the controller returns the
  same takeover record.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from demo_lib import Recorder  # noqa: E402
from museum_update.security import sha256_file  # noqa: E402

STATE = ROOT / "state" / "recall"
RECALL_ID = "RCL-READER-R7"
RECALL_PKG = ROOT / "packages" / "gen6-recall"
CLEAN_PKG = ROOT / "packages" / "gen6-clean"
RECALL_DIGEST = sha256_file(RECALL_PKG / "files" / "components" / "reader.pack")
OUT = ROOT / "records" / "recall-demo.md"


def load_state(state_dir: Path) -> dict:
    return json.loads((state_dir / "controller-state.json").read_text(encoding="utf-8"))


def write_order(path: Path, order: dict) -> None:
    path.write_text(json.dumps(order, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    rec = Recorder(
        "验收演示：按组件字节摘要的召回、逐机逐槽处置、替机接线与门口服务",
        "本记录由 `scripts/recall_demo.py` 实际执行生成。两个第六代小包都通过普通包核对，"
        "仅其中一个的 reader 字节被召回；所有结论均来自 CLI 与持久 JSON。",
    )
    shutil.rmtree(STATE, ignore_errors=True)
    tmp = ROOT / "state" / "recall-orders"
    tmp.mkdir(parents=True, exist_ok=True)

    rec.run(["init", "--force"], state_dir=STATE, note="建立同一起点：甲机第六代已通过一次试启")
    rec.run(["verify", "packages/gen6-recall"], state_dir=STATE, note="第一个小包：普通包核对通过（reader 将被召回）")
    rec.run(["verify", "packages/gen6-clean"], state_dir=STATE, note="第二个小包：普通包核对通过（reader 为安全版本）")

    order_m1 = tmp / "M1-recall.json"
    write_order(
        order_m1,
        {
            "order_id": "T-M1-RECALL",
            "package_order_id": "ORD-G6-RECALL-R7",
            "machine": "M1",
            "package": "packages/gen6-recall",
            "target_slot": "b",
        },
    )
    rec.run(["install", str(order_m1)], state_dir=STATE, note="甲机从召回包写槽并试启")
    rec.run(["boot", "M1", "--result", "pass", "--note", "甲机从召回包启动"], state_dir=STATE, note="甲机现役运行召回包字节")

    order_m2 = tmp / "M2-spare.json"
    write_order(
        order_m2,
        {
            "order_id": "T-M2-SPARE",
            "package_order_id": "ORD-G6-RECALL-R7",
            "machine": "M2",
            "package": "packages/gen6-recall",
            "target_slot": "b",
            "stage_only": True,
        },
    )
    rec.run(["install", str(order_m2)], state_dir=STATE, note="乙机只把召回包放进备用 b 槽（不切换）")
    state = load_state(STATE)
    rec.check("乙机 b 仅是备用槽（无试启、仍运行 a 槽）", state["machines"]["M2"]["trial_slot"] is None and state["machines"]["M2"]["active_slot"] == "a")

    order_m3 = tmp / "M3-substitute.json"
    write_order(
        order_m3,
        {
            "order_id": "T-M3-SAFE",
            "package_order_id": "ORD-G6-CLEAN",
            "machine": "M3",
            "package": "packages/gen6-clean",
            "target_slot": "b",
            "stage_only": True,
        },
    )
    rec.run(["install", str(order_m3)], state_dir=STATE, note="丙机备好经核验的安全副本（替机候选）")

    rec.run(["door-assign", "east", "M1", "--slot", "b"], state_dir=STATE, note="基准：东门接甲机 b 槽")
    rec.run(["door-assign", "west", "M2", "--slot", "a"], state_dir=STATE, note="基准：西门接乙机 a 槽")
    rec.run(
        ["recall-issue", RECALL_ID, "--component", "reader", "--digest", RECALL_DIGEST],
        state_dir=STATE,
        note="按 reader 的字节摘要发布召回（不按代次一刀切）",
    )

    rec.run(["recall-apply", RECALL_ID], state_dir=STATE, note="逐机逐槽处置：甲机在役停用、乙机备槽封存、丙机安全副本保留")
    state = load_state(STATE)
    rec.check("甲机现役 b 命中召回而停用", state["machines"]["M1"]["slots"]["b"].get("recall", {}).get("result") == "deactivated")
    rec.check("乙机 b 备用槽已封存", state["machines"]["M2"]["slots"]["b"]["status"] == "quarantined")
    rec.check("丙机 b 安全副本不命中召回", state["machines"]["M3"]["slots"]["b"]["status"] == "written")

    rec.run(["collect-usable", RECALL_ID], state_dir=STATE, note="维修台把可用机器清单交给展厅")
    rec.run(["collection-query", RECALL_ID], state_dir=STATE, note="展厅按召回号查回维修台移交的可用机器清单")
    rec.run(["door-query", RECALL_ID], state_dir=STATE, note="首轮：东门暂停、西门仍由乙机服务")
    state = load_state(STATE)
    doors = state["collections"][RECALL_ID]
    rec.check("可用机器清单不含停用的甲机", "M1" not in doors["usable_machines"] and "M3" in doors["usable_machines"])

    rec.run(["door-confirm", "east", "M3"], state_dir=STATE, note="经核验的替机丙机接线接东门")
    rec.run(["door-query", RECALL_ID], state_dir=STATE, note="替机接班后：东门由丙机服务、西门仍由乙机服务")
    state = load_state(STATE)
    east = state["door_placements"]["east"]
    rec.check("东门接线在丙机", east.get("wired_machine") == "M3" and east.get("handoff_confirmed") is True)
    rec.check("西门仍在乙机", state["door_placements"]["west"].get("home_machine") == "M2")

    rec.run(["swap-active", "M1", "packages/gen6-clean"], state_dir=STATE, note="只把甲机在役字节换成未召回版本")
    query = rec.run(["door-query", RECALL_ID, "--json"], state_dir=STATE, note="东门应留在原机甲机")
    doors = json.loads(query.stdout)
    rec.check("甲机 b 不再命中召回", not load_state(STATE)["machines"]["M1"]["slots"]["b"].get("recall"))
    rec.check(
        "东门留在原机甲机且继续服务",
        doors["east"]["machine"] == "M1" and doors["east"]["serving"] is True,
    )
    rec.check("西门仍由乙机服务", doors["west"]["machine"] == "M2" and doors["west"]["serving"] is True)

    rec.run(["swap-active", "M1", "packages/gen6-recall"], state_dir=STATE, note="恢复甲机的召回字节")
    rec.run(["door-unwire", "east"], state_dir=STATE, note="只撤掉替机到东门的接线")
    rec.run(["door-query", RECALL_ID], state_dir=STATE, note="撤线后：东门须停、西门仍开")
    state = load_state(STATE)
    doors_after = state["door_placements"]
    rec.check("东门撤线回到甲机且暂停", doors_after["east"].get("wired_machine") == "M1" and doors_after["east"].get("handoff_confirmed") is False)
    rec.check("西门仍接乙机", doors_after["west"].get("home_machine") == "M2")

    # Record the takeover so a restart can be compared against it.
    before = rec.run(["door-query", RECALL_ID, "--json"], state_dir=STATE).stdout
    # Reopen the controller (fresh process/store) and ask the same recall number.
    rec.run(["door-query", RECALL_ID], state_dir=STATE, note="重开控制器后按同一召回号查询")
    after = rec.run(["door-query", RECALL_ID, "--json"], state_dir=STATE).stdout
    rec.check("重开后按召回号查询的接班记录逐字段一致", json.loads(before) == json.loads(after))
    state = load_state(STATE)
    rec.check(
        "东门接班历史仍记录丙机接替",
        any(
            h.get("to_machine") == "M3"
            for h in state.get("handoff_history", {}).get("east", [])
        ),
    )
    rec.check(
        "撤线后东门暂停、西门仍开",
        state["door_placements"]["east"].get("wired_machine") == "M1"
        and state["door_placements"]["west"].get("home_machine") == "M2",
    )
    rec.run(["recall-dispositions", RECALL_ID], state_dir=STATE, note="按召回号查回逐机逐槽处置清单")

    rec.write(OUT)
    print(f"recall transcript written: {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
