#!/usr/bin/env python3
"""现场数据代次/权威介质/服务合同的验收脚本（实际驱动 CLI 并留痕）。

对应题面的两条服务路线、独立改槽/改席、转正前后掉电，以及
"仅试显示 vs 确已出件" 的区分。所有结论都来自真实落盘的业务状态、
权威指针和签回单，而不是当前程序代号。
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from demo_lib import Recorder  # noqa: E402

OUT = ROOT / "records" / "catalog-acceptance.md"
ORDER_M2 = "orders/M2-gen6.json"


def load_business(state_dir: Path) -> dict:
    return json.loads((state_dir / "business-state.json").read_text(encoding="utf-8"))


def load_authority(state_dir: Path) -> dict:
    return json.loads((state_dir / "media" / "authority.json").read_text(encoding="utf-8"))


def main() -> int:
    rec = Recorder(
        "验收演示：数据代次、权威介质、服务合同与掉电交接",
        "本记录由 scripts/catalog_acceptance.py 实际执行生成。程序槽代次与数据代次分别记账。",
    )
    base = ROOT / "state" / "catalog"
    safe_dir = base / "rollback-safe"
    new_dir = base / "new-ledger"
    shutil.rmtree(base, ignore_errors=True)

    # ------------------------------------------------------------------
    # 路线一：保回退合同
    # ------------------------------------------------------------------
    rec.run(["init", "--force"], state_dir=safe_dir, note="路线一：建立控制器与双槽起点")
    rec.run(
        [
            "catalog-init", "--force", "--contract", "ROLLBACK_SAFE",
            "--entry", "P1:PUBLIC:普通公开展目",
            "--entry", "S1:IN_LIBRARY:仅馆内阅览",
        ],
        state_dir=safe_dir,
        note="保回退合同：五代兼容簿成为唯一权威，馆内条目以密封哨兵保留",
    )
    view = rec.run(["offline-view", "M2", "S1"], state_dir=safe_dir, note="五代旧台离线读馆内条目")
    rec.check("五代旧台读到馆内条目为密封不可读", "密封不可读" in view.stdout)
    rec.run(["order-place", "O-PUB", "M2", "P1", "T"], state_dir=safe_dir, note="公开业务旧台照常承接")
    decline = rec.run(
        ["order-place", "O-INLIB", "M2", "S1", "S"], state_dir=safe_dir,
        note="馆内阅览在保回退合同下必须明确未承接",
    )
    rec.check("馆内阅览被明确拒办且不降级公开", "未承接" in decline.stdout)
    bs = load_business(safe_dir)
    rec.check("拒办留痕没有签回单号", "receipt_id" not in bs["orders"]["O-INLIB"])
    rec.run(["promote", "ROLLBACK_SAFE"], state_dir=safe_dir, note="保回退交接不转出权威")
    rec.check(
        "交接后权威仍是五代兼容簿",
        load_authority(safe_dir)["medium_id"] == "medium-v5-compatible",
    )
    blocked_export = rec.run(["export-v5"], state_dir=safe_dir, expect=2, note="不得签发含馆内权利的五代等效簿")
    rec.check("等效五代簿被拒绝", blocked_export.returncode == 2)

    # ------------------------------------------------------------------
    # 路线二：新制账簿（含试运行、转正前后掉电）
    # ------------------------------------------------------------------
    rec.run(["init", "--force"], state_dir=new_dir, note="路线二：重建干净起点")
    rec.run(
        [
            "catalog-init", "--force", "--contract", "NEW_LEDGER",
            "--entry", "P1:PUBLIC:普通公开展目",
            "--entry", "S1:IN_LIBRARY:仅馆内阅览",
        ],
        state_dir=new_dir,
        note="新制合同：起点权威仍是五代兼容簿",
    )
    rec.run(["install", ORDER_M2], state_dir=new_dir, note="六代写槽并切换试启")
    rec.run(["boot", "M2", "--result", "pass"], state_dir=new_dir, note="六代接班（程序代次=6，数据代次仍=5）")
    rec.run(["trial-prepare"], state_dir=new_dir, note="六代新制簿落盘供试运行，权威不切换")
    trial = rec.run(["trial-read", "M2", "S1", "S"], state_dir=new_dir, note="试运行仅显示馆内件")
    rec.check("试运行结果标记为仅显示、无签单", "未转正，无签回单" in trial.stdout)
    rec.check("转正前权威仍是五代簿", load_authority(new_dir)["promoted"] is False)
    pre = rec.run(
        ["order-place", "O-TRIAL", "M2", "S1", "S"], state_dir=new_dir,
        note="未转正时馆内阅览不能确认真实出件",
    )
    rec.check("转正前馆内订单被拒", "未承接" in pre.stdout or "密封不可读" in pre.stdout)

    # 两份内容相同的公开试单：转正前一份仅试显示、一份走正常入口确已出件。
    rec.run(["trial-read", "M2", "P1", "T"], state_dir=new_dir, note="公开件 A：仅试显示")
    rec.run(["order-place", "PUB-REAL", "M2", "P1", "T"], state_dir=new_dir, note="公开件 B：正常入口确已出件")
    bs = load_business(new_dir)
    rec.check("仅试显示不产生订单", "P1" not in bs["orders"])
    rec.check("真实出件存在 FULFILLED 签单", bs["orders"]["PUB-REAL"]["status"] == "FULFILLED")

    # 转正之前掉电。
    rec.run(
        ["promote", "NEW_LEDGER", "--power-loss-after", "v5_frozen"],
        state_dir=new_dir, expect=42, note="权威指针原子切换前掉电",
    )
    rec.check("掉电后权威仍是五代", load_authority(new_dir)["medium_id"] == "medium-v5-compatible")
    rec.run(["catalog-resume"], state_dir=new_dir, note="重上电按持久阶段接续转正")
    rec.check("接续后权威切到六代新制簿", load_authority(new_dir)["medium_id"] == "medium-v6-new-ledger")

    # 六代当班的权利边界。
    s_order = rec.run(["order-place", "O-S", "M2", "S1", "S"], state_dir=new_dir, note="馆内席 S 确实读到馆内件")
    rec.check("馆内席 S 取得 FULFILLED 签单", "已兑现" in s_order.stdout)
    t_order = rec.run(["order-place", "O-T", "M2", "S1", "T"], state_dir=new_dir, note="外借席 T 不得读馆内件")
    rec.check("外借席 T 被拒", "无权读取" in t_order.stdout)

    # 独立改席号身份（不动活动槽）。
    rec.run(["seat-reassign", "S", "LENDING"], state_dir=new_dir, note="只把席 S 改成外借身份")
    reassign = rec.run(["order-place", "O-S2", "M2", "S1", "S"], state_dir=new_dir, note="改身份后同一展目不可读")
    rec.check("改身份后馆内件被拒", "无权读取" in reassign.stdout or "未承接" in reassign.stdout)
    rec.run(["seat-reassign", "S", "IN_HOUSE"], state_dir=new_dir, note="恢复席 S 的馆内身份")

    # 转正之后掉电 + 旧槽回启五代。
    rec.run(["boot", "M2", "--result", "fail"], state_dir=new_dir, note="六代自检失败，按回退条件切回五代活动槽")
    sealed = rec.run(["offline-view", "M2", "S1"], state_dir=new_dir, note="五代旧台从六代权威介质读馆内件")
    rec.check("旧台读到密封而非公开", "密封不可读" in sealed.stdout)
    old = rec.run(["order-place", "O-OLD", "M2", "S1", "S"], state_dir=new_dir, note="旧席不能输出馆内权利")
    rec.check("旧席请求被拒", old.returncode == 0 and "未承接" in old.stdout)
    bs = load_business(new_dir)
    rec.check("已兑现的 O-S 签单在回退后原样保留", bs["orders"]["O-S"]["status"] == "FULFILLED")
    # 重复提交不双发。
    again = rec.run(["order-place", "O-S", "M2", "S1", "S"], state_dir=new_dir, note="重复提交同一单")
    rec.check("重复单返回原签单、不双发", bs["orders"]["O-S"]["receipt_id"] in again.stdout)
    blocked = rec.run(["export-v5"], state_dir=new_dir, expect=2, note="回退后仍不能签发五代等效账簿")
    rec.check("五代等效账簿继续被拒", blocked.returncode == 2)

    rec.write(OUT)
    print(f"catalog acceptance transcript written: {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
