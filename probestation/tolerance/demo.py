"""End-to-end demonstration of the integer-paper / exact-rational attachment.

Run:  python3 -m probestation.tolerance.demo

It walks every decision the task names, using only exact rationals:

1. 49/10 and 51/10 both print integer 5 on paper, yet against an inclusive
   limit of exactly 5 one is admitted and the other gets a rejection slip;
2. a value sitting exactly on 5 is admitted under the inclusive policy and
   rejected when only the order's equality policy is flipped;
3. correcting the current calibration (49/10 -> 51/10) while the paper still
   prints 5 and the order is unchanged flips the release;
4. withdrawing the customer agent scope blocks an otherwise good piece;
5. an order in an equivalent unit reaches the same physical verdict, and the
   old paper card still drives the legacy lookup at the original bench;
6. the two attachment designs (standardised value vs sealed raw segment)
   reach identical verdicts.
"""

from __future__ import annotations

from fractions import Fraction

from .credential import MODE_RAW, MODE_STANDARD
from .factory import (
    PROBE,
    REV_R1,
    mode_a_window,
    mode_b_window,
    order_in_u,
    order_in_v,
    policy,
    registry_r1_current,
    registry_r2_current,
    registry_with_boundary,
    station,
    unit_table,
)
from .sampling import Role


def _hr(title: str) -> None:
    print()
    print("=" * 76)
    print(title)
    print("=" * 76)


def _decide(window, st, reading, order):
    assert st.verify_attachment(Role.WINDOW, reading.token)  # independent cross-check
    return window.evaluate(Role.WINDOW, reading.token, order, reading.item_id)


def main() -> None:
    order5 = order_in_u(Fraction(5))

    _hr("1. 同样纸面整数 5：49/10 可领，51/10 超差（界限恰好 5，含等号）")
    r1, r2 = registry_r1_current(), registry_r2_current()
    s1, s2 = station(r1), station(r2)
    piece49 = s1.take_reading(Role.METROLOGIST, PROBE, 5, "件-49/10", MODE_STANDARD)
    piece51 = s2.take_reading(Role.METROLOGIST, PROBE, 5, "件-51/10", MODE_STANDARD)
    for reading, st, reg in ((piece49, s1, r1), (piece51, s2, r2)):
        v = _decide(mode_a_window(reg, policy(), st), st, reading, order5)
        print(f"  实测 {reading.value.value} U -> 纸面只印 {reading.card.printed_integer}"
              f"（版本 {reading.value.revision}）: {v.delivery_or_slip}")
    assert piece49.card.printed_integer == piece51.card.printed_integer == 5

    _hr("2. 交界正好 5：含等号可领；只把订单改成不含等号即超差")
    rb = registry_with_boundary()
    sb = station(rb)
    edge = sb.take_reading(Role.METROLOGIST, PROBE, 5, "件-交界", MODE_STANDARD)
    wb = mode_a_window(rb, policy(), sb)
    print("  含等号:", _decide(wb, sb, edge, order_in_u(Fraction(5), True)).delivery_or_slip)
    print("  不含等号:", _decide(wb, sb, edge, order_in_u(Fraction(5), False)).delivery_or_slip)

    _hr("3. 仅纠正当前标定（R1 49/10 -> R2 51/10），纸面 5 与同一订单不变，放行翻转")
    before = s1.take_reading(Role.METROLOGIST, PROBE, 5, "件-纠正前", MODE_STANDARD)
    after = s2.take_reading(Role.METROLOGIST, PROBE, 5, "件-纠正后", MODE_STANDARD)
    vb = _decide(mode_a_window(r1, policy(), s1), s1, before, order5)
    va = _decide(mode_a_window(r2, policy(), s2), s2, after, order5)
    print(f"  纠正前 实测 {before.value.value}（纸面 {before.card.printed_integer}）: {vb.delivery_or_slip}")
    print(f"  纠正后 实测 {after.value.value}（纸面 {after.card.printed_integer}）: {va.delivery_or_slip}")
    # an attachment still pinned to the retired R1 is refused for new admission
    stale = mode_a_window(r2, policy(), s1).evaluate(
        Role.WINDOW, before.token, order5, before.item_id)
    print("  旧 R1 附证拿到现行窗口:", stale.delivery_or_slip)

    _hr("4. 恢复实际 49/10，仅撤去该客户代理范围：测量有效仍不可交件")
    good = s1.take_reading(Role.METROLOGIST, PROBE, 5, "件-撤权", MODE_STANDARD)
    v_granted = _decide(mode_a_window(r1, policy(True), s1), s1, good, order5)
    v_revoked = _decide(mode_a_window(r1, policy(False), s1), s1, good, order5)
    print("  授权在:", v_granted.delivery_or_slip)
    print("  撤权后:", v_revoked.delivery_or_slip)

    _hr("5. 等价值单位新单同一物理判决；原纸仍可在旧台按卡查回")
    table = unit_table()
    limit_v = table.from_standard(Fraction(5), "V")  # 5 U = 15/7 V
    order_v = order_in_v(limit_v)
    v51 = _decide(mode_a_window(r2, policy(), s2), s2, piece51, order_v)
    v49 = _decide(mode_a_window(r1, policy(), s1), s1, piece49, order_v)
    print(f"  V 单界限 {limit_v} V；51/10 件: {v51.delivery_or_slip}；49/10 件: {v49.delivery_or_slip}")
    print(f"  两者换算到标准单位的实测分别为 {v51.measured_standard}、{v49.measured_standard}")
    entry = s1.legacy_lookup(Role.TELLER, piece49.card)
    print(f"  旧台按纸卡 {piece49.card.card_serial} 查回: 件={entry.item_id} "
          f"纸面={entry.paper_integer} 实测原值={entry.value} {entry.unit} 版本={entry.revision}")

    _hr("6. 两种附证设计判决一致（模式一标准化值 / 模式二封原始分段）")
    for reg, label, expect in ((r1, "49/10 世界", True), (r2, "51/10 世界", False)):
        st = station(reg)
        wa, wb2 = mode_a_window(reg, policy(), st), mode_b_window(reg, policy(), st)
        ra = st.take_reading(Role.METROLOGIST, PROBE, 5, f"{label}-A", MODE_STANDARD)
        rb2 = st.take_reading(Role.METROLOGIST, PROBE, 5, f"{label}-B", MODE_RAW)
        va = _decide(wa, st, ra, order5)
        vb2 = _decide(wb2, st, rb2, order5)
        assert va.admitted == vb2.admitted == expect
        print(f"  {label}: 模式一={va.delivery_or_slip} | 模式二={vb2.delivery_or_slip}")

    _hr("7. 权限：普通柜员看不到标定表，也不能对别人的读数任意试问")
    try:
        s1.inspect_curve(Role.TELLER, PROBE, REV_R1)
    except PermissionError as exc:
        print("  柜员查标定表被拒:", exc)
    try:
        s1.arbitrary_reading(Role.TELLER, PROBE, 5)
    except PermissionError as exc:
        print("  柜员任意精度查询被拒:", exc)
    print("  附证模式枚举可用，授权判决接口仅装模窗口角色可调（测试覆盖）。")

    print("\n完成：所有比较均为精确有理数，无浮点进入任何判决。")


if __name__ == "__main__":
    main()
