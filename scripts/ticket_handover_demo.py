#!/usr/bin/env python3
"""读档票断电接班全场景回放，落一份事实性 Markdown 记录。

场景与题面一一对应：
  A. 甲（不记名/可转让）与乙（实名受托）两种合法申请分别重放；
     再模拟拿同内容另一件的人提出与乙一样的取件声明。
  B. 同一停电窗口一张订单重做两次：迟到核销消息在重办前后各到一次；
     只持原纸不能让两张有效票并存，消息不能改写原交事实。
  C. 掉电发生在“旧号已作废、新号未生成”之间，重开后续做不补第二张票。
  D. 从真实安装/开机/打印路径接入新卡；只改取件见证、只改受托范围；
     凭一条订单号在切换及重开后辨别原交、核销状态和实际新号。
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from museum_update import controller, tickets  # noqa: E402
from museum_update.errors import PowerCut  # noqa: E402
from museum_update.store import Store  # noqa: E402

TicketError = tickets.TicketError

PACKAGE = ROOT / "packages" / "gen6"
STATE_ROOT = ROOT / "state" / "ticket-handover"
OUT = ROOT / "records" / "ticket-handover-demo.md"

DIGEST_JIA = "sha256:archive-jia"
DIGEST_YI = "sha256:archive-yi"
DIGEST_DUP = "sha256:same-public-text-other-item"


class Transcript:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.checks: list[str] = []

    def h(self, level: int, text: str) -> None:
        self.lines.append("#" * level + " " + text)
        self.lines.append("")

    def p(self, text: str) -> None:
        self.lines.append(text)
        self.lines.append("")

    def code(self, data: object) -> None:
        self.lines.append("```json")
        self.lines.append(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True))
        self.lines.append("```")
        self.lines.append("")

    def check(self, desc: str, ok: bool) -> None:
        if not ok:
            raise AssertionError(desc)
        self.checks.append(desc)

    def expect_error(self, desc: str, fn, *args, **kwargs) -> str:
        try:
            fn(*args, **kwargs)
        except TicketError as exc:
            self.check(desc, True)
            self.p(f"预期拒绝：{exc}")
            return str(exc)
        raise AssertionError(f"应当被拒绝但没有: {desc}")

    def write(self, path: Path) -> None:
        parts = ["# 读档票断电接班全场景回放", ""]
        parts.append("本记录由 `scripts/ticket_handover_demo.py` 实际执行生成；所有结论取自持久状态。")
        parts.append("")
        parts.append("## 自动核对点")
        parts.append("")
        parts.extend(f"- ✅ {c}" for c in self.checks)
        parts.append("")
        parts.extend(self.lines)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(parts), encoding="utf-8")


def fresh_state(name: str) -> tuple[Store, dict]:
    state_dir = STATE_ROOT / name
    shutil.rmtree(state_dir, ignore_errors=True)
    store = Store(state_dir)
    state = controller.initialize_state(store, force=True, package_dir=PACKAGE)
    return store, state


def bearer_paper(store, state, oid, witness_secret):
    ticket = state["read_archive_tickets"][oid]["ticket"]
    return {"kind": "bearer_paper", "paper_secret": ticket["paper_secret"],
            "witness_secret": witness_secret}


def scenario_a(t: Transcript) -> None:
    t.h(2, "场景 A：同一停电窗口的甲、乙两单，与同内容另一件冒领")
    store, state = fresh_state("a-jia-yi")

    # 甲：不记名、可转让，购入时要求没人能事后按实名查出它。
    jia = tickets.open_ticket_order(
        store, state, "M2", archive_ref="ARC-JIA", content_digest=DIGEST_JIA,
        policy=tickets.BEARER, order_id="RA-JIA",
    )["order_id"]
    t.expect_error("不记名票拒绝留姓名", tickets.open_ticket_order,
                   store, state, "M2", archive_ref="X", content_digest=DIGEST_JIA,
                   policy=tickets.BEARER, holder="某甲")
    jia_ticket, jia_witness = tickets.print_ticket(store, state, jia), None
    _pk, jia_witness = tickets.record_pickup(store, state, jia, taken=True)
    t.p("甲票取走，生成不含姓名的自持交付见证：")
    t.code({"witness": _pk["witness"], "self_secret_only_returned_once": bool(jia_witness)})

    # 乙：实名认领、已许可受托留档，故障前真正取得票、之后遗失，仅补历史存根。
    yi = tickets.open_ticket_order(
        store, state, "M2", archive_ref="ARC-YI", content_digest=DIGEST_YI,
        policy=tickets.CUSTODIAN, holder="权利人乙", custodian_consent=True,
        order_id="RA-YI",
    )["order_id"]
    yi_ticket = tickets.print_ticket(store, state, yi)
    tickets.record_pickup(store, state, yi, taken=True)

    # 下班换槽，断电接班。
    materials = tickets.close_shift_for_handover(store, state, "M2")
    t.p("接班台接手材料（不含姓名）：")
    t.code(materials)
    t.check("接手材料包含甲、乙两单", len(materials) == 2)
    raw = json.loads(store.state_path.read_text(encoding="utf-8"))
    t.check("订单侧无任何姓名", "权利人乙" not in json.dumps(raw["read_archive_tickets"], ensure_ascii=False))
    t.check("姓名只在受托柜", "权利人乙" in json.dumps(raw["custodian_cabinet"], ensure_ascii=False))

    # 甲：实际持有人携已受让原纸到场——允许的那笔实际交接待查（换号）。
    jia_new = tickets.exchange_ticket(store, state, jia, claim=bearer_paper(store, state, jia, jia_witness))
    t.check("甲凭原纸+自持见证实际换得新票", jia_new["valid"] and jia_new["replaces"] == jia_ticket["ticket_no"])
    t.p("甲换号结果：")
    t.code(tickets.query_order(state, jia))

    # 乙：纸已遗失，仅补历史存根，不新增兑付权。
    yi_stub = tickets.issue_history_stub(
        store, state, yi, claim={"kind": "custodian_holder", "holder": "权利人乙"}
    )
    t.check("乙的历史存根不新增兑付权", yi_stub["grants_redemption"] is False)
    t.p("乙的历史存根：")
    t.code(yi_stub)

    # 乙可凭原号看到还缺什么（outlook 给出可领项/等待原因）。
    t.p("乙凭单号查询可办项：")
    t.code(tickets.holder_outlook(state, yi, {"kind": "custodian_holder", "holder": "权利人乙"}))

    # 冒领：拿同内容另一件，提出与乙一样的取件声明。
    impostor = {"kind": "content_only", "content_digest": DIGEST_DUP}
    t.expect_error("相同公开内容不能证明乙曾亲取（存根拒绝）",
                   tickets.issue_history_stub, store, state, yi, claim=impostor)
    t.expect_error("相同公开内容不能生成可重复兑付的票（换号拒绝）",
                   tickets.exchange_ticket, store, state, yi, claim=impostor)
    t.expect_error("对甲同样不能凭相同文字冒领",
                   tickets.issue_history_stub, store, state, jia, claim=impostor)
    t.check("冒领查询只能得到 must_wait",
            tickets.holder_outlook(state, yi, impostor)["outlook"] == "must_wait")


def scenario_b(t: Transcript) -> None:
    t.h(2, "场景 B：同一订单两次重做，迟到消息在重办前后各到一次")
    store, state = fresh_state("b-two-runs")
    oid = tickets.open_ticket_order(
        store, state, "M2", archive_ref="ARC-P", content_digest=DIGEST_JIA,
        policy=tickets.BEARER, order_id="RA-POWER",
    )["order_id"]
    ticket = tickets.print_ticket(store, state, oid)
    _pk, witness_secret = tickets.record_pickup(store, state, oid, taken=True)
    tickets.close_shift_for_handover(store, state, "M2")
    claim = bearer_paper(store, state, oid, witness_secret)

    # 第一次：持卡者已拿到纸、打印确认缺失、核销处未联通，却有合法取件见证。
    # 迟到核销消息在“重办之前”到达。
    tickets.receive_redeem_message(store, state, ticket["ticket_no"],
                                   result="redeemed", source_window="window-7")
    t.expect_error("旧号已在他窗核销：只持原纸不能换出第二张有效票",
                   tickets.exchange_ticket, store, state, oid, claim=claim)
    stub = tickets.issue_history_stub(store, state, oid, claim=claim)
    t.check("核销消息不改写原交事实", stub["pickup_fact"] == tickets.PICKUP_CONFIRMED)

    # 同一消息在“重办之后”再到一次：幂等，不翻转。
    before = tickets.query_order(state, oid)
    tickets.receive_redeem_message(store, state, ticket["ticket_no"],
                                   result="redeemed", source_window="window-7")
    after = tickets.query_order(state, oid)
    t.check("迟到消息重放幂等", before["redeem_state"] == after["redeem_state"]
            and after["redeem_event_count"] == 2)
    t.check("原交事实始终是 confirmed_taken",
            after["original_delivery_fact"] == tickets.PICKUP_CONFIRMED)
    t.p("消息重放后的订单视图：")
    t.code(after)

    # 第二次重做（新订单视角同一订单号的延续）：换号路径验证两张有效票永不并存。
    store2, state2 = fresh_state("b-two-runs-live")
    oid2 = tickets.open_ticket_order(
        store2, state2, "M2", archive_ref="ARC-P", content_digest=DIGEST_JIA,
        policy=tickets.BEARER, order_id="RA-POWER-2",
    )["order_id"]
    t0 = tickets.print_ticket(store2, state2, oid2)
    _p, w0 = tickets.record_pickup(store2, state2, oid2, taken=True)
    tickets.close_shift_for_handover(store2, state2, "M2")
    c0 = bearer_paper(store2, state2, oid2, w0)
    first = tickets.exchange_ticket(store2, state2, oid2, claim=c0)
    _p2, w1 = tickets.record_pickup(store2, state2, oid2, taken=True)
    rec = state2["read_archive_tickets"][oid2]
    c1 = {"kind": "bearer_paper", "paper_secret": rec["ticket"]["paper_secret"], "witness_secret": w1}
    second = tickets.exchange_ticket(store2, state2, oid2, claim=c1)
    view = tickets.query_order(state2, oid2)
    t.check("两次换号后只有当前一张有效票",
            view["current_ticket_valid"] and view["current_ticket_no"] == second["ticket_no"]
            and view["exchanged_from"] == first["ticket_no"])
    t.check("最早原号已在链底作废", view["exchanged_to"] == second["ticket_no"])
    t.p("两次重做后的订单视图：")
    t.code(view)


def scenario_c(t: Transcript) -> None:
    t.h(2, "场景 C：掉电在旧号作废与新号生成之间")
    store, state = fresh_state("c-void-power-cut")
    oid = tickets.open_ticket_order(
        store, state, "M2", archive_ref="ARC-C", content_digest=DIGEST_JIA,
        policy=tickets.BEARER, order_id="RA-CUT",
    )["order_id"]
    old = tickets.print_ticket(store, state, oid)
    _pk, witness_secret = tickets.record_pickup(store, state, oid, taken=True)
    tickets.close_shift_for_handover(store, state, "M2")
    claim = bearer_paper(store, state, oid, witness_secret)

    cut_phase = None
    try:
        tickets.exchange_ticket(store, state, oid, claim=claim, power_loss_after="voided")
    except PowerCut as cut:
        cut_phase = cut.phase
    t.check("掉电注入在 voided 阶段", cut_phase == "voided")

    # 重开：旧号已作废落盘，新号未生成。
    fresh = Store(store.root)
    state2 = fresh.load()
    rec = state2["read_archive_tickets"][oid]
    t.check("旧号已作废且无新号", rec["ticket"]["valid"] is False and rec["exchanged_to"] is None)
    resumed = tickets.resume_ticket_pending(fresh, state2)
    t.check("恢复后标记换号中断待续做", state2["read_archive_tickets"][oid]["exchange_interrupted"])
    t.code({"resumed": resumed, "query": tickets.query_order(state2, oid)})

    new_ticket = tickets.exchange_ticket(fresh, state2, oid, claim=claim)
    view = tickets.query_order(fresh.load(), oid)
    t.check("续做后新票有效且顶替旧号",
            view["current_ticket_no"] == new_ticket["ticket_no"]
            and view["exchanged_from"] == old["ticket_no"]
            and view["current_ticket_valid"])
    t.p("续做完成：")
    t.code(view)


def scenario_d(t: Transcript) -> None:
    t.h(2, "场景 D：真实安装/开机/打印路径，与见证、受托范围的单点修改")
    store, state = fresh_state("d-real-path")

    # M2 走真实安装单升级到第六代，新卡必须落在 b 槽 gen6 打印路径。
    controller.install_order(store, state, {
        "order_id": "TICKET-M2", "package_order_id": "ORD-G6-001",
        "machine": "M2", "package": str(PACKAGE), "target_slot": "b",
    })
    controller.boot_machine(store, state, "M2", "pass")
    state = store.load()

    oid = tickets.open_ticket_order(
        store, state, "M2", archive_ref="ARC-D", content_digest=DIGEST_YI,
        policy=tickets.CUSTODIAN, holder="权利人丁", custodian_consent=True,
        order_id="RA-D",
    )["order_id"]
    ticket = tickets.print_ticket(store, state, oid)
    tickets.record_pickup(store, state, oid, taken=True)
    t.check("新票落在真实现役 b 槽第6代", ticket["slot"] == "b" and ticket["generation"] == 6)

    # 固定持卡人，只把当次取件从见证确知改为未知：原交认定随之变。
    tickets.amend_pickup_evidence(store, state, oid, witness_known=False)
    view_unknown = tickets.query_order(state, oid)
    t.check("见证改未知后原交认定=unknown",
            view_unknown["original_delivery_fact"] == tickets.PICKUP_UNKNOWN)
    t.expect_error("见证未知时受托主张也不能补件",
                   tickets.issue_history_stub, store, state, oid,
                   claim={"kind": "custodian_holder", "holder": "权利人丁"})

    # 恢复整个取件证据，再只改来办者受托范围。
    tickets.amend_pickup_evidence(store, state, oid, witness_known=True, taken=True)
    t.check("证据恢复后原交认定恢复",
            tickets.query_order(state, oid)["original_delivery_fact"] == tickets.PICKUP_CONFIRMED)

    release_before = tickets.window_content_release(
        state, oid, {"kind": "custodian_holder", "holder": "权利人丁"})
    tickets.amend_custodian_scope(store, state, oid, consent=False)
    release_after = tickets.window_content_release(
        state, oid, {"kind": "custodian_holder", "holder": "权利人丁"})
    t.check("许可有效时窗口可出内容", release_before["release_printed_content"] is True)
    t.check("只改受托范围后窗口不得向他出打印内容",
            release_after["release_printed_content"] is False)
    t.expect_error("受托范围收回后存根也被拒",
                   tickets.issue_history_stub, store, state, oid,
                   claim={"kind": "custodian_holder", "holder": "权利人丁"})
    tickets.amend_custodian_scope(store, state, oid, consent=True)

    # 下班、断电重开后，凭一条订单号辨别三件事。
    tickets.close_shift_for_handover(store, state, "M2")
    tickets.resume_ticket_pending(store, state)
    final_view = tickets.query_order(store.load(), oid)
    t.check("重开后可辨别原交/核销/新号三项",
            final_view["original_delivery_fact"] == tickets.PICKUP_CONFIRMED
            and final_view["redeem_state"] == "unredeemed"
            and final_view["current_ticket_no"] == ticket["ticket_no"])
    t.check("任何查询入口都不回显姓名", final_view["holder_name_visible"] is False)
    t.p("最终订单视图：")
    t.code(final_view)


def main() -> int:
    t = Transcript()
    scenario_a(t)
    scenario_b(t)
    scenario_c(t)
    scenario_d(t)
    t.write(OUT)
    print(f"ticket handover transcript written: {OUT}")
    print(f"checks: {len(t.checks)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
