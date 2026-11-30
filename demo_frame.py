"""End-to-end demonstration of the calibration-frame qualification layer.

Run:  python3 demo_frame.py

Prints, for each required narrative, what the frame-review desk concludes and
what the receiving lab is allowed to hand over.  Also runs the two development
organisations on the same change history and shows they reach the same work
orders -- without ever stitching a two-range proof from two frames.
"""

from __future__ import annotations

import json

from probestation.frame_scenarios import (
    double_order,
    low_order,
    main_order_dual_pass,
    qualify_in_session,
    run_both_orgs,
    run_work_orders_both_orgs,
    swap_identical_ring_high_fails,
    synthetic_bench,
    withdraw_installed_clamp_high_hold,
)
from probestation.rig import SLOT_LABELS
from probestation.scenarios import INSERTION_A


def hr(title: str) -> None:
    print()
    print("=" * 74)
    print(title)
    print("=" * 74)


def show_window(label: str, w) -> None:
    print(f"  {label}")
    q = w.qual
    if q:
        print(f"    架 {q.assembly_id}")
        for r in q.ranges:
            ev = q.evidence[r]
            print(f"    档 {r:4s}: {ev.state:12s}  {ev.detail}")
    print(f"    可交: 双档单={'是' if w.usable['double'] else '否'}"
          f" / 低档单={'是' if w.usable['low_only'] else '否'}")


def main() -> None:
    hr("1. 正单：原型号探头已认证，新架低/高两档实测均过")
    show_window(main_order_dual_pass().label, main_order_dual_pass())

    hr("2. 源方换到外观相同的 R2：已支持低档，实测高档不合格")
    r2 = swap_identical_ring_high_fails()
    show_window(r2["window"].label, r2["window"])
    print("    说明: 旧高档证明仍在档，但不能拼到新架上 -> 双档单被挡，低档单可接")

    hr("3. 还原两档证明，只撤掉收货试验室所装夹具的高档自持")
    c = withdraw_installed_clamp_high_hold()
    print(f"    纸面证明覆盖: {list(c['qual'].ranges)}（两档都成立）")
    print(f"    双档单: {c['double'].status}  <- {c['double'].reason}")
    print(f"    低档单: {c['low'].status}")
    print("    本地夹具检查:", json.dumps(c["double"].checks, ensure_ascii=False))

    hr("4. 验收员新搭合成机位：原证明与后续修订各覆盖哪些可交工作单")
    for st in synthetic_bench()["stations"]:
        print(f"    {st['revision']:22s} 双档单={'可交' if st['covers_double'] else '不可交'}"
              f"  低档单={'可交' if st['covers_low'] else '不可交'}")
        print(f"      {st['note']}")

    hr("5. 两种开发组织，同一变动历史（R2 换环，高档实际不过）")
    out = run_both_orgs()
    print(f"  同一变动历史下两组织结论一致: {out['same_deliverable']}")
    for key, label in (("whole_rig_retest", "整架重测"),
                       ("impact_only", "只测受影响")):
        o = out[key]
        print(f"  [{label}] 交付: 双档={o.deliverable['double']} 低档={o.deliverable['low_only']}")
        print(f"     证据: {json.dumps(o.evidence_summary, ensure_ascii=False)}")
        print(f"     旧事实复核问题: {o.retained_problems}")
        print(f"     拒绝拼证: {o.stitch_blocked}")
    print(f"  低档在前 + 高档在后的拼证被接受? {out['stitched_dual_accepted']}  (必须 False)")
    print(f"  旧双档证明仍合法覆盖旧架? {out['old_dual_covers_old_assembly']}  (应为 True)")

    hr("6. 按同一变动历史完成两组工作单（两组织结果应相同）")
    wo = run_work_orders_both_orgs()
    for key, label in (("whole_rig_retest", "整架重测"),
                       ("impact_only", "只测受影响")):
        res = wo["work_orders"][key]
        print(f"  [{label}]")
        for kind, order in (("double", double_order()), ("low_only", low_order())):
            acc = res[kind]
            print(f"    {order.order_id:10s} -> {acc.status}  ({acc.reason})")

    hr("7. 在真实探头台会话中：装夹 -> 独立认槽 -> 标定 -> 核架")
    good = qualify_in_session()
    ac = good["approved_clamp"]
    print(f"    现场认槽: 槽 {ac.slot} 认回 {ac.recognized_probe}"
          f"（本架探头 {ac.expected_probe}）-> 装夹关系获准={ac.session_ok}")
    if good["calibration_report"]:
        ln = good["calibration_report"].lines[0]
        print(f"    标定: 槽 {ln.slot} 身份 {ln.identity} 换算 {ln.converted:.3f}")
    print(f"    核架签发档位: {list(good['qual'].ranges) if good['qual'] else None}")
    bad = qualify_in_session(slot="甲", insertion=INSERTION_A)
    acb = bad["approved_clamp"]
    print(f"    反例（此插入下甲槽实为 {acb.recognized_probe}）:"
          f" 获准={acb.session_ok} -> 签发档位={bad['qual']}（装夹关系不获准则一档不发）")

    print("\n完成。")


if __name__ == "__main__":
    main()
