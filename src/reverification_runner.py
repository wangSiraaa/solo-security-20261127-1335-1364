"""双端复验编排入口（第二阶段扩展，离线可执行）。

沿用维护依据门禁：必须已签发 outputs/maintenance_basis.json。消费
  inputs/reverification_orders.json    两张工单（甲先发收后核参考件，乙相反）
  inputs/reference_part.json           参考件校准版本与借用窗口
  inputs/equipment_post_state.json     设备岗既有状态（已售时段/授权/已完成记录）
选定「提前联合承诺」方案办理两单，并给出：
  outputs/reverification_requirement.json   交设备岗的复验要求
  outputs/reverification_execution.json     设备岗实际签发/归还/领用/读数
  outputs/reverification_report.json        占用时段、完成结论、逐格测量日志

同时跑三笔对照（不覆盖主输出）：
  cf1_recalibrated   仅换校准材料 -> 乙必用参考件跨过截止，设备岗不得给乙发完成单
  cf2_receipt_hold   另一项合规试验占用甲站回条台 -> 不能凭材料认定甲已核实
  scheme=incremental 分次受理 -> 演示同一资源次序/失败归还/避免互相占住

另做重开工具后的查询自检：query_slot/query_line 只读持久化日志。
"""
from __future__ import annotations

import json
import os
import sys
from typing import Dict, Tuple

sys.path.insert(0, os.path.dirname(__file__))

from reverification import (  # noqa: E402
    WorkOrder,
    RefCalibration,
    SCHEME_JOINT,
    SCHEME_INCREMENTAL,
    run_joint_commitment,
    run_incremental,
    issue_requirement,
    execute_at_equipment_post,
    write_report,
    query_slot,
    query_line,
)

ROOT = os.path.join(os.path.dirname(__file__), "..")
IN = os.path.join(ROOT, "inputs")
OUT = os.path.join(ROOT, "outputs")


def _load(name: str) -> dict:
    with open(os.path.join(IN, name)) as fh:
        return json.load(fh)


def _gate() -> None:
    if not os.path.exists(os.path.join(OUT, "maintenance_basis.json")):
        raise SystemExit(
            "门禁失败：维护依据尚未签发。请先运行 python3 src/patrol_analysis.py"
        )


def _orders(raw: dict) -> list:
    return [
        WorkOrder(
            order_id=o["order_id"],
            station_end=o["station_end"],
            line=o["line"],
            steps=o["steps"],
            booked_start_slot=o["booked_start_slot"],
            arrival_delay_slots=o["arrival_delay_slots"],
            deadline_slot=o["deadline_slot"],
            grace_slots=o["grace_slots"],
            materials_complete=o["materials_complete"],
            recovery_after_send_recv_slots=o.get("recovery_after_send_recv_slots", 0),
        )
        for o in raw["orders"]
    ]


def _measurement_readings() -> Dict[str, Tuple[float, float]]:
    """由已签发维护依据（端到端损耗范围）给出模拟端口读数，绝不读真值。"""
    basis = json.load(open(os.path.join(OUT, "maintenance_basis.json")))
    readings: Dict[str, Tuple[float, float]] = {}
    for line in ("R1", "R2"):
        lo, hi = basis["paths"][line]["end_to_end_range_db"]
        readings[line] = (round(lo, 3), round(hi, 3))
    ref = _load("reference_part.json")
    obs = round(float(ref["observed_reading_db"]), 3)
    readings["reference"] = (round(obs - 0.01, 3), round(obs + 0.01, 3))
    return readings


def _run_scheme(orders, cal, sold, readings, compliance, scheme):
    if scheme == SCHEME_JOINT:
        result = run_joint_commitment(orders, cal, sold, readings, compliance)
    else:
        result = run_incremental(orders, cal, sold, readings, compliance)
    req = issue_requirement(orders, cal, result, sold, readings, compliance)
    return result, req


def main() -> None:
    _gate()
    orders = _orders(_load("reverification_orders.json"))
    ref = _load("reference_part.json")
    cal = RefCalibration.from_json(ref)
    prior = _load("equipment_post_state.json")
    sold = set(prior.get("sold_ref_part_slots", []))
    readings = _measurement_readings()

    # ---------------- 主方案：提前联合承诺 ----------------
    result, req = _run_scheme(orders, cal, sold, readings, None, SCHEME_JOINT)
    execution = execute_at_equipment_post(req, prior, readings)

    main_report = {
        "scheme": SCHEME_JOINT,
        "committed": result["committed"],
        "note": result["note"],
        "calibration_version": cal.version,
        "requirements": req["requirements"],
        "placements": result["placements"],
        "occupancy": result["occupancy"],
        "journal": result["journal"],
        "issued_results": execution["issued_results"],
        "withheld": execution["withheld"],
    }
    write_report(os.path.join(OUT, "reverification_requirement.json"), req)
    write_report(os.path.join(OUT, "reverification_execution.json"), execution)
    write_report(os.path.join(OUT, "reverification_report.json"), main_report)

    # ---------------- 对照 1：仅换校准材料 ----------------
    # 在「分次受理」下评估，才能把跨截止归因到乙本身（而非原子整单回滚）。
    recal = _load("reference_part_recalibrated.json")
    cal2 = RefCalibration.from_json(recal)
    r2, req2 = _run_scheme(orders, cal2, sold, readings, None, SCHEME_INCREMENTAL)
    exec2 = execute_at_equipment_post(req2, prior, readings)
    cf1 = {
        "scheme": SCHEME_INCREMENTAL,
        "calibration_version": cal2.version,
        "committed": r2["committed"],
        "requirements": req2["requirements"],
        "results": r2["results"],
        "issued_results": exec2["issued_results"],
        "withheld": exec2["withheld"],
        "journal": r2["journal"],
    }

    # ---------------- 对照 2：合规试验占用甲站回条台 ----------------
    compliance = _load("compliance_test_occupancy.json")
    r3, req3 = _run_scheme(orders, cal, sold, readings, compliance, SCHEME_INCREMENTAL)
    exec3 = execute_at_equipment_post(req3, prior, readings)
    cf2 = {
        "scheme": SCHEME_INCREMENTAL,
        "calibration_version": cal.version,
        "compliance_occupancy": compliance,
        "committed": r3["committed"],
        "requirements": req3["requirements"],
        "results": r3["results"],
        "issued_results": exec3["issued_results"],
        "withheld": exec3["withheld"],
        "journal": r3["journal"],
    }

    # ---------------- 对照 3：分次受理 ----------------
    r4, req4 = _run_scheme(orders, cal, sold, readings, None, SCHEME_INCREMENTAL)
    exec4 = execute_at_equipment_post(req4, prior, readings)
    cf3 = {
        "scheme": SCHEME_INCREMENTAL,
        "calibration_version": cal.version,
        "committed": r4["committed"],
        "attempts": r4["attempts"],
        "deadlock_avoided": r4["deadlock_avoided"],
        "results": r4["results"],
        "occupancy": r4["occupancy"],
        "journal": r4["journal"],
        "issued_results": exec4["issued_results"],
        "withheld": exec4["withheld"],
    }

    full = {
        **main_report,
        "_counterfactuals": {
            "cf1_recalibrated": cf1,
            "cf2_receipt_hold": cf2,
            "incremental_scheme": cf3,
        },
    }
    write_report(os.path.join(OUT, "reverification_report.json"), full)

    # ---------------- 重开工具后的查询自检（只读持久化日志） ----------------
    reopened = json.load(open(os.path.join(OUT, "reverification_report.json")))
    slot_queries = {
        str(s): query_slot(reopened, s)
        for s in sorted({e["slot"] for e in reopened["journal"]})
    }
    line_queries = {
        line: query_line(reopened, line) for line in ("R1", "R2")
    }
    write_report(os.path.join(OUT, "reverification_slot_query.json"),
                 {"by_slot": slot_queries, "by_line": line_queries})

    _summary(full)


def _summary(rep: dict) -> None:
    print("== 双端复验（提前联合承诺，选定方案） ==")
    print(f"  整单生效={rep['committed']}  校准版本={rep['calibration_version']}")
    for req in rep["requirements"]:
        print(f"  {req['order_id']}（{req['line']}，{req['station_end']}站）："
              f"步骤={req['step_order']} 借用窗口={req['borrow_window']} "
              f"空等={req['bounded_idle_slots']} 恢复空等={req['recovery_idle_slots']} "
              f"截止={req['effective_deadline']} 可行={req['feasible']}")
    for r in rep["issued_results"]:
        print(f"  签发 {r['order_id']} -> {r['conclusion']}；"
              f"参考件归还@{r['reference_part']['returned_at_slot']} "
              f"领用@{r['reference_part']['picked_up_at_slot']}")
    for w in rep["withheld"]:
        print(f"  暂缓 {w['order_id']}：{w['reason']}")
    print("  占用时段：")
    for e in rep["occupancy"]:
        print(f"    {e['resource']} [{e['start']},{e['end']}] <- {e['order_id']}"
              f"（{e['purpose']}）")
    print("  逐格测量：")
    for e in sorted(rep["journal"], key=lambda x: x["slot"]):
        print(f"    slot {e['slot']}: {e['line']} {e['kind']} "
              f"读数{e['reading_db']} ({e['resource']})")

    cf = rep["_counterfactuals"]
    c1 = cf["cf1_recalibrated"]
    print("\n== 对照1：仅换校准材料（分次受理评估，逐单归因） ==")
    print(f"  版本={c1['calibration_version']}")
    for req in c1["requirements"]:
        print(f"  {req['order_id']}：可行={req['feasible']} "
              f"单排可行={req.get('individually_feasible')} "
              f"原因={req.get('infeasible_reason')}")
    print(f"  签发={[r['order_id'] for r in c1['issued_results']]} "
          f"暂缓={[(w['order_id'], w['reason']) for w in c1['withheld']]}")
    c2 = cf["cf2_receipt_hold"]
    print("\n== 对照2：合规试验占甲站回条台（分次受理评估） ==")
    for req in c2["requirements"]:
        print(f"  {req['order_id']}：可行={req['feasible']} "
              f"单排可行={req.get('individually_feasible')} "
              f"原因={req.get('infeasible_reason')}")
    print(f"  签发={[r['order_id'] for r in c2['issued_results']]}"
          f" 暂缓={[(w['order_id'], w['reason']) for w in c2['withheld']]}")
    c3 = cf["incremental_scheme"]
    print("\n== 对照3：分次受理 ==")
    print(f"  全部完成={c3['committed']} 尝试={c3['attempts']} "
          f"避免互相占住={c3['deadlock_avoided']}")
    for oid, r in c3["results"].items():
        print(f"  {oid}: done={r['done']} attempt={r.get('attempt')} "
              f"failure={r.get('failure')}")


if __name__ == "__main__":
    main()
