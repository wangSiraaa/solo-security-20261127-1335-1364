"""双端复验回归：工单顺序、共用参考件、占用时段、逐格测量、两种方案与两笔反事实。

运行：python3 tests/test_reverification.py
"""
import json
import os
import subprocess
import sys

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))

from reverification import (  # noqa: E402
    WorkOrder, RefCalibration,
    run_joint_commitment, run_incremental,
    issue_requirement, execute_at_equipment_post,
    query_slot, query_line,
    REF, PORT, RECEIPT,
)


def _orders():
    raw = json.load(open(os.path.join(ROOT, "inputs", "reverification_orders.json")))
    return [
        WorkOrder(o["order_id"], o["station_end"], o["line"], o["steps"],
                  o["booked_start_slot"], o["arrival_delay_slots"],
                  o["deadline_slot"], o["grace_slots"], o["materials_complete"],
                  o.get("recovery_after_send_recv_slots", 0))
        for o in raw["orders"]
    ]


def _cal(name="reference_part.json"):
    return RefCalibration.from_json(
        json.load(open(os.path.join(ROOT, "inputs", name))))


def _prior():
    return json.load(open(os.path.join(ROOT, "inputs", "equipment_post_state.json")))


def _readings():
    return {"R1": (1.86, 2.46), "R2": (5.05, 5.65), "reference": (0.46, 0.48)}


def test_positions_and_shared_ref():
    orders = _orders()
    cal = _cal()
    sold = set(_prior()["sold_ref_part_slots"])
    res = run_joint_commitment(orders, cal, sold, _readings())
    assert res["committed"], res["note"]

    by_id = {p["order_id"]: p for p in res["placements"]}
    jia = {s["step"]: s["slot"] for s in by_id["REV-JIA"]["steps"]}
    yi = {s["step"]: s["slot"] for s in by_id["REV-YI"]["steps"]}

    # 甲先发收后核参考件；乙先核参考件后发收 —— 工序相反
    assert jia["send_recv"] < jia["reference"]
    assert yi["reference"] < yi["send_recv"]

    # 唯一参考件在任何格至多被一单占用；两单各拿到一次核参考件
    ref_entries = [e for e in res["occupancy"] if e["resource"] == REF]
    assert len(ref_entries) == 2
    assert sum(e["end"] - e["start"] + 1 for e in ref_entries) == 2
    # 模拟端口同一格不并发
    port_slots = [e["start"] for e in res["occupancy"] if e["resource"] == PORT]
    assert len(port_slots) == len(set(port_slots))

    # 甲比预约晚一格（arrival = booked + 1）
    jia_req = next(r for r in issue_requirement(orders, cal, res)["requirements"]
                   if r["order_id"] == "REV-JIA")
    assert jia_req["arrival_slot"] == next(
        o for o in orders if o.order_id == "REV-JIA").booked_start_slot + 1


def test_requirement_fields():
    orders = _orders()
    cal = _cal()
    sold = set(_prior()["sold_ref_part_slots"])
    res = run_joint_commitment(orders, cal, sold, _readings())
    req = issue_requirement(orders, cal, res, sold, _readings())
    for r in req["requirements"]:
        assert r["calibration_version"] == cal.version
        assert r["borrow_window"] == list(cal.window_for(r["line"]))
        assert r["recovery_idle_slots"] == next(
            o for o in orders if o.order_id == r["order_id"]
        ).recovery_after_send_recv_slots
        assert r["bounded_idle_slots"] is not None


def test_equipment_post_custody():
    orders = _orders()
    cal = _cal()
    sold = set(_prior()["sold_ref_part_slots"])
    res = run_joint_commitment(orders, cal, sold, _readings())
    req = issue_requirement(orders, cal, res, sold, _readings())
    ex = execute_at_equipment_post(req, _prior(), _readings())
    assert {r["order_id"] for r in ex["issued_results"]} == {"REV-JIA", "REV-YI"}
    assert all(r["conclusion"] == "可复验" for r in ex["issued_results"])
    # 前脚归还、后脚领用：第二单的 borrowed_from_returned_at_slot 等于第一单归还格
    chain = sorted(ex["custody_chain"], key=lambda c: c["physical_order"])
    assert chain[0]["borrowed_from_returned_at_slot"] is None
    assert chain[1]["borrowed_from_returned_at_slot"] == chain[0]["returned_at_slot"]


def test_cf1_recalibrated_blocks_yi_only():
    orders = _orders()
    cal2 = _cal("reference_part_recalibrated.json")
    sold = set(_prior()["sold_ref_part_slots"])
    # 分次受理评估：归一因到乙跨截止
    res = run_incremental(orders, cal2, sold, _readings())
    req = issue_requirement(orders, cal2, res, sold, _readings())
    ex = execute_at_equipment_post(req, _prior(), _readings())
    issued = {r["order_id"] for r in ex["issued_results"]}
    assert "REV-YI" not in issued, "换校准材料后乙必用参考件跨截止，不得给乙发完成单"
    yi_req = next(r for r in req["requirements"] if r["order_id"] == "REV-YI")
    assert yi_req["borrow_window"] == [15, 18]


def test_cf2_receipt_hold_blocks_jia_only():
    orders = _orders()
    cal = _cal()
    sold = set(_prior()["sold_ref_part_slots"])
    compliance = json.load(open(os.path.join(
        ROOT, "inputs", "compliance_test_occupancy.json")))
    res = run_incremental(orders, cal, sold, _readings(), compliance)
    req = issue_requirement(orders, cal, res, sold, _readings(), compliance)
    ex = execute_at_equipment_post(req, _prior(), _readings())
    issued = {r["order_id"] for r in ex["issued_results"]}
    assert "REV-JIA" not in issued, "回条台被占时不能凭材料认定甲已核实"
    assert "REV-YI" in issued


def test_joint_commitment_recovery_on_rejection():
    orders = _orders()
    cal = _cal()
    sold = set(_prior()["sold_ref_part_slots"])
    # 乙未确认 -> 整体不生效、恢复现场、不签发
    res = run_joint_commitment(orders, cal, sold, _readings(),
                               confirmations={"REV-YI": False})
    assert not res["committed"] and res["recovered"]
    assert res["occupancy"] == [] and res["journal"] == []


def test_incremental_deadlock_avoidance():
    """两单都想用唯一参考件的同一格：分次受理须归还未完成那单的占用，不留互占。"""
    cal = RefCalibration(version="tight", open_slot=10, close_slot=10)
    # OB 先发收（占用端口/回条台）再核参考件；端口被发收与核参考件共用，
    # 与 OA 的核参考件在同一格争抢，必然产生部分占用后再失败。
    oa = WorkOrder("OA", "A", "R1", ["reference"], 10, 0, 12, 0, True)
    ob = WorkOrder("OB", "B", "R2", ["send_recv", "reference"], 10, 0, 12, 0, True)
    res = run_incremental([oa, ob], cal, set(), _readings(), max_retries=4)
    done = [k for k, r in res["results"].items() if r["done"]]
    # 唯一参考件同一格不可能两单都核；至多一单完成
    assert len(done) <= 1, res["results"]
    # 未完成那单若曾取得部分占用，必须显式归还
    for oid, r in res["results"].items():
        if not r["done"]:
            assert r.get("requeued")
            if r.get("returned_occupancy"):
                # 归还的占用不得残留在最终账本
                assert all(e["order_id"] != oid for e in res["occupancy"])
    # 结算后账本不得残留未完成单的占用（避免互相占住）
    for oid, r in res["results"].items():
        if not r["done"]:
            assert all(e["order_id"] != oid for e in res["occupancy"])


def test_grace_slot_is_load_bearing():
    """甲的迟到使最后一步恰落在截止+宽限那一格：若取消宽限则应判不可行。"""
    orders = _orders()
    jia = next(o for o in orders if o.order_id == "REV-JIA")
    assert jia.arrival_delay_slots == 1  # 比预约晚一格
    cal = _cal()
    sold = set(_prior()["sold_ref_part_slots"])
    res = run_joint_commitment(orders, cal, sold, _readings())
    jia_steps = next(p["steps"] for p in res["placements"]
                     if p["order_id"] == "REV-JIA")
    last = max(s["slot"] for s in jia_steps)
    assert last == jia.deadline_slot + jia.grace_slots, (last, jia.effective_deadline)
    # 去掉宽限（grace=0）后，同一排期应判逾截止、不可行
    strict = WorkOrder("REV-JIA", jia.station_end, jia.line, jia.steps,
                       jia.booked_start_slot, jia.arrival_delay_slots,
                       jia.deadline_slot, 0, jia.materials_complete,
                       jia.recovery_after_send_recv_slots)
    others = [o for o in orders if o.order_id != "REV-JIA"]
    strict_res = run_incremental([strict] + others, cal, sold, _readings())
    assert not strict_res["results"]["REV-JIA"]["done"]


def test_reopen_slot_query():
    _run_runner()
    rep = json.load(open(os.path.join(ROOT, "outputs", "reverification_report.json")))
    # 每一格至少被记过一次，且 by_line 能还原两条线各自的测量
    assert rep["journal"]
    for e in rep["journal"]:
        assert query_slot(rep, e["slot"])
    lines = {e["line"] for e in rep["journal"]}
    assert lines == {"R1", "R2"}
    assert query_line(rep, "R1") and query_line(rep, "R2")


def _run_runner():
    subprocess.run([sys.executable, os.path.join(ROOT, "src", "patrol_analysis.py")],
                   cwd=ROOT, check=True, capture_output=True)
    subprocess.run([sys.executable, os.path.join(ROOT, "src", "reverification_runner.py")],
                   cwd=ROOT, check=True, capture_output=True)


if __name__ == "__main__":
    test_positions_and_shared_ref()
    test_requirement_fields()
    test_equipment_post_custody()
    test_cf1_recalibrated_blocks_yi_only()
    test_cf2_receipt_hold_blocks_jia_only()
    test_joint_commitment_recovery_on_rejection()
    test_incremental_deadlock_avoidance()
    test_grace_slot_is_load_bearing()
    test_reopen_slot_query()
    print("双端复验回归全部断言通过")
