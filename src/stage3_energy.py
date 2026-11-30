"""第三阶段编排：共轨凭据 → 班账 → 两种边界结算 → 后班余量授权。

前置门禁：第二阶段核验报告 outputs/verification_report.json 必须存在，
体现“先有真正的发收调度与有版次校表材料，才能做可核耗量凭据”。

四组场景（与谜语逐句对应）：
  baseline            两场各实收各页，恰好用掉 6 单位，各留 1 单位空档；
  extra_ack           前班一次实际确认多占 1 单位，原空档被吃，后班不能再用；
  restore_reallocated 用量恢复后，后班把 1 单位预先批准给他人，后班不再获签；
  maintenance_late    抢修最后一次回报迟到半格，验证迟到证物能否解除预留。

每个场景同时跑 exclusive（独占核对格）与 per_side（逐侧核对）两种结算，
二者使用同样的轨、时隙与许可，结果须在耗量与授权上一致，仅交接代价不同。
"""
from __future__ import annotations

import json
import os
import sys
from fractions import Fraction
from typing import Dict, List, Optional

sys.path.insert(0, os.path.dirname(__file__))

from energy_rail import (  # noqa: E402
    INPUT_PATH, OUT_PATH, F,
    load_config, make_calibration, issue_vouchers,
    build_class_ledgers, grant_for_next_class, settled_class_view,
    settle_exclusive, settle_per_side, side_meter_readings,
)

ROOT = os.path.join(os.path.dirname(__file__), "..")
OUT = os.path.join(ROOT, "outputs")


def gate_check() -> None:
    report = os.path.join(OUT, "verification_report.json")
    if not os.path.exists(report):
        raise SystemExit(
            "门禁失败：第二阶段发收调度核验报告尚未签发。请先运行 python3 src/verify.py"
        )


def _scenario_actions(cfg: dict, name: str) -> List[dict]:
    sc = cfg["scenarios"][name]
    if "actions" in sc:
        return [dict(a) for a in sc["actions"]]
    actions = [dict(a) for a in cfg["scenarios"][sc["base"]]["actions"]]
    actions.extend(dict(a) for a in sc.get("extra_actions", []))
    return actions


def _settlement_to_dict(st) -> dict:
    return {
        "mode": st.mode,
        "rail_total_capacity_units": float(st.rail_total),
        "sold_window_reserved_units": float(st.sold_reserved),
        "class_consumed_units": {k: float(v) for k, v in st.class_consumed.items()},
        "duplicates_blocked": st.duplicates_blocked,
        "discrepancies": st.discrepancies,
        "handoff_slot_used": (None if st.handoff_slot_used is None
                              else float(st.handoff_slot_used)),
        "reconciled_before_next_class": st.reconciled,
        "late_evidence": st.late_evidence,
    }


def _class_view(ledger) -> dict:
    """本班自查：只能看到本班用量、种类明细与获得的授权。"""
    return {
        "class": ledger.class_id,
        "role": ledger.role,
        "side": ledger.side,
        "permit_cap_units": float(ledger.permit_cap),
        "consumed_units": float(ledger.consumed()),
        "kind_totals_units": {k: float(v) for k, v in ledger.kind_totals().items()},
        "preapproved_out_units": float(ledger.preapproved_out),
        "permit_headroom_units": float(ledger.headroom()),
        "vouchers": [v.to_dict() for v in ledger.vouchers],
    }


def run_scenario(cfg: dict, cal, name: str) -> dict:
    sc = cfg["scenarios"][name]
    actions = _scenario_actions(cfg, name)
    preapprovals = sc.get("preapprovals", [])

    # 1) 真实调度动作 + 有版次校表 → 可核耗量凭据（版次不符/重复动作拒收）
    vouchers, rejected = issue_vouchers(actions, cal, accepted_cal_version=cal.version)

    # 2) 分班建账（本班只见本班凭据），叠加预批给他人的冻结单位
    ledgers = build_class_ledgers(cfg, vouchers, preapprovals)

    # 3) 两种班间边界结算（同样的轨/时隙/许可，防重复、班前结账）
    handoff = F(str(cfg["rail"]["handoff_slot"]))
    exclusive = settle_exclusive(cfg, ledgers, handoff)

    side_meters = side_meter_readings(ledgers)
    late_evidence = None
    if "late_report" in sc:
        lr = dict(sc["late_report"])
        lr["calibration_fp"] = cal.fingerprint()   # 迟到证物须带校表指纹才可采信
        late_evidence = lr
    per_side = settle_per_side(cfg, ledgers, side_meters, late_evidence)

    # 4) 后班授权：以结账后余量决定可借单位（不是凭页数）。
    # 两场在时间上先后接续：共轨余量只算一次，前班 A 在交接格结账后会话关闭，
    # 共轨余量结转给下一堂课 B；B 取 min(本班许可余量, 共轨结转余量)。
    # 注意：预批给他人的单位物理上仍留在轨上（计入共轨结转余量），但已从本班
    # 许可余量里冻结，故由 permit_headroom=0 这一侧拦截，两条上界口径互不重复。
    rail_total = F(str(cfg["rail"]["total_capacity_units"]))
    sold = sum((F(str(w["reserved_units"])) for w in cfg["sold_windows"]), F(0))
    consumed_all = sum((lg.consumed() for lg in ledgers.values()), F(0))
    rail_margin = rail_total - sold - consumed_all
    grants = {
        "A": settled_class_view(ledgers["A"], rail_margin),
        "B": grant_for_next_class(ledgers["B"], rail_margin),
    }

    return {
        "title": sc.get("title", name),
        "calibration_fp": cal.fingerprint(),
        "rejected_vouchers": rejected,
        "class_views": {cid: _class_view(lg) for cid, lg in ledgers.items()},
        "settlements": {
            "exclusive": _settlement_to_dict(exclusive),
            "per_side": _settlement_to_dict(per_side),
        },
        "next_class_grants": grants,
    }


def main() -> None:
    gate_check()
    cfg = load_config(INPUT_PATH)
    cal = make_calibration(cfg)

    report = {
        "rail_id": cfg["rail"]["rail_id"],
        "calibration": {
            "material": cal.material_id, "version": cal.version,
            "fingerprint": cal.fingerprint(),
            "action_cost_units": {k: float(v) for k, v in cal.action_cost.items()},
        },
        "scenarios": {},
    }
    for name in ("baseline", "extra_ack", "restore_reallocated", "maintenance_late"):
        report["scenarios"][name] = run_scenario(cfg, cal, name)

    os.makedirs(OUT, exist_ok=True)
    with open(OUT_PATH, "w") as fh:
        json.dump(report, fh, indent=2, ensure_ascii=False, default=float)
    print("共轨能耗报告已写出 → outputs/energy_rail_report.json")
    _print_summary(report)


def _print_summary(rep: dict) -> None:
    for name, sc in rep["scenarios"].items():
        print(f"\n== {name}：{sc['title']} ==")
        for cid, view in sc["class_views"].items():
            print(f"  {cid} 耗量={view['consumed_units']} "
                  f"明细={view['kind_totals_units']} "
                  f"预批出={view['preapproved_out_units']} "
                  f"许可余量={view['permit_headroom_units']}")
        for mode, st in sc["settlements"].items():
            print(f"  [{mode}] 已结账={st['reconciled_before_next_class']} "
                  f"班耗={st['class_consumed_units']} "
                  f"重复拦截={st['duplicates_blocked']} 差异={st['discrepancies']} "
                  f"交接格={st['handoff_slot_used']}"
                  + (f" 迟到证物={st['late_evidence']}" if st['late_evidence'] else ""))
        for cid, g in sc["next_class_grants"].items():
            print(f"  授权 {cid}: 签发={g['signed']} 可借单位={g['granted_units']} —— {g['reason']}")


if __name__ == "__main__":
    main()
