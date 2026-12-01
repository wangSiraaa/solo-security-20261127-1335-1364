#!/usr/bin/env python3
"""Run the negative-cabinet custody workflow end-to-end and save a transcript."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from demo_lib import Recorder  # noqa: E402

STATE = ROOT / "state" / "custody"
OUT = ROOT / "records" / "custody-demo.md"
ORDER_M2 = "orders/M2-gen6.json"


def load_state(path: Path) -> dict:
    return json.loads((path / "controller-state.json").read_text(encoding="utf-8"))


def main() -> int:
    rec = Recorder(
        "底片柜双机联锁与借簿排程：实际命令与输出",
        "本记录由 `scripts/custody_demo.py` 实际执行生成。状态全部来自 CLI 与持久 JSON。",
    )
    shutil.rmtree(STATE, ignore_errors=True)

    rec.run(["init", "--force"], state_dir=STATE, note="同一起点：甲机第六代已过一次试启")
    rec.run(["family-list"], state_dir=STATE, note="核验家族按摘要登记：X 与 Y 各自独立")
    rec.run(["advance-shift", "--by", "1"], state_dir=STATE, note="进入第 1 班，各机开始实际开机")

    # A 靠 X，B 靠 Y：两站实际接班后签当班票。
    rec.run(["boot", "M1", "--result", "pass", "--note", "A 甲机以 X 家族核验件试启合格"], state_dir=STATE, note="A 机接班（X 家族）")
    rec.run(["install", ORDER_M2], state_dir=STATE, note="B 乙机写入第六代 b 槽（携带 Y 家族核验件）")
    rec.run(["boot", "M2", "--result", "pass", "--note", "B 乙机以 Y 家族核验件试启合格"], state_dir=STATE, note="B 机接班（Y 家族）")
    rec.run(["ticket-list"], state_dir=STATE, note="两张当班票：包、核验件与家族均可追索")
    ok_interlock = rec.run(["interlock"], state_dir=STATE, note="A(X)+B(Y) 家族毫无交集 → 具备独立见证")

    # 联锁成立时，一份可达两站、时段合适的底片可以领。
    rec.run(
        ["loan-add", "--borrower", "staff-zhou", "--negative", "NEG-1042", "--start", "1", "--end", "2", "--machines", "M1", "M2"],
        state_dir=STATE,
        note="借簿登记：staff-zhou 想借 NEG-1042，可达 A、B 两站",
    )
    rec.run(["loans-plan"], state_dir=STATE, note="两站空着且都在可达范围，且具备独立见证 → 这份底片可领")
    state = load_state(STATE)
    rec.check("联锁在 A(X)/B(Y) 时具备独立见证", ok_interlock.returncode == 0)
    rec.check("NEG-1042 领片单被分配且锁定两站", state["occupancy"].get("M1") is not None and state["occupancy"].get("M2") is not None)
    loan_id = state["loans"][0]["id"]
    rec.run(["loan-return", loan_id], state_dir=STATE, note="归还底片后释放两站")

    # B 切回也使用 X 的旧槽：两站虽自检正常，联锁仍闭合。
    rec.run(
        ["boot", "M2", "--result", "pass", "--slot", "a", "--note", "B 切回旧槽，旧槽仍用 X 核验件"],
        state_dir=STATE,
        note="B 在同一班切回仍使用 X 的旧槽",
    )
    closed = rec.run(["interlock"], state_dir=STATE, expect=3, note="两站自检都通过，但家族同为 X → 联锁闭合")
    rec.check("B 切回 X 旧槽后联锁闭合", closed.returncode == 3)

    # 恢复正常独立见证，然后演示“B 已同班借出仍保留领片申请”。
    rec.run(
        ["boot", "M2", "--result", "pass", "--slot", "b", "--note", "B 切回携带 Y 的第六代槽"],
        state_dir=STATE,
        note="B 显式回到携带 Y 的第六代槽，联锁恢复",
    )
    reopened = rec.run(["interlock"], state_dir=STATE, note="B 回到 Y 后 A(X)+B(Y) 再次具备独立见证")
    rec.run(
        ["loan-add", "--borrower", "staff-lin", "--negative", "NEG-2001", "--start", "1", "--end", "3", "--machines", "M1", "M2"],
        state_dir=STATE,
        note="staff-lin 长时段借用两站",
    )
    rec.run(["loans-plan"], state_dir=STATE, note="staff-lin 的整单锁定两站")
    rec.run(
        ["loan-add", "--borrower", "staff-chen", "--negative", "NEG-3003", "--start", "1", "--end", "2", "--machines", "M1", "M2"],
        state_dir=STATE,
        note="staff-chen 又登记一份需要同一时段的整单",
    )
    rec.run(["loans-plan"], state_dir=STATE, note="B 本时段已被 staff-lin 借出（仍运行 Y），staff-chen 的申请保留在借簿")
    state = load_state(STATE)
    deferred = [l for l in state["loans"] if l["status"] == "pending"]
    rec.check("staff-chen 的领片申请仍在借簿且未丢弃", any(l["borrower"] == "staff-chen" for l in deferred))
    rec.check("B 回到 Y 槽后联锁恢复", reopened.returncode == 0)

    rec.run(["custody"], state_dir=STATE, note="底片柜保管总览：家族、机位占用、借簿")
    rec.write(OUT)
    print(f"custody transcript written: {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
