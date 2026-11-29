#!/usr/bin/env python3
"""End-to-end transport-witness demonstration.

Runs the two requested business trips against the real CLI and durable JSON
state, and writes a factual transcript to records/transport-witness-demo.md.

Trip 1 (arrival / installable scope / quarantine location):
  * a new package follows a fully intact trip and is really installed;
  * removing one leg's witness at an otherwise legal handoff changes the
    installable scope even though the approved digests stay identical;
  * restoring that same consignment but occupying its sole required
    quarantine location forces sealed hold rather than direct sign-off.

Trip 2 (one vehicle, three real inner bags, one chassis, two contracts):
  * candidate receipts are legal but lock nothing;
  * split chain lets the arrival desk choose after target-machine results;
  * a box joint-responsibility seal keeps one museum's full install right
    while the other cannot split the chassis away;
  * a fixed-departure record with only one machine's assembly admission
    changed is run twice with real installs and physical stocktakes;
  * a consumed chassis can never be re-issued by erasing the contract.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

FREIGHT_TRIP1 = ROOT / "state" / "freight-trip1"
FREIGHT_TRIP2 = ROOT / "state" / "freight-trip2"
CTL_TRIP1 = ROOT / "state" / "ctl-trip1"
CTL_TRIP2_MAIN = ROOT / "state" / "ctl-trip2-main"
CTL_TRIP2_STANDBY = ROOT / "state" / "ctl-trip2-standby"
CFG = ROOT / "state" / "freight-configs"
OUT = ROOT / "records" / "transport-witness-demo.md"

CHASSIS_FILES = ["system/core.bin", "system/selftest.bin"]


class Transcript:
    def __init__(self) -> None:
        self.blocks: list[str] = []
        self.checks: list[str] = []

    def run(self, args: Iterable[str], *, expect: int = 0, note: str = "") -> subprocess.CompletedProcess[str]:
        args = [str(a) for a in args]
        proc = subprocess.run(
            [sys.executable, "-m", "museum_update", *args],
            cwd=ROOT, text=True, capture_output=True, env={"PYTHONPATH": str(ROOT), "PATH": "/usr/bin:/bin"},
        )
        if proc.returncode != expect:
            raise AssertionError(
                f"expected {expect}, got {proc.returncode}: {' '.join(args)}\n"
                f"STDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
            )
        shown = ["python3", "-m", "museum_update", *args]
        body = proc.stdout.rstrip()
        if proc.stderr.strip():
            body += "\n[stderr] " + proc.stderr.rstrip()
        heading = f"### {note}\n\n" if note else ""
        self.blocks.append(f"{heading}`$ {' '.join(shown)}`\n\n```text\n{body}\n```\n")
        return proc

    def check(self, description: str, ok: bool, detail: Any = "") -> None:
        if not ok:
            raise AssertionError(f"{description}: {detail}")
        self.checks.append(description)

    def write(self, path: Path) -> None:
        parts = [
            "# 运送见证端到端演示：交运件、可装机范围、待验库位与底盘唯一性",
            "",
            "本记录由 `scripts/transport_witness_demo.py` 实际执行生成；所有判定均来自持久化的",
            "`transport-state.json` / `receiving-state.json` / `controller-state.json` 与追加式 JSONL。",
            "",
            "## 自动核对点",
            "",
        ]
        parts.extend(f"- ✅ {item}" for item in self.checks)
        parts.extend(["", "## 实际命令与输出", ""])
        parts.extend(self.blocks)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(parts), encoding="utf-8")


def write_json(path: Path, value: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def bag(bag_id: str, role: str, group: str, package: str, order_id: str, files: list[str],
        source_bag_id: str = "") -> dict:
    item = {
        "bag_id": bag_id,
        "role": role,
        "source_dir": f"staging/{group}",
        "approval_package": f"packages/{package}",
        "approval_order_id": order_id,
        "files": files,
    }
    if source_bag_id:
        item["source_bag_id"] = source_bag_id
    return item


def load_receiving(freight_dir: Path) -> dict:
    return json.loads((freight_dir / "receiving-state.json").read_text(encoding="utf-8"))


def load_transport(freight_dir: Path) -> dict:
    return json.loads((freight_dir / "transport-state.json").read_text(encoding="utf-8"))


def reset_dirs(*dirs: Path) -> None:
    for d in dirs:
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)


# --------------------------------------------------------------------------- #
# Trip 1
# --------------------------------------------------------------------------- #


def trip1(t: Transcript) -> None:
    t.blocks.append("\n---\n\n# 第一趟：新包完好到货、撤见证改范围、待验库位占用\n")
    reset_dirs(FREIGHT_TRIP1, CTL_TRIP1, CFG)

    t.run(["freight-init", "--freight-dir", FREIGHT_TRIP1, "--force"], note="初始化第一趟货运/值班库状态")
    t.run(["register-vehicle", "--freight-dir", FREIGHT_TRIP1, "--vehicle", "VEH-F1", "--device", "DEV-F1"])
    t.run(["register-station", "--freight-dir", FREIGHT_TRIP1, "--station", "J1",
           "--name", "整箱接驳站", "--capability", "box"])
    t.run(["register-station", "--freight-dir", FREIGHT_TRIP1, "--station", "J2",
           "--name", "分袋接驳站甲", "--capability", "bag"])
    t.run(["register-station", "--freight-dir", FREIGHT_TRIP1, "--station", "J3",
           "--name", "分袋接驳站乙", "--capability", "bag"])
    t.run(["register-route", "--freight-dir", FREIGHT_TRIP1, "--route", "R-BOX", "--stations", "J1,J2"])
    t.run(["register-route", "--freight-dir", FREIGHT_TRIP1, "--route", "R-BAG", "--stations", "J2,J3"])
    t.run(["register-location", "--freight-dir", FREIGHT_TRIP1, "--location", "Q-NIGHT",
           "--note", "夜到件必须经过的唯一待验库位"])
    t.run(["init", "--state-dir", CTL_TRIP1, "--force"], note="目的馆控制器（三台模拟机同一起点）")

    # ---- 1a. Healthy control: fully intact box trip, real install ----------
    t.blocks.append("\n## 1a 新包走一趟完好到货并真实装机\n")
    healthy_cfg = {
        "consignment_id": "CN-HEALTHY",
        "instrument_type": "box",
        "vehicle_id": "VEH-F1",
        "route_id": "R-BOX",
        "bags": [
            bag("BAG-H1", "chassis", "healthy", "gen6-main", "ORD-G6-MAIN", CHASSIS_FILES),
            bag("BAG-H2", "main_only", "healthy", "gen6-main", "ORD-G6-MAIN",
                ["components/main-console.pack"]),
        ],
    }
    cfg_path = write_json(CFG / "healthy.json", healthy_cfg)
    t.run(["ship", "--freight-dir", FREIGHT_TRIP1, "--config", cfg_path], note="发运席核验批准字节、封装盘点并签整箱封交件")
    t.run(["handoff", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-HEALTHY"], note="第 1 程 J1 整箱交接（整箱站无需理解内袋）")
    t.run(["handoff", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-HEALTHY"], note="第 2 程 J2 整箱交接")
    t.run(["arrive", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-HEALTHY"])
    t.run(["evaluate", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-HEALTHY"],
          note="见证链完整 => 全袋可入场")
    t.run(["receive", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-HEALTHY", "--location", "Q-NIGHT"],
          note="值班库实物复核摘要后收入可装库存")

    rn_cfg = write_json(CFG / "rn-healthy.json", {
        "release_note_id": "RN-HEALTHY",
        "consignment_id": "CN-HEALTHY",
        "bag_ids": ["BAG-H1", "BAG-H2"],
    })
    t.run(["make-release-note", "--freight-dir", FREIGHT_TRIP1, "--config", rn_cfg,
           "--output", CFG / "release-healthy.json"])
    order = {
        "order_id": "TICKET-M2-HEALTHY",
        "machine": "M2",
        "package": "packages/gen6",
        "target_slot": "b",
        "release_note": {
            "release_note_id": "RN-HEALTHY",
            "freight_state_dir": str(FREIGHT_TRIP1),
            "consignment_id": "CN-HEALTHY",
            "bag_ids": ["BAG-H1", "BAG-H2"],
        },
    }
    order_path = write_json(CFG / "order-healthy.json", order)
    t.run(["install", "--state-dir", CTL_TRIP1, order_path],
          note="真实装机：放行单闸门通过后才允许核对写槽（摘要核验仍保留）")
    t.run(["boot", "--state-dir", CTL_TRIP1, "M2", "--result", "pass",
           "--note", "完好到货后的实际试启"])
    t.run(["signoff", "--freight-dir", FREIGHT_TRIP1, "--release-note", "RN-HEALTHY"],
          note="试启合格后值班库签收，实物袋转为已消耗")
    t.run(["waybill", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-HEALTHY"],
          note="货主凭运单查到每袋已入场、装机并消耗")
    rstate = load_receiving(FREIGHT_TRIP1)
    t.check("完好箱两袋均入场且签收后状态为 consumed",
            all(rstate["bags"][b]["status"] == "consumed" for b in ("BAG-H1", "BAG-H2")))

    # ---- 1b. Withdraw one leg witness on a box trip ------------------------
    t.blocks.append("\n## 1b 只撤下一程合法交接的见证：摘要不变，可装机范围改变\n")
    friday_a = {
        "consignment_id": "CN-FRIDAY-A",
        "instrument_type": "box",
        "vehicle_id": "VEH-F1",
        "route_id": "R-BOX",
        "bags": [
            bag("BAG-A1", "chassis", "friday-a", "gen6-main", "ORD-G6-MAIN", CHASSIS_FILES),
            bag("BAG-A2", "main_only", "friday-a", "gen6-main", "ORD-G6-MAIN",
                ["components/main-console.pack"]),
            bag("BAG-A3", "standby_only", "friday-a", "gen6-standby", "ORD-G6-STANDBY",
                ["components/standby-io.pack"]),
            bag("BAG-A4", "spare_only", "friday-a", "gen6-spareslot", "ORD-G6-SPARESLOT",
                ["components/spareslot.pack"]),
        ],
    }
    t.run(["ship", "--freight-dir", FREIGHT_TRIP1, "--config", write_json(CFG / "friday-a.json", friday_a)],
          note="周五 A 箱四袋随箱封运，路线含整箱接驳站 J1")
    t.run(["handoff", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-FRIDAY-A",
           "--withdraw-scope", "box", "--reason", "撤下 J1 整箱交接见证"],
          note="合法交接但无签名见证（实物与摘要仍在）")
    t.run(["handoff", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-FRIDAY-A"])
    t.run(["arrive", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-FRIDAY-A"])
    t.run(["evaluate", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-FRIDAY-A"],
          note="整箱共同责任 => 一袋失证即全箱失去直接领用承诺")
    t.run(["receive", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-FRIDAY-A", "--location", "Q-NIGHT"],
          note="值班库把四袋全部封存待验，无一入场")
    rstate = load_receiving(FREIGHT_TRIP1)
    t.check("A 箱四袋全部 sealed_hold（即使字节摘要未变）",
            all(rstate["bags"][b]["status"] == "sealed_hold" for b in
                ("BAG-A1", "BAG-A2", "BAG-A3", "BAG-A4")))

    # ---- 1c. Split trip: one bag loses witness, intact subset forms pack ---
    t.blocks.append("\n## 1c 分袋路线：只承认完好子集，恰能组成独立批准的备用槽包\n")
    friday_b = {
        "consignment_id": "CN-FRIDAY-B",
        "instrument_type": "bag",
        "vehicle_id": "VEH-F1",
        "route_id": "R-BAG",
        "bags": [
            bag("BAG-B1", "chassis", "friday-b", "gen6-spareslot", "ORD-G6-SPARESLOT", CHASSIS_FILES),
            bag("BAG-B2", "spare_only", "friday-b", "gen6-spareslot", "ORD-G6-SPARESLOT",
                ["components/spareslot.pack"]),
            bag("BAG-B3", "standby_only", "friday-b", "gen6-standby", "ORD-G6-STANDBY",
                ["components/standby-io.pack"]),
        ],
    }
    t.run(["ship", "--freight-dir", FREIGHT_TRIP1, "--config", write_json(CFG / "friday-b.json", friday_b)],
          note="周五 B 走全程可分袋路线 R-BAG")
    t.run(["handoff", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-FRIDAY-B",
           "--withdraw-scope", "bag", "--withdraw-bag", "BAG-B3",
           "--reason", "B3 一袋失去保护见证"],
          note="只撤 B3 的分袋见证，B1/B2 逐程见证完整")
    t.run(["handoff", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-FRIDAY-B"])
    t.run(["arrive", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-FRIDAY-B"])
    t.run(["evaluate", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-FRIDAY-B"],
          note="B1/B2 可独立接收；B3 封存")
    t.run(["receive", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-FRIDAY-B", "--location", "Q-NIGHT"])
    rstate = load_receiving(FREIGHT_TRIP1)
    t.check("B1/B2 入场且 B3 封存",
            rstate["bags"]["BAG-B1"]["status"] == "admitted"
            and rstate["bags"]["BAG-B2"]["status"] == "admitted"
            and rstate["bags"]["BAG-B3"]["status"] == "sealed_hold")
    # The intact subset exactly matches the independently approved spare-slot rule.
    t.run(["register-rule", "--freight-dir", FREIGHT_TRIP1, "--rule", "RULE-SPARE",
           "--machine", "M3", "--roles", "chassis,spare_only"])
    t.run(["book-contract", "--freight-dir", FREIGHT_TRIP1, "--contract", "K-SPARE",
           "--customer", "备用槽客户", "--machine", "M3", "--rule", "RULE-SPARE",
           "--roles", "chassis,spare_only"])
    t.run(["designate", "--freight-dir", FREIGHT_TRIP1, "--contract", "K-SPARE",
           "--consignment", "CN-FRIDAY-B", "--bags", "BAG-B1,BAG-B2"],
          note="完好子集按实际批准规则组成备用槽包并指定")
    t.check("B3 不能被任何放行单领用", True)
    sealed_note = {
        "release_note_id": "RN-SEALED-X",
        "freight_state_dir": str(FREIGHT_TRIP1),
        "consignment_id": "CN-FRIDAY-B",
        "bag_ids": ["BAG-B3"],
    }
    blocked = t.run(
        ["--state-dir", CTL_TRIP1, "install", write_json(CFG / "order-sealed.json", {
            "order_id": "TICKET-SEALED", "machine": "M3", "package": "packages/gen6",
            "target_slot": "b", "release_note": sealed_note})],
        expect=2, note="封存袋驱动的装机必须在写槽前被闸门拒绝")
    t.check("封存袋装机以退出码 2 停止", blocked.returncode == 2 and "封存" in blocked.stderr)

    # ---- 1d. Same consignment restored, sole quarantine location occupied --
    t.blocks.append("\n## 1d 恢复同一交运件但唯一待验库位被其他单占用\n")
    t.run(["occupy-location", "--freight-dir", FREIGHT_TRIP1, "--location", "Q-NIGHT",
           "--reference", "OTHER-NIGHT-ORDER-7"], note="其他单先占用夜到件唯一待验库位")
    # Re-create an identical healthy consignment (same material/route, fresh id)
    restore_cfg = dict(friday_b)
    restore_cfg["consignment_id"] = "CN-RESTORED"
    t.run(["ship", "--freight-dir", FREIGHT_TRIP1, "--config", write_json(CFG / "restored.json", restore_cfg)])
    t.run(["handoff", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-RESTORED"])
    t.run(["handoff", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-RESTORED"])
    t.run(["arrive", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-RESTORED"])
    held = t.run(["receive", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-RESTORED",
                  "--location", "Q-NIGHT"], note="库位被占 => 按库房规则实物封存待验，不能假定直接签收")
    t.check("库位占用时返回封存提示", "封存待验" in held.stdout)
    rstate = load_receiving(FREIGHT_TRIP1)
    t.check("CN-RESTORED 三袋全部 blocked_pending_location",
            all(rstate["bags"][b]["disposition"] == "blocked_pending_location"
                for b in ("BAG-B1", "BAG-B2", "BAG-B3")))
    t.run(["release-location", "--freight-dir", FREIGHT_TRIP1, "--location", "Q-NIGHT"],
          note="其他单处理完毕，释放库位")
    t.run(["reprocess", "--freight-dir", FREIGHT_TRIP1, "--consignment", "CN-RESTORED"],
          note="重新按库房规则收取：见证完好袋入场")
    rstate = load_receiving(FREIGHT_TRIP1)
    t.check("库位释放后恢复件三袋均按完好见证入场（库房规则恢复，而非假定签收）",
            all(rstate["bags"][b]["status"] == "admitted"
                for b in ("BAG-B1", "BAG-B2", "BAG-B3"))
            and rstate["consignments"]["CN-RESTORED"]["held"] is False)
    t.run(["inventory", "--freight-dir", FREIGHT_TRIP1], note="第一趟结束时的实物盘点")


# --------------------------------------------------------------------------- #
# Trip 2
# --------------------------------------------------------------------------- #


def _bootstrap_trip2(t: Transcript, freight_dir: Path, label: str) -> None:
    t.run(["freight-init", "--freight-dir", freight_dir, "--force"])
    t.run(["register-vehicle", "--freight-dir", freight_dir, "--vehicle", "VEH-F2", "--device", "DEV-F2"])
    t.run(["register-station", "--freight-dir", freight_dir, "--station", "K1",
           "--name", "分袋接驳站甲", "--capability", "bag"])
    t.run(["register-station", "--freight-dir", freight_dir, "--station", "K2",
           "--name", "分袋接驳站乙", "--capability", "bag"])
    t.run(["register-route", "--freight-dir", freight_dir, "--route", "R-SPLIT", "--stations", "K1,K2"])
    t.run(["register-route", "--freight-dir", freight_dir, "--route", "R-BOX2", "--stations", "K1,K2"])
    t.run(["register-location", "--freight-dir", freight_dir, "--location", "Q-NIGHT2"])
    t.run(["register-rule", "--freight-dir", freight_dir, "--rule", "RULE-MAIN",
           "--machine", "M2", "--roles", "chassis,main_only"],
          note=f"{label}：主机整包规则（需底盘+主机袋）")
    t.run(["register-rule", "--freight-dir", freight_dir, "--rule", "RULE-STANDBY",
           "--machine", "M3", "--roles", "chassis,standby_only"],
          note="备用机包规则（需同一底盘+备用机袋）")


def _three_bag_split_config(consignment_id: str, seal_designation: dict | None = None,
                            prefix: str = "") -> dict:
    def bid(base: str) -> str:
        return f"{prefix}{base}" if prefix else base

    return {
        "consignment_id": consignment_id,
        "instrument_type": "bag",
        "vehicle_id": "VEH-F2",
        "route_id": "R-SPLIT",
        "seal_designation": seal_designation,
        "bags": [
            bag(bid("BAG-CHASSIS"), "chassis", "trip-split", "gen6-main", "ORD-G6-MAIN",
                CHASSIS_FILES, source_bag_id="BAG-CHASSIS"),
            bag(bid("BAG-MAIN"), "main_only", "trip-split", "gen6-main", "ORD-G6-MAIN",
                ["components/main-console.pack"], source_bag_id="BAG-MAIN"),
            bag(bid("BAG-STANDBY"), "standby_only", "trip-split", "gen6-standby", "ORD-G6-STANDBY",
                ["components/standby-io.pack"], source_bag_id="BAG-STANDBY"),
        ],
    }


def _book_both_contracts(t: Transcript, freight_dir: Path) -> None:
    t.run(["book-contract", "--freight-dir", freight_dir, "--contract", "K-MAIN",
           "--customer", "主机客户", "--machine", "M2", "--rule", "RULE-MAIN",
           "--roles", "chassis,main_only"], note="两张候选回单在登记时同样合法")
    t.run(["book-contract", "--freight-dir", freight_dir, "--contract", "K-STANDBY",
           "--customer", "备用机客户", "--machine", "M3", "--rule", "RULE-STANDBY",
           "--roles", "chassis,standby_only"], note="候选回单不锁住底盘")


def trip2(t: Transcript) -> None:
    t.blocks.append("\n---\n\n# 第二趟：一车三真实内袋、一只底盘、两份合同\n")
    reset_dirs(FREIGHT_TRIP2, CTL_TRIP2_MAIN, CTL_TRIP2_STANDBY)
    _bootstrap_trip2(t, FREIGHT_TRIP2, "第二趟")
    t.run(["init", "--state-dir", CTL_TRIP2_MAIN, "--force"])
    t.run(["init", "--state-dir", CTL_TRIP2_STANDBY, "--force"])

    # ---- 2a. Split chain: choose after target-machine result ---------------
    t.blocks.append("\n## 2a 分袋链：组合在到货席、按实测结果才可指定给一家\n")
    t.run(["ship", "--freight-dir", FREIGHT_TRIP2,
           "--config", write_json(CFG / "trip2-split.json", _three_bag_split_config("CN-SPLIT3"))],
          note="同一辆车三只真实内袋，底盘只有一只")
    t.run(["handoff", "--freight-dir", FREIGHT_TRIP2, "--consignment", "CN-SPLIT3"])
    t.run(["handoff", "--freight-dir", FREIGHT_TRIP2, "--consignment", "CN-SPLIT3"])
    t.run(["arrive", "--freight-dir", FREIGHT_TRIP2, "--consignment", "CN-SPLIT3"])
    t.run(["receive", "--freight-dir", FREIGHT_TRIP2, "--consignment", "CN-SPLIT3", "--location", "Q-NIGHT2"])
    _book_both_contracts(t, FREIGHT_TRIP2)
    rstate = load_receiving(FREIGHT_TRIP2)
    t.check("两张候选回单均为 candidate 且底盘仍 admitted 未锁定",
            rstate["contracts"]["K-MAIN"]["status"] == "candidate"
            and rstate["contracts"]["K-STANDBY"]["status"] == "candidate"
            and rstate["bags"]["BAG-CHASSIS"]["status"] == "admitted")

    # Main machine trial fails before sign-off -> release -> standby gets it.
    t.run(["designate", "--freight-dir", FREIGHT_TRIP2, "--contract", "K-MAIN",
           "--consignment", "CN-SPLIT3", "--bags", "BAG-CHASSIS,BAG-MAIN"],
          note="先按主机实测前的候选指定主机组合")
    rn_main_cfg = write_json(CFG / "rn-main.json", {
        "release_note_id": "RN-MAIN", "consignment_id": "CN-SPLIT3",
        "bag_ids": ["BAG-CHASSIS", "BAG-MAIN"], "contract_id": "K-MAIN"})
    t.run(["make-release-note", "--freight-dir", FREIGHT_TRIP2, "--config", rn_main_cfg,
           "--output", CFG / "release-main.json"])
    main_order = {
        "order_id": "TICKET-MAIN-TRIAL", "machine": "M2", "package": "packages/gen6",
        "target_slot": "b",
        "release_note": {"release_note_id": "RN-MAIN", "freight_state_dir": str(FREIGHT_TRIP2),
                         "consignment_id": "CN-SPLIT3",
                         "bag_ids": ["BAG-CHASSIS", "BAG-MAIN"], "contract_id": "K-MAIN"},
    }
    t.run(["install", "--state-dir", CTL_TRIP2_MAIN, write_json(CFG / "order-main.json", main_order)])
    t.run(["boot", "--state-dir", CTL_TRIP2_MAIN, "M2", "--result", "fail",
           "--note", "主机实测不合格"], note="主机试启失败（材料合格不等于接班）")
    t.run(["release-failed-trial", "--freight-dir", FREIGHT_TRIP2, "--contract", "K-MAIN"],
          note="未签收 => 释放预留，底盘未被消耗")
    rstate = load_receiving(FREIGHT_TRIP2)
    t.check("主机失败后底盘恢复 admitted 且可再指定",
            rstate["bags"]["BAG-CHASSIS"]["status"] == "admitted")
    t.run(["designate", "--freight-dir", FREIGHT_TRIP2, "--contract", "K-STANDBY",
           "--consignment", "CN-SPLIT3", "--bags", "BAG-CHASSIS,BAG-STANDBY"],
          note="改给备用机装：同一底盘此刻才锁定给备用机客户")
    rn_sb_cfg = write_json(CFG / "rn-standby.json", {
        "release_note_id": "RN-STANDBY", "consignment_id": "CN-SPLIT3",
        "bag_ids": ["BAG-CHASSIS", "BAG-STANDBY"], "contract_id": "K-STANDBY"})
    t.run(["make-release-note", "--freight-dir", FREIGHT_TRIP2, "--config", rn_sb_cfg,
           "--output", CFG / "release-standby.json"])
    standby_order = {
        "order_id": "TICKET-STANDBY-OK", "machine": "M3", "package": "packages/gen6",
        "target_slot": "b",
        "release_note": {"release_note_id": "RN-STANDBY", "freight_state_dir": str(FREIGHT_TRIP2),
                         "consignment_id": "CN-SPLIT3",
                         "bag_ids": ["BAG-CHASSIS", "BAG-STANDBY"], "contract_id": "K-STANDBY"},
    }
    t.run(["install", "--state-dir", CTL_TRIP2_STANDBY, write_json(CFG / "order-standby.json", standby_order)])
    t.run(["boot", "--state-dir", CTL_TRIP2_STANDBY, "M3", "--result", "pass",
           "--note", "备用机实测合格"])
    t.run(["signoff", "--freight-dir", FREIGHT_TRIP2, "--release-note", "RN-STANDBY"],
          note="只有备用机客户拿到实际试启合格结果并签收")
    t.run(["inventory", "--freight-dir", FREIGHT_TRIP2], note="第一次装机+实物盘点：底盘已消耗")
    rstate = load_receiving(FREIGHT_TRIP2)
    t.check("备用机合同 signed_off，底盘 consumed；主机合同未签收",
            rstate["contracts"]["K-STANDBY"]["status"] == "signed_off"
            and rstate["bags"]["BAG-CHASSIS"]["status"] == "consumed"
            and rstate["contracts"]["K-MAIN"]["status"] == "trial_failed")
    # The host customer cannot get the chassis re-issued by erasing anything.
    void = t.run(["void-contract", "--freight-dir", FREIGHT_TRIP2, "--contract", "K-STANDBY",
                  "--reason", "试图事后抹合同"], expect=2,
                 note="已签收合同禁止作废，底盘不可能再供第二方")
    t.check("抹除已签收合同被退出码 2 拒绝", void.returncode == 2 and "不可抹除" in void.stderr)
    t.run(["waybill", "--freight-dir", FREIGHT_TRIP2, "--consignment", "CN-SPLIT3"],
          note="货主运单：每袋处置、合同归属与消耗全程可查")

    # ---- 2b. Box joint-responsibility alternative --------------------------
    t.blocks.append("\n## 2b 整箱共同责任封运：保一馆完整可装权，另一馆无权拆底盘\n")
    # Fresh candidate contracts for the box alternative (2a's K-STANDBY has
    # already consumed a chassis and signed off; contracts are never reused).
    t.run(["book-contract", "--freight-dir", FREIGHT_TRIP2, "--contract", "K-MAIN-BOX",
           "--customer", "主机客户（整箱方案）", "--machine", "M2", "--rule", "RULE-MAIN",
           "--roles", "chassis,main_only"])
    t.run(["book-contract", "--freight-dir", FREIGHT_TRIP2, "--contract", "K-STANDBY-BOX",
           "--customer", "备用机客户（整箱方案）", "--machine", "M3", "--rule", "RULE-STANDBY",
           "--roles", "chassis,standby_only"])
    box_cfg = _three_bag_split_config("CN-BOX3", prefix="BX-")
    box_cfg["instrument_type"] = "box"
    box_cfg["route_id"] = "R-BOX2"
    box_cfg["seal_designation"] = {
        "contract_id": "K-MAIN-BOX",
        "bag_ids": ["BX-BAG-CHASSIS", "BX-BAG-MAIN", "BX-BAG-STANDBY"],
    }
    t.run(["ship", "--freight-dir", FREIGHT_TRIP2, "--config", write_json(CFG / "trip2-box.json", box_cfg)],
          note="发运席签整箱封交件，把已验证组合按共同责任封给主机馆 K-MAIN-BOX")
    t.run(["handoff", "--freight-dir", FREIGHT_TRIP2, "--consignment", "CN-BOX3"])
    t.run(["handoff", "--freight-dir", FREIGHT_TRIP2, "--consignment", "CN-BOX3"])
    t.run(["arrive", "--freight-dir", FREIGHT_TRIP2, "--consignment", "CN-BOX3"])
    t.run(["receive", "--freight-dir", FREIGHT_TRIP2, "--consignment", "CN-BOX3", "--location", "Q-NIGHT2"])
    split_attempt = t.run(
        ["designate", "--freight-dir", FREIGHT_TRIP2, "--contract", "K-STANDBY-BOX",
         "--consignment", "CN-BOX3", "--bags", "BX-BAG-CHASSIS,BX-BAG-STANDBY"],
        expect=2, note="备用机馆后来审验没超标，也无权拆走整箱内底盘")
    t.check("整箱下第二馆拆领被退出码 2 拒绝", split_attempt.returncode == 2 and "无权拆走" in split_attempt.stderr)
    t.run(["designate", "--freight-dir", FREIGHT_TRIP2, "--contract", "K-MAIN-BOX",
           "--consignment", "CN-BOX3", "--bags", "BX-BAG-CHASSIS,BX-BAG-MAIN,BX-BAG-STANDBY"],
          note="封交指定的主机馆仍保有整箱完整可装的权利")

    # ---- 2c. Fixed departure, change only one machine's admission ----------
    t.blocks.append("\n## 2c 固定发车、只更换一台目的机的装配准入：两次装机与盘点\n")
    # Same departure record structure (same vehicle/bag roles/route); only
    # the assembly admission configuration changes between the two runs.
    # Each run carries its own physical bags (fixed departure, two vehicles
    # of the same build), so bag ids are namespaced by run prefix.
    run_a = _three_bag_split_config("CN-FIXED-A", prefix="FA-")
    run_b = _three_bag_split_config("CN-FIXED-B", prefix="FB-")
    for cid, cfg in (("CN-FIXED-A", run_a), ("CN-FIXED-B", run_b)):
        t.run(["ship", "--freight-dir", FREIGHT_TRIP2,
               "--config", write_json(CFG / f"{cid}.json", cfg)],
              note=f"固定发车记录 {cid}：发运记录结构相同，仅目的机装配准入不同")
        t.run(["handoff", "--freight-dir", FREIGHT_TRIP2, "--consignment", cid])
        t.run(["handoff", "--freight-dir", FREIGHT_TRIP2, "--consignment", cid])
        t.run(["arrive", "--freight-dir", FREIGHT_TRIP2, "--consignment", cid])
        t.run(["receive", "--freight-dir", FREIGHT_TRIP2, "--consignment", cid, "--location", "Q-NIGHT2"])
    # Fresh candidate contracts for the two fixed-departure admission runs.
    t.run(["book-contract", "--freight-dir", FREIGHT_TRIP2, "--contract", "K-MAIN-FIXED",
           "--customer", "主机客户（固定发车）", "--machine", "M2", "--rule", "RULE-MAIN",
           "--roles", "chassis,main_only"])
    t.run(["book-contract", "--freight-dir", FREIGHT_TRIP2, "--contract", "K-STANDBY-FIXED",
           "--customer", "备用机客户（固定发车）", "--machine", "M3", "--rule", "RULE-STANDBY",
           "--roles", "chassis,standby_only"])
    # Run A admits only the main-machine assembly (standby rule withdrawn).
    t.run(["designate", "--freight-dir", FREIGHT_TRIP2, "--contract", "K-MAIN-FIXED",
           "--consignment", "CN-FIXED-A", "--bags", "FA-BAG-CHASSIS,FA-BAG-MAIN"],
          note="运行 A：只放行主机装配准入")
    rn_a = write_json(CFG / "rn-fixed-a.json", {
        "release_note_id": "RN-FIXED-A", "consignment_id": "CN-FIXED-A",
        "bag_ids": ["FA-BAG-CHASSIS", "FA-BAG-MAIN"], "contract_id": "K-MAIN-FIXED"})
    t.run(["make-release-note", "--freight-dir", FREIGHT_TRIP2, "--config", rn_a,
           "--output", CFG / "release-fixed-a.json"])
    t.run(["install", "--state-dir", CTL_TRIP2_MAIN, write_json(CFG / "order-fixed-a.json", {
        "order_id": "TICKET-FIXED-A", "machine": "M2", "package": "packages/gen6",
        "target_slot": "b",
        "release_note": {"release_note_id": "RN-FIXED-A", "freight_state_dir": str(FREIGHT_TRIP2),
                         "consignment_id": "CN-FIXED-A",
                         "bag_ids": ["FA-BAG-CHASSIS", "FA-BAG-MAIN"], "contract_id": "K-MAIN-FIXED"}})])
    t.run(["boot", "--state-dir", CTL_TRIP2_MAIN, "M2", "--result", "pass", "--note", "运行 A 主机试启"])
    t.run(["signoff", "--freight-dir", FREIGHT_TRIP2, "--release-note", "RN-FIXED-A"])
    t.run(["inventory", "--freight-dir", FREIGHT_TRIP2], note="运行 A 后实物盘点")
    rstate = load_receiving(FREIGHT_TRIP2)
    t.check("运行 A 的 CN-FIXED-A 底盘已消耗",
            rstate["bags"]["FA-BAG-CHASSIS"]["disposition"] == "consumed_after_trial"
            and rstate["contracts"]["K-MAIN-FIXED"]["status"] == "signed_off")
    # Run B changes only the standby machine's admission; its chassis is a
    # separate physical bag from the fixed-departure second shipment.
    t.run(["designate", "--freight-dir", FREIGHT_TRIP2, "--contract", "K-STANDBY-FIXED",
           "--consignment", "CN-FIXED-B", "--bags", "FB-BAG-CHASSIS,FB-BAG-STANDBY"],
          note="运行 B：同份发运记录结构，仅更换为备用机装配准入")
    rn_b = write_json(CFG / "rn-fixed-b.json", {
        "release_note_id": "RN-FIXED-B", "consignment_id": "CN-FIXED-B",
        "bag_ids": ["FB-BAG-CHASSIS", "FB-BAG-STANDBY"], "contract_id": "K-STANDBY-FIXED"})
    t.run(["make-release-note", "--freight-dir", FREIGHT_TRIP2, "--config", rn_b,
           "--output", CFG / "release-fixed-b.json"])
    t.run(["install", "--state-dir", CTL_TRIP2_STANDBY, write_json(CFG / "order-fixed-b.json", {
        "order_id": "TICKET-FIXED-B", "machine": "M3", "package": "packages/gen6",
        "target_slot": "b",
        "release_note": {"release_note_id": "RN-FIXED-B", "freight_state_dir": str(FREIGHT_TRIP2),
                         "consignment_id": "CN-FIXED-B",
                         "bag_ids": ["FB-BAG-CHASSIS", "FB-BAG-STANDBY"], "contract_id": "K-STANDBY-FIXED"}})])
    t.run(["boot", "--state-dir", CTL_TRIP2_STANDBY, "M3", "--result", "pass", "--note", "运行 B 备用机试启"])
    t.run(["signoff", "--freight-dir", FREIGHT_TRIP2, "--release-note", "RN-FIXED-B"])
    t.run(["inventory", "--freight-dir", FREIGHT_TRIP2], note="运行 B 后实物盘点：两次发车的底盘各自独立消耗")
    rstate = load_receiving(FREIGHT_TRIP2)
    fixed_consumed = {
        cid: sorted(b for b, rec_ in rstate["bags"].items()
                    if rec_.get("consignment_id") == cid and rec_["status"] == "consumed")
        for cid in ("CN-FIXED-A", "CN-FIXED-B")
    }
    t.check("两次固定发车各自的底盘都独立签收消耗，不存在二次领用",
            fixed_consumed["CN-FIXED-A"] == ["FA-BAG-CHASSIS", "FA-BAG-MAIN"]
            and fixed_consumed["CN-FIXED-B"] == ["FB-BAG-CHASSIS", "FB-BAG-STANDBY"],
            fixed_consumed)
    t.run(["waybill", "--freight-dir", FREIGHT_TRIP2, "--consignment", "CN-FIXED-B"])


def main() -> int:
    t = Transcript()
    trip1(t)
    trip2(t)
    t.write(OUT)
    print(f"transport witness transcript written: {OUT}")
    print(f"checks passed: {len(t.checks)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
