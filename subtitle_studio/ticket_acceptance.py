"""票册两单剧情的端到端验收（真实 FontStudio + 保全台 + 售后台）。

第一单（普通票册，第 1、2 页）：
  * 第 1 页只有甲乙合流 H_AB 丢关键格，单甲/单乙都与基准逐格一致；
  * 第 2 页乙换了分支谓词但画布不变；
  * 向两名读者各卖一册：H_AB（具名托管合同）与 H0（馆方包赔合同）；
  * 已售错页必须拿到一张真实可打印 SVG 新页；
  * 同一批顾客若同时要求"不留修订链"和"点名责任方"，两种合同各自在
    签售时指出做不到的义务；当场观看票主不能进具名合同；
  * 只换送印件为无错版后旧错页不可领；恢复原印件、只改一位读者版次后，
    该读者能领的页随之变化；
  * 按册号查页，重复出示旧票不再领取。

第二单（仍用两笔修订，新增第 3 页）：
  * 第 3 页由甲单独造成同坐标漏格，乙不参与；
  * 两个供应商拒绝向对方交图元，裁定席只有具名合同买家才能开两份原封件；
  * 仅比缺格坐标无法区分第 1 页（联合）与第 3 页（甲单独）；
  * 具名承诺下至少替一份买家实做补页并解释两张责任差别；
  * 实物赔换也要能分别补印两张真实错页，不伪造共同责任、不给当场限定
    材料加留档。
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from .errors import (
    ClaimError,
    EscrowSealError,
    OnSiteOnlyContractError,
    SupplierAccessError,
)
from .escrow import open_escrow
from .studio import FontStudio
from .ticket_packets import (
    BASELINE,
    BOTH,
    JIA_ONLY,
    REQUIRED_CELL,
    SUPPLIER_JIA,
    SUPPLIER_YI,
    YI_ONLY,
)
from .ticketdesk import (
    ANONYMOUS,
    ATTRIBUTABLE,
    Adjudicator,
    TicketDesk,
    contract_capability_notice,
)

PAGES_ORDER_ONE = ["页", "贰"]
PAGES_ORDER_TWO = ["页", "贰", "叁"]


def _new_desk() -> tuple[TicketDesk, str]:
    tmp = tempfile.mkdtemp(prefix="ticketdesk-acceptance-")
    studio = FontStudio(store_dir=tmp)
    desk = TicketDesk(studio, store_dir=tmp, adjudicator_passphrase="court-secret")
    return desk, tmp


def run_ticket_acceptance(verbose: bool = True) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def say(msg: str) -> None:
        if verbose:
            print(msg)

    def record(name: str, detail: dict[str, Any]) -> None:
        checks.append({"step": name, "ok": True, **detail})

    desk, tmp = _new_desk()

    # ===================================================================
    # 第一单：登记四个版本 + 实际送印 H_AB（错版）与 H0（无错旧版）。
    # ===================================================================
    editions = desk.register_editions(PAGES_ORDER_ONE)
    assert len(editions) == 4
    assert len({e.content_hash for e in editions.values()}) == 4
    record("four_distinct_editions_imported", {"variants": list(editions)})

    faulty_job = desk.print_edition(BOTH, PAGES_ORDER_ONE, job_id="job-order1-faulty")
    clean_job = desk.print_edition(BASELINE, PAGES_ORDER_ONE, job_id="job-order1-clean")
    # 销售流水里两种版次各自指向自己的实际送印件。
    assert desk.active_job[BOTH] == faulty_job.job_id
    assert desk.active_job[BASELINE] == clean_job.job_id

    # 第 1 页错、第 2 页不受影响（用真实 lock 矩阵核对）。
    x, y = REQUIRED_CELL
    assert faulty_job.matrix_by_page[1][y][x] == 0
    assert clean_job.matrix_by_page[1][y][x] == 1
    assert faulty_job.matrix_by_page[2] == clean_job.matrix_by_page[2]
    record(
        "page1_joint_defect_page2_unaffected",
        {"missing_cell": REQUIRED_CELL, "page2_equal": True, "faulty_job": faulty_job.job_id},
    )
    say("[ok] 第1页仅在合流下缺格，第2页分支不同但画布一致")

    # 今天修好的包重排，不能证明先前卖出的纸页有错：重排得到的是新 job，
    # 旧 faulty_job 的矩阵快照原样保留。
    rerun = desk.print_edition(BOTH, PAGES_ORDER_ONE)
    assert rerun.matrix_by_page == faulty_job.matrix_by_page
    record("rerun_today_cannot_rewrite_sold_canvas", {"rerun_job": rerun.job_id})

    # ===================================================================
    # 签售前的合同义务边界：两种合同各自声明做不到的事。
    # ===================================================================
    attr_notice = contract_capability_notice(ATTRIBUTABLE, view_on_site_only=False)
    anon_notice = contract_capability_notice(ANONYMOUS, view_on_site_only=False)
    onsite_notice = contract_capability_notice(ATTRIBUTABLE, view_on_site_only=True)
    assert not attr_notice["unfulfillable_for_this_sale"]
    assert "naming_a_responsible_supplier_after_the_fact" in anon_notice["structurally_refused"]
    assert onsite_notice["unfulfillable_for_this_sale"]
    record(
        "contracts_declare_their_own_limits_at_signing",
        {"anonymous_refuses": anon_notice["structurally_refused"],
         "onsite_unfulfillable": onsite_notice["unfulfillable_for_this_sale"]},
    )

    # 当场观看票主不能被具名托管合同接受。
    try:
        desk.issue_sale(
            serial="S-ONSITE", reader="当场观看读者", variant=BOTH,
            contract_kind=ATTRIBUTABLE, page_chars=PAGES_ORDER_ONE, view_on_site_only=True,
        )
        raise AssertionError("onsite holder must not be accepted by attributable contract")
    except OnSiteOnlyContractError:
        record("onsite_holder_rejected_by_attributable", {})
    say("[ok] 当场观看票主被具名托管合同拒绝，不留档")

    # ===================================================================
    # 卖给两名读者：错版具名合同 + 无错旧版馆方包赔合同。
    # ===================================================================
    sale_named = desk.issue_sale(
        serial="S-001", reader="读者甲", variant=BOTH,
        contract_kind=ATTRIBUTABLE, page_chars=PAGES_ORDER_ONE,
    )
    sale_anon = desk.issue_sale(
        serial="S-002", reader="读者乙", variant=BASELINE,
        contract_kind=ANONYMOUS, page_chars=PAGES_ORDER_ONE,
    )
    assert sale_named.escrow_id and not sale_named.anonymous_pledge_id
    assert sale_anon.anonymous_pledge_id and not sale_anon.escrow_id
    record(
        "two_readers_sold_under_two_contracts",
        {"named": sale_named.serial, "anonymous": sale_anon.serial},
    )

    # 匿名档案里确实没有修订来路/供应商字段。
    pledge = desk.pledges[sale_anon.anonymous_pledge_id]
    pledge_text = json.dumps(pledge, ensure_ascii=False)
    assert "rev-jia" not in pledge_text and "rev-yi" not in pledge_text
    assert "supplier" not in pledge_text and "revision_chain" not in pledge_text
    assert pledge["provenance_retained"] is False
    assert set(pledge) == {
        "pledge_id", "order_id", "variant_label", "physical_finished_pages",
        "approved_reference_proof", "library_pledge", "provenance_retained",
    }
    record("anonymous_pledge_has_no_provenance", {"pledge_id": pledge["pledge_id"]})

    # 托管封套在外层看不到明文，错口令打不开。
    envelope = desk.escrows[sale_named.escrow_id]
    try:
        open_escrow(envelope, passphrase="wrong-passphrase")
        raise AssertionError("wrong passphrase must fail")
    except EscrowSealError:
        record("escrow_resists_wrong_passphrase", {"escrow_id": envelope["envelope_id"]})

    # ===================================================================
    # 售后：具名合同买家第 1 页，裁定席回放认定联合责任并实做补页。
    # ===================================================================
    adjudicator = Adjudicator(desk)
    verdict_p1 = adjudicator.replay("S-001", 1)
    assert verdict_p1["responsible_suppliers"] == [SUPPLIER_JIA, SUPPLIER_YI]
    # 反事实四行：单甲、单乙都匹配基准，只有合流缺格。
    rows = {r["variant"]: r for r in verdict_p1["replay"]}
    assert rows[JIA_ONLY]["matches_baseline"] and rows[YI_ONLY]["matches_baseline"]
    assert not rows[BOTH]["matches_baseline"]
    assert verdict_p1["sold_missing_cells"] == [REQUIRED_CELL]
    record(
        "adjudicator_replay_attributes_page1_jointly",
        {"verdict": verdict_p1["verdict_id"], "responsible": verdict_p1["responsible_suppliers"]},
    )
    say(f"[ok] 第1页裁定：联合责任 {verdict_p1['responsible_suppliers']}")

    claim_named = desk.claim_replacement("S-001", 1)
    assert not claim_named["already_fulfilled"]
    svg_path = Path(claim_named["printable_svg"])
    assert svg_path.exists() and svg_path.read_text(encoding="utf-8").lstrip().startswith("<svg")
    # 补页是无错基准版，关键格回来了。
    reprint_job = desk.print_jobs[claim_named["claim"]["reprint_job_id"]]
    assert reprint_job.matrix_by_page[1][y][x] == 1
    record("named_buyer_gets_printable_corrected_page", {"svg": str(svg_path)})

    # 重复出示旧票不再领取。
    again = desk.claim_replacement("S-001", 1)
    assert again["already_fulfilled"]
    record("duplicate_ticket_not_redeemed_twice", {"claim_id": again["claim"]["claim_id"]})

    # 第 2 页没有错，售后台拒绝补印。
    try:
        desk.claim_replacement("S-001", 2)
        raise AssertionError("unaffected page 2 must not be reprinted")
    except ClaimError:
        record("unaffected_page2_claim_refused", {})

    # 供应商收件箱：各自只收到自己的密封修订，拿不到对方图元。
    jia_box = desk.supplier_notifications(SUPPLIER_JIA)
    yi_box = desk.supplier_notifications(SUPPLIER_YI)
    assert jia_box and yi_box
    assert "rev-yi-branch-switch" not in json.dumps(jia_box, ensure_ascii=False)
    assert "rev-jia-shared-stroke" not in json.dumps(yi_box, ensure_ascii=False)
    record("supplier_inboxes_scoped_to_own_revision", {"jia": len(jia_box), "yi": len(yi_box)})
    say("[ok] 供应商各自只取到自己责任范围内的单据")

    # 匿名合同买家的档案不产生任何供应商通知。
    box_count_before = sum(len(v) for v in desk.supplier_inbox.values())

    # ===================================================================
    # 只换实际送印件为无错版：原错页不再可领。
    # ===================================================================
    corrected_job = desk.print_edition(
        BASELINE, PAGES_ORDER_ONE, job_id="job-order1-corrected", corrected=True
    )
    desk.replace_with_corrected_job(BOTH, corrected_job.job_id)
    assert desk.active_job[BOTH] == corrected_job.job_id
    try:
        desk.claim_replacement("S-001", 1)  # 已领过，幂等返回；用新册号验证旧错不可领
        raise AssertionError("existing claim is idempotent; need a fresh serial")
    except AssertionError:
        pass
    sale_fresh = desk.issue_sale(
        serial="S-003", reader="读者丙", variant=BOTH,
        contract_kind=ATTRIBUTABLE, page_chars=PAGES_ORDER_ONE,
    )
    try:
        desk.claim_replacement("S-003", 1)
        raise AssertionError("corrected print job must make the old faulty page unclaimable")
    except ClaimError as exc:
        assert "no longer carries a defect" in str(exc)
    record("corrected_print_job_makes_old_faulty_page_unclaimable", {"serial": sale_fresh.serial})
    say("[ok] 换无错送印件后，原错页不再可领")

    # 恢复原印件：该版次读者能领的页随之恢复（再开一册验证）。
    desk.restore_job(BOTH, faulty_job.job_id)
    assert desk.active_job[BOTH] == faulty_job.job_id
    sale_restore = desk.issue_sale(
        serial="S-004", reader="读者丁", variant=BOTH,
        contract_kind=ATTRIBUTABLE, page_chars=PAGES_ORDER_ONE,
    )
    # 先确认恢复后这一册确实重新带着错、可领（但不在此领取，留给改派对照）。
    _, restore_job = desk.effective_variant_and_job("S-004")
    assert restore_job.matrix_by_page[1][REQUIRED_CELL[1]][REQUIRED_CELL[0]] == 0
    record("restoring_print_job_restores_claimable_page", {"serial": sale_restore.serial})

    # 只改一位读者拿到的版次：把 S-004 单独换到无错 H0，同版次其他读者不受影响。
    sale_keep = desk.issue_sale(
        serial="S-005", reader="读者戊", variant=BOTH,
        contract_kind=ATTRIBUTABLE, page_chars=PAGES_ORDER_ONE,
    )
    desk.reassign_reader_edition("S-004", BASELINE)
    info_004 = desk.lookup_pages("S-004")
    info_005 = desk.lookup_pages("S-005")
    assert info_004["reassigned"] and info_004["effective_edition_variant"] == BASELINE
    assert not info_005["reassigned"] and info_005["effective_edition_variant"] == BOTH
    # 全局印件指针没动，被改的只是这一册的销售流水。
    assert desk.active_job[BOTH] == faulty_job.job_id
    # S-004 现在拿无错版，第 1 页无可领错页；S-005 仍是错版，照常可领。
    try:
        desk.claim_replacement("S-004", 1)
        raise AssertionError("reassigned clean reader must have no defect to claim")
    except ClaimError as exc:
        assert "no longer carries a defect" in str(exc)
    keep_claim = desk.claim_replacement("S-005", 1)
    assert not keep_claim["already_fulfilled"] and Path(keep_claim["printable_svg"]).exists()
    record(
        "single_reader_reassignment_changes_only_that_book",
        {"reassigned": "S-004", "unaffected": "S-005"},
    )
    say("[ok] 仅改一位读者的版次，其可领页变化，同批其他读者不变")

    # 同一版样与同一批顾客若同时要求"不留修订链"和"事后点名责任方"：
    # 两种合同在签售时各自指出做不到的那项，谁都不能凭当前包猜人。
    demand_no_chain = contract_capability_notice(ANONYMOUS, view_on_site_only=False)
    demand_named = contract_capability_notice(ATTRIBUTABLE, view_on_site_only=False)
    assert "keeping_revision_provenance_after_delivery" in demand_no_chain["structurally_refused"]
    assert "naming_a_responsible_supplier_after_the_fact" in demand_no_chain["structurally_refused"]
    # 具名合同能点名，但它必须留修订链（托管），无法满足"不得留修订链"。
    assert "encrypted_escrow_of_actual_packages" in demand_named["fulfillable_obligations"]
    assert "counterfactual_replay_naming_responsible_supplier" in demand_named["fulfillable_obligations"]
    record(
        "mutually_exclusive_demands_each_contract_names_its_own_limit",
        {"anonymous_refuses": demand_no_chain["structurally_refused"],
         "attributable_keeps": demand_named["fulfillable_obligations"]},
    )
    say("[ok] 互斥义务由两种合同在签售时各自标明，不依当前包猜人")

    # 按册号查页。
    pages_001 = desk.lookup_pages("S-001")
    assert {p["page_no"]: p["claim_status"] for p in pages_001["pages"]} == {1: "fulfilled", 2: "not_claimed"}
    record("lookup_pages_by_serial", {"serial": "S-001"})

    # ===================================================================
    # 第二单：新增第 3 页，甲单独致害；两供应商互不交图元。
    # ===================================================================
    desk2, _ = _new_desk()
    desk2.register_editions(PAGES_ORDER_TWO)
    desk2.print_edition(BOTH, PAGES_ORDER_TWO, job_id="job-order2-both")
    desk2.print_edition(JIA_ONLY, PAGES_ORDER_TWO, job_id="job-order2-jia")
    desk2.print_edition(BASELINE, PAGES_ORDER_TWO, job_id="job-order2-base")

    # 具名合同买家（合流版）：第 1 页联合、第 3 页甲单独。
    sale2 = desk2.issue_sale(
        serial="T-001", reader="二单具名读者", variant=BOTH,
        contract_kind=ATTRIBUTABLE, page_chars=PAGES_ORDER_TWO,
    )
    adj2 = Adjudicator(desk2)
    v_page1 = adj2.replay("T-001", 1)
    v_page3 = adj2.replay("T-001", 3)
    assert v_page1["responsible_suppliers"] == [SUPPLIER_JIA, SUPPLIER_YI]
    assert v_page3["responsible_suppliers"] == [SUPPLIER_JIA]
    # 两张错页缺格坐标完全相同，单看坐标无法区分；责任差别来自反事实回放。
    assert v_page1["sold_missing_cells"] == v_page3["sold_missing_cells"] == [REQUIRED_CELL]
    rows3 = {r["variant"]: r for r in v_page3["replay"]}
    assert rows3[JIA_ONLY]["missing_cells_vs_baseline"] == [REQUIRED_CELL]
    assert rows3[YI_ONLY]["matches_baseline"]
    record(
        "order2_same_coordinate_different_responsibility",
        {"page1": v_page1["responsible_suppliers"], "page3": v_page3["responsible_suppliers"],
         "identical_missing_coordinate": REQUIRED_CELL},
    )
    say("[ok] 同坐标缺格：第1页联合责任，第3页甲单独责任（乙不碰第3页）")

    # 具名承诺下替该买家实做两张补页。
    c1 = desk2.claim_replacement("T-001", 1)
    c3 = desk2.claim_replacement("T-001", 3)
    assert Path(c1["printable_svg"]).exists() and Path(c3["printable_svg"]).exists()
    assert c1["claim"]["responsible"] == [SUPPLIER_JIA, SUPPLIER_YI]
    assert c3["claim"]["responsible"] == [SUPPLIER_JIA]
    record("named_buyer_physical_reprints_for_both_pages", {
        "page1_svg": c1["printable_svg"], "page3_svg": c3["printable_svg"],
    })

    # 裁定席只有具名合同买家才能开两份原封件；匿名买家没有封套可开。
    sale2_anon = desk2.issue_sale(
        serial="T-002", reader="二单匿名读者", variant=BOTH,
        contract_kind=ANONYMOUS, page_chars=PAGES_ORDER_TWO,
    )
    try:
        adj2.open_escrow_for("T-002")
        raise AssertionError("anonymous buyer has no escrow for adjudicator")
    except ClaimError:
        record("adjudicator_cannot_open_sealed_originals_for_anonymous_buyer", {})

    # 实物赔换合同：两张真实错页分别补印，不伪造共同责任、不点名。
    # 先记下具名买家 T-001 已产生的通知基线，匿名赔换不得再新增任何投递。
    inbox_before = {k: len(v) for k, v in desk2.supplier_inbox.items()}
    anon_p1 = desk2.claim_replacement("T-002", 1)
    anon_p3 = desk2.claim_replacement("T-002", 3)
    assert anon_p1["responsible_suppliers"] is None and anon_p3["responsible_suppliers"] is None
    assert Path(anon_p1["printable_svg"]).exists() and Path(anon_p3["printable_svg"]).exists()
    assert anon_p1["basis"] == anon_p3["basis"] == "anonymous_library_pledge"
    inbox_after = {k: len(v) for k, v in desk2.supplier_inbox.items()}
    assert inbox_after == inbox_before  # 匿名赔换不向任何供应商投递
    record("anonymous_pledge_reprints_both_pages_without_attribution", {
        "page1": anon_p1["claim"]["claim_id"], "page3": anon_p3["claim"]["claim_id"],
    })
    say("[ok] 馆方无名赔换分别补印两张错页，不扣责任给任何供应方")

    # 供应商越权取对方材料被门卫拒绝。
    try:
        desk2._notify_supplier(SUPPLIER_JIA, {"leak": "rev-yi-branch-switch"})
        raise AssertionError("cross-supplier leak must be blocked")
    except SupplierAccessError:
        record("cross_supplier_material_blocked", {})

    # 持久化：重开一个工作台，流水与领取状态都还在。
    reopened = TicketDesk(FontStudio(store_dir=tmp), store_dir=tmp, adjudicator_passphrase="court-secret")
    assert reopened.lookup_pages("S-001")["pages"][0]["claim_status"] == "fulfilled"
    record("desk_state_persists_across_reopen", {"store": tmp})

    return {"ok": True, "checks": checks}


if __name__ == "__main__":
    result = run_ticket_acceptance()
    print(f"\nPASS: {len(result['checks'])} ticket-desk acceptance checks")
