#!/usr/bin/env python3
"""施工票与电池出借柜验收演示：真实执行并保存 transcript。

场景：
1. 单客全程保单：先需两格、后遇四格不可停段的票，逐边界掉电恢复；
2. 单客分段保单：同一计划逐段签收，同样完成；
3. 双客现场（交付选择：分段保单）：甲首段锁两格，乙当场得两格不可撤销保单，
   两个持票人入口各自验真，两个答复不能同时成立；
4. 双客全程保单（对照）：甲签走四格，乙一无所获，一致性同样成立；
5. 增大必需组件到五格不可停段：柜空着四格也签不出；
6. 恢复组件后冻结一格给另一单：甲全程保单领不齐；
7. 旧槽始终可依现行政策启动的机器：保留额 0 格，断电后旧槽实际启动记录。
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from demo_lib import Recorder  # noqa: E402
from museum_update.pkgbuild import build_approved_package  # noqa: E402

OUT = ROOT / "records" / "workticket-demo.md"
WT = ROOT / "state" / "workticket"
PKG_DIR = WT / "packages"
PACKAGE = ROOT / "packages" / "gen6"

S_FULL = WT / "solo-full"
S_SEG = WT / "solo-segmented"
S_DUAL = WT / "dual-segmented"
S_DUAL_FULL = WT / "dual-full-journey"
S_LIMITS = WT / "limits"
S_BOOTABLE = WT / "old-slot-bootable"


def load_state(state_dir: Path) -> dict:
    return json.loads((state_dir / "controller-state.json").read_text(encoding="utf-8"))


def query_json(rec: Recorder, state: Path, ticket_id: str) -> dict:
    proc = rec.run(["ticket-query", ticket_id, "--json"], state_dir=state, record=False)
    return json.loads(proc.stdout)


def plan_json(rec: Recorder, state: Path, *args: str) -> dict:
    proc = rec.run(["plan", *args, "--json"], state_dir=state, record=False)
    return json.loads(proc.stdout)


def build_demo_packages() -> tuple[Path, Path]:
    """紧急内核包（2 个系统组件）与增大必需组件后的六组件包。"""
    shutil.rmtree(PKG_DIR, ignore_errors=True)
    kernel = build_approved_package(
        PKG_DIR / "gen6-kernel",
        files={
            "system/core.bin": b"gen6 emergency kernel core\n",
            "system/selftest.bin": b"gen6 emergency kernel selftest\n",
        },
        components=[
            {"name": "core", "path": "system/core.bin", "role": "system"},
            {"name": "selftest", "path": "system/selftest.bin", "role": "system"},
        ],
        order_id="ORD-G6-KERNEL",
        generation=6,
    )
    files = {
        rel: (PACKAGE / "files" / rel).read_bytes()
        for rel in (
            "system/core.bin",
            "system/selftest.bin",
            "components/reader.pack",
            "components/index.pack",
            "components/fonts.pack",
        )
    }
    files["components/speech.pack"] = b"gen6 speech component; approved companion\n"
    speech = build_approved_package(
        PKG_DIR / "gen6-speech",
        files=files,
        components=[
            {"name": "core", "path": "system/core.bin", "role": "system"},
            {"name": "selftest", "path": "system/selftest.bin", "role": "system"},
            {"name": "reader", "path": "components/reader.pack", "role": "companion"},
            {"name": "archive-index", "path": "components/index.pack", "role": "companion"},
            {"name": "fonts", "path": "components/fonts.pack", "role": "companion"},
            {"name": "speech", "path": "components/speech.pack", "role": "companion"},
        ],
        order_id="ORD-G6-SPEECH",
        generation=6,
    )
    return kernel, speech


def fresh(rec: Recorder, state: Path) -> None:
    shutil.rmtree(state, ignore_errors=True)
    rec.run(["init", "--force"], state_dir=state, record=False)
    rec.run(["cabinet-init", "--cells", "4"], state_dir=state, note="四格电池出借柜上线")


def solo_full(rec: Recorder) -> None:
    state = S_FULL
    shutil.rmtree(state, ignore_errors=True)
    rec.run(["init", "--force"], state_dir=state, record=False)
    rec.run(["cabinet-init", "--cells", "4"], state_dir=state, note="场景一：单客全程保单；四格柜上线")

    plan = plan_json(rec, state, "--machine", "M2", "--package", "packages/gen6", "--target-slot", "a")
    rec.check(
        "作业计划：首段 2 格、后段 4 格不可停段、最坏 4 格",
        [s["cells"] for s in plan["segments"]] == [2, 4] and plan["worst_case_cells"] == 4,
    )
    rec.run(
        ["plan", "--machine", "M2", "--package", "packages/gen6", "--target-slot", "a"],
        state_dir=state,
        note="在真实包组件上编制作业计划：旧槽须先移交，先需两格、后遇四格不可停段",
    )
    rec.run(
        ["ticket-issue", "--machine", "M2", "--package", "packages/gen6", "--target-slot", "a",
         "--mode", "full-journey", "--holder", "tech-jia", "--ticket-out", str(state / "tickets" / "A.json")],
        state_dir=state,
        note="全程保单：接单时把最坏四格的支配权一次签走",
    )
    q = query_json(rec, state, "WT-0001")
    rec.check("全程保单签下 4 格并覆盖全程", q["cells_held"] == 4 and q["full_journey_guaranteed"])

    for boundary in range(1, 7):
        cmd = "ticket-run" if boundary == 1 else "ticket-resume"
        cut = rec.run(
            [cmd, "WT-0001", "--power-loss-after", str(boundary)],
            state_dir=state,
            expect=42,
            note=f"写入边界 {boundary} 后模拟掉电" if boundary in (1, 6) else "",
            record=boundary in (1, 6),
        )
        rec.check(f"边界 {boundary} 掉电返回 42", cut.returncode == 42)
    rec.run(["ticket-resume", "WT-0001"], state_dir=state, note="最后一次上电：全部步骤已完成，等待开机")
    rec.run(["boot", "M2", "--result", "pass", "--note", "施工票接班试启"], state_dir=state,
            note="落盘恢复由实际可启动的槽证实")
    data = load_state(state)
    rec.check("断电逐边界恢复后实际启动第六代", data["machines"]["M2"]["last_boot"]["generation"] == 6)
    rec.check("施工票已销票", data["work_tickets"]["WT-0001"]["status"] == "completed")
    rec.check("保单已结算、四格全部回柜", data["cabinet"]["leases"]["BAT-0001"]["status"] == "completed")


def solo_segmented(rec: Recorder) -> None:
    state = S_SEG
    shutil.rmtree(state, ignore_errors=True)
    rec.run(["init", "--force"], state_dir=state, record=False)
    rec.run(["cabinet-init", "--cells", "4"], state_dir=state, note="场景二：单客分段保单；同一作业计划")

    rec.run(
        ["ticket-issue", "--machine", "M2", "--package", "packages/gen6", "--target-slot", "a",
         "--mode", "segmented", "--holder", "tech-jia", "--ticket-out", str(state / "tickets" / "A.json")],
        state_dir=state,
        note="分段保单：只在当前可启动边界签下一段（首段 2 格）",
    )
    q = query_json(rec, state, "WT-0001")
    rec.check("首段只签 2 格、只保到第 1 段", q["cells_held"] == 2 and not q["full_journey_guaranteed"])

    cut = rec.run(["ticket-run", "WT-0001", "--power-loss-after", "1"], state_dir=state, expect=42,
                  note="首段内掉电")
    rec.check("首段内掉电返回 42", cut.returncode == 42)
    rec.run(["ticket-resume", "WT-0001"], state_dir=state, note="恢复后到达已签边界 2")
    stop = rec.run(["ticket-run", "WT-0001"], state_dir=state, expect=2,
                   note="未换签前不能越过已签供能边界")
    rec.check("越界施工被拒绝（退出码 2）", stop.returncode == 2)
    rec.run(["ticket-advance", "WT-0001"], state_dir=state, note="在可启动边界交回首段、签下第二段（4 格）")
    q = query_json(rec, state, "WT-0001")
    rec.check("第二段签下 4 格、全程在保", q["cells_held"] == 4 and q["full_journey_guaranteed"])
    cut = rec.run(["ticket-run", "WT-0001", "--power-loss-after", "4"], state_dir=state, expect=42,
                  note="第二段内掉电")
    rec.check("第二段内掉电返回 42", cut.returncode == 42)
    rec.run(["ticket-resume", "WT-0001"], state_dir=state, note="恢复后完成全部写入并切换")
    rec.run(["boot", "M2", "--result", "pass"], state_dir=state, record=False)
    data = load_state(state)
    rec.check("分段服务同样完成并实际启动第六代", data["machines"]["M2"]["last_boot"]["generation"] == 6)


def dual_segmented(rec: Recorder, kernel: Path) -> None:
    state = S_DUAL
    shutil.rmtree(state, ignore_errors=True)
    rec.run(["init", "--force"], state_dir=state, record=False)
    rec.run(
        ["cabinet-init", "--cells", "4"],
        state_dir=state,
        note="场景三（交付选择的服务：分段保单）：先来甲、后有紧急维修乙，四格柜",
    )
    tickets = state / "tickets"

    rec.run(
        ["ticket-issue", "--machine", "M2", "--package", "packages/gen6", "--target-slot", "a",
         "--mode", "segmented", "--holder", "tech-jia", "--ticket-out", str(tickets / "A.json")],
        state_dir=state,
        note="甲接单：首段锁两格，凭据带离柜台",
    )
    rec.run(
        ["ticket-issue", "--machine", "M3", "--package", str(kernel), "--target-slot", "a",
         "--mode", "full-journey", "--holder", "tech-yi", "--ticket-out", str(tickets / "B.json")],
        state_dir=state,
        note="紧急维修乙到场：当场获得余下两格的不可撤销保单",
    )
    q_a = query_json(rec, state, "WT-0001")
    q_b = query_json(rec, state, "WT-0002")
    rec.check("甲只保到第 1 段，不能答复“现在离站包完整施工”", not q_a["full_journey_guaranteed"])
    rec.check("乙已有两格可自行用", q_b["cells_held"] == 2 and q_b["full_journey_guaranteed"])
    rec.check(
        "两个答复不同时成立（一致性）",
        not (q_a["full_journey_guaranteed"] and q_b["cells_held"] >= 2),
    )
    rec.check("柜中可签电量为 0，不能再签给第三台", q_a["cabinet_free_cells"] == 0 and not q_a["can_sign_other"])

    rec.run(["ticket-check", "--ticket", tickets / "A.json"], state_dir=None,
            note="甲的入口：只凭票文件离线自检承诺范围（断网可验）")
    rec.run(["ticket-check", "--ticket", tickets / "B.json"], state_dir=None,
            note="乙的入口：只凭票文件离线自检承诺范围（断网可验）")
    rec.run(["ticket-verify", "--ticket", tickets / "A.json"], state_dir=state,
            note="柜台入口：柜钥匙与台账核对甲的凭据")
    rec.run(["ticket-verify", "--ticket", tickets / "B.json"], state_dir=state,
            note="柜台入口：柜钥匙与台账核对乙的凭据")

    cut = rec.run(["ticket-run", "WT-0001", "--power-loss-after", "1"], state_dir=state, expect=42,
                  note="两位持票人同时不联网；甲在首段内施工时掉电")
    rec.check("甲首段内掉电返回 42", cut.returncode == 42)
    rec.run(["ticket-resume", "WT-0001"], state_dir=state, note="甲在已签首段内恢复并到达边界 2")
    denied = rec.run(["ticket-advance", "WT-0001"], state_dir=state, expect=2,
                     note="甲回柜想签第二段：需要 4 格，但乙的两格不可追回")
    rec.check("甲签第二段被拒（退出码 2）", denied.returncode == 2)
    rec.run(["cabinet-status"], state_dir=state, note="乙的两格仍在乙名下：不得追回已交给乙的电量")
    data = load_state(state)
    lease_b = data["cabinet"]["leases"]["BAT-0002"]
    rec.check("乙的保单仍是 2 格且有效", lease_b["cells_held"] == 2 and lease_b["status"] == "active")
    lease_a = data["cabinet"]["leases"]["BAT-0001"]
    rec.check("甲仍只签到第 1 段", lease_a["covered_through_segment"] == 1 and lease_a["cells_held"] == 2)


def dual_full_journey(rec: Recorder, kernel: Path) -> None:
    state = S_DUAL_FULL
    shutil.rmtree(state, ignore_errors=True)
    rec.run(["init", "--force"], state_dir=state, record=False)
    rec.run(["cabinet-init", "--cells", "4"], state_dir=state,
            note="场景四（对照：全程保单）：同一双客现场的另一种服务")
    rec.run(
        ["ticket-issue", "--machine", "M2", "--package", "packages/gen6", "--target-slot", "a",
         "--mode", "full-journey", "--holder", "tech-jia", "--ticket-out", str(state / "tickets" / "A.json")],
        state_dir=state,
        note="甲接单即签走最坏四格：断网仍可包完整施工",
    )
    denied = rec.run(
        ["ticket-issue", "--machine", "M3", "--package", str(kernel), "--target-slot", "a",
         "--mode", "full-journey", "--holder", "tech-yi"],
        state_dir=state,
        expect=2,
        note="紧急维修乙到场：柜中已无可签电量",
    )
    rec.check("全程服务下乙当场一无所获（退出码 2）", denied.returncode == 2)
    q_a = query_json(rec, state, "WT-0001")
    rec.check("全程服务下甲可以离站包完整施工", q_a["full_journey_guaranteed"])
    data = load_state(state)
    rec.check("乙没有保单，两个答复同样不可能同时成立", len(data["cabinet"]["leases"]) == 1)


def limits(rec: Recorder, speech: Path) -> None:
    state = S_LIMITS
    shutil.rmtree(state, ignore_errors=True)
    rec.run(["init", "--force"], state_dir=state, record=False)
    rec.run(["cabinet-init", "--cells", "4"], state_dir=state,
            note="场景五/六：五格不可停段与冻结一格；柜始终是空的四格")

    plan = plan_json(rec, state, "--machine", "M2", "--package", str(speech), "--target-slot", "a")
    rec.check(
        "增大必需组件后不可停段需 5 格",
        [s["cells"] for s in plan["segments"]] == [2, 5] and plan["worst_case_cells"] == 5,
    )
    rec.run(["plan", "--machine", "M2", "--package", str(speech), "--target-slot", "a"],
            state_dir=state, note="只增大甲必需组件：第二段变成五格不可停段")
    denied_full = rec.run(
        ["ticket-issue", "--machine", "M2", "--package", str(speech), "--target-slot", "a",
         "--mode", "full-journey", "--holder", "tech-jia"],
        state_dir=state, expect=2, note="全程保单：最坏五格超过柜总量",
    )
    rec.check("全程保单被拒（退出码 2）", denied_full.returncode == 2)
    denied_seg = rec.run(
        ["ticket-issue", "--machine", "M2", "--package", str(speech), "--target-slot", "a",
         "--mode", "segmented", "--holder", "tech-jia"],
        state_dir=state, expect=2, note="分段保单：第二段任何时刻都签不出，同样拒开",
    )
    rec.check("分段保单也被拒：四格再空也不能跨该段", denied_seg.returncode == 2)

    rec.run(["cabinet-freeze", "--cells", "1", "--ref", "ORDER-ARCHIVE-7", "--note", "另一单的保留"],
            state_dir=state, note="恢复组件（回到五组件包），只在柜中冻结一格给另一单")
    denied = rec.run(
        ["ticket-issue", "--machine", "M2", "--package", "packages/gen6", "--target-slot", "a",
         "--mode", "full-journey", "--holder", "tech-jia"],
        state_dir=state, expect=2, note="甲的全程保单需要 4 格，柜中只剩 3 格可签",
    )
    rec.check("冻结一格后甲确实不能领齐（退出码 2）", denied.returncode == 2)
    rec.run(["cabinet-status"], state_dir=state, note="柜况：冻结 1 格、可签 3 格、无任何保单")


def old_slot_bootable(rec: Recorder) -> None:
    state = S_BOOTABLE
    shutil.rmtree(state, ignore_errors=True)
    rec.run(["init", "--force"], state_dir=state, record=False)
    rec.run(["cabinet-init", "--cells", "4"], state_dir=state,
            note="场景七：旧槽始终可依现行政策启动的机器（写备用槽 b）")

    plan = plan_json(rec, state, "--machine", "M3", "--package", "packages/gen6", "--target-slot", "b")
    rec.check(
        "旧槽始终可启动：没有不可停段，实际需要保留额 0 格",
        plan["segments"] == [] and plan["worst_case_cells"] == 0,
    )
    rec.run(["plan", "--machine", "M3", "--package", "packages/gen6", "--target-slot", "b"],
            state_dir=state, note="每个写入边界都可停工：保留额 0 格")
    rec.run(
        ["ticket-issue", "--machine", "M3", "--package", "packages/gen6", "--target-slot", "b",
         "--mode", "full-journey", "--holder", "tech-lin", "--ticket-out", str(state / "tickets" / "C.json")],
        state_dir=state, note="0 格保单：断电保全责任覆盖空集",
    )
    cut = rec.run(["ticket-run", "WT-0001", "--power-loss-after", "3"], state_dir=state, expect=42,
                  note="写到一半掉电")
    rec.check("掉电返回 42", cut.returncode == 42)
    rec.run(["boot", "M3", "--slot", "a", "--result", "pass", "--note", "断电后旧槽实际启动"],
            state_dir=state, note="断电后启动记录：旧槽第五代依现行政策实际启动")
    rec.run(["ticket-resume", "WT-0001"], state_dir=state, note="上电后续跑完成写入并切换")
    rec.run(["boot", "M3", "--result", "pass"], state_dir=state, record=False)
    rec.run(["show", "M3"], state_dir=state, note="回执序列：断电后先见第五代启动、后见第六代接班")
    data = load_state(state)
    m3 = data["machines"]["M3"]
    generations = [r["generation"] for r in m3["receipts"]]
    rec.check("断电后启动记录为第五代，随后第六代接班", generations[-2:] == [5, 6])
    rec.check("施工票已销票", data["work_tickets"]["WT-0001"]["status"] == "completed")


def main() -> int:
    rec = Recorder(
        "施工票与电池出借柜：断电保全验收演示",
        "本记录由 `scripts/workticket_demo.py` 实际执行生成。施工票在真实包的组件上编制作业计划；"
        "盘内核准的包、当前允许启动的代次、旧槽是否必须先移交共同决定可停工的边界。"
        "双客现场交付选择的服务是**分段保单**：甲首段锁两格，紧急维修乙当场获得余下两格的"
        "不可撤销保单；两位持票人此后同时不联网，已交给乙的电量不得追回。",
    )
    kernel, speech = build_demo_packages()
    solo_full(rec)
    solo_segmented(rec)
    dual_segmented(rec, kernel)
    dual_full_journey(rec, kernel)
    limits(rec, speech)
    old_slot_bootable(rec)
    rec.write(OUT)
    print(f"workticket transcript written: {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
