"""The water-gallery shift narrative, run against the real device.

Phases:

1. Closed-network shift (partition contract): both posts hold their own
   update orders and refresh their own side; an explanation that would
   cross the protection band only gets a short version.
2. Receipt discipline: a glyph-only package change makes the same settings
   overdraw; old receipts cannot be reused; restoring the package restores
   the exact same proof.
3. Composed shift: normal-with-margin and independent short content both
   display; an exact-width explanation blocked by the band is composed
   after maintenance approves moving the reminder to the backup area.
4. Real cut-screen: same screen, same live 停泵, same application — but a
   legitimate new reminder arrives after the move approval and before the
   screen confirmation.  The long version is deferred, the warning never
   leaves the screen, normal new items still complete, and the final
   handover receipt is issued after a controller restart.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
from typing import Any

from .controller import COMPOSED, PARTITION, ScreenController
from .device import DisplayDevice
from .studio import FontStudio

PACKAGE_DIR = Path(__file__).resolve().parent.parent / "packages"

SCREEN = (30, 12)
PARTITION_LAYOUT = {
    "host": [0, 0, 17, 12],
    "band": [17, 0, 2, 12],
    "maintenance": [19, 0, 11, 12],
}
BACKUP_AREAS = [{"id": "backup_row2", "rect": [20, 6, 8, 6], "approved_by": "maintenance"}]
REMINDER_POS = (20, 0)


def render(matrix: list[list[int]]) -> str:
    return "\n".join("".join("█" if v else "·" for v in row) for row in matrix)


def _app(
    studio: FontStudio,
    text: str,
    *,
    package_id: str,
    applicant: str,
    kind: str,
    placement: tuple[int, int],
    update: str,
    region: list[int] | None,
    line_width: int,
    canvas_width: int,
    tag: str,
    reminder_id: str | None = None,
    declared_bbox: list[int] | None = None,
) -> dict[str, Any]:
    lock = studio.lock_layout(
        text,
        package_id=package_id,
        line_width=line_width,
        canvas_width=canvas_width,
    )
    return studio.apply_for_screen(
        lock["lock_id"],
        applicant=applicant,
        kind=kind,
        placement=placement,
        update=update,
        region=region,
        screen=SCREEN,
        request_tag=tag,
        reminder_id=reminder_id,
        declared_bbox=declared_bbox,
    )


def _reminder_app(studio: FontStudio, *, update: str, tag: str, reminder_id: str | None = None) -> dict[str, Any]:
    return _app(
        studio,
        "停泵",
        package_id="weihu",
        applicant="maintenance",
        kind="reminder",
        placement=REMINDER_POS,
        update=update,
        region=[REMINDER_POS[0], REMINDER_POS[1], 8, 6] if update == "region" else None,
        line_width=8,
        canvas_width=8,
        tag=tag,
        reminder_id=reminder_id,
    )


def run_screen_narrative(verbose: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {"phases": {}}

    def say(message: str = "") -> None:
        if verbose:
            print(message)

    def show_frame(entry: dict[str, Any]) -> None:
        flag = "✓ 警告完整" if entry["warning_intact"] else "✗ 警告缺失!"
        say(f"  -- 屏面 seq={entry['seq']} epoch={entry['epoch']} [{flag}] {entry['note']}")
        for row in render(entry["matrix"]).splitlines():
            say(f"     {row}")

    with tempfile.TemporaryDirectory(prefix="screen-narrative-") as tmp:
        root = Path(tmp)
        studio = FontStudio(store_dir=root / "studio")
        studio.import_path(PACKAGE_DIR / "fangyuan.json")
        studio.import_path(PACKAGE_DIR / "weihu.json")
        device = DisplayDevice(SCREEN[0], SCREEN[1], store_dir=root / "device")
        controller = ScreenController(studio, device, store_dir=root / "controller")

        # ================= phase 1: closed-network shift (partition) ======
        say("=" * 72)
        say("班次一：闭网班（隔带合同）— 两岗各有更新单，断联也能各自刷新本侧")
        say("=" * 72)
        shift1 = controller.open_shift(PARTITION, layout=PARTITION_LAYOUT)
        out["phases"]["partition_shift"] = {"shift_id": shift1["shift_id"], "epoch": shift1["epoch"]}

        app_r1 = _reminder_app(studio, update="region", tag="rem-initial")
        rec_r1 = controller.submit_application(app_r1)
        assert rec_r1["decision"]["action"] == "accepted"
        rem_1 = controller._live_reminders()[0]["reminder_id"]
        say(f"[接单] 维护岗上线『停泵』 @{REMINDER_POS} -> {rem_1}")

        # Host asks for a 20-wide explanation: it would cross the band.
        app_cross = _app(
            studio, "启明学校永",
            package_id="fangyuan", applicant="host", kind="explanation",
            placement=(0, 0), update="region", region=[0, 0, 20, 6],
            line_width=20, canvas_width=20, tag="host-long-20",
        )
        rec_cross = controller.submit_application(app_cross)
        assert rec_cross["decision"]["action"] == "restricted"
        assert rec_cross["decision"]["reason"] == "crosses_band"
        say(f"[受限] 讲解『启明学校永』横跨保护带 -> 只能给短版或留待另一块屏"
            f"（主持区最宽 {rec_cross['decision']['max_host_line_width']}）")

        # Host takes the short version.
        app_short = _app(
            studio, "启明学校",
            package_id="fangyuan", applicant="host", kind="explanation",
            placement=(0, 0), update="region", region=[0, 0, 16, 6],
            line_width=16, canvas_width=16, tag="host-short",
        )
        rec_short = controller.submit_application(app_short)
        assert rec_short["decision"]["action"] == "accepted"
        assert rec_short["receipt"]["on_screen"]
        say(f"[接单] 主持台短版『启明学校』上屏，主持人取得显示回单 {rec_short['receipt']['receipt_id']}")

        # Host adds one more line of its own; maintenance refreshes its side.
        app_yw = _app(
            studio, "永王",
            package_id="fangyuan", applicant="host", kind="explanation",
            placement=(0, 6), update="region", region=[0, 6, 16, 6],
            line_width=16, canvas_width=16, tag="host-yw",
        )
        rec_yw = controller.submit_application(app_yw)
        assert rec_yw["decision"]["action"] == "accepted"
        app_r1_refresh = _reminder_app(studio, update="region", tag="rem-refresh", reminder_id=rem_1)
        rec_refresh = controller.submit_application(app_r1_refresh)
        assert rec_refresh["decision"]["action"] == "accepted"
        say("[接单] 主持台加一条『永王』、维护岗按自己的更新单刷新『停泵』，互不见草稿")

        # The opening question: is the pool-side 停泵 still intact?
        readback = controller.work_order_readback(rec_yw["work_order_id"])
        assert readback["warning_intact"]
        say(f"[读回] 工单 {rec_yw['work_order_id']}：停泵提醒仍在 {readback['live_reminders'][0]['position']}，完整有效")
        out["phases"]["partition_shift"]["readback_after_host_added_line"] = {
            "warning_intact": readback["warning_intact"],
            "reminders": readback["live_reminders"],
        }
        say(render(readback["screen"]["matrix"]))

        # ============ phase 2: receipt discipline (glyph-only change) =====
        say("-" * 72)
        say("插曲：正常短件只改图元，同样设置下实画越权 —— 旧回单不能重用")
        say("-" * 72)
        original_raw = json.loads((PACKAGE_DIR / "fangyuan.json").read_text(encoding="utf-8"))
        mutated = copy.deepcopy(original_raw)
        mutated["primitives"]["wang"] += [
            {"op": "square", "x": 3, "y": 0},
            {"op": "square", "x": 3, "y": 4},
        ]
        studio.import_dict(mutated)
        mut_lock = studio.lock_layout("永王", package_id="fangyuan", line_width=16)
        mut_glyph = mut_lock["glyph_results"][1]
        assert mut_glyph["outcome"] == "substituted"
        say(f"[实画] 同样的 line_width=16 下，改动后的『王』实画第 {mut_glyph['requested_attempt']['cell_writes']}"
            f" 次格写越权 -> 原子替代为 '{mut_glyph['rendered_char']}'")
        rec_reuse = controller.submit_application(app_yw)
        assert rec_reuse["decision"]["action"] == "rejected"
        assert rec_reuse["decision"]["reason"] == "stale_admission"
        say(f"[拒收] 主持台拿旧回单重提『永王』-> {rec_reuse['decision']['reason']}，旧回单不能重用")

        studio.import_dict(original_raw)
        rec_restore = controller.submit_application(app_yw)
        assert rec_restore["decision"]["action"] == "accepted"
        say("[恢复] 原包恢复后同一证明重新验证通过，旧内容可重作上屏")
        out["phases"]["receipt_discipline"] = {
            "mutated_outcome": mut_glyph["outcome"],
            "reuse_rejected": rec_reuse["decision"]["reason"],
            "restored": rec_restore["decision"]["action"],
        }

        # ================= phase 3: composed shift ========================
        say("-" * 72)
        say("班次二：合屏合同 —— 合屏台收两岗授权，一次完整更新组合画布")
        say("-" * 72)
        shift2 = controller.open_shift(COMPOSED, backup_areas=BACKUP_AREAS, coordinator_online=True)
        out["phases"]["composed_shift"] = {"shift_id": shift2["shift_id"], "epoch": shift2["epoch"]}

        # Normal with margin + an independent short item from each post.
        app_meng = _app(
            studio, "梦",
            package_id="fangyuan", applicant="host", kind="explanation",
            placement=(8, 6), update="frame", region=None,
            line_width=4, canvas_width=4, tag="host-meng",
        )
        rec_meng = controller.submit_application(app_meng)
        assert rec_meng["decision"]["action"] == "accepted"
        say("[接单] 普通有余量：『启明学校』『永王』『梦』与『停泵』同屏，提醒字形原样保留")

        # Exact-width explanation blocked by the reminder: approval, then compose.
        app_long = _app(
            studio, "启明学校永王",
            package_id="fangyuan", applicant="host", kind="explanation",
            placement=(0, 0), update="frame", region=None,
            line_width=24, canvas_width=24, tag="host-long-24",
        )
        rec_long_blocked = controller.submit_application(app_long)
        assert rec_long_blocked["decision"]["action"] == "restricted"
        say(f"[受限] 确切宽度 24 的讲解被原保护带位置的提醒挡住 -> {rec_long_blocked['decision']['reason']}")

        controller.approve_move(rem_1, (20, 6), area_id="backup_row2", approver="maintenance")
        rec_long = controller.submit_application(app_long)
        assert rec_long["decision"]["action"] == "accepted"
        assert rec_long["receipt"]["on_screen"]
        say(f"[接单] 维护批准移提醒到备用区 (20,6)，合屏成单；主持回单 {rec_long['receipt']['receipt_id']}")
        say(render(device.read_back()["matrix"]))

        # Slot ends: the long version leaves, the reminder goes home.
        controller.expire_application(app_long["application_id"])
        restored = controller.restore_reminder(rem_1, authorized_by="maintenance")
        assert restored["action"] == "accepted"
        say("[复位] 长版占用时段结束，提醒平移回原位 (20,0)")
        out["phases"]["composed_shift"]["long_version"] = {
            "blocked": rec_long_blocked["decision"]["reason"],
            "accepted_after_approval": rec_long["decision"]["action"],
            "host_receipt": rec_long["receipt"]["receipt_id"],
        }

        # ================= phase 4: the real cut-screen ===================
        say("-" * 72)
        say("真切屏：同一台屏、同一条已上线『停泵』、同一笔申请，再处理一次")
        say("-" * 72)
        controller.approve_move(rem_1, (20, 6), area_id="backup_row2", approver="maintenance")
        prep = controller.prepare_application(app_long)
        assert prep["decision"]["action"] == "prepared"
        plan_id = prep["plan_id"]
        say(f"[准备] 维护再次批准移提醒，主持台准备领取跨带长版（{plan_id} 待屏确认）")

        # The maintenance phone receives a legitimate new reminder now.
        app_r2 = _reminder_app(studio, update="frame", tag="rem-phone-2")
        reg2 = controller.register_pending_reminder(app_r2)
        rem_2 = reg2["reminder_id"]
        say(f"[插单] 批准后、屏确认前，停泵岗位手机收到合法新提醒 -> {rem_2} 待上屏")

        conf = controller.confirm_plan(plan_id)
        assert conf["decision"]["action"] == "deferred"
        assert conf["decision"]["reason"] == "new_reminder_pending"
        say(f"[留待] 屏确认时发现新提醒待上屏 -> 长版留待，旧内容一格未动（{conf['decision']['reason']}）")

        # Old-shift partial write rights: confirmed unable to cover the new spot.
        stale = controller.confirm_no_stale_write_right([REMINDER_POS[0], REMINDER_POS[1], 8, 6])
        assert stale["clear"]
        say(f"[确认] 旧班局部写权已不能覆盖新位置：设备 epoch={stale['device_epoch']}，"
            f"在册区域写权 {len(stale['stale_region_rights'])} 张（归还回单稍后才到，不影响此结论）")

        # The new reminder takes the old one's exact position atomically.
        app_r2_live = dict(app_r2)
        app_r2_live["reminder_id"] = rem_2
        swap = controller.urgent_reminder_replace(app_r2_live, replaces=rem_1)
        assert swap["decision"]["action"] == "accepted"
        assert not swap["decision"]["approvals_inherited"]
        say(f"[切屏] 一次原子整帧：{rem_2} 在原位接替 {rem_1}，在场人每一拍都看得到警告")

        # The previously negotiated approval does not cover the new reminder.
        rec_long_again = controller.submit_application(app_long)
        assert rec_long_again["decision"]["action"] == "restricted"
        assert rec_long_again["decision"]["blocking_reminders"] == [rem_2]
        say(f"[受限] 先前协商批准只绑定 {rem_1}，不能覆盖 {rem_2} -> 长版继续留待")

        # A normal new item conforming to the contract still completes.
        app_short2 = _app(
            studio, "启明学校",
            package_id="fangyuan", applicant="host", kind="explanation",
            placement=(0, 0), update="frame", region=None,
            line_width=16, canvas_width=16, tag="host-short-2",
        )
        rec_short2 = controller.submit_application(app_short2)
        assert rec_short2["decision"]["action"] == "accepted"
        assert rec_short2["receipt"]["on_screen"]
        say(f"[接单] 符合本班模式的正常新件『启明学校』照常办妥，回单 {rec_short2['receipt']['receipt_id']}")

        # Restart: which on-site state is adopted?
        controller2, reconcile = ScreenController.restart(studio, device, root / "controller")
        assert reconcile["reminders"][0]["reminder_id"] == rem_2
        assert reconcile["reminders"][0]["cells_present"]
        say(f"[重开] 控屏端重启：采用设备读回（seq={reconcile['device_seq']}），{rem_2} 仍在线且完整")

        # Final handover receipt; late device receipts are drained here.
        handover = controller2.handover_receipt()
        assert handover["warning_intact"]
        assert handover["all_frames_warning_intact"]
        late = handover["late_device_receipts"]
        say(f"[交班] 接班回单 {handover['receipt_id']}：{len(handover['frames'])} 拍连续屏面全部警告完整；"
            f"{len(late)} 张设备回单此刻才到（含 epoch 确认），均晚于切屏动作，仅作审计")
        out["phases"]["cut_screen"] = {
            "plan_aborted": plan_id,
            "deferred": conf["decision"],
            "stale_write_right": stale,
            "swap": swap["decision"],
            "long_still_deferred": rec_long_again["decision"]["reason"],
            "normal_item_after": rec_short2["receipt"]["receipt_id"],
            "reconcile": reconcile,
            "handover": handover,
        }

        # ============ continuous captured frames (no skipped beat) ========
        say("=" * 72)
        say("实际抓取的连续屏面（每一拍都在，含切屏前后，不许只给终帧）")
        say(f"注：{plan_id}（长版+移提醒的预案）在屏确认前被中止，从未成为屏面；")
        say("    下列每一帧都是设备读回的真实屏面，警告在任何一拍都没有丢。")
        say("=" * 72)
        for entry in controller2.journal["frame_log"]:
            show_frame(entry)
        out["frame_log"] = controller2.journal["frame_log"]
        out["handover_receipt"] = handover
        out["ok"] = True
    return out


if __name__ == "__main__":
    run_screen_narrative()
