"""保全链端到端演示（虚构设备，stdlib only）。

运行:  python3 demo_custody.py
逐条演示：普通单两路皆通、张瓶李戴被拒、占柜不得改写、重开查验、封签损伤
挂起、台账断段挂起、普通换外套两路办到底、分装静默改指被拒。
"""

from __future__ import annotations

from custodychain.scenarios import (
    broken_ledger_segment_holds,
    damaged_seal_holds,
    declared_subdivision,
    foreign_measurement_rejected,
    normal_order,
    occupied_cabinet_not_rewritten,
    relabel_survives_label_change,
    reopen_round,
    silent_retarget_after_subdivision_rejected,
)


def hr(title: str) -> None:
    print()
    print("=" * 72)
    print(title)
    print("=" * 72)


def show_verdict(v, prefix="  ") -> None:
    print(f"{prefix}公共底线: {'通过' if v.base_ok else '硬伤 ' + '; '.join(v.base_errors)}")
    print(f"{prefix}封签路线: {'走通' if v.seal.ok else '挂起/拒收 ' + '; '.join(v.seal.holds + v.seal.rejected)}")
    print(f"{prefix}台账路线: {'走通' if v.ledger.ok else '挂起/拒收 ' + '; '.join(v.ledger.holds + v.ledger.rejected)}")
    print(f"{prefix}复核室是否接收: {'是' if v.accepted else '否'}")


def main() -> None:
    hr("0. 普通单：新瓶→一号架靠左→换外套→二号架右侧→复核室见证入库")
    world, bottle, ledger, seal, result = normal_order()
    print("  外套标签变化:", ledger.labels_seen(), "（内瓶身份始终是", bottle.bottle_id, "）")
    print("  受理:", result.accepted, "柜位:", result.cabinet, "|", result.reason)
    show_verdict(result.verdict)
    print("  走过的站:", result.verdict.ledger.stations)

    hr("1. 张瓶李戴：同探头对乙瓶的有效测量，改挂到甲瓶凭证")
    _w, _l, verdict = foreign_measurement_rejected()
    show_verdict(verdict)

    hr("2. 占柜：原保留柜被以前一单占用，当前单不得写成已交柜")
    _w, _b, _l, _s, blocked, freed = occupied_cabinet_not_rewritten()
    print("  申请 cab-7:", blocked.accepted, "|", blocked.reason)
    print("  改申请空柜 cab-8:", freed.accepted, "|", freed.reason)

    hr("3. 一轮重开：站间停留后，持单者对同一实体再查验")
    _w, b2, _l, _s, first, (re_verdict, trace) = reopen_round()
    print("  首次受理:", first.accepted, "；重开验链:", re_verdict.accepted)
    print("  按原入口回溯:", trace)

    hr("4. 封签损伤：封签路线挂起，台账路线独立成立，整链仍可接收")
    _w, _l, seal3, verdict = damaged_seal_holds()
    print("  封签完好?", seal3.intact)
    show_verdict(verdict)

    hr("5. 台账断段：接收站实收副签缺失，台账路线挂起，封签路线仍成立")
    _w, _l, verdict = broken_ledger_segment_holds()
    show_verdict(verdict)

    hr("6. 无争议普通换外套：标签大变，两条路线都办到底")
    _w, b7, l7, verdict = relabel_survives_label_change()
    print("  标签轨迹:", l7.labels_seen())
    show_verdict(verdict)

    hr("7. 分装：声明可追溯；静默改指另一样件被拒")
    _w, parent, child, pl, cl = declared_subdivision()
    sub = next(e for e in pl.events if e.kind == "subdivide")
    print("  子单", sub.body["child_bottle_id"], "如实引用父实体", sub.body["parent_bottle_id"])
    _w, _pl, bad = silent_retarget_after_subdivision_rejected()
    print("  静默改指后接收:", bad.accepted, "|", bad.base_errors)

    print("\n完成。")


if __name__ == "__main__":
    main()
