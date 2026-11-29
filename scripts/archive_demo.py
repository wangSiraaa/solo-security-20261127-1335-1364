#!/usr/bin/env python3
"""旧签单承认与阅档室交付的验收演示（实际执行、保存事实输出）。"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from demo_lib import Recorder  # noqa: E402

STATE = ROOT / "state" / "archive-demo"
OUT = ROOT / "records" / "archive-demo.md"


def load_state(state_dir: Path) -> dict:
    return json.loads((state_dir / "controller-state.json").read_text(encoding="utf-8"))


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="archive-demo-"))
    scope_full = "inputs/archive-scope-full.json"
    scope_narrow = "inputs/archive-scope-narrow.json"

    rec = Recorder(
        "验收演示：退休维护员旧签单的承认、交付与两种档案服务",
        "本记录由 `scripts/archive_demo.py` 实际执行生成。所有结论来自 CLI 与持久 JSON。"
        "甲在退休前第 1 班于乙机以第五代签下读档单；原纸签名不参与任何判定。",
    )
    try:
        shutil.rmtree(STATE, ignore_errors=True)
        rec.run(["init", "--force"], state_dir=STATE, note="建立三台模拟机同一起点")

        # Real operation context on M2: a genuine signed gen5 boot receipt at shift 1,
        # advance to shift 1, then a field-ops-v5 acceptance for the read.
        rec.run(
            ["boot", "M2", "--result", "pass", "--slot", "a", "--note", "乙机第五代真机自检"],
            state_dir=STATE,
            note="乙机在实际运行第五代（真实签名开机回执）",
        )
        rec.run(["advance-shift", "--by", "1"], state_dir=STATE, note="进入第 1 班（甲仍在职：退休日班 3）")
        rec.run(
            ["operate", "M2", "--operation", "read-archive-card CARD-1042", "--by", "staff-lin"],
            state_dir=STATE,
            note="当时现场按旧合同受理了 CARD-1042 读档",
        )
        rec.run(
            ["operate", "M2", "--operation", "read-archive-card CARD-1050", "--by", "staff-lin"],
            state_dir=STATE,
            note="同一档册里还有 CARD-1050 的读档（B 的那张）",
        )

        rec.run(
            ["maintainer-add", "--employee", "E-JIA", "--name", "甲",
             "--hired-shift", "0", "--retired-shift", "3", "--scope", scope_full],
            state_dir=STATE,
            note="登记维护员甲：任职班 0–2，退休日班 3 当日起不得再签",
        )

        # A's order: legitimately signed at shift 1 on gen5 M2.
        rec.run(
            ["order-add", "OLD-A", "--maintainer", "E-JIA", "--machine", "M2",
             "--shift", "1", "--generation", "5",
             "--operation", "read-archive-card", "--card", "CARD-1042"],
            state_dir=STATE,
            note="登记甲的旧单 OLD-A（纸面签名甲）",
        )
        rec.run(["recognize", "OLD-A"], state_dir=STATE, note="真实开机+现场受理+范围内 → 当时已受理")

        # B's order: same volume, valid facts, but B was never pre-registered for witness.
        rec.run(
            ["order-add", "OLD-B", "--maintainer", "E-JIA", "--machine", "M2",
             "--shift", "1", "--generation", "5",
             "--operation", "read-archive-card", "--card", "CARD-1050"],
            state_dir=STATE,
            note="登记 B 的旧单 OLD-B（同一完整档册里的另一份操作）",
        )

        # Ultra-vires cases.
        rec.run(
            ["order-add", "OLD-RET", "--maintainer", "E-JIA", "--machine", "M2",
             "--shift", "3", "--generation", "5",
             "--operation", "read-archive-card", "--card", "CARD-1042"],
            state_dir=STATE,
            note="一张写着甲、但签发在退休日当天（第 3 班）的单",
        )
        rec.run(["recognize", "OLD-RET"], state_dir=STATE, note="退休日起不得再签 → 根本越权")

        rec.run(
            ["order-add", "OLD-NEW", "--maintainer", "E-JIA", "--machine", "M2",
             "--shift", "1", "--generation", "6",
             "--operation", "read-archive-card", "--card", "CARD-1042",
             "--origin", "new_terminal_resend"],
            state_dir=STATE,
            note="甲在新台以第六代重发同内容单据",
        )
        rec.run(["recognize", "OLD-NEW"], state_dir=STATE, note="新台重发不算旧单 → 根本越权")

        # Insufficient-evidence case: no acceptance record for a fabricated card.
        rec.run(
            ["order-add", "OLD-LOST", "--maintainer", "E-JIA", "--machine", "M2",
             "--shift", "1", "--generation", "5",
             "--operation", "read-archive-card", "--card", "CARD-1088"],
            state_dir=STATE,
            note="一张没有当场受理记录的旧单",
        )
        rec.run(["recognize", "OLD-LOST"], state_dir=STATE, note="缺现场受理/柜台记录 → 材料欠证")

        # Counter back-log adds the missing acceptance fact, flipping to accepted.
        rec.run(
            ["counter-add", "CR-1", "--machine", "M2", "--shift", "1",
             "--operation", "read-archive-card", "--card", "CARD-1088",
             "--operator", "counter-desk"],
            state_dir=STATE,
            note="用实际柜台补登 CARD-1088 的当时受理记录",
        )
        rec.run(["recognize", "OLD-LOST"], state_dir=STATE, note="补上受理记录后 → 当时已受理")

        # Scope narrowing: the same order's recognition is recomputed against current scope.
        rec.run(
            ["scope-set", "E-JIA", "--scope", scope_narrow, "--reason", "只把当时任职的读档授权收窄为其它操作"],
            state_dir=STATE,
            note="只收窄甲当前生效的工作范围（历史范围保留）",
        )
        rec.run(["recognize", "OLD-A"], state_dir=STATE, note="同一张 OLD-A 的承认随范围收窄而变化 → 根本越权")
        rec.run(
            ["scope-set", "E-JIA", "--scope", scope_full, "--reason", "交接收窄演示完毕，恢复原范围"],
            state_dir=STATE,
            note="恢复原工作范围，供后续交付演示",
        )
        rec.run(["recognize", "OLD-A"], state_dir=STATE, note="恢复范围后 OLD-A 仍为当时已受理")

        # Delivery: legal != deliverable. Needs delegation and single redemption.
        rec.run(
            ["delegation-issue", "DG-A", "--order-id", "OLD-A", "--party", "P-A"],
            state_dir=STATE,
            note="阅档室向当事人 P-A 签发持单委托",
        )
        rec.run(["deliver", "OLD-A", "--by", "clerk-lin"], state_dir=STATE, note="按委托交付 OLD-A")
        dup = rec.run(
            ["deliver", "OLD-A", "--by", "clerk-lin"],
            state_dir=STATE,
            expect=2,
            note="已经兑过的单不能重复交件",
        )
        rec.check("重复交付被拒（退出码 2）", dup.returncode == 2)

        # Revoke the current party's delegation: window stops, legality unchanged.
        rec.run(
            ["delegation-issue", "DG-B", "--order-id", "OLD-B", "--party", "P-B"],
            state_dir=STATE,
            note="给 OLD-B 的当事人 P-B 签委托",
        )
        rec.run(
            ["delegation-revoke", "DG-B", "--reason", "撤现任阅档室当事人委托"],
            state_dir=STATE,
            note="只撤回现任当事人的持单委托",
        )
        rec.run(["deliver", "OLD-B", "--by", "clerk-lin"], state_dir=STATE, expect=2, note="窗口不再交件")
        rec.run(["order-query", "OLD-B"], state_dir=STATE, note="重开 OLD-B：合法性仍在，但未交付")

        rec.run(["credential-issue", "OLD-LOST", "--by", "archive"], state_dir=STATE, note="为合法旧单出承认凭证")
        rec.run(["receipt-query", "REC-OLD-LOST"], state_dir=STATE, note="重开凭证：签名有效，但纸面签名不作证明")

        # Two mutually exclusive services on a single lease.
        rec.run(
            ["service-select", "witness", "--holder", "vendor-W"],
            state_dir=STATE,
            note="租用上门见证服务（唯一一套设备）",
        )
        rec.run(
            ["service-select", "controlled", "--holder", "vendor-C"],
            state_dir=STATE,
            expect=2,
            note="不能再租第二家：只能租一家",
        )

        # A books witness; B cannot pre-register. Immediate whole-volume cleanup would
        # destroy B's unlisted authorization, so a common acceptance needs witness+retention.
        rec.run(
            ["witness-book", "--holder", "A", "--for-shift", "3"],
            state_dir=STATE,
            note="A 预约退休日（第 3 班）上门见证，要求整体交还",
        )
        rec.run(
            ["witness-migrate", "OLD-A", "OLD-LOST", "--by", "A"],
            state_dir=STATE,
            note="见证日逐单把甲当时授权迁入新名录（B 不能登记，未露面）",
        )

        # Demonstrate the conflict: immediate cleanup + backup retention is forbidden.
        rec.run(
            ["witness-cleanup", "--immediate", "--retain-backup", "--by", "A"],
            state_dir=STATE,
            expect=2,
            note="即时清理时不得保留旧档册作后备（只有一套设备）",
        )

        # The common path: witness cleanup with permitted retention, then joint acceptance.
        rec.run(
            ["witness-cleanup", "--permit-retention-until", "5", "--by", "A"],
            state_dir=STATE,
            note="在见证且许可留档的前提下清理：原档保留到第 5 班供受控阅验",
        )
        rec.run(
            ["common-accept", "OLD-B"],
            state_dir=STATE,
            note="见证+许可留档，使两方案共同接得下 B 的晚来正单",
        )
        rec.run(["common-accept", "OLD-B", "--no-retention"], state_dir=STATE, expect=2, note="不许可留档则同一张单接不下")

        rec.run(["archive-report"], state_dir=STATE, note="旧签单与阅档室交付的完整记录")

        state = load_state(STATE)
        arch = state["archive"]
        rec.check("OLD-A 当时已受理", arch["orders"]["OLD-A"]["legal_status"] == "accepted_at_time")
        rec.check("OLD-B 当时已受理并被共同接下", arch["orders"]["OLD-B"]["legal_status"] == "accepted_at_time")
        rec.check("OLD-RET 根本越权", arch["orders"]["OLD-RET"]["legal_status"] == "ultra_vires")
        rec.check("OLD-NEW 根本越权", arch["orders"]["OLD-NEW"]["legal_status"] == "ultra_vires")
        rec.check("OLD-LOST 补受理后当时已受理", arch["orders"]["OLD-LOST"]["legal_status"] == "accepted_at_time")
        rec.check("OLD-A 已兑一次", arch["orders"]["OLD-A"]["delivery"]["redeemed"] is True)
        rec.check("OLD-B 未兑且委托已撤", arch["orders"]["OLD-B"]["delivery"]["redeemed"] is False)
        rec.check("OLD-B 的委托已撤回", arch["reading_room"]["delegations"]["DG-B"]["revoked"] is True)
        rec.check("未租第二家服务", arch["services"]["selected"] == "witness")
        rec.check("原档保留到第 5 班", arch["services"]["controlled"]["retention_until_shift"] == 5)

        rec.write(OUT)
        print(f"archive transcript written: {OUT}")
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
