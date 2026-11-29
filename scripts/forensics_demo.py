#!/usr/bin/env python3
"""四格取证循环匣的端到端事实演示。

实际通过 CLI 跑两条封存路线、断电、事故席保单/赔款与清运交接，
把命令与输出写到 records/forensics-demo.md，并断言关键需求点。
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from demo_lib import Recorder  # noqa: E402

PRE_DIR = ROOT / "state" / "forensics-prehistory"
CONS_DIR = ROOT / "state" / "forensics-consequence"
ORDER_M2 = "orders/M2-gen6.json"
OUT = ROOT / "records" / "forensics-demo.md"


def load_state(state_dir: Path) -> dict:
    return json.loads((state_dir / "controller-state.json").read_text(encoding="utf-8"))


def main() -> int:
    rec = Recorder(
        "四格取证循环匣：前史匣 / 后果匣、受托说明、事故保单与清运交接",
        "本记录由 scripts/forensics_demo.py 实际执行生成；证物只来自四格匣内的完整封件。",
    )
    shutil.rmtree(PRE_DIR, ignore_errors=True)
    shutil.rmtree(CONS_DIR, ignore_errors=True)

    # ---- 路线一：前史匣（触发即封三格前史+失败） ----
    rec.run(["init", "--force"], state_dir=PRE_DIR, note="前史路线：建立同一起点")
    rec.run(
        ["fbox", "contract", "M2", "--product", "prehistory", "--by", "dev-a"],
        state_dir=PRE_DIR,
        note="事前签订前史封存产品（失败后不可改、不可补签）",
    )
    rec.run(["install", ORDER_M2], state_dir=PRE_DIR, note="真实安装：留下换包、换组件封件")
    rec.run(
        ["boot", "M2", "--result", "fail", "--note", "第一次试启失败（事故触发）"],
        state_dir=PRE_DIR,
        note="失败瞬间封匣：三格前史 + 失败事件",
    )
    rec.run(["fbox", "boxes", "M2"], state_dir=PRE_DIR, note="查看四格匣：前史匣已封，后续回执进新匣")
    rec.run(
        ["fbox", "statement", "CASE-M2-001"],
        state_dir=PRE_DIR,
        note="受托说明：可签准备动作次序，恢复项只能记未观察",
    )
    state = load_state(PRE_DIR)
    pre_box = state["forensics"]["boxes"]["BOX-M2-001"]
    pre_kinds = [c["envelope"]["kind"] for c in pre_box["cells"] if c["envelope"]]
    rec.check("前史匣四格恰为换包/换组件/试启/失败", pre_kinds == [
        "package_change", "component_replace", "trial_boot", "boot_fail"])
    rec.check("前史匣触发即封", pre_box["status"] == "sealed")
    stmt = state["forensics"]["statements"]["STMT-0001"]
    rec.check("前史匣不签恢复成功", stmt["facts"]["recovery_to_allowed_slot"] == "unobserved")
    rec.check("前史匣可签两次准备先后", stmt["facts"]["component_before_trial"] == "success")

    # 事后改合同必须被拒绝。
    late = rec.run(
        ["fbox", "contract", "M2", "--product", "consequence", "--by", "dev-late"],
        state_dir=PRE_DIR,
        expect=2,
        note="看过结果后改合同：拒绝",
    )
    rec.check("事后改合同返回退出码 2", late.returncode == 2)

    # ---- 路线二：后果匣（保持取证至两项后续，较早准备被覆盖） ----
    rec.run(["init", "--force"], state_dir=CONS_DIR, note="后果路线：建立同一起点")
    rec.run(
        ["fbox", "contract", "M2", "--product", "consequence", "--by", "dev-b"],
        state_dir=CONS_DIR,
        note="事前签订后果封存产品",
    )
    rec.run(["install", ORDER_M2], state_dir=CONS_DIR, note="真实安装")
    cut = rec.run(
        ["boot", "M2", "--result", "fail", "--power-loss-after", "rollback_selected"],
        state_dir=CONS_DIR,
        expect=42,
        note="失败并选择回退后真实断电：恢复自检回执尚未留下",
    )
    rec.check("断电返回 42", cut.returncode == 42)
    state = load_state(CONS_DIR)
    open_case = state["forensics"]["cases"]["CASE-M2-001"]
    rec.check("断电期间后果匣保持 open_collecting、未封", open_case["status"] == "open_collecting")
    rec.run(
        ["fbox", "boxes", "M2"],
        state_dir=CONS_DIR,
        note="断电时格内只有回退选择、没有恢复自检；最早换包已被覆盖",
    )
    rec.run(
        ["recover", "M2"],
        state_dir=CONS_DIR,
        note="临时电源恢复后补做恢复自检，留下成功回执（这才完成恢复业务）",
    )
    rec.run(
        ["fbox", "statement", "CASE-M2-001"],
        state_dir=CONS_DIR,
        note="受托说明：恢复=证实成功；最早两项次序=未观察（不补发次序证明）",
    )
    state = load_state(CONS_DIR)
    cons_case = state["forensics"]["cases"]["CASE-M2-001"]
    cons_box = state["forensics"]["boxes"][cons_case["box_id"]]
    cons_kinds = [c["envelope"]["kind"] for c in cons_box["cells"] if c["envelope"]]
    rec.check("后果匣不含被覆盖的最早换包", "package_change" not in cons_kinds)
    rec.check("后果匣含恢复自检成功封件", "recovery_self_check" in cons_kinds)
    rec.check("两项后续齐备后封匣", cons_case["status"] == "sealed")
    cons_stmt = state["forensics"]["statements"]["STMT-0001"]
    rec.check("后果匣证实恢复成功", cons_stmt["facts"]["recovery_to_allowed_slot"] == "success")
    rec.check("后果匣不替最早两项补发次序",
              cons_stmt["facts"]["package_before_component"] == "unobserved")

    # ---- 事故席：独立保单、免赔、错机器保单 ----
    rec.run(
        ["fbox", "policy", "POL-M2-C", "M2", "--route", "consequence",
         "--deductible", "1000", "--limit", "50000"],
        state_dir=CONS_DIR,
        note="事故席登记承保 M2 后果路线的保单（免赔 1000）",
    )
    rec.run(
        ["fbox", "policy", "POL-M3-C", "M3", "--route", "consequence"],
        state_dir=CONS_DIR,
        note="另一张只承保 M3 的保单",
    )
    rec.run(
        ["fbox", "claim", "CASE-M2-001", "POL-M2-C", "--loss", "20000"],
        state_dir=CONS_DIR,
        note="按约封存且原件可验：实付 19000",
    )
    denied = rec.run(
        ["fbox", "claim", "CASE-M2-001", "POL-M3-C", "--loss", "20000"],
        state_dir=CONS_DIR,
        note="换成只保 M3 的保单：证据仍可验，但赔款不能付",
    )
    rec.check("错机器保单理赔命令仍正常返回", denied.returncode == 0)
    state = load_state(CONS_DIR)
    claims = state["forensics"]["claims"]
    rec.check("匹配保单单实付 19000", claims["CLAIM-0001"]["paid_amount"] == 19000)
    rec.check("错机器保单拒赔且证据可验",
              claims["CLAIM-0002"]["status"] == "denied"
              and claims["CLAIM-0002"]["evidence_verifiable"] is True)

    # ---- 清运：交给不接触原机日志的另一进程 ----
    clear = rec.run(
        ["fbox", "clear", "CASE-M2-001", "--json"],
        state_dir=CONS_DIR,
        note="下班清运：导出自带封件与封匣清单的独立封套",
    )
    bundle_path = CONS_DIR / "custody-bundle.json"
    bundle_path.write_text(clear.stdout, encoding="utf-8")
    verify = rec.run(
        ["fbox", "verify-bundle", str(bundle_path)],
        state_dir=CONS_DIR,
        note="另一进程独立验封：不读原机日志，逐封件与封匣清单验签",
    )
    result = json.loads(verify.stdout)
    rec.check("清运封套独立验证 admissible=true", result["admissible"] is True)

    # 事实说明与已付账分别查询。
    rec.run(["fbox", "statements"], state_dir=CONS_DIR, note="事实说明查询")
    rec.run(["fbox", "claims", "--json"], state_dir=CONS_DIR, note="已付/拒赔账查询（与说明分开）")

    rec.write(OUT)
    print(f"forensics transcript written: {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
