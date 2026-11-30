"""第三阶段（共轨能耗）离线回归：凭据生成 → 班账 → 两种结算 → 后班授权。

运行：python3 tests/test_energy_rail.py
断言谜语逐句要求的关键性质：
  1) 耗量只认有版次校表的台架读数，页数不作为耗量依据；
  2) 确认(ACK)与补交(TX)、恢复(RESTORE)同样计费；
  3) 重复动作去重、校表版次不符的凭据拒收；
  4) 两种边界结算（独占核对格 / 逐侧核对）班耗一致、班前结账、防重复；
  5) 后班可借 = min(本班许可余量, 共轨结转余量)，四场景授权因果成立；
  6) 抢修迟到半格时，带校表指纹且动作/预留相符的证物足以解除预留。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from fractions import Fraction as F  # noqa: E402

from energy_rail import (  # noqa: E402
    load_config, make_calibration, issue_vouchers,
    build_class_ledgers, grant_for_next_class,
    settle_exclusive, settle_per_side, side_meter_readings,
    Calibration, Voucher,
)
from stage3_energy import run_scenario, gate_check  # noqa: E402


CFG = load_config()
CAL = make_calibration(CFG)


def _scenario(name):
    return run_scenario(CFG, CAL, name)


def test_calibration_costs_and_no_page_counting() -> None:
    # 校表台架读数：TX=2、ACK=1、RESTORE=1
    assert CAL.cost_of("TX") == F(2)
    assert CAL.cost_of("ACK") == F(1)
    assert CAL.cost_of("RESTORE") == F(1)
    # 凭据耗量取自校表，与“收了几页”无关：同种类动作耗量恒等
    base = _scenario("baseline")
    for view in base["class_views"].values():
        assert view["consumed_units"] == 6.0          # 2 TX*2 + 2 ACK*1
        assert view["kind_totals_units"] == {"TX": 4.0, "ACK": 2.0, "RESTORE": 0.0}
    print("校表台架读数计费、不按页数计量 测试通过")


def test_ack_and_restore_are_billable() -> None:
    late = _scenario("maintenance_late")
    b = late["class_views"]["B"]
    # 后班含一次台架恢复：2TX+2ACK+1RESTORE = 4+2+1 = 7
    assert b["kind_totals_units"]["RESTORE"] == 1.0
    assert b["consumed_units"] == 7.0
    extra = _scenario("extra_ack")
    a = extra["class_views"]["A"]
    # 前班一次额外实际确认多占一单位：ACK 合计 3
    assert a["kind_totals_units"]["ACK"] == 3.0 and a["consumed_units"] == 7.0
    print("确认/补交/恢复均计费 测试通过")


def test_dedup_and_calibration_version_reject() -> None:
    actions = [dict(x) for x in CFG["scenarios"]["baseline"]["actions"]]
    # 追加一条同 id 重复动作，必须被去重拦截
    actions.append(dict(actions[0]))
    vouchers, rejected = issue_vouchers(actions, CAL, accepted_cal_version=CAL.version)
    ids = [v.action_id for v in vouchers]
    assert len(ids) == len(set(ids)), "同一动作 id 不得重复入账"
    assert any("重复" in r for r in rejected)
    # 校表版次不符：所有凭据拒收
    old_cal = Calibration(CAL.material_id, CAL.version - 1, dict(CAL.action_cost))
    v2, r2 = issue_vouchers(actions[:1], old_cal, accepted_cal_version=CAL.version)
    assert v2 == [] and any("版次" in r for r in r2)
    print("重复去重与校表版次拒收 测试通过")


def test_two_settlements_agree_and_reconcile() -> None:
    for name in ("baseline", "extra_ack", "restore_reallocated", "maintenance_late"):
        sc = _scenario(name)
        ex, ps = sc["settlements"]["exclusive"], sc["settlements"]["per_side"]
        # 两种结算班耗完全一致，且都在班前结账、无重复无差异
        assert ex["class_consumed_units"] == ps["class_consumed_units"], name
        assert ex["reconciled_before_next_class"] and ps["reconciled_before_next_class"], name
        assert not ex["duplicates_blocked"] and not ps["duplicates_blocked"], name
        assert not ex["discrepancies"] and not ps["discrepancies"], name
        # 独占格占用一个交接时隙；逐侧核对不占
        assert ex["handoff_slot_used"] == 9.0 and ps["handoff_slot_used"] is None, name
    print("两种边界结算一致、班前结账、防重复 测试通过")


def test_grant_causality_across_scenarios() -> None:
    base = _scenario("baseline")["next_class_grants"]["B"]
    extra = _scenario("extra_ack")["next_class_grants"]["B"]
    restore = _scenario("restore_reallocated")["next_class_grants"]["B"]
    late = _scenario("maintenance_late")["next_class_grants"]["B"]

    # 基线：许可余量与共轨结转各 1，后班可借 1（标题之问的正面答案）
    assert base["signed"] and base["granted_units"] == 1.0
    # 前班多占：许可仍有余量，但共轨结转被吃到 0，后班不能再用原空档
    assert not extra["signed"]
    assert extra["permit_headroom_units"] == 1.0
    assert extra["rail_margin_carried_over_units"] == 0.0
    # 用量恢复后预批他人：共轨仍空，但本班许可余量被冻结为 0，不再获签
    assert not restore["signed"]
    assert restore["permit_headroom_units"] == 0.0
    assert restore["rail_margin_carried_over_units"] == 1.0
    # 抢修恢复实耗：两侧余量均归零
    assert not late["signed"]
    assert late["permit_headroom_units"] == 0.0
    assert late["rail_margin_carried_over_units"] == 0.0
    print("四场景后班授权因果 测试通过")


def test_late_evidence_releases_reservation() -> None:
    late = _scenario("maintenance_late")
    ev = late["settlements"]["per_side"]["late_evidence"]
    assert ev is not None
    assert ev["reservation_released"] is True
    assert ev["lateness_slots"] == 0.5
    # 反例：缺校表指纹的迟到证物不足以解除预留
    bad = {"reservation_id": "X", "action_id": "X", "reservation_action_id": "X",
           "lateness_slots": 0.5}  # 无 calibration_fp
    ledgers = build_class_ledgers(CFG, [])
    st = settle_per_side(CFG, ledgers, side_meter_readings(ledgers), bad)
    assert st.late_evidence["reservation_released"] is False
    assert not st.reconciled
    print("迟到证物解除预留规则 测试通过")


def test_class_views_are_partitioned() -> None:
    # 本班自查只能看到本班凭据，看不到另一班动作
    base = _scenario("baseline")
    a_ids = {v["action_id"] for v in base["class_views"]["A"]["vouchers"]}
    b_ids = {v["action_id"] for v in base["class_views"]["B"]["vouchers"]}
    assert a_ids and b_ids and a_ids.isdisjoint(b_ids)
    assert all(i.startswith("A-") for i in a_ids) and all(i.startswith("B-") for i in b_ids)
    print("分班用量视图隔离 测试通过")


def test_gate_requires_stage2_report() -> None:
    # 门禁函数本身不应在第二阶段报告存在时报错
    gate_check()
    print("第三阶段门禁（依赖第二阶段报告）测试通过")


if __name__ == "__main__":
    test_calibration_costs_and_no_page_counting()
    test_ack_and_restore_are_billable()
    test_dedup_and_calibration_version_reject()
    test_two_settlements_agree_and_reconcile()
    test_grant_causality_across_scenarios()
    test_late_evidence_releases_reservation()
    test_class_views_are_partitioned()
    test_gate_requires_stage2_report()
    print("全部共轨能耗测试通过")
