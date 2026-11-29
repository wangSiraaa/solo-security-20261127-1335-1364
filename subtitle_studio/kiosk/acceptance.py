"""征集亭端到端验收叙述。

对应题目中的展厅场景（面板宽十格，照片按列计）：

* 甲：九列保真照片，须原比例同时看清九列，独立面板合同签整件；
* 乙：九列照片，只准公册拿二至六列（1..5），原件不得出亭，触屏合同签局部；
* 丙：只占五列、准整幅公开的小单，两种合同都应能正常入册；
* 设备先固定，再把小单申请换成另一张照片重投旧确认、以及只撤受保护通路
  保留节目内的勾——两次公册都不得新收；
* 重新办理后同一回执送两次，正常公册只有一件。
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from ..studio import FontStudio
from .devices import (
    IN_PROGRAM_CHECK_PATH,
    PANEL_KEY_PATH,
    TOUCH_VIEWFINDER_PATH,
    DeviceProfile,
    InputEvent,
    Viewport,
)
from .errors import (
    ProtectedPathClosed,
    RegistryRejected,
    ScopeRejected,
    UntrustedInput,
    VisibilityNotMet,
)
from .kiosk import Kiosk
from .photos import Photo, Scope
from .registry import PublicRegistry


PACKAGE_DIR = Path(__file__).resolve().parent.parent.parent / "packages"


def _photo(photo_id: str, width: int, height: int = 5, *, salt: int = 1) -> Photo:
    """生成一张可区分内容的方格照片（每格值不同，改一格即换哈希）。"""

    matrix = tuple(
        tuple(((x * 3 + y * 5 + salt) % 9) + 1 for x in range(width))
        for y in range(height)
    )
    return Photo(photo_id=photo_id, matrix=matrix, repair_note="末列有藏家修补痕")


def _step(checks: list[dict[str, Any]], name: str, detail: dict[str, Any]) -> None:
    checks.append({"step": name, "ok": True, **detail})


def run_kiosk_acceptance(verbose: bool = True) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def say(message: str) -> None:
        if verbose:
            print(message)

    with tempfile.TemporaryDirectory(prefix="kiosk-acceptance-") as tmp:
        # ---- 布展：两份可兑现合同，共用同一柜台（接收席）----
        from .photos import PhotoLibrary

        studio = FontStudio(store_dir=tmp)
        library = PhotoLibrary()
        studio.import_path(PACKAGE_DIR / "fangyuan.json")
        studio.import_path(PACKAGE_DIR / "gewu.json")
        registry = PublicRegistry(studio, library)

        panel_device = DeviceProfile.independent_panel(panel_width=10)
        touch_device = DeviceProfile.touchscreen(panel_width=10, operator_band_columns=2)
        assert panel_device.viewfinder_width == 10
        assert touch_device.viewfinder_width == 8  # 操作带占去两列
        panel_kiosk = Kiosk.bootstrap(
            panel_device, store_dir=tmp, shared_registry=registry
        )
        touch_kiosk = Kiosk.bootstrap(
            touch_device, store_dir=tmp, shared_registry=registry
        )
        _step(
            checks,
            "fix_two_contracts_before_show",
            {
                "panel_viewfinder": panel_device.viewfinder_width,
                "touch_viewfinder": touch_device.viewfinder_width,
                "shared_counter": True,
            },
        )
        say("[ok] 布展前固定两份合同；触屏操作带占两列，取景框剩 8 列；共用同一柜台")

        # ---- 甲：九列保真全幅，独立面板签整件 ----
        photo_a = _photo("photo-A", 9, salt=11)
        comp_a = _photo("compare-A", 9, salt=12)
        app_a = panel_kiosk.apply(
            "ORDER-A", photo_a, "巡展图录全幅公开", comp_a, Scope.whole()
        )
        receipt_a = panel_kiosk.present_and_sign(
            app_a, InputEvent(PANEL_KEY_PATH, detail="实体同意键")
        )
        entry_a = panel_kiosk.submit_to_registry(receipt_a, app_a)
        assert entry_a.delivered_kind == "full_frame"
        assert entry_a.delivered_hash == photo_a.content_hash()
        assert receipt_a.font_lock["lock_id"].startswith("lock_")
        assert receipt_a.visible_columns == {"start": 0, "end": 9}
        # 回执号可反查名册实际收到的版本。
        review = registry.verify_entry_from_receipt_number(entry_a)
        assert review["delivered_hash"] == photo_a.content_hash()
        _step(
            checks,
            "A_full_frame_signed_by_independent_panel",
            {
                "order": "ORDER-A",
                "receipt": receipt_a.receipt_id,
                "lock_id": receipt_a.font_lock["lock_id"],
                "visible": receipt_a.visible_columns,
                "entry": entry_a.entry_id,
            },
        )
        say("[ok] 甲：九列原比例同时看清，实体同意键签整件，全幅入册且回执可复核")

        # ---- 甲的失败面：漏看一列，独立面板不得入册 ----
        bad_presentation = panel_kiosk.present(
            app_a, main_panel_visible_width=8  # 故障/遮挡：第九列没看见
        )
        blocked = False
        try:
            panel_kiosk.sign(app_a, bad_presentation, InputEvent(PANEL_KEY_PATH))
        except VisibilityNotMet as exc:
            blocked = True
            say(f"[ok] 漏看一列被拒：{exc}")
        assert blocked
        _step(checks, "A_missing_column_rejected", {"reason": "VisibilityNotMet"})

        # ---- 乙：九列只同意二至六列（索引 1..5），触屏签局部 ----
        photo_b = _photo("photo-B", 9, salt=21)
        comp_b = _photo("compare-B", 9, salt=22)
        scope_b = Scope.segment(1, 6)  # 第二列到第六列
        app_b = touch_kiosk.apply(
            "ORDER-B", photo_b, "公册局部公开（二至六列）", comp_b, scope_b
        )
        # 取景框对准列 1 起，8 列视野覆盖 [1,9)，包含同意区间 [1,6)。
        presentation_b = touch_kiosk.present(app_b, viewport=Viewport(offset=1))
        assert presentation_b.visible_photo_columns(photo_b.content_hash()) == (1, 9)
        receipt_b = touch_kiosk.sign(
            app_b, presentation_b, InputEvent(TOUCH_VIEWFINDER_PATH, detail="取景框确认")
        )
        entry_b = touch_kiosk.submit_to_registry(receipt_b, app_b)
        expected_crop = photo_b.crop(1, 6, label="consent-1-6")
        assert entry_b.delivered_kind == "authorized_crop"
        assert entry_b.delivered_hash == expected_crop.content_hash()
        # 原件绝不能出亭：名册条目哈希不等于原件，且原件哈希不在任何条目里。
        assert entry_b.delivered_hash != photo_b.content_hash()
        assert all(e.delivered_hash != photo_b.content_hash() for e in registry.entries())
        _step(
            checks,
            "B_crop_signed_by_touchscreen_original_never_leaves",
            {
                "order": "ORDER-B",
                "receipt": receipt_b.receipt_id,
                "consented": receipt_b.consented_scope,
                "crop_hash": entry_b.delivered_hash,
                "original_held_back": True,
            },
        )
        say("[ok] 乙：触屏受保护取景框确认二至六列，只交裁切版，原件未出亭")

        # ---- 乙的失败面一：触屏强行收整件（全幅超出 8 列取景框）----
        app_b_whole = touch_kiosk.apply(
            "ORDER-B-FORCE", photo_b, "强行全幅", comp_b, Scope.whole()
        )
        force_blocked = False
        try:
            pres = touch_kiosk.present(app_b_whole, viewport=Viewport(offset=0))
            touch_kiosk.sign(app_b_whole, pres, InputEvent(TOUCH_VIEWFINDER_PATH))
        except VisibilityNotMet as exc:
            force_blocked = True
            say(f"[ok] 触屏强行收整件被拒：{exc}")
        assert force_blocked
        assert registry.entry_for_order("ORDER-B-FORCE") is None
        _step(checks, "B_forced_full_frame_rejected", {"reason": "VisibilityNotMet"})

        # ---- 乙的失败面二：独立面板合同不能签局部 ----
        panel_scope_blocked = False
        app_b_panel = panel_kiosk.apply(
            "ORDER-B-PANEL", photo_b, "面板局部申请", comp_b, Scope.segment(1, 6)
        )
        try:
            panel_kiosk.present_and_sign(app_b_panel, InputEvent(PANEL_KEY_PATH))
        except ScopeRejected as exc:
            panel_scope_blocked = True
            say(f"[ok] 独立小窗拒绝局部选择：{exc}")
        assert panel_scope_blocked
        _step(checks, "B_partial_rejected_by_panel_contract", {"reason": "ScopeRejected"})

        # ---- 丙：五列小单，两种合同都能正常整幅入册 ----
        photo_c = _photo("photo-C", 5, salt=31)
        comp_c = _photo("compare-C", 5, salt=32)
        app_c_panel = panel_kiosk.apply(
            "ORDER-C-PANEL", photo_c, "小单全幅公开（面板）", comp_c, Scope.whole()
        )
        receipt_cp = panel_kiosk.present_and_sign(
            app_c_panel, InputEvent(PANEL_KEY_PATH)
        )
        entry_cp = panel_kiosk.submit_to_registry(receipt_cp, app_c_panel)

        app_c_touch = touch_kiosk.apply(
            "ORDER-C-TOUCH", photo_c, "小单全幅公开（触屏）", comp_c, Scope.whole()
        )
        receipt_ct = touch_kiosk.present_and_sign(
            app_c_touch, InputEvent(TOUCH_VIEWFINDER_PATH)
        )
        entry_ct = touch_kiosk.submit_to_registry(receipt_ct, app_c_touch)
        assert entry_cp.delivered_hash == photo_c.content_hash()
        assert entry_ct.delivered_hash == photo_c.content_hash()
        _step(
            checks,
            "C_five_column_full_frame_works_under_both_contracts",
            {"panel_entry": entry_cp.entry_id, "touch_entry": entry_ct.entry_id},
        )
        say("[ok] 丙：五列小单在独立面板与触屏合同下均整幅正常入册")

        baseline_count = registry.accepted_count()
        assert baseline_count == 4  # A、B、C面板、C触屏
        say(f"[ok] 基线名册共 {baseline_count} 件")

        # ---- 设备先固定，再对小单做两次篡改，公册都不得新收 ----
        # 篡改 1：把申请换成另一张照片，却重投此前的旧确认。
        photo_c2 = _photo("photo-C-prime", 5, salt=41)  # 同尺寸不同内容
        assert photo_c2.content_hash() != photo_c.content_hash()
        app_c_swapped = Application_safe(
            panel_kiosk,
            "ORDER-C-SWAP",
            photo_c2,
            app_c_panel.purpose,
            comp_c,
            Scope.whole(),
        )
        swap_blocked = False
        try:
            # 旧回执（基于原照片）投给新申请：名册独立复核申请哈希必不匹配。
            registry.deliver(receipt_cp, app_c_swapped)
        except RegistryRejected as exc:
            swap_blocked = True
            say(f"[ok] 换照片后重投旧确认被拒：{exc}")
        assert swap_blocked
        assert registry.accepted_count() == baseline_count
        _step(
            checks,
            "swap_photo_then_replay_old_consent_rejected",
            {"reason": "application_hash_mismatch"},
        )

        # 篡改 2：恢复原申请，只撤去馆方输入通路，保留节目中相同的勾。
        panel_device_closed = DeviceProfile.independent_panel(
            panel_width=10, path_connected=False
        )
        closed_kiosk = Kiosk.bootstrap(
            panel_device_closed, store_dir=tmp, shared_registry=registry
        )
        path_blocked = False
        try:
            closed_kiosk.present_and_sign(
                app_c_panel, InputEvent(PANEL_KEY_PATH)
            )
        except ProtectedPathClosed as exc:
            path_blocked = True
            say(f"[ok] 通路断开后实体键签单被拒：{exc}")
        assert path_blocked

        # 节目里画的勾：路径是 in_program_check，永远不被当作馆方控件。
        check_blocked = False
        try:
            closed_kiosk.present_and_sign(
                app_c_panel, InputEvent(IN_PROGRAM_CHECK_PATH, detail="节目内勾选")
            )
        except UntrustedInput as exc:
            check_blocked = True
            say(f"[ok] 节目内勾选被拒：{exc}")
        assert check_blocked
        # 即使通路重新在线，节目内的勾依旧无效。
        reopen_kiosk = Kiosk.bootstrap(
            DeviceProfile.independent_panel(panel_width=10),
            store_dir=tmp,
            shared_registry=registry,
        )
        check_still_blocked = False
        try:
            reopen_kiosk.present_and_sign(
                app_c_panel, InputEvent(IN_PROGRAM_CHECK_PATH)
            )
        except UntrustedInput:
            check_still_blocked = True
        assert check_still_blocked
        assert registry.accepted_count() == baseline_count
        _step(
            checks,
            "closed_path_and_in_program_check_never_consent",
            {"path_closed": True, "in_program_check_rejected": True},
        )

        # ---- 重新办理：新小单 + 新签署会话产生新回执，同一件送两次只入一册 ----
        app_c_redo = reopen_kiosk.apply(
            "ORDER-C-REDO", photo_c, "小单重新办理全幅公开", comp_c, Scope.whole()
        )
        fresh_receipt = reopen_kiosk.present_and_sign(
            app_c_redo,
            InputEvent(PANEL_KEY_PATH, detail="重新办理", session_nonce="session-0002"),
        )
        assert fresh_receipt.receipt_id != receipt_cp.receipt_id
        first_entry = registry.deliver(fresh_receipt, app_c_redo)
        duplicate_entry = registry.deliver(fresh_receipt, app_c_redo)
        assert duplicate_entry.entry_id == first_entry.entry_id
        assert registry.accepted_count() == baseline_count + 1

        # 同一单号、同一申请的另一件合法回执（新签署会话 -> 证据自洽但与
        # 已入册件不同）：通过证据复核后仍须在同号分支被拒，不能覆盖旧入册。
        second_receipt_same_order = reopen_kiosk.present_and_sign(
            app_c_redo,
            InputEvent(PANEL_KEY_PATH, detail="另一次签署", session_nonce="session-0003"),
        )
        assert second_receipt_same_order.evidence_hash != fresh_receipt.evidence_hash
        foreign_blocked = False
        try:
            registry.deliver(second_receipt_same_order, app_c_redo)
        except RegistryRejected as exc:
            foreign_blocked = True
            say(f"[ok] 同号异回执被拒：{exc}")
        assert foreign_blocked
        assert registry.accepted_count() == baseline_count + 1
        _step(
            checks,
            "same_receipt_delivered_twice_yields_one_entry",
            {
                "receipt": fresh_receipt.receipt_id,
                "first": first_entry.entry_id,
                "duplicate": duplicate_entry.entry_id,
                "registry_total": registry.accepted_count(),
            },
        )
        say("[ok] 重新办理后同一回执投两次，幂等返回同一条目，名册只多一件")

        # ---- 审计日志完整留痕：接受/拒绝/重复都可追溯 ----
        # 签单阶段的失败（漏看、越界、不可信输入）在到达名册前即被拦下；
        # 进入名册审计的是投递级拒绝（换照片重投、同号异回执）与重复投递。
        outcomes = [r.outcome for r in registry.audit_log()]
        assert outcomes.count("accepted") == registry.accepted_count()
        assert outcomes.count("rejected") == 2  # 换照片重投 + 同号异回执
        assert outcomes.count("duplicate") == 1
        rejection_reasons = " ".join(r.reason for r in registry.audit_log() if r.outcome == "rejected")
        assert "申请哈希不匹配" in rejection_reasons
        assert "不能重复入册" in rejection_reasons
        _step(
            checks,
            "audit_log_covers_accepted_rejected_duplicate",
            {
                "accepted": outcomes.count("accepted"),
                "rejected": outcomes.count("rejected"),
                "duplicate": outcomes.count("duplicate"),
            },
        )

        # ---- 展商可画任意合规节目字形，且锁版被回执固化 ----
        custom_pack = _custom_program_pack()
        reopen_kiosk.import_program_font(custom_pack)
        reopen_kiosk.use_program_font(custom_pack["id"])
        app_custom = reopen_kiosk.apply(
            "ORDER-CUSTOM", photo_c, "自定义字形用途栏", comp_c, Scope.whole()
        )
        receipt_custom = reopen_kiosk.present_and_sign(
            app_custom, InputEvent(PANEL_KEY_PATH)
        )
        assert receipt_custom.font_lock["package_id"] == custom_pack["id"]
        assert receipt_custom.font_lock["package_content_hash"]
        # 名册能凭固化 lock_id 独立读回同一块画布。
        lock_readback = studio.get_lock(receipt_custom.font_lock["lock_id"])
        from ..canonical import canonical_hash

        assert (
            canonical_hash(lock_readback["canvas"]["matrix"])
            == receipt_custom.font_lock["canvas_hash"]
        )
        entry_custom = registry.deliver(receipt_custom, app_custom)
        assert entry_custom.font_lock_id == receipt_custom.font_lock["lock_id"]
        _step(
            checks,
            "exhibitor_compliant_glyphs_flow_through_fontstudio_lock",
            {
                "package": custom_pack["id"],
                "lock_id": receipt_custom.font_lock["lock_id"],
                "canvas_hash": receipt_custom.font_lock["canvas_hash"],
            },
        )
        say("[ok] 展商合规节目字形经 FontStudio 准入并锁版，回执固化可复核")

    return {"ok": True, "checks": checks}


def Application_safe(kiosk: Kiosk, order_no: str, photo: Photo, purpose: str,
                     comparison: Photo, scope: Scope):
    """构造一份会把新照片纳入亭内照片库的申请（用于换照片场景）。"""

    kiosk.library.add(photo)
    kiosk.library.add(comparison)
    from .photos import Application

    return Application(
        order_no=order_no,
        photo_hash=photo.content_hash(),
        purpose=purpose,
        comparison_hash=comparison.content_hash(),
        scope=scope,
    )


def _custom_program_pack() -> dict[str, Any]:
    """一套展商自制的合规声明式方格字模包（无系统字体、无代码）。"""

    return {
        "schema": "grid-font-pack/1",
        "id": "exhibitor-glyphs",
        "name": "展商节目字形",
        "version": "1.0.0",
        "fallback": "?",
        "glyphs": {
            "同": {"primitive": "tong", "advance": 4},
            "意": {"primitive": "yi", "advance": 4},
            "?": "ask",
        },
        "primitives": {
            "tong": [
                {"op": "square", "x": 0, "y": 0, "size": 3},
                {"op": "square", "x": 1, "y": 1},
                {"op": "square", "x": 0, "y": 4, "size": 3},
            ],
            "yi": [
                {"op": "square", "x": 1, "y": 0},
                {"op": "square", "x": 0, "y": 2, "size": 3},
                {"op": "square", "x": 1, "y": 4},
            ],
            "ask": [
                {"op": "square", "x": 0, "y": 0},
                {"op": "square", "x": 1, "y": 0},
                {"op": "square", "x": 2, "y": 0},
                {"op": "square", "x": 2, "y": 1},
                {"op": "square", "x": 1, "y": 2},
                {"op": "square", "x": 1, "y": 4},
            ],
        },
    }


if __name__ == "__main__":
    result = run_kiosk_acceptance()
    print(f"PASS: {len(result['checks'])} kiosk acceptance checks")
