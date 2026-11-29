"""End-to-end demonstration of the warehouse hand-over / correction desk.

Run:  python3 demo_handover.py

This complements ``demo.py`` (the metrology side).  It prints the stepwise
operations the brief asks for: receiver scan -> correction effective -> buyer
confirmation, plus the two legal routes to the same hand-over promise.
"""

from __future__ import annotations

import json

from probestation.workshops import (
    dual_route_workshop,
    scope_move_and_restore_workshop,
    three_operation_workshop,
    tray_receipt_recovery_workshop,
    withdraw_permit_workshop,
)


def hr(title: str) -> None:
    print()
    print("=" * 74)
    print(title)
    print("=" * 74)


def show_work(wh, work, label: str) -> None:
    ok, why = wh.check_permit(work)
    print(f"    {label}: status={work.status}  permit={'ok' if ok else why}")


def main() -> None:
    # ---------------------------------------------------------------- 1
    hr("1. 三步操作：出库扫码 -> 计量所更正生效 -> 客户最终确认")
    w = three_operation_workshop()
    wh = w.warehouse
    for line in w.log:
        print("  " + line)
    print()
    print("  托盘核对（同一 P-B2 上/下午都读到 200，但按轮次分账）:")
    for tray, work in (("TR-1 首件(R1)", w.first_tray),
                       ("TR-2 第二件(R1)", w.second_tray),
                       ("TR-3 下一轮(R2)", w.next_round_tray)):
        show_work(wh, work, tray)
    st = wh.delivery_status(w.first_delivery_no)
    print(f"    首件回执原样保留 = {wh.receipt_kept(w.first_delivery_no)}  "
          f"更正需通知 = {st.correction_notice}")
    print(f"    库存扣减记录 = {[d['tray_id'] for d in wh.deductions]} "
          f"（通知不重新扣库存）")
    print("  生效簿（追加写，不覆盖）:")
    for r in wh.effective:
        print(f"    seq{r.seq} {r.round}/{r.probe_id}: {r.verdict} ({r.action})")

    # ---------------------------------------------------------------- 2
    hr("2. 可发行更正件：沿用原会话签验与槽归属，独立标定修订")
    report, doc = wh.reissue_correction_report(w.correction_id)
    print(f"  更正号 {doc['correction_id']}  影响轮次 {doc['affected_rounds']}")
    print(f"  独立标定修订 {doc['independent_revision']}")
    print(f"  原值→新评价: {doc['old_verdict_summary']} -> {doc['new_verdict']}")
    print(f"  文档签名 doc_tag = {doc['doc_tag'][:24]}…")
    for e in doc["round_entries"]:
        print(f"    {e['round']}/{e['probe_id']}: {e['old_verdict']} -> "
              f"{e['new_verdict']}  revision={e['curve_revision']}")

    # ---------------------------------------------------------------- 3
    hr("3. 修订范围移到另一轮：第二件由停验变可交；随后恢复工票原样")
    s = scope_move_and_restore_workshop()
    for line in s.log:
        print("  " + line)
    print(f"    第二件最终状态 = {s.second_tray.status}  "
          f"交割号 = {s.second_delivery_no}")

    # ---------------------------------------------------------------- 4
    hr("4. 下一轮正单买家名下收回装卸许可：托盘仍留仓")
    wp = withdraw_permit_workshop()
    for line in wp.log:
        print("  " + line)
    print(f"    托盘位置 = {wp.warehouse.tray_location('TR-3')}")

    # ---------------------------------------------------------------- 5
    hr("5. 窗口换班：凭托盘收条定位旧交割态（原签收页已遗失）")
    rc = tray_receipt_recovery_workshop()
    for line in rc.log:
        print("  " + line)
    for row in rc.warehouse.locate_tray("TR-1"):
        print("    " + json.dumps(row, ensure_ascii=False))

    # ---------------------------------------------------------------- 6
    hr("6. 任选：受控交割顺序 与 可撤准备签 两条路，承接同一承诺")
    d = dual_route_workshop()
    for line in d.log:
        print("  " + line)
    print(f"    受控路线实交 = {d.controlled_delivery_no}")
    print(f"    准备签在留验托盘上书 = {d.advisory_held_label_status}")

    print("\n完成。")


if __name__ == "__main__":
    main()
