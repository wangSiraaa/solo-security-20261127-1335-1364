#!/usr/bin/env python3
"""Record the cross-library transit-pass narrative with real CLI runs.

Produces:
  records/transit-demo.md               human-readable transcript + checks
  records/artifacts/transit/*.json      signed artefacts, registry, audits

Nothing here is hand-written output: every block is captured from the CLI,
and every check reads persisted state.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from demo_lib import Recorder  # noqa: E402

ART = ROOT / "records" / "artifacts" / "transit"

MAIN = ROOT / "state" / "transit-main"
ROUTES = ROOT / "state" / "transit-routes"
CONTEST = ROOT / "state" / "transit-contest"


def load_state(state_dir: Path) -> dict:
    return json.loads((state_dir / "controller-state.json").read_text(encoding="utf-8"))


def fresh(rec: Recorder, state: Path) -> None:
    shutil.rmtree(state, ignore_errors=True)
    rec.run(["init", "--force"], state_dir=state, note="建立同一起点：甲机第六代已试启一次未烧桥；乙、丙运行第五代")


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    ART.mkdir(parents=True, exist_ok=True)
    rec = Recorder(
        "跨馆通行单：权限承认、共同票、逐段声明与最后一站交付",
        "本记录由 `scripts/transit_demo.py` 实际执行 CLI 生成。三个分馆使用相同的获批组件，"
        "但运行代次与权限词表不同；所有“可承认用途”都由真实开机状态和现行词表推出，"
        "不是凭单据自述。签名件保存在 `records/artifacts/transit/`，可供相邻机构用登记簿独立核验。",
    )

    # =================================================================
    # Part 1 — pre-flight scope and independent recognition
    # =================================================================
    fresh(rec, MAIN)
    rec.run(["transit-vocab", "M1"], state_dir=MAIN, note="甲馆：旧词表只许当面读档")
    rec.run(["transit-vocab", "M2"], state_dir=MAIN, note="乙馆：旧词表当面读档 + 交获准副本")
    rec.run(["transit-vocab", "M3"], state_dir=MAIN, note="丙馆：新词表当面读档 + 现场播放")

    scope = rec.run(
        ["transit-scope", "--route", "甲,乙,丙", "--json"],
        state_dir=MAIN,
        note="甲、乙可不下单先查路径的可委托范围（不建单、不留订单）",
    )
    scope_obj = json.loads(scope.stdout)
    rec.check("初态路径可委托交集仅为当面读档", scope_obj["delegable_scope"] == ["read-in-person"])
    rec.check("乙可承认交获准副本但非全路径交集", "hand-approved-copy" in scope_obj["per_leg_union"])
    rec.check("预查未创建任何安装单", load_state(MAIN)["orders"] == {})

    rec.run(["transit-registry", "--out", str(ART / "registry.json")], state_dir=MAIN,
            note="发布各馆词表与验证密钥登记簿，供相邻机构离线核验")
    rec.run(
        ["transit-recognize", "--request", "REQ-HAND", "--purpose", "hand-approved-copy",
         "--out", str(ART / "recognition-hand.json")],
        state_dir=MAIN,
        note="按真实开机状态签出承认件：申请用途为交获准副本",
    )
    rec.run(
        ["transit-recognize", "--request", "REQ-READ", "--purpose", "read-in-person",
         "--out", str(ART / "recognition-read.json")],
        state_dir=MAIN,
        note="同一路径签出承认件：申请用途为当面读档",
    )
    hand_art = read_json(ART / "recognition-hand.json")
    read_art = read_json(ART / "recognition-read.json")
    rec.check("承认件：交获准副本在该路径不受支持", hand_art["purpose_supported"] is False)
    rec.check("承认件：当面读档在该路径受支持", read_art["purpose_supported"] is True)
    rec.run(
        ["transit-verify", str(ART / "recognition-hand.json"), "--registry", str(ART / "registry.json"), "--json"],
        state_dir=MAIN,
        note="相邻机构仅用导出的登记簿独立核验承认件",
    )
    rec.check("承认件可被独立核验（签名与重算范围一致）",
              _verify_ok(rec, MAIN, ART / "recognition-hand.json"))

    # =================================================================
    # Part 2 — Route A (offline pre-signed joint ticket) vs Route B
    # =================================================================
    fresh(rec, ROUTES)
    rec.run(["transit-vocab", "M1", "new-read-hand"], state_dir=ROUTES,
            note="为演示当日新用途，甲馆获批词表扩到交获准副本")
    rec.run(["transit-vocab", "M3", "new-read-hand"], state_dir=ROUTES,
            note="丙馆窗口词表也涵盖交获准副本")
    rec.run(["transit-registry"], state_dir=ROUTES, note="重发登记簿")

    rec.run(
        ["transit-ticket", "--ticket", "JT-A", "--purpose", "read-in-person", "--out", str(ART / "ticket-A.json")],
        state_dir=ROUTES,
        note="Route A：三馆提前各核签一张最窄共同票，冻结当面读档",
    )
    jt_a = read_json(ART / "ticket-A.json")
    rec.run(
        ["transit-deliver", "--delivery", "DL-A", "--request", "REQ-A", "--purpose", "read-in-person",
         "--via", "joint-ticket", "--ticket", "JT-A", "--ticket-version", jt_a["version"],
         "--copy-serial", "AUDIO-A"],
        state_dir=ROUTES,
        note="Route A：乙中转现场席离线，但批准版本经守班人确认未变；凭预签共同票离线交付文件",
    )
    state = load_state(ROUTES)
    rec.check("Route A 确实交出一份有声文件", state["transit"]["deliveries"]["DL-A"]["status"] == "delivered")

    # Route B: same-day new purpose, no joint ticket, all desks reachable
    for idx, branch in enumerate(("甲", "乙", "丙")):
        rec.run(
            ["transit-leg-declare", "--request", "REQ-B", "--branch", branch,
             "--purpose", "hand-approved-copy", "--index", str(idx)],
            state_dir=ROUTES,
            note=f"Route B：{branch} 现场席按现行词表逐段核明并转出受限声明",
        )
    rec.run(
        ["transit-leg-declare", "--request", "REQ-B", "--branch", "乙",
         "--purpose", "hand-approved-copy", "--index", "1", "--offline"],
        state_dir=ROUTES,
        expect=2,
        note="反例：乙中转现场席离线时不能临时出该段声明",
    )
    for b in ("甲", "乙", "丙"):
        rec.run(
            ["transit-delegation", "--branch", b, "--customer", "CUST-9"],
            state_dir=ROUTES,
            note=f"登记 {b} 对客户 CUST-9 的委托",
        )
    rec.run(
        ["transit-deliver", "--delivery", "DL-B", "--request", "REQ-B", "--purpose", "hand-approved-copy",
         "--via", "leg-declarations", "--customer", "CUST-9", "--copy-serial", "AUDIO-B"],
        state_dir=ROUTES,
        note="Route B：三馆可达且逐段已授权，丙核完真实链交件",
    )
    state = load_state(ROUTES)
    rec.check("Route B 交出另一份文件并留办理回单",
              state["transit"]["deliveries"]["DL-B"]["status"] == "delivered")

    # Both routes also carry an ordinary jointly-signed ticket (all reachable).
    rec.run(
        ["transit-ticket", "--ticket", "JT-ORD", "--purpose", "read-in-person", "--out", str(ART / "ticket-ordinary.json")],
        state_dir=ROUTES,
        note="当日另有一张各方可达、已授权益的普通共同票",
    )
    jt_ord = read_json(ART / "ticket-ordinary.json")
    for did, req in (("DL-A2", "REQ-A2"), ("DL-B2", "REQ-B2")):
        rec.run(
            ["transit-deliver", "--delivery", did, "--request", req, "--purpose", "read-in-person",
             "--via", "joint-ticket", "--ticket", "JT-ORD", "--ticket-version", jt_ord["version"]],
            state_dir=ROUTES,
            note=f"普通共同票应办：{did} 凭当日共同签票交付",
        )
    state = load_state(ROUTES)
    rec.check("两路普通共同票订单均已完成办理回单",
              state["transit"]["deliveries"]["DL-A2"]["status"] == "delivered"
              and state["transit"]["deliveries"]["DL-B2"]["status"] == "delivered")

    # =================================================================
    # Part 3 — break the version condition, restore, then revoke a delegation
    # =================================================================
    fresh(rec, MAIN)
    for mid, voc in (("M1", "new-read-hand"), ("M3", "new-read-hand")):
        rec.run(["transit-vocab", mid, voc], state_dir=MAIN, note=f"{mid} 词表扩到可交获准副本，使该用途可作交付目的")
    for b in ("甲", "乙", "丙"):
        rec.run(["transit-delegation", "--branch", b, "--customer", "CUST-7"], state_dir=MAIN,
                note=f"登记 {b} 对 CUST-7 的委托")
    rec.run(["transit-registry"], state_dir=MAIN, note="重发登记簿")
    rec.run(
        ["transit-ticket", "--ticket", "JT-H", "--purpose", "hand-approved-copy", "--out", str(ART / "ticket-H.json")],
        state_dir=MAIN,
        note="新请求起点：三方签好交获准副本的共同票",
    )
    jt_h = read_json(ART / "ticket-H.json")
    rec.run(
        ["transit-deliver", "--delivery", "DL-H0", "--request", "REQ-H0", "--purpose", "hand-approved-copy",
         "--via", "joint-ticket", "--ticket", "JT-H", "--ticket-version", jt_h["version"],
         "--customer", "CUST-7", "--copy-serial", "AUDIO-H0"],
        state_dir=MAIN,
        note="合规链：交付成功",
    )
    state = load_state(MAIN)
    rec.check("合规链首次交付成功", state["transit"]["deliveries"]["DL-H0"]["status"] == "delivered")

    rec.run(["transit-vocab", "M2", "old-play-only"], state_dir=MAIN,
            note="只改乙回退后可承认的用途（旧代仅准现场播放），使旧共同票版本条件失效")
    rec.run(
        ["transit-deliver", "--delivery", "DL-H1", "--request", "REQ-H1", "--purpose", "hand-approved-copy",
         "--via", "joint-ticket", "--ticket", "JT-H", "--ticket-version", jt_h["version"],
         "--customer", "CUST-7", "--copy-serial", "AUDIO-H1"],
        state_dir=MAIN,
        expect=2,
        note="丙重核不能沿用原交付权：版本条件不成立，出拒领回单",
    )
    state = load_state(MAIN)
    dl_h1 = state["transit"]["deliveries"]["DL-H1"]
    rec.check("失效后的请求被拒且指明哪一段未成立",
              dl_h1["status"] == "refused" and any("乙" in p or "版本条件" in p for p in dl_h1["problems"]))

    rec.run(["transit-vocab", "M2", "old-read-hand"], state_dir=MAIN, note="乙恢复原用途；旧共同票仍因 epoch 改变不能复用")
    rec.run(
        ["transit-ticket", "--ticket", "JT-H2", "--purpose", "hand-approved-copy", "--out", str(ART / "ticket-H2.json")],
        state_dir=MAIN,
        note="恢复到合规链：必须重新三方签票，不能沿用原票",
    )
    jt_h2 = read_json(ART / "ticket-H2.json")
    rec.run(
        ["transit-deliver", "--delivery", "DL-H2", "--request", "REQ-H2", "--purpose", "hand-approved-copy",
         "--via", "joint-ticket", "--ticket", "JT-H2", "--ticket-version", jt_h2["version"],
         "--customer", "CUST-7", "--copy-serial", "AUDIO-H2"],
        state_dir=MAIN,
        note="合规链恢复后，重签共同票可交付",
    )
    state = load_state(MAIN)
    rec.check("恢复合规链后可再次交付", state["transit"]["deliveries"]["DL-H2"]["status"] == "delivered")

    rec.run(["transit-delegation", "--branch", "丙", "--customer", "CUST-7", "--revoke"],
            state_dir=MAIN, note="只撤丙地持单人的委托")
    rec.run(
        ["transit-deliver", "--delivery", "DL-H3", "--request", "REQ-H3", "--purpose", "hand-approved-copy",
         "--via", "joint-ticket", "--ticket", "JT-H2", "--ticket-version", jt_h2["version"],
         "--customer", "CUST-7", "--copy-serial", "AUDIO-H3"],
        state_dir=MAIN,
        expect=2,
        note="仅撤丙委托后仍不能拿件，出拒领回单",
    )
    state = load_state(MAIN)
    dl_h3 = state["transit"]["deliveries"]["DL-H3"]
    rec.check("撤丙委托后丙拒领，指明委托失效",
              dl_h3["status"] == "refused" and any("丙 的客户委托不在有效状态" in p for p in dl_h3["problems"]))
    rec.run(["transit-audit", "--out", str(ART / "audit-main.md")], state_dir=MAIN,
            note="保存已签件与最终交付的独立记录，可回查转出范围及哪一段未成立")

    # =================================================================
    # Part 4 — one copy, two services, same messages + rollback
    # =================================================================
    fresh(rec, CONTEST)
    rec.run(
        ["commit", "M1", "--accept-early-risk", "--by", "guard-luo",
         "--reason", "把甲机最低代次提到 6，模拟回退后旧代许可失效的地板"],
        state_dir=CONTEST,
        note="用真实控制器把甲机最低可启动代次提到 6（烧桥），作为回退地板",
    )
    rec.run(
        ["transit-classify", "--service", "乙-承诺", "--arrived", "evidence-received",
         "--generation", "5", "--branch", "甲"],
        state_dir=CONTEST,
        note="守点离线时，凭真实最低代次 6 辨别申报第 5 代的证据已不可兑现（许可已失效）",
    )
    classify = rec.run(
        ["transit-classify", "--service", "乙-承诺", "--arrived", "evidence-received",
         "--generation", "5", "--branch", "甲", "--json"],
        state_dir=CONTEST, record=False,
    )
    rec.check("真实地板将第 5 代证据归类为许可已失效",
              json.loads(classify.stdout)["arrived"] == "permission-expired")

    rec.run(
        ["transit-contest", "--copy", "AUDIO-ONLY-1",
         "--claim", "乙-承诺:copy-handover:pending:1",
         "--claim", "丙-来客:on-site-play:pending:0",
         "--onsite", "丙-来客"],
        state_dir=CONTEST,
        note="乙刚承认交件但确认回单在路上；丙另收一张无争议现场播放单；只有一份副本",
    )
    c1 = load_state(CONTEST)["transit"]["contested_copies"]["AUDIO-ONLY-1"]
    rec.check("尚不可兑现的乙请求被冻结，无争议现场播放单先兑现", c1["released_to"] == "丙-来客")

    rec.run(
        ["transit-contest", "--copy", "AUDIO-ONLY-2",
         "--claim", "乙-承诺:copy-handover:evidence-received:1",
         "--claim", "丙-来客:on-site-play:pending:0",
         "--onsite", "丙-来客"],
        state_dir=CONTEST,
        note="乙的确认证据及时到达：足以留住原承诺，后来客按现场播放结算而不重复交件",
    )
    c2 = load_state(CONTEST)["transit"]["contested_copies"]["AUDIO-ONLY-2"]
    rec.check("及时到达的确认证据留住乙承诺", c2["released_to"] == "乙-承诺")
    rec.check("无争议现场播放单被明确结算而非静默丢弃",
              c2["onsite_settled"]["outcome"] == "settled-play-without-copy")

    rec.run(
        ["transit-contest", "--copy", "AUDIO-ONLY-3",
         "--claim", "乙-承诺:copy-handover:permission-expired:5",
         "--claim", "丙-来客:on-site-play:pending:0",
         "--onsite", "丙-来客"],
        state_dir=CONTEST,
        note="乙回退到仅准现场播放旧代，原交付许可已失效；后来客现场播放单可领",
    )
    c3 = load_state(CONTEST)["transit"]["contested_copies"]["AUDIO-ONLY-3"]
    rec.check("许可已失效的交付请求不可兑现", c3["frozen"][0]["reason"] == "许可已失效")
    rec.check("明确无争议的现场播放单仍可兑现", c3["released_to"] == "丙-来客")

    rec.run(
        ["transit-contest", "--copy", "AUDIO-ONLY-4",
         "--claim", "乙-承诺:copy-handover:pending:1",
         "--claim", "丙-来客:copy-handover:pending:2"],
        state_dir=CONTEST,
        note="两路确认都未到：都不能凭两边重开各自交出同一件，副本冻结待核",
    )
    c4 = load_state(CONTEST)["transit"]["contested_copies"]["AUDIO-ONLY-4"]
    rec.check("两路均待核时不交出同一件", c4["status"] == "frozen-pending" and c4["released_to"] is None)
    rec.run(["transit-audit", "--out", str(ART / "audit-contest.md")], state_dir=CONTEST,
            note="保存两份服务同一组往返消息与回退的判定记录")

    rec.write(ROOT / "records" / "transit-demo.md")
    print(f"wrote {ROOT / 'records' / 'transit-demo.md'}")
    print(f"artefacts in {ART}")
    return 0


def _verify_ok(rec: Recorder, state: Path, artefact: Path) -> bool:
    proc = rec.run(
        ["transit-verify", str(artefact), "--registry", str(ART / "registry.json"), "--json"],
        state_dir=state,
        note="独立核验（复用已导出登记簿）",
        record=False,
    )
    return proc.returncode == 0


if __name__ == "__main__":
    raise SystemExit(main())
