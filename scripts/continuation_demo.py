#!/usr/bin/env python3
"""Continued-use (续用) demo: compile artifacts, duty trial, mutate scope.

Produces ``records/continuation-demo.md`` from actual CLI runs against the
persistent state, mirroring the style of the other record scripts.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from demo_lib import Recorder  # noqa: E402

STATE = ROOT / "state" / "continuation"
OUT = ROOT / "records" / "continuation-demo.md"


def load(state_dir: Path) -> dict:
    return json.loads((state_dir / "controller-state.json").read_text(encoding="utf-8"))


def main() -> int:
    rec = Recorder(
        "续用演示：供货签章停用后，凭独立证据为已装终端出具续用件",
        "本记录由 `scripts/continuation_demo.py` 实际执行生成。规程选择“在位续用边界”："
        "以已确认的在位组合为续用边界，逐件延续并在换件时定向撤回；新组合不冒充原不停机许可。",
    )
    shutil.rmtree(STATE, ignore_errors=True)
    rec.run(["init", "--force"], state_dir=STATE, note="建立同一班次的三台已装终端与续用单")

    # C first: regular, correct pairing, both evidence sources, local qualification.
    rec.run(["continuation-issue", "CU-C"], state_dir=STATE, note="核仓席为常规终端 C 编成续用件")
    rec.run(["continuation-trial", "CU-C"], state_dir=STATE, note="值班处在目标槽试启：维持运营")

    # A: in-place confirmed combination, cannot uninstall, night commitment.
    rec.run(["continuation-issue", "CU-A"], state_dir=STATE, note="核仓席为连续服务终端 A 编成续用件")
    rec.run(["continuation-trial", "CU-A"], state_dir=STATE, note="A 在位续用，无法卸下，维持运营")

    # B: replaced part, new combination, no joint record -> suspend, targeted withdrawal.
    rec.run(["continuation-issue", "CU-B"], state_dir=STATE, note="换件终端 B：新组合无合用记录")
    rec.run(["continuation-trial", "CU-B"], state_dir=STATE, note="B 定向撤回换入件，服务挂起")

    # D: two individually certified parts, mis-paired -> quarantine.
    rec.run(["continuation-issue", "CU-D"], state_dir=STATE, note="拼错组合终端 D：两件均单独有证")
    rec.run(["continuation-trial", "CU-D"], state_dir=STATE, note="D 整体隔离")

    # Extra order from the library clerk: same fixed maintenance window.
    rec.run(["continuation-issue", "CU-A-ALT"], state_dir=STATE, note="库员另加的续用单，固定同一维修窗口")
    rec.run(["continuation-trial", "CU-A-ALT"], state_dir=STATE, note="另加单同样维持运营")

    data = load(STATE)
    orders = data["continued_use"]["orders"]
    rec.check("C 配对正确且两种独立证据齐备", orders["CU-C"]["actual_status"] == "running")
    rec.check("A 以确认的在位组合续用", orders["CU-A"]["actual_status"] == "running"
              and orders["CU-A"]["artifact"]["confirmed_in_place"])
    rec.check("B 新组合挂起且换入件被定向撤回",
              orders["CU-B"]["actual_status"] == "suspend"
              and any(i["status"] == "withdraw" and i["path"] == "components/reader.pack"
                      for i in orders["CU-B"]["artifact"]["items"]))
    rec.check("D 整体隔离", orders["CU-D"]["actual_status"] == "quarantine")
    rec.check("old approval cannot carry continuation alone",
              all(not o["artifact"]["old_supplier_approval_sufficient"] for o in orders.values()))
    rec.check("库员另加单与 A 共用同一维修窗口",
              orders["CU-A"]["artifact"]["maintenance_window"]
              == orders["CU-A-ALT"]["artifact"]["maintenance_window"])

    # Fixed maintenance window: removing the independent evidence withdraws the item.
    rec.run(["continuation-disable-evidence", "CU-A", "EV-A-INV-0007"], state_dir=STATE,
            note="固定窗口下撤去 A 所依据的独立盘验")
    rec.run(["continuation-issue", "CU-A"], state_dir=STATE, note="续用件据此定向撤回该件")
    rec.run(["continuation-trial", "CU-A"], state_dir=STATE, note="A 由维持转为挂起")
    data = load(STATE)
    rec.check("撤去独立证据后 A 的续用件撤回该件",
              data["continued_use"]["orders"]["CU-A"]["artifact"]["decision"] == "suspend")

    # Restore evidence, then change ONLY the duty desk trust scope.
    rec.run(["continuation-restore-evidence", "CU-A", "EV-A-INV-0007"], state_dir=STATE,
            note="恢复凭件")
    rec.run(["continuation-trust", "C", "--remove"], state_dir=STATE,
            note="只把 C 移出值班处本机维修信任范围")
    rec.run(["continuation-issue", "CU-C"], state_dir=STATE)
    rec.run(["continuation-trial", "CU-C"], state_dir=STATE,
            note="原本能正常试启的 C 因信任范围变化不能取得接班")
    data = load(STATE)
    c_trial = data["continued_use"]["orders"]["CU-C"]["trial"]
    rec.check("信任范围变化使正常终端转为挂起", data["continued_use"]["orders"]["CU-C"]["actual_status"] == "suspend")
    rec.check("槽位本身仍校验通过，仅信任不覆盖", c_trial["slot_valid"] and not c_trial["trusted"])
    rec.run(["continuation-trust", "C"], state_dir=STATE, note="恢复信任范围后 C 再次维持运营")
    rec.run(["continuation-trial", "CU-C"], state_dir=STATE)

    # Mid-way replacement on A: which signed receipts remain operable.
    rec.run(["continuation-issue", "CU-A"], state_dir=STATE)
    rec.run(["continuation-trial", "CU-A"], state_dir=STATE, note="A 先取得一次 signed 试启回单")
    rec.run(["continuation-replace", "A", "components/reader.pack",
             "--instance", "B_READER_REPL", "--batch", "BATCH-X"], state_dir=STATE,
            note="同一班次中途替换 A 的一枚部件（不重写历史盘验）")
    rec.run(["continuation-applicability", "A"], state_dir=STATE,
            note="哪些已签回单仍能据以操作")

    # Per-order query: validated slot, independent credentials, actual status.
    rec.run(["continuation-query", "CU-C"], state_dir=STATE, note="凭单号查询 C 的槽位、凭据与运行状态")
    rec.run(["continuation-query", "CU-B"], state_dir=STATE, note="凭单号查询 B 的槽位、凭据与挂起状态")
    rec.run(["continuation-query", "CU-D"], state_dir=STATE, note="凭单号查询 D 的槽位、凭据与隔离状态")

    rec.write(OUT)
    print(f"continuation transcript written: {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
