#!/usr/bin/env python3
"""Exercise the rental desk and save factual transcripts from real CLI runs.

Produces:

* ``records/rental-happy.md``      -- a normal order through write -> handover
  -> customer usable -> rent actually collected, plus a witnessed order.
* ``records/rental-invariants.md`` -- the parked machine and the two business
  models' limits; a genuine first-boot failure (stock / deposit consequences);
  a restored success trace whose receiver signoff is moved to another order;
  and a machine swap with both original business records cross-checked.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from demo_lib import Recorder  # noqa: E402
from museum_update import rental  # noqa: E402

ORDER_M2 = "orders/M2-gen6.json"
ORDER_M3 = "orders/M3-gen6.json"


def load(state_dir: Path) -> dict:
    return json.loads((state_dir / "controller-state.json").read_text(encoding="utf-8"))


def fresh(rec: Recorder, state: Path, note: str = "同一起点：甲机已试启，乙、丙机停在第五代") -> None:
    shutil.rmtree(state, ignore_errors=True)
    rec.run(["init", "--force"], state_dir=state, note=note)


# ---------------------------------------------------------------------------
def happy() -> None:
    state = ROOT / "state" / "rental-happy"
    out = ROOT / "records" / "rental-happy.md"
    rec = Recorder(
        "租用台正常订单：写入 → 交机 → 客户可用 → 实收租金",
        "产品选定「完整首启交机」为正式营业。安装席先签发可移交封签，"
        "租用单带走尚完整的一次首启机会，租客在自己接收端开封取得首启回执后，"
        "定金才转为租金。第二笔演示见证交机：出租方事前用掉首启、交出已验好机器。",
    )
    fresh(rec, state)
    rec.run(["rental", "mode", "sealed", "--by", "product",
             "--reason", "产品正式选定完整首启交机"], state_dir=state,
            note="产品宣布正式营业模式")

    # ---- normal sealed order: write -> handover -> usable -> rent --------
    rec.run(["install", ORDER_M2], state_dir=state,
            note="第一笔：第六代写入 b 槽并切为一次性试启，停在首次启动之前")
    rec.run(["rental", "seal", "M2", "--by", "install-desk"], state_dir=state,
            note="安装席签发可移交试启封签（绑定本机本次安装本套字节）")
    rec.run(["rental", "order", "M2", "--mode", "sealed", "--customer", "tenant-001",
             "--deposit", "100", "--rent", "300"], state_dir=state,
            note="建立完整首启租用单，定金先作在库负债")
    rec.run(["rental", "revenue"], state_dir=state,
            note="交机前：定金为在库负债，未认列为收入")
    rec.run(["rental", "handover", "RL-0001"], state_dir=state,
            note="交机：回单写明交付的是「首次试启权」，不是已验好的机器")
    rec.run(["rental", "boot", "RL-0001", "--result", "pass",
             "--experiencer", "tenant-001",
             "--note", "租客在自己接收端执行首次真实开机"],
            state_dir=state, note="租客端首次真实开机通过，回执锁定经历者")
    rec.run(["rental", "signoff", "RL-0001", "--signed-by", "tenant-001"],
            state_dir=state, note="接收人独立签收")
    rec.run(["rental", "settle", "RL-0001"], state_dir=state,
            note="取得本端首启回执与独立签收后，定金转租金并实收")
    rec.run(["rental", "audit", "RL-0001"], state_dir=state,
            note="全链路：安装 → 首启 → 签收 → 收款")
    rec.run(["rental", "revenue"], state_dir=state,
            note="实收后：定金已转租金，计入已认列收入")

    data = load(state)
    o = data["rental"]["orders"]["RL-0001"]
    rec.check("交机回单写的是首次试启权", o["handover"]["item"] == "first_trial_boot_right")
    rec.check("首启回执经历者锁定为租客", o["first_boot"]["experiencer"] == "tenant-001")
    rec.check("正常订单已实收租金", o["status"] == "settled" and o["rent"]["status"] == "collected")
    rec.check("定金已由 held 转为 converted", o["deposit"]["status"] == "converted")
    rev = rental.revenue_summary(load(state))
    rec.check("认列收入为 400（定金100+租金300）", rev["recognized_total"] == 400.0)
    rec.check("在库负债清零", rev["held_total"] == 0.0)

    # ---- witnessed order on the other machine ---------------------------
    rec.run(["install", ORDER_M3], state_dir=state, note="第二笔：丙机停在首启前")
    rec.run(["rental", "seal", "M3", "--by", "install-desk"], state_dir=state)
    rec.run(["rental", "order", "M3", "--mode", "witnessed", "--customer", "guest-002",
             "--deposit", "50", "--rent", "200"], state_dir=state,
            note="见证交机租用单：出租方在客户到场前用掉首次试启")
    rec.run(["rental", "boot", "RL-0002", "--result", "pass", "--experiencer", "lessor-op",
             "--note", "出租方在客户到场前实际试启"], state_dir=state,
            note="见证方实际用掉一次性首启，取得可信实测")
    rec.run(["rental", "handover", "RL-0002"], state_dir=state,
            note="回单写明交付的是「已验好的机器」")
    rec.run(["rental", "signoff", "RL-0002", "--signed-by", "guest-002"], state_dir=state,
            note="客户签收（首启由出租方经历）")
    rec.run(["rental", "settle", "RL-0002"], state_dir=state)
    rec.run(["rental", "revenue"], state_dir=state)

    data = load(state)
    o = data["rental"]["orders"]["RL-0002"]
    rec.check("见证交机回单写明已验好的机器", o["handover"]["item"] == "verified_machine")
    rec.check("见证方首启经历者不是客户", o["first_boot"]["experiencer"] == "lessor-op")
    rev = rental.revenue_summary(load(state))
    rec.check("两笔合计认列收入 650", rev["recognized_total"] == 650.0)
    rec.write(out)
    print(f"wrote {out}")


# ---------------------------------------------------------------------------
def parked_and_models() -> None:
    state = ROOT / "state" / "rental-parked"
    out = ROOT / "records" / "rental-invariants.md"
    rec = Recorder(
        "租用台边界：停在首启前的同一台机器、两种营业互不越界、真实失败、签收改挂、换机",
        "机器停在首次启动之前，租客尚未到场且出租方无第二台可代测。"
        "验机营业可取得本机合格回执并提前承诺已验机，却不能再交付原封首启；"
        "首启营业可交原封，却不能出具本机成功实测证明。",
    )
    fresh(rec, state)

    # ---- (A) parked machine, witnessed operator --------------------------
    rec.run(["install", ORDER_M2], state_dir=state,
            note="乙机写入并切到一次性试启，停在首次启动之前；只有这一台，无第二台可代测")
    rec.run(["rental", "seal", "M2", "--by", "install-desk"], state_dir=state,
            note="安装席签发可移交封签")
    rec.run(["rental", "order", "M2", "--mode", "witnessed", "--customer", "guest-w",
             "--deposit", "80", "--rent", "240"], state_dir=state,
            note="验机营业先建见证交机单")
    blocked = rec.run(["rental", "handover", "RL-0001"], state_dir=state, expect=2,
                      note="尚未实测：不能按已验机交机，租金扣住")
    rec.check("未实测时拒绝按已验机交机", "必须先有本机合格实测" in blocked.stderr)
    rec.run(["rental", "boot", "RL-0001", "--result", "pass", "--experiencer", "lessor-op"],
            state_dir=state, note="验机营业者取得本机合格回执")
    rec.run(["rental", "precommit", "RL-0001", "--by", "lessor-op"],
            state_dir=state, note="验机营业者提前承诺已验机（依据本机合格回执）")
    rec.run(["rental", "handover", "RL-0001", "--to", "guest-w"], state_dir=state,
            note="验机营业交机：回单是已验好的机器")
    rec.check("验机营业交机回单是已验机",
              load(state)["rental"]["orders"]["RL-0001"]["handover"]["item"] == "verified_machine")
    reopened = rec.run(["rental", "order", "M2", "--mode", "sealed", "--customer", "guest-w",
                        "--deposit", "1", "--rent", "1"], state_dir=state, expect=2,
                       note="验机营业者不能再把已花掉的首启当原封首启交付")
    rec.check("已实测机器不能再按原封首启出租",
              "已" in reopened.stderr or "不能" in reopened.stderr)

    # ---- (B) parked machine, sealed operator -----------------------------
    rec.run(["install", ORDER_M3], state_dir=state, note="丙机写入并停在首启前")
    rec.run(["rental", "seal", "M3", "--by", "install-desk"], state_dir=state)
    rec.run(["rental", "order", "M3", "--mode", "sealed", "--customer", "tenant-y",
             "--deposit", "90", "--rent", "280"], state_dir=state,
            note="首启营业：原封机会交租客")
    rec.run(["rental", "handover", "RL-0002"], state_dir=state,
            note="首启营业交原封（回单写明首次试启权）")
    rec.check("首启营业交机回单是首次试启权",
              load(state)["rental"]["orders"]["RL-0002"]["handover"]["item"] == "first_trial_boot_right")
    no_proof = rec.run(["rental", "precommit", "RL-0002"], state_dir=state, expect=2,
                       note="首启营业者不能出具本机成功实测证明")
    rec.check("首启营业拒绝出具实测证明", "不出具实测证明" in no_proof.stderr)
    settle_early = rec.run(["rental", "settle", "RL-0002"], state_dir=state, expect=2,
                           note="未取得本端首启回执前，定金不能转为租金")
    rec.check("无本端首启回执不得收款", settle_early.returncode == 2)

    rec.write(out)
    print(f"wrote {out}")


def genuine_failure() -> None:
    state = ROOT / "state" / "rental-failure"
    out = ROOT / "records" / "rental-failure.md"
    rec = Recorder(
        "真实试启失败：已验机库不得按合格出库，首启客户定金不得当成合格机收入",
        "同一台机器停在首次启动前，令它真正试启失败。控制器的失败回退和最低代次约束不变。",
    )
    fresh(rec, state)

    # witnessed operator: the first boot is the trial, and it fails.
    rec.run(["install", ORDER_M2], state_dir=state, note="乙机停在首启前")
    rec.run(["rental", "seal", "M2"], state_dir=state)
    rec.run(["rental", "order", "M2", "--mode", "witnessed", "--customer", "guest-f",
             "--deposit", "80", "--rent", "240"], state_dir=state,
            note="验机营业见证交机单")
    rec.run(["rental", "boot", "RL-0001", "--result", "fail", "--experiencer", "lessor-op",
             "--note", "外设探针真实失败"], state_dir=state,
            note="本机真实试启失败；控制器按原回退条件恢复第五代")
    rec.run(["rental", "revenue"], state_dir=state,
            note="失败：定金转退款待办，未认列为收入")
    stock = rental.verified_stock(load(state))
    rec.check("已验机库没有乙机", "M2" not in stock and stock == [])
    rec.check("失败订单未认列收入", rental.revenue_summary(load(state))["recognized_total"] == 0.0)
    rec.check("租金被扣住", load(state)["rental"]["orders"]["RL-0001"]["rent"]["status"] == "withheld")
    denied = rec.run(["rental", "handover", "RL-0001"], state_dir=state, expect=2,
                     note="已验机库不得让失败机器按合格出库")
    rec.check("失败机器不得按合格出库", denied.returncode == 2)
    rec.run(["show", "M2"], state_dir=state, note="控制器记录：失败后已回到第五代")

    # sealed customer: deposit is a held liability, not revenue of a delivered
    # qualified machine; the trial then fails too.
    rec.run(["install", ORDER_M3], state_dir=state, note="丙机停在首启前")
    rec.run(["rental", "seal", "M3"], state_dir=state)
    rec.run(["rental", "order", "M3", "--mode", "sealed", "--customer", "tenant-f",
             "--deposit", "90", "--rent", "280"], state_dir=state,
            note="首启营业：定金先作在库负债")
    rec.run(["rental", "handover", "RL-0002"], state_dir=state,
            note="原封机会已交到租客接收端（尚未开封）")
    held = rental.revenue_summary(load(state))
    rec.check("已交原封但未开封：定金仍是在库负债",
              held["recognized_total"] == 0.0 and held["held_total"] == 90.0)
    rec.run(["rental", "boot", "RL-0002", "--result", "fail", "--experiencer", "tenant-f",
             "--note", "租客端真实首启失败"], state_dir=state,
            note="租客端真实首启失败")
    after = rental.revenue_summary(load(state))
    rec.check("首启失败后定金不得当成已交合格机收入",
              after["recognized_total"] == 0.0 and after["held_total"] == 0.0)
    rec.check("首启失败订单定金为退款待办",
              load(state)["rental"]["orders"]["RL-0002"]["deposit"]["status"] == "refund_due")
    rec.write(out)
    print(f"wrote {out}")


def signoff_reassign() -> None:
    state = ROOT / "state" / "rental-signoff"
    out = ROOT / "records" / "rental-signoff-reassign.md"
    rec = Recorder(
        "恢复成功轨迹后，仅把接收人的独立签收改到其他订单",
        "一张客户签单不能对应两次实际收款。改挂后，租用台不能向原单划款。",
    )
    fresh(rec, state)

    # Successful trace on M2 (pass + signoff) but hold settlement.
    rec.run(["install", ORDER_M2], state_dir=state, note="乙机停首启前")
    rec.run(["rental", "seal", "M2"], state_dir=state)
    rec.run(["rental", "order", "M2", "--mode", "sealed", "--customer", "tenant-z",
             "--deposit", "100", "--rent", "300"], state_dir=state)
    rec.run(["rental", "handover", "RL-0001"], state_dir=state)
    rec.run(["rental", "boot", "RL-0001", "--result", "pass", "--experiencer", "tenant-z"],
            state_dir=state, note="成功轨迹：本端首启合格")
    rec.run(["rental", "signoff", "RL-0001", "--signed-by", "tenant-z"],
            state_dir=state, note="取得接收人独立签收 SO-0001，先不收款")
    # Independent second order on M3 as the reassignment target.
    rec.run(["install", ORDER_M3], state_dir=state, note="丙机停首启前")
    rec.run(["rental", "seal", "M3"], state_dir=state)
    rec.run(["rental", "order", "M3", "--mode", "sealed", "--customer", "tenant-z2",
             "--deposit", "90", "--rent", "280"], state_dir=state,
            note="另建一笔丙机租用单作为改挂目标")
    rec.run(["rental", "reassign-signoff", "SO-0001", "RL-0002"],
            state_dir=state, note="仅把接收人独立签收改挂到另一订单")
    blocked = rec.run(["rental", "settle", "RL-0001"], state_dir=state, expect=2,
                      note="原单不能凭已改挂的签收划款")
    rec.check("原单不得划款", "改挂" in blocked.stderr or "不能" in blocked.stderr)
    rec.check("收入仍为 0", rental.revenue_summary(load(state))["recognized_total"] == 0.0)
    rec.write(out)
    print(f"wrote {out}")


def swap() -> None:
    state = ROOT / "state" / "rental-swap"
    out = ROOT / "records" / "rental-swap.md"
    rec = Recorder(
        "换机另开一笔，核验两处原始业务记录",
        "换机不重置已花掉的首次机会，也不重复计定金。原单与新单各保留完整记录且相互独立。",
    )
    fresh(rec, state)
    rec.run(["install", ORDER_M2], state_dir=state, note="乙机停首启前")
    rec.run(["rental", "seal", "M2"], state_dir=state)
    rec.run(["install", ORDER_M3], state_dir=state, note="丙机停首启前")
    rec.run(["rental", "seal", "M3"], state_dir=state)
    rec.run(["rental", "order", "M2", "--mode", "sealed", "--customer", "tenant-s",
             "--deposit", "100", "--rent", "300"], state_dir=state,
            note="原单：乙机完整首启")
    rec.run(["rental", "swap", "RL-0001", "M3"], state_dir=state,
            note="换机：另开一笔丙机租用单，原、新两处原始记录都保留")
    rec.run(["rental", "verify-swap", "RL-0001"], state_dir=state,
            note="核验两处原始业务记录的对应关系与独立性")
    rec.run(["rental", "list"], state_dir=state, note="两笔记录并列可查")

    data = load(state)
    o = data["rental"]["orders"]["RL-0001"]
    n = data["rental"]["orders"][o["superseded_by"]]
    rec.check("原单标记为已换机并指向新单", o["status"] == "swapped_out" and o["superseded_by"] == n["rental_order_id"])
    rec.check("新单记录 replaces 原单", n["replaces"] == "RL-0001")
    rec.check("新单使用不同机器/封签/安装",
              n["machine"] == "M3" and n["seal_id"] != o["seal_id"] and n["install_id"] != o["install_id"])
    rec.check("定金只计一次", rental.revenue_summary(data)["held_total"] == 100.0)
    rec.write(out)
    print(f"wrote {out}")


def main() -> int:
    happy()
    parked_and_models()
    genuine_failure()
    signoff_reassign()
    swap()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
