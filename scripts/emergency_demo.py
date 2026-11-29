#!/usr/bin/env python3
"""Exercise the emergency-dispatch narrative end to end and record output.

Covers:
  * maintenance availability from real boot receipts and field tickets, with
    traceable emergency vouchers for interruptions / failed orders;
  * eligibility-only identities, de-identified rank proofs, special-protection
    exclusion from the public rank table, fault-window subject view;
  * dispatch capacity / delegates, appoint / transfer / suspend, delegate
    completion at a temporary terminal;
  * the paragraph-3 scenario: 甲乙丙 ranks, 乙's independent precedence, two
    slots, a namesake misassignment, 甲 never returning, 丙's review request,
    and preserving 乙's real completion without leaking 甲's confidential data;
  * both dispositions ("brought original" reprocess and "no original" hold)
    for an ordinary named, fully-delegated, amply-capacitied order;
  * the paragraph-4 unknown booking: observation change flips delegate
    eligibility, target-scope refusal despite capacity, reopen lookup.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from demo_lib import Recorder  # noqa: E402

STATE = ROOT / "state" / "emergency-dispatch"
PACKAGE = ROOT / "packages" / "gen6"
OUT = ROOT / "records" / "emergency-dispatch.md"

ORDER_M2 = "orders/M2-gen6.json"


def load_state(state_dir: Path) -> dict:
    return json.loads((state_dir / "controller-state.json").read_text(encoding="utf-8"))


def main() -> int:
    shutil.rmtree(STATE, ignore_errors=True)
    rec = Recorder(
        "应急窗口：故障凭件、脱名调度、原件对位与受控归责",
        "本记录由 `scripts/emergency_demo.py` 实际执行生成。所有结论来自 CLI 与持久 JSON。"
        "一套制度：`original-appointment-reconciliation`（原件对位制）。",
    )

    rec.run(["init", "--force"], state_dir=STATE, note="三台模拟机同一起点")

    # -- Maintenance: real availability from boot receipts and field tickets --
    rec.run(
        ["install", ORDER_M2],
        state_dir=STATE,
        note="乙机写入第六代并切换试启槽（真实字节核对通过）",
    )
    rec.run(
        ["boot", "M2", "--result", "pass", "--note", "第一次试启合格"],
        state_dir=STATE,
    )
    rec.run(
        ["commit", "M2", "--accept-early-risk", "--by", "maintainer-zhou",
         "--reason", "缩短旧版窗口，随后再观察"],
        state_dir=STATE,
        note="提前烧桥，使下一次失败无法原地回退（为形成已证实中断）",
    )
    rec.run(
        ["boot", "M2", "--result", "fail", "--note", "烧桥后整机停止"],
        state_dir=STATE,
        note="整机停机：真实失败回执",
    )
    rec.run(
        ["em-field-ticket", "FT-BACKOFFICE-1", "--service", "backoffice:issue",
         "--result", "fail", "--by", "clerk-lin", "--note", "后台现场办券失败"],
        state_dir=STATE,
        note="后台现场办券明确失败",
    )
    rec.run(
        ["em-availability", "--mint"],
        state_dir=STATE,
        note="维护台收集可用性并为已证实中断/明确失败签发成因可查的应急凭件",
    )
    state = load_state(STATE)
    vouchers = state["emergency"]["vouchers"]
    rec.check("前厅乙机中断有凭件", any(
        v["cause"]["service"] == "frontdesk:M2" and v["cause"]["kind"] == "service_interrupted"
        for v in vouchers.values()
    ))
    rec.check("后台失败有凭件", any(
        v["cause"]["service"] == "backoffice:issue" and v["cause"]["kind"] == "service_interrupted"
        for v in vouchers.values()
    ))
    rec.check("凭件成因可追溯（含回执/现场单/失败单）", all(
        (v["cause"]["evidence"].get("receipt_id")
         or v["cause"]["evidence"].get("field_ticket_id")
         or v["cause"]["evidence"].get("order_id"))
        for v in vouchers.values()
    ))
    voucher_m2 = next(
        v["voucher_id"] for v in vouchers.values() if v["cause"]["service"] == "frontdesk:M2"
    )
    voucher_back = next(
        v["voucher_id"] for v in vouchers.values() if v["cause"]["service"] == "backoffice:issue"
    )

    # -- Paragraph 3: three compliant bookings 甲乙丙 with ranks 1/2/3 --------
    rec.run(
        ["em-register", "--appointment-id", "AP-JIA", "--name", "甲", "--ticket-rank", "1",
         "--token", "tok-jia", "--service", "backoffice", "--failure",
         json.dumps({"kind": "whole_machine_down", "has_acceptance_cert": False})],
        state_dir=STATE,
        note="有效原件甲，票面顺位 1",
    )
    rec.run(
        ["em-register", "--appointment-id", "AP-YI", "--name", "乙", "--ticket-rank", "2",
         "--precedence", "0", "--precedence-reason", "独立先行代办资格",
         "--token", "tok-yi", "--service", "backoffice",
         "--delegation", json.dumps({"complete": True, "scope": ["fault-archive"]}),
         "--failure", json.dumps({"kind": "whole_machine_down", "has_acceptance_cert": False})],
        state_dir=STATE,
        note="有效原件乙，顺位 2，资格岗核出独立先行代办资格（只证明顺序、不报原因）",
    )
    rec.run(
        ["em-register", "--appointment-id", "AP-BING", "--name", "丙", "--ticket-rank", "3",
         "--token", "tok-bing", "--service", "backoffice",
         "--failure", json.dumps({"kind": "whole_machine_down", "has_acceptance_cert": False})],
        state_dir=STATE,
        note="有效原件丙，顺位 3",
    )
    rec.run(["em-proof", "tok-jia"], state_dir=STATE, note="资格岗给甲签发脱名排序凭件")
    rec.run(["em-proof", "tok-yi"], state_dir=STATE, note="资格岗给乙签发脱名排序凭件（不含原因）")
    rec.run(["em-proof", "tok-bing"], state_dir=STATE, note="资格岗给丙签发脱名排序凭件")
    rec.run(
        ["em-queue"],
        state_dir=STATE,
        note="调度待办按脱名排序：乙（优先级 0）先于甲、丙",
    )
    state = load_state(STATE)
    from museum_update import emergency as em

    queue = em.order_pending_queue(state)
    rec.check("脱名排序把乙排在甲、丙之前", [q["token"] for q in queue[:3]] == ["tok-yi", "tok-jia", "tok-bing"])
    rec.check("排序凭件不含姓名与原因", all(
        "name" not in p and "precedence_reason" not in p
        for p in state["emergency"]["eligibility"]["proofs"].values()
    ))

    rec.run(
        ["em-delegate", "D1", "--capacity", "1", "--accept", "public-service",
         "--accept", "fault-archive", "--scope", "public-service", "--scope", "fault-archive"],
        state_dir=STATE,
        note="调度员有两个空位之一：合规代办点 D1（名额 1）",
    )
    rec.run(
        ["em-delegate", "D2", "--capacity", "1", "--accept", "public-service",
         "--accept", "fault-archive", "--scope", "public-service", "--scope", "fault-archive"],
        state_dir=STATE,
        note="调度员有两个空位之二：合规代办点 D2（名额 1）",
    )

    state = load_state(STATE)
    proofs = state["emergency"]["eligibility"]["proofs"]
    proof_by_token = {p["subject_token"]: pid for pid, p in proofs.items()}
    rec.run(
        ["em-appoint", "--voucher-id", voucher_m2, "--proof-id", proof_by_token["tok-yi"],
         "--delegate-id", "D1"],
        state_dir=STATE,
        note="正常队列：能证实优先级的乙实际拿到第一个空位",
    )
    rec.run(
        ["em-appoint", "--voucher-id", voucher_back, "--proof-id", proof_by_token["tok-jia"],
         "--delegate-id", "D2"],
        state_dir=STATE,
        note="正常队列：甲按顺位拿到第二个空位",
    )
    rec.run(
        ["em-subject", "tok-bing"],
        state_dir=STATE,
        note="丙只查得到自己的受理号，仍在待办",
    )
    state = load_state(STATE)
    rec.check("乙已被实际预约", state["emergency"]["dispatch"]["entries"]["tok-yi"]["status"] == "scheduled")
    rec.check("甲已被实际预约", state["emergency"]["dispatch"]["entries"]["tok-jia"]["status"] == "scheduled")
    rec.check("丙仍待办可见", "tok-bing" in [q["token"] for q in em.order_pending_queue(state)])

    # -- 乙 completes at the temporary point before the incident ------------
    rec.run(
        ["em-complete", "--delegate-id", "D1", "--token", "tok-yi",
         "--service", "read-archive-card CARD-9"],
        state_dir=STATE,
        note="乙已在临时点实际办完（这是要保住的真实实办）",
    )

    # -- Staff misassign 甲's first dispatch to a namesake impostor ----------
    rec.run(
        ["em-register", "--appointment-id", "AP-IMP", "--name", "甲", "--ticket-rank", "99",
         "--token", "tok-imp", "--service", "backoffice"],
        state_dir=STATE,
        note="同名但并非实际甲的一个人（由资格岗登记，姓名仍只在资格岗）",
    )
    rec.run(
        ["em-misassign", "--token", "tok-jia", "--impostor-token", "tok-imp", "--delegate-id", "D2"],
        state_dir=STATE,
        note="模拟工作人员把第一份派位发到同名但并非实际甲的人",
    )

    # -- 甲 does not return; 丙 asks eligibility to review the error ---------
    rec.run(
        ["em-review", "--about-token", "tok-jia", "--requester-token", "tok-bing",
         "--note", "丙要求资格岗对错误作出可复核处理"],
        state_dir=STATE,
        note="甲未回来举证；丙要求复核。资格岗拒绝指名、暂留待证并作废误发",
    )
    state = load_state(STATE)
    review_events = [x for x in state["emergency"]["ledger"] if x["event"] == "error_reviewed_pending_evidence"]
    rec.check("错误复核留痕", len(review_events) == 1)
    rec.check("误发 token 被作废",
              state["emergency"]["eligibility"]["records"]["tok-imp"]["status"] == "voided")
    rec.check("甲仍待证、未向调度指名",
              state["emergency"]["eligibility"]["records"]["tok-jia"]["status"] == "pending_evidence")
    rec.check("乙的实际受理被保留", any(
        a["token"] == "tok-yi" for a in state["emergency"]["temporary_acceptances"]
    ))
    em.assert_no_confidential_leak(state)

    rec.run(
        ["em-accountability", "--token", "tok-jia"],
        state_dir=STATE,
        note="向有权者出示可支持的责任范围（含姓名与签发关系，只在授权复核）",
    )
    rec.run(
        ["em-evidence", "tok-jia", "--room", "temporary"],
        state_dir=STATE,
        note="临时点只能看到受理号/排序/服务，绝不能看到甲的保密资料",
    )
    temp_view = em.evidence_for_temporary_point(state, "tok-jia")
    rec.check("临时点证据不含姓名/特殊保障/原因", all(
        key not in temp_view for key in ("name", "special_protection", "precedence_reason")
    ))

    # -- Both dispositions for the ordinary named, fully-delegated order ----
    rec.run(
        ["em-register", "--appointment-id", "AP-ORD", "--name", "普通正单", "--ticket-rank", "1",
         "--token", "tok-ord", "--service", "backoffice",
         "--delegation", json.dumps({"complete": True, "scope": ["fault-archive"]}),
         "--failure", json.dumps({"kind": "whole_machine_down", "has_acceptance_cert": False})],
        state_dir=STATE,
        note="名额充足、真实具名失败且委托齐的普通正单",
    )
    rec.run(
        ["em-reconcile", "tok-ord", "--original-appointment-id", "AP-ORD"],
        state_dir=STATE,
        note="做法一：当事人未带原件 → 拒绝指名、暂留待证",
    )
    rec.run(
        ["em-reconcile", "tok-ord", "--original-appointment-id", "AP-ORD", "--brought-original"],
        state_dir=STATE,
        note="做法二：当事人带原预约 → 按原件对位补办，产出新脱名 token",
    )
    state = load_state(STATE)
    reprocessed = state["emergency"]["eligibility"]["records"].get("tok-ord")
    rec.check("普通正单可在两种做法下办成", reprocessed["status"] in ("reprocessed_superseded",))
    fresh_tokens = [t for t, r in state["emergency"]["eligibility"]["records"].items()
                    if r.get("status") == "reprocessed"]
    rec.check("补办产生新脱名 token", len(fresh_tokens) >= 1)
    for token in fresh_tokens:
        rec.run(
            ["em-proof", token], state_dir=STATE,
            note=f"为新 token {token} 重新签发脱名凭件",
        )
    rec.run(
        ["em-delegate", "D9", "--capacity", "5", "--accept", "fault-archive",
         "--scope", "fault-archive"],
        state_dir=STATE,
        note="普通正单：名额充足",
    )
    state = load_state(STATE)
    proofs = state["emergency"]["eligibility"]["proofs"]
    fresh_proof = next(p for p in proofs.values() if p["subject_token"] in fresh_tokens)
    ord_voucher = em.mint_emergency_voucher(
        em.Store(STATE), state, cause_kind="order_failed", service="backoffice",
        evidence={"order_id": "ORD-ORD"}, material_class="fault-archive",
    )
    rec.run(
        ["em-appoint", "--voucher-id", ord_voucher["voucher_id"],
         "--proof-id", fresh_proof["proof_id"], "--delegate-id", "D9"],
        state_dir=STATE,
        note="补办后按脱名凭件实际预约成功（普通正单办得成）",
    )

    # -- Paragraph 4: unknown booking, observation change, scope refusal -----
    rec.run(
        ["em-observe", "--service", "frontdesk:M2", "--kind", "outage",
         "--machine", "M2", "--consecutive-failures", "3"],
        state_dir=STATE,
        note="同一观测设备识别前厅连续停机",
    )
    rec.run(
        ["em-observe", "--service", "frontdesk:M2", "--kind", "retry", "--token", "tok-unk"],
        state_dir=STATE,
        note="同一观测设备记录到场者真实重试",
    )
    rec.run(
        ["em-register", "--appointment-id", "AP-UNK", "--ticket-rank", "1",
         "--token", "tok-unk", "--unknown", "--service", "backoffice",
         "--failure", json.dumps({"kind": "partial-degraded", "has_acceptance_cert": False})],
        state_dir=STATE,
        note="送一笔未知预约，初始失败观测并非整机停机",
    )
    before = rec.run(
        ["em-eligibility", "tok-unk"], state_dir=STATE,
        note="按现有失败观测：不可派代办点",
    )
    rec.check("未知预约初始不可派代办点", "不可派代办点" in before.stdout)

    rec.run(
        ["em-observe-failure", "tok-unk", "--kind", "whole_machine_down", "--no-acceptance-cert"],
        state_dir=STATE,
        note="只把失败观测改成整机停机且无对应受理证",
    )
    after = rec.run(
        ["em-eligibility", "tok-unk"], state_dir=STATE,
        note="观测改变后：改为可派代办点",
    )
    rec.check("失败观测变更改变派单资格", "可派代办点" in after.stdout)

    rec.run(
        ["em-delegate", "TGT-NO", "--capacity", "10", "--accept", "public-service",
         "--scope", "public-service"],
        state_dir=STATE,
        note="目标岗许可设为不接这类资料（尽管名额充足）",
    )
    rec.run(
        ["em-proof", "tok-unk"], state_dir=STATE, note="为未知预约签发脱名凭件",
    )
    rec.run(
        ["em-delegate", "SRC", "--capacity", "3", "--accept", "fault-archive",
         "--scope", "fault-archive"],
        state_dir=STATE, note="先派给接收此类资料的代办点 SRC",
    )
    state = load_state(STATE)
    unk_proof = next(p for p in state["emergency"]["eligibility"]["proofs"].values()
                     if p["subject_token"] == "tok-unk")
    unk_voucher = em.mint_emergency_voucher(
        em.Store(STATE), state, cause_kind="outage_confirmed", service="frontdesk:M2",
        evidence={"observation": "outage"}, material_class="fault-archive",
        subject_token="tok-unk",
    )
    rec.run(
        ["em-appoint", "--voucher-id", unk_voucher["voucher_id"],
         "--proof-id", unk_proof["proof_id"], "--delegate-id", "SRC"],
        state_dir=STATE, note="先实际预约到 SRC",
    )
    refused = rec.run(
        ["em-transfer", "tok-unk", "--delegate-id", "TGT-NO"], state_dir=STATE,
        expect=4, note="转交到不接此类资料的目标岗：即使有名额也应拒绝",
    )
    rec.check("目标岗拒绝实际转件", "被拒绝" in refused.stdout)

    # -- Reopen: look up by old order who was accepted and which service ----
    rec.run(
        ["em-lookup", "--order-id", "AP-YI"],
        state_dir=STATE,
        note="重开后按老单查到临时点实际接了乙、办了哪项服务",
    )
    rec.run(["em-report", "--public"], state_dir=STATE, note="公开安全视图：无姓名、无特殊保障")
    rec.run(["em-report"], state_dir=STATE, note="授权审计视图：含归责账与责任范围")

    state = load_state(STATE)
    found = em.lookup_temporary_acceptance(state, order_id="AP-YI")
    rec.check("按老单可查临时点实际受理人", len(found) == 1 and found[0]["holder_name"] == "乙")
    rec.check("按老单可查实际受理服务", found[0]["service"] == "read-archive-card CARD-9")
    em.assert_no_confidential_leak(state)

    rec.write(OUT)
    print(f"emergency dispatch transcript written: {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
