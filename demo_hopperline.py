"""污染影响核算端到端演示（无真实硬件；纯标准库）。

Run:  python3 demo_hopperline.py

逐场景打印两套架构（集中核算席 / 段边界）对同一事实集的裁决，以及工坊
领用、保管交接与 fail-closed 行为。
"""

from __future__ import annotations

from hopperline.model import Verdict
from hopperline.scenarios import (
    MATERIALS,
    ROUND,
    bad_facts_world,
    baseline_world,
    clean_receipt_removed,
    notice_moved_to_bypass,
    notice_other_round,
    run_central,
    run_segmented,
)
from hopperline.workshop import CourseRequest, Workshop

_LABEL = {
    Verdict.AFFECTED: "挂起(受影响)",
    Verdict.UNRESOLVED: "挂起(依据不足·尚待发回)",
    Verdict.CLEAR: "可交",
}


def hr(title: str) -> None:
    print()
    print("=" * 76)
    print(title)
    print("=" * 76)


def show(world, title: str) -> None:
    hr(title)
    desk = run_central(world)
    _, seg = run_segmented(world)
    d = desk.current.derivation
    print(f"  推导版本 {d.version}（内容哈希 {desk.current.content_hash[:12]}…）"
          f"  生效告示 {d.notice_ids}")
    for bag in world.bag_ids:
        cv = d.verdicts[bag]
        sv = seg[bag]
        flag = "✓" if cv.verdict == sv else "✗两架构不一致"
        extra = cv.blocking_notice or cv.voucher or (
            f"清洁回执切断@{cv.clean_receipt_seq}" if cv.clean_receipt_seq else "")
        print(f"  袋 {bag}: 集中={_LABEL[cv.verdict]:<22} 段边界={_LABEL[sv]:<22} "
              f"{flag}  依据: {'; '.join(cv.reasons)} {extra}")


def main() -> None:
    # 0. 基线
    base = baseline_world()
    show(base, "0. 基线：甲、乙先后过同一料斗；丙旁路；真实清洁后丁过斗；甲触发告示")
    desk = run_central(base)
    d = desk.current.derivation
    assert set(d.affected) == {"甲", "乙"} and set(d.clear) == {"丙", "丁"}

    # 1. 工坊消费 + 课程委托领用
    hr("1. 工坊消费告示：同轮有效委托下的安全领用与隔离拒领")
    ws = Workshop()
    for bag in base.bag_ids:
        ws.record_arrival(bag, ROUND, base.materials[bag])
        v = d.verdicts[bag]
        ws.consume(bag, v.verdict, d.version, v.blocking_notice)
    print("  到货顺序:", ws.arrival_order())
    e1 = ws.claim("丁", CourseRequest("REQ-丁", ROUND, MATERIALS["丁"], 1,
                                      material_of_bag=MATERIALS["丁"]))
    e2 = ws.claim("丙", CourseRequest("REQ-丙", ROUND, MATERIALS["丙"], 1))
    print(f"  丁（清洁后过斗）领取: {e1.state} —— {e1.reason}")
    print(f"  丙（物理旁路凭单）领取: {e2.state} —— {e2.reason}")
    refused = ws.claim("甲", CourseRequest("REQ-甲", ROUND, MATERIALS["甲"], 1))
    print(f"  甲（受影响）持委托领取: {refused.state} —— {refused.reason}（不记已领）")
    assert e1.state == e2.state == "released" and refused.state == "held"

    # 2. 保管交接
    hr("2. 另一保管员登录，凭原告示 N-甲 查未回收件")
    vmap = {b: v.verdict for b, v in d.verdicts.items()}
    rmap = {b: v.route for b, v in d.verdicts.items()}
    hov = ws.handover_query("保管员-李", "N-甲", vmap, rmap)
    print("  确定没过料斗（物理旁路凭单）:", hov["bypass_confirmed"])
    print("  实际过斗但被真实清洁隔开（可交，不属“没过料斗”）:", hov["hopper_clean_cleared"])
    print("  受影响挂起:", hov["affected_held"])
    print("  依据不足·尚待发回:", hov["insufficient_grounds"])
    print("  未回收合计（绝不假装收回）:", hov["unrecovered"])
    assert hov["unrecovered"] == ["甲", "乙"]
    assert hov["bypass_confirmed"] == ["丙"] and hov["hopper_clean_cleared"] == ["丁"]

    # 3. 告示位置改旁路
    show(notice_moved_to_bypass(),
         "3. 核准告示发生位置改成旁路丙所在的 B1：料斗侧停用范围消失")

    # 4. 告示来源换成另一轮
    show(notice_other_round(),
         "4. 告示来源换成真正的另一轮 R2：本轮事实不被波及")

    # 5. 去掉清洁回执
    show(clean_receipt_removed(),
         "5. 恢复甲告示、独立去掉丁之前的真实清洁回执（待清洁不切断）：丁也暂缓")

    # 6. 坏事实
    hr("6. 退化输入：伪造/越权信封拒收；旁路缺凭单 fail-closed")
    bad_world, bad_envs = bad_facts_world()
    ledger = bad_world.ledger()
    print(f"  账本拒收 {len(ledger.rejected)} 件（伪造料斗事实、越权签名）：")
    for env in ledger.rejected:
        print(f"    - signer={env.signer} kind={env.payload['kind']} "
              f"bag={env.payload.get('bag_id')}")
    desk_bad = run_central(bad_world)
    _, seg_bad = run_segmented(bad_world)
    for bag in bad_world.bag_ids:
        cv = desk_bad.current.derivation.verdicts[bag].verdict
        print(f"  袋 {bag}: {_LABEL[cv]}  段边界={_LABEL[seg_bad[bag]]}")
    assert desk_bad.current.derivation.verdicts["丙"].verdict == Verdict.UNRESOLVED

    # 7. 段架构 fail-closed
    hr("7. 段边界架构：过站停用范围被篡改（信号未确认）-> fail-closed")
    mesh, verdicts = run_segmented(base, corrupt_scope=True)
    print("  未确认过站:", mesh.unconfirmed_handoffs)
    for bag in ("甲", "乙"):
        assert verdicts[bag] in (Verdict.AFFECTED, Verdict.UNRESOLVED)
    print("  甲、乙均未被放行；丙的旁路凭单仍终止传播 ->", _LABEL[verdicts["丙"]])

    # 8. 版本边界
    hr("8. 版本边界与协调签收：事实变化逐版重推，旧版本签收不可改写")
    print(f"  基线共生成 {len(desk.versions)} 个内容寻址版本；"
          f"当前版本停用范围 {desk.stop_scope()['affected']}")
    so = desk.sign_off("WORKSHOP", "甲", "hold", at_version=desk.versions[0].derivation.version)
    print(f"  旧版本挂起签收仍可验: {desk.verify_signoff(so)}；"
          f"对甲的放行签收被接受? {desk.sign_off('WORKSHOP', '甲', 'release').accepted}")

    print("\n完成：污染告示圈定的不是某条名义支路，而是“实际同斗且未被真实清洁切断”的全部袋子。")


if __name__ == "__main__":
    main()
