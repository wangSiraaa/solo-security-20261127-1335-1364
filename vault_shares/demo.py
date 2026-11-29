"""端到端模拟：库门目验片的发行、寄送与两站/正常室验收。

运行：python3 -m vault_shares.demo
全程不联网、不读系统字体；密图取自 FontStudio 的真实 lock 画布与小片测试图。
"""

from __future__ import annotations

import random

from subtitle_studio import FontStudio

from .grids import Grid, ShareKind
from .mailer import IssueLedger
from .rooms import Room, RoomCapability, Verdict
from .security import verify_single_share_indistinguishable


def _hr(title: str) -> None:
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def _show_grid(grid: Grid) -> str:
    return grid.render(filled="█", empty="·")


def fontstudio_secret(text: str, *, line_width: int) -> Grid:
    """从 FontStudio 真实锁定一副版面，取黑白格作为库门说明。"""

    studio = FontStudio()
    receipt = studio.import_path("packages/fangyuan.json")
    lock = studio.lock_layout(
        text,
        package_id=receipt["package_id"],
        font_size=5,
        line_width=line_width,
    )
    canvas = studio.read_canvas(lock["lock_id"])
    secret = Grid.from_fontstudio_canvas(canvas)
    print(f"[FontStudio] lock={lock['lock_id']}  画布 {secret.width}x{secret.height}")
    return secret


def main() -> None:
    rng = random.Random(20261129)

    # ------------------------------------------------------------------
    _hr("一、馆内：从 FontStudio 真实锁下两张等尺寸的三格宽小锁版")
    # 用小片测试图模拟“两种等尺寸说明”；它们也用于后面的穷举安全核对。
    lock_alpha = Grid.from_rows([
        [1, 0, 1],
        [0, 1, 0],
        [1, 0, 1],
    ])
    lock_beta = Grid.from_rows([
        [1, 1, 0],
        [0, 1, 0],
        [0, 1, 1],
    ])
    print("甲版说明 A（3x3）：\n" + _show_grid(lock_alpha))
    print("乙版说明 B（3x3，与 A 等尺寸）：\n" + _show_grid(lock_beta))

    # 再用 FontStudio 锁一张真实版面，证明密图来源是真实排版机。
    real_secret = fontstudio_secret("永", line_width=4)
    print("FontStudio 锁定的“永”字画布：\n" + _show_grid(real_secret))

    # ------------------------------------------------------------------
    _hr("二、馆内发行：两单各两片，分席目录独立；馆外只拿信封与合同")
    ledger = IssueLedger()
    visual_contract, v_env1, v_env2 = ledger.issue("ORD-V", lock_alpha, ShareKind.VISUAL, rng)
    digital_contract, d_env1, d_env2 = ledger.issue("ORD-D", lock_beta, ShareKind.DIGITAL, rng)

    for seat in (1, 2):
        entries = ledger.catalogs[seat].entries()
        print(f"第 {seat} 席寄送目录（只见版式/寄片号/尺寸，不见内容）：")
        for entry in entries:
            print(
                f"  {entry.mail_id}  版式={entry.kind.value:<7} "
                f"尺寸={entry.width}x{entry.height}  版次={entry.edition}  状态={entry.state}"
            )
    print(f"\n视觉单合同：要求 {visual_contract.required_device}，"
          f"物理片宽 {visual_contract.physical_width}（灯箱需看到完整横向像素对）")
    print(f"数字单合同：要求 {digital_contract.required_device}，"
          f"片宽 {digital_contract.physical_width}（校准置换仅存合同，不随片寄出）")

    # ------------------------------------------------------------------
    _hr("三、两个付费站 + 一间正常室：合同能力与现场交件承诺")
    station_jia = Room("甲站（仅六格宽断电灯箱）", RoomCapability(lightbox_width=6))
    station_yi = Room("乙站（仅三格宽双路读头）", RoomCapability(reader_width=3))
    normal = Room(
        "正常室（六格灯箱 + 三格双路读头）",
        RoomCapability(lightbox_width=6, reader_width=3),
    )
    for room in (station_jia, station_yi, normal):
        room.install_contract(visual_contract)
        room.install_contract(digital_contract)

    cases = [
        ("视觉单 -> 甲站（灯箱断电仍可看）", station_jia, "ORD-V", (v_env1, v_env2), False),
        ("视觉单 -> 乙站（无灯箱）", station_yi, "ORD-V", (v_env1, v_env2), False),
        ("数字单 -> 乙站（双路读头）", station_yi, "ORD-D", (d_env1, d_env2), True),
        ("数字单 -> 甲站（无读头）", station_jia, "ORD-D", (d_env1, d_env2), True),
        ("视觉单 -> 正常室", normal, "ORD-V", (v_env1, v_env2), True),
        ("数字单 -> 正常室", normal, "ORD-D", (d_env1, d_env2), True),
    ]
    for title, room, order_id, envelopes, power in cases:
        receipt = room.intake(order_id, envelopes, power_on=power)
        print(f"\n{title}\n  -> {receipt.verdict.value}: {receipt.reason}")
        if receipt.signed:
            visible = Grid.from_dict(receipt.visible_grid)
            print("  实读说明：\n" + "\n".join("    " + line for line in _show_grid(visible).splitlines()))

    # ------------------------------------------------------------------
    _hr("四、串单：只把第二片换成另一发行单的同尺寸片")
    other_contract, other_e1, other_e2 = ledger.issue(
        "ORD-X", lock_alpha, ShareKind.DIGITAL, rng
    )
    # ORD-X 的第二片与 ORD-D 同为 3x3 数字编码格，尺寸完全相同。
    tampered = normal.intake("ORD-D", (d_env1, other_e2))
    print(f"正常室收 ORD-D 但第二片来自 ORD-X：\n  -> {tampered.verdict.value}: {tampered.reason}")

    print("\n恢复正确两片后，正常室重新验收：")
    recovered = normal.intake("ORD-D", (d_env1, d_env2))
    print(f"  -> {recovered.verdict.value}: {recovered.reason}")

    # ------------------------------------------------------------------
    _hr("五、只改观测宽度或读头能力：验实际能读的版与签收/缺件回单")
    narrow_box = Room("窄灯箱室（视口仅三格宽）", RoomCapability(lightbox_width=3, reader_width=3))
    narrow_box.install_contract(visual_contract)
    narrow_box.install_contract(digital_contract)
    cut = narrow_box.intake("ORD-V", (v_env1, v_env2))
    print(f"视觉单进三格宽灯箱（片宽六格）：\n  -> {cut.verdict.value}: {cut.reason}")

    wide_reader = Room("宽读头室（读幅六格但无灯箱）", RoomCapability(reader_width=6))
    wide_reader.install_contract(digital_contract)
    wide_reader.install_contract(visual_contract)
    no_light = wide_reader.intake("ORD-V", (v_env1, v_env2))
    print(f"视觉单进只有双路读头的室：\n  -> {no_light.verdict.value}: {no_light.reason}")
    digital_ok = wide_reader.intake("ORD-D", (d_env1, d_env2))
    print(f"同一室收数字单：\n  -> {digital_ok.verdict.value}: {digital_ok.reason}")

    print("\n普通灯箱叠两张数字编码格（无读头、无校准）：")
    from .devices import LightBox
    photo = LightBox(6).read(d_env1._contents.share, d_env2._contents.share)
    print(f"  -> {photo.status.value}: {photo.detail}")
    if photo.grid is not None:
        print("  灯箱里的两层合影（与说明无对应关系）：")
        print("\n".join("    " + line for line in _show_grid(photo.grid).splitlines()))

    # ------------------------------------------------------------------
    _hr("六、重发：旧版作废、重掷随机量、新片新合同版次")
    new_contract, new_e1, new_e2 = ledger.reissue("ORD-V", rng)
    print(f"重发后版次 {visual_contract.edition} -> {new_contract.edition}，寄片号全部更换")
    # 一间只持有第 1 版合同的房间：新版片版次不符，必须在拆封前拒收。
    stale_room = Room(
        "旧合同房间（仍持第 1 版）",
        RoomCapability(lightbox_width=6, reader_width=3),
    )
    stale_room.install_contract(visual_contract)
    stale = stale_room.intake("ORD-V", (new_e1, new_e2))
    print(f"拿新版两片到仍持旧合同的房间：\n  -> {stale.verdict.value}: {stale.reason}（信封不拆）")
    print("两席目录里旧寄片号状态：",
          [e.state for seat in (1, 2) for e in ledger.catalogs[seat].entries()
           if e.order_id == "ORD-V" and e.edition == 1])
    stale_room.install_contract(new_contract)  # 馆方送达新版合同后才受理新片
    fresh = stale_room.intake("ORD-V", (new_e1, new_e2))
    print(f"换领新合同后，新版两片验收：\n  -> {fresh.verdict.value}: {fresh.reason}")

    # ------------------------------------------------------------------
    _hr("七、可穷举小随机量：单片分布对两张等尺寸说明完全相同")
    tiny_1 = Grid.from_rows([[1, 0], [0, 1]])
    tiny_2 = Grid.from_rows([[1, 1], [0, 0]])
    small_1 = lock_alpha
    small_2 = lock_beta
    for name, g1, g2 in (("2x2 小图", tiny_1, tiny_2), ("3x3 小图", small_1, small_2)):
        report = verify_single_share_indistinguishable(g1, g2)
        print(f"\n{name}（每片穷举 {2 ** (g1.cells)} 套随机选择）")
        for kind in ("visual", "digital"):
            for seat, item in report[kind].items():
                print(
                    f"  {kind:<7} {seat}: 可见构型 {item['distinct_views']} 种、"
                    f"分布逐项相同={item['identical_distribution']}"
                )
        print(f"  结论 passed={report['passed']}")

    # ------------------------------------------------------------------
    _hr("八、换字再办一单：用 FontStudio 真实锁定的“永”字画布发行")
    real_contract, r_env1, r_env2 = ledger.issue("ORD-R", real_secret, ShareKind.VISUAL, rng)
    # 视觉片把每格展成两枚横向小格：16 宽画布的物理片宽为 32，灯箱必须照得全。
    real_room = Room(
        "大字正常室（灯箱宽 32）",
        RoomCapability(lightbox_width=2 * real_secret.width, reader_width=real_secret.width),
    )
    real_room.install_contract(real_contract)
    real_receipt = real_room.intake("ORD-R", (r_env1, r_env2), power_on=False)
    print(f"断电灯箱实读：{real_receipt.verdict.value}: {real_receipt.reason}")
    if real_receipt.signed:
        print("还原画布：\n" + "\n".join(
            "    " + line for line in _show_grid(Grid.from_dict(real_receipt.visible_grid)).splitlines()
        ))

    print("\n全部场景模拟完成。")


if __name__ == "__main__":
    main()
