from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil
import tempfile
from typing import Any

from .errors import DeliveryError, FrameMismatch, StaleAdmissionError
from .studio import FontStudio
from .touring import TouringOffice, TouringReceiver


PACKAGE_DIR = Path(__file__).resolve().parent.parent / "packages"
EXAMPLE_DIR = Path(__file__).resolve().parent.parent / "examples" / "touring"


def _step(results: list[dict[str, Any]], name: str, detail: dict[str, Any]) -> None:
    results.append({"step": name, "ok": True, **detail})


def _duplicate_condition_package() -> dict[str, Any]:
    # The same predicate text occurs in two independent primitives.
    return {
        "id": "dup-condition",
        "fallback": "q",
        "glyphs": {
            "A": "root",
            "q": "q",
        },
        "primitives": {
            "left": [
                {
                    "op": "branch",
                    "cases": [
                        {"when": {"line_width_lte": 12}, "ops": [{"op": "square", "x": 0, "y": 0}]},
                        {"otherwise": True, "ops": [{"op": "square", "x": 0, "y": 4}]},
                    ],
                }
            ],
            "right": [
                {
                    "op": "branch",
                    "cases": [
                        {"when": {"max_line_width": 12}, "ops": [{"op": "square", "x": 2, "y": 0}]},
                        {"otherwise": True, "ops": [{"op": "square", "x": 2, "y": 4}]},
                    ],
                }
            ],
            "root": [
                {"op": "ref", "ref": "left"},
                {"op": "ref", "ref": "right"},
            ],
            "q": [
                {"op": "square", "x": 1, "y": 2},
            ],
        },
    }


def run_acceptance(verbose: bool = True) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def say(message: str) -> None:
        if verbose:
            print(message)

    with tempfile.TemporaryDirectory(prefix="subtitle-acceptance-") as tmp:
        studio = FontStudio(store_dir=tmp)

        # 1. The acceptor can import two independent packages.
        fy_path = PACKAGE_DIR / "fangyuan.json"
        gw_path = PACKAGE_DIR / "gewu.json"
        fy = studio.import_path(fy_path)
        gw = studio.import_path(gw_path)
        assert fy["package_id"] == "fangyuan"
        assert gw["package_id"] == "gewu"
        _step(checks, "import_two_packages", {"ids": [fy["package_id"], gw["package_id"]]})
        say(f"[ok] imported {fy['package_id']} and {gw['package_id']}")

        # 2. Lock one real school-name layout and read the canvas back.
        lock = studio.lock_layout("启明学校", package_id="fangyuan", line_width=16)
        readback = studio.read_canvas(lock["lock_id"])
        assert lock["promise"] == "whole_line_committed_for_locked_profile"
        assert all(g["promised_whole"] for g in lock["glyph_results"])
        assert readback.filled_cells > 30
        assert readback.width == 16 and readback.height == 6
        _step(
            checks,
            "lock_school_name_and_read_canvas",
            {"lock_id": lock["lock_id"], "filled_cells": readback.filled_cells, "canvas": readback.matrix},
        )
        say("[ok] locked 启明学校 and read back:")
        say(readback.unicode_art)

        # The second package can also compose the name.
        lock_b = studio.lock_layout("启明学校", package_id="gewu", line_width=16)
        assert all(g["outcome"] == "committed" for g in lock_b["glyph_results"])
        _step(checks, "second_package_layout", {"lock_id": lock_b["lock_id"]})

        # Repeated references really draw repeatedly: 王 uses bar3 three times.
        wang = studio.lock_layout("王", package_id="fangyuan", line_width=16)
        assert wang["canvas"]["filled_cells"] == 11
        assert wang["glyph_results"][0]["final_attempt"]["refs_followed"] == 3
        _step(checks, "repeated_reference_draws_repeatedly", {"filled_cells": 11})

        # 3. An admitted glyph changed to self-reference invalidates admission.
        original_raw = json.loads((PACKAGE_DIR / "fangyuan.json").read_text(encoding="utf-8"))
        original_hash = fy["content_hash"]
        original_admission = fy["admission_id"]
        assert studio.verify_admission(original_admission)["valid"]

        mutated = copy.deepcopy(original_raw)
        mutated["primitives"]["yong"].append({"op": "ref", "ref": "yong"})
        mutated_receipt = studio.import_dict(mutated)
        assert "永" in mutated_receipt["rejected"]
        assert "cyclic_or_recursive_dependency" in mutated_receipt["rejected"]["永"]
        assert "yong" in mutated_receipt["cyclic_primitives"]

        stale = False
        try:
            studio.verify_admission(original_admission)
        except StaleAdmissionError:
            stale = True
        assert stale
        _step(
            checks,
            "self_reference_invalidates_original_admission",
            {"new_admission": mutated_receipt["admission_id"], "old_was_stale": True},
        )
        say("[ok] self-reference rejected by static admission; old token is stale")

        # New-machine execution must stop safely and substitute atomically.
        cyclic_lock = studio.lock_layout("永", package_id="fangyuan", line_width=16)
        result = cyclic_lock["glyph_results"][0]
        assert result["outcome"] == "substituted"
        assert result["requested_attempt"]["failure_reason"] == "CycleDetected"
        assert cyclic_lock["canvas"]["filled_cells"] == 6  # approved '?' only
        _step(checks, "cyclic_glyph_atomic_substitution", {"rendered": result["rendered_char"]})

        # 4. Restore exact original bytes, then narrow the actual line width.
        restored = studio.import_dict(original_raw)
        assert restored["content_hash"] == original_hash
        assert studio.verify_admission(original_admission)["valid"]

        wide = studio.lock_layout("永", package_id="fangyuan", line_width=16)
        narrow = studio.lock_layout("永", package_id="fangyuan", line_width=15)
        assert wide["canvas"]["matrix"] != narrow["canvas"]["matrix"]
        narrow_glyph = narrow["glyph_results"][0]
        assert narrow_glyph["requested_attempt"]["ok"] is False
        assert narrow_glyph["requested_attempt"]["failure_reason"] == "BudgetExceeded"
        assert narrow_glyph["outcome"] == "substituted"
        assert narrow["canvas"]["filled_cells"] == 6
        _step(
            checks,
            "narrow_branch_recomputes_and_substitutes_under_slice",
            {"condition": narrow["condition_decisions"], "outcome": narrow_glyph["outcome"]},
        )
        say("[ok] narrow profile re-executed the expensive branch and substituted atomically")

        # With a larger, still finite draw slice, the same narrow branch can be
        # promised whole.  This proves the compositor decides after relayout.
        narrow_whole = studio.lock_layout(
            "永",
            package_id="fangyuan",
            line_width=15,
            work_budget=40,
            cell_budget=16,
        )
        ng = narrow_whole["glyph_results"][0]
        assert ng["outcome"] == "committed"
        assert ng["final_attempt"]["cell_writes"] == 13
        assert narrow_whole["canvas"]["filled_cells"] == 13
        _step(checks, "narrow_branch_whole_glyph_feasible", {"cell_writes": 13})
        say("[ok] with enough finite budget, narrow branch is drawn as a complete 永")

        # 5. Duplicate predicates share one locked layout answer.
        dup_receipt = studio.import_dict(_duplicate_condition_package())
        assert dup_receipt["package_id"] == "dup-condition"
        dup_lock = studio.lock_layout("A", package_id="dup-condition", line_width=12)
        decisions = dup_lock["condition_decisions"]
        assert len(decisions) == 1
        assert decisions[0]["occurrences"] == 2
        assert decisions[0]["result"] is True
        assert dup_lock["canvas"]["matrix"][0][0] == 1
        assert dup_lock["canvas"]["matrix"][0][2] == 1
        _step(checks, "duplicate_condition_uses_one_layout_truth", decisions[0])

        # 6. Live mode can promise the statically expensive conditional glyph
        # because the impossible heavy branch is not actually selected.
        promises = studio.promised_chars("fangyuan", font_size=5, line_width=16, mode="live")
        assert "梦" in promises["promised_chars"]
        classic = studio.promised_chars("fangyuan", mode="classic")
        assert "梦" not in classic["promised_chars"]
        _step(checks, "live_preserves_actually_cheap_conditional_glyph", {})

    return {"ok": True, "checks": checks}


# Private material names of packages/dongxi.json.  None of them may appear in
# a delivery directory — the apprentice's private names stay in-house.
_DONGXI_PRIVATE_TOKENS = [
    "heng3",
    "dong_body",
    "dong_narrow",
    "dong_wide",
    "dong_flourish",
    "xi_body",
    "ye_pie",
    "ye_body",
    "lan_body",
    "lu_body",
    "wu_hook",
    "ask3",
    "dongxi",
    "admission",
]


def _assert_delivery_sanitized(delivery_dir: Path, allowed_chars: set[str]) -> None:
    files = {p.name for p in delivery_dir.iterdir() if p.is_file()}
    assert files == {"manifest.json", "parts.json", "glyphs.json"}, files
    glyphs = json.loads((delivery_dir / "glyphs.json").read_text(encoding="utf-8"))
    assert set(glyphs) == allowed_chars, set(glyphs)
    for path in delivery_dir.iterdir():
        data = path.read_bytes()
        for token in _DONGXI_PRIVATE_TOKENS:
            assert token.encode("utf-8") not in data, (path.name, token)


def run_touring_acceptance(verbose: bool = True) -> dict[str, Any]:
    """The touring-exhibition narrative on the workshop (工坊版) contract."""

    checks: list[dict[str, Any]] = []

    def say(message: str) -> None:
        if verbose:
            print(message)

    with tempfile.TemporaryDirectory(prefix="touring-acceptance-") as tmp_str:
        tmp = Path(tmp_str)
        studio = FontStudio(store_dir=tmp / "store")
        office = TouringOffice(studio)
        receipt = studio.import_path(PACKAGE_DIR / "dongxi.json")
        admission_id = receipt["admission_id"]
        # The in-house admission classically covers 岚 — yet that token is not
        # the external receiving list and cannot ship 岚 to a touring machine.
        assert "岚" in receipt["classic_glyphs"]

        agreement = json.loads((EXAMPLE_DIR / "agreement.dongxi.json").read_text(encoding="utf-8"))
        full_order = json.loads((EXAMPLE_DIR / "order.full.json").read_text(encoding="utf-8"))
        out_root = tmp / "deliveries"

        # 1. 制包: one full order, exported to a real delivery directory.
        report = office.export_order("dongxi", agreement, full_order, out_root)
        assert report["complete"] and set(report["delivered"]) == {"东", "西"}
        assert report["substitutions"].get("西"), "西 must use the public equivalent"
        delivery_dir = Path(report["out_dir"])
        assert delivery_dir.is_dir()
        _assert_delivery_sanitized(delivery_dir, {"东", "西"})
        _step(
            checks,
            "full_order_exported_and_sanitized",
            {"delivery_id": report["delivery_id"], "delivered": sorted(report["delivered"])},
        )
        say(f"[ok] 足额订单导出 {report['delivery_id']}：东、西完整交付，交付目录无私有名称")

        # 2. 巡展排字: start the receiver from the real export directory.
        receiver = TouringReceiver(delivery_dir, frame_width=16)
        verification = receiver.verification_report()
        assert verification["verified"]
        combo = receiver.compose("东西")
        assert all(g["outcome"] == "committed" for g in combo["glyph_results"])
        assert combo["canvas"]["filled_cells"] == 21
        # 额外点名的岚: refused by the receiving list, drawn as approved '?'.
        probe = receiver.compose("东岚")
        statuses = {g["requested_char"]: g["delivery_status"] for g in probe["glyph_results"]}
        assert statuses["岚"] == "not_in_receiving_list"
        assert probe["glyph_results"][1]["rendered_char"] == "?"
        _step(
            checks,
            "receiver_composes_from_real_delivery",
            {"combo_filled": 21, "lan_status": statuses["岚"]},
        )
        say("[ok] 接收机从真实导出目录启动：东西组合 21 格；额外点名的岚被拒并以前获准 '?' 代替")
        say(combo["canvas"]["unicode"])

        # 3. 工坊版: edit the shared horizontal stroke on the touring machine.
        shared_parts = set(receiver.delivered["东"]["parts"]) & set(receiver.delivered["西"]["parts"])
        assert len(shared_parts) == 1
        shared_alias = shared_parts.pop()
        receiver.edit_part(shared_alias, [{"op": "square", "x": 0, "y": 0}, {"op": "square", "x": 1, "y": 0}])
        edited = receiver.compose("东西")
        assert edited["canvas"]["filled_cells"] == 19  # one cell lost per character
        assert edited["canvas"]["matrix"][1][2] == 0  # 东's bar shortened
        assert edited["canvas"]["matrix"][0][6] == 0  # 西's bar shortened
        assert receiver.verification_report()["locally_modified"]
        _step(checks, "workshop_shared_stroke_edited", {"shared_part": shared_alias, "filled": 19})
        say(f"[ok] 工坊版在巡展机改共同的一横({shared_alias})并重排：东西同步变化 21→19 格")

        # 4. Revoke only 西's exhibition authorization and rebuild.
        revoked = copy.deepcopy(agreement)
        revoked["chars"]["西"]["exhibit"] = False
        report2 = office.export_order("dongxi", revoked, full_order, out_root)
        assert set(report2["delivered"]) == {"东"}
        assert report2["refused"] == {"西": "not_approved"}
        assert report2["delivery_id"] != report["delivery_id"]
        receiver2 = TouringReceiver(report2["out_dir"], frame_width=16)
        lock2 = receiver2.compose("东西")
        status2 = {g["requested_char"]: g["delivery_status"] for g in lock2["glyph_results"]}
        assert status2["东"] == "exhibited"
        assert status2["西"] == "refused:not_approved"
        _assert_delivery_sanitized(Path(report2["out_dir"]), {"东"})
        # The old delivery fact for 西 stays queryable in the museum ledger.
        facts_xi = office.facts_for_char("西")
        assert [f["status"] for f in facts_xi] == ["delivered", "refused"]
        assert facts_xi[0]["delivery_id"] == report["delivery_id"]
        _step(
            checks,
            "revoke_xi_rebuild_dong_survives",
            {"old_delivery_still_recorded": facts_xi[0]["delivery_id"]},
        )
        say("[ok] 撤掉西的展出授权并重制：东仍可用；旧版已交出西的事实仍可在台账查到")

        # 5. Restore the authorization: content addressing reproduces v1.
        report3 = office.export_order("dongxi", agreement, full_order, out_root)
        assert report3["delivery_id"] == report["delivery_id"]
        assert report3["reused_existing"]
        assert [f["status"] for f in office.facts_for_char("西")] == [
            "delivered",
            "refused",
            "delivered",
        ]
        _step(checks, "restore_xi_content_addressed", {"delivery_id": report3["delivery_id"]})
        say("[ok] 恢复授权后重制：内容寻址得到同一交付，台账记录完整授权轨迹")

        # 6. Narrow only the receiver's frame; compare contracted vs placeable.
        fresh = TouringReceiver(delivery_dir, frame_width=16)
        assert fresh.frame_report("东西")["fits"]
        narrow = TouringReceiver(delivery_dir, frame_width=7)
        report_frame = narrow.frame_report("东西")
        assert report_frame["contracted_width"] == 8
        assert report_frame["frame_width"] == 7
        assert not report_frame["fits"]
        mismatch = None
        try:
            narrow.compose("东西")
        except FrameMismatch as exc:
            mismatch = exc.report
        assert mismatch is not None and mismatch["contracted_width"] == 8
        _step(
            checks,
            "narrowed_frame_compared_to_contract",
            {"contracted": 8, "local_frame": 7, "fits": False},
        )
        say("[ok] 只收窄接收方展框：签约宽度 8，当地实际可安放 7，须更大幅面或另订")

        # 7. The order this contract cannot fully take: 露 needs a photo plate.
        separate_order = json.loads((EXAMPLE_DIR / "order.separate.json").read_text(encoding="utf-8"))
        sep = office.export_order("dongxi", agreement, separate_order, out_root)
        assert set(sep["delivered"]) == {"东"}
        assert sep["undelivered"] == {"露": "restricted_material_without_public_equivalent"}
        assert not sep["complete"]
        assert sep["requires_separate_handling"] == ["露"]
        _assert_delivery_sanitized(Path(sep["out_dir"]), {"东"})
        # An unsigned width must be ordered separately as well.
        wide_order = json.loads((EXAMPLE_DIR / "order.wide.json").read_text(encoding="utf-8"))
        wide = office.export_order("dongxi", agreement, wide_order, out_root)
        assert wide["refused"] == {"东": "spec_not_signed"}
        assert wide["requires_separate_handling"] == ["东"]
        _step(
            checks,
            "separate_handling_orders",
            {"lu": sep["undelivered"]["露"], "wide": wide["refused"]["东"]},
        )
        say("[ok] 交付边界：露的受限原料无公开替用品须另办（照相版）；未签宽度 12 须另订")

        # 8. An in-house admission token is not an external receiving list.
        assert studio.verify_admission(admission_id)["valid"]
        fake_dir = tmp / "fake-delivery"
        fake_dir.mkdir()
        admission_record = json.loads(
            (tmp / "store" / "admissions" / f"{admission_id}.json").read_text(encoding="utf-8")
        )
        (fake_dir / "manifest.json").write_text(
            json.dumps(admission_record, ensure_ascii=False), encoding="utf-8"
        )
        rejected_token = False
        try:
            TouringReceiver(fake_dir)
        except DeliveryError:
            rejected_token = True
        assert rejected_token
        assert "admission" not in (delivery_dir / "manifest.json").read_text(encoding="utf-8")
        _step(checks, "admission_token_is_not_a_receiving_list", {"rejected": True})
        say("[ok] 馆内准入令牌不能冒充外部收货清单：接收机拒收")

        # 9. Detached: the receiver works after the in-house store is gone.
        detached = tmp / "detached" / delivery_dir.name
        detached.parent.mkdir()
        shutil.copytree(delivery_dir, detached)
        shutil.rmtree(tmp / "store")
        off_grid = TouringReceiver(detached, frame_width=16)
        assert off_grid.verification_report()["verified"]
        assert off_grid.compose("西东")["glyph_results"][0]["outcome"] == "committed"
        _step(checks, "receiver_detached_from_in_house_store", {"verified": True})
        say("[ok] 脱离馆内包：馆内仓库已删除，接收机仍验证收货清单并排出西东")

    return {"ok": True, "checks": checks}


if __name__ == "__main__":
    result = run_acceptance()
    print(f"PASS: {len(result['checks'])} acceptance checks")
