"""学籍误并拆分剧情（所选制度：持卡器具名见证封存）。

剧情与题目逐项对应：

1. 同名学员甲（A 校）、乙（B 校）被登记处误并在同一条校际关联上，
   两台真实卡其实分别绑在两人各自的持卡器上；今天订正并办技能档案拆分。
2. 旧工序带四类绑定（台次席位 / 当班私有持有人证明 / 检查点摘要 / 旧混合关联），
   初始归属只能到混合关联，旧关联号不决定自然人。
3. 每步操作时由在场持卡器封存具名见证；见证平时不可读，仅在拆分申诉案件受理期间可开启。
4. 构造两步工序：第一步确为甲所做；第二步旧记录只认到混合关联，封存库中存在
   分别具名甲、乙的竞争见证，由认定席在不同主张下比对。
5. 认定结论的四种状态与题目给出的判定一一对应，并断言整项资格不能同时授两人。
6. 复做走正常入口（重新取号、重新示证），复做记录入分校派送；换卡不自动继承旧工序。
7. 另立一次新拆分申请（复核），从两校各自的正常导出核对实际入档和补做记录。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .identity import HolderDevice
from .lab import Lab
from .split import AssessmentSeat, TWO_STEP_CONTRACT
from .store import canonical_digest, new_id, utc_now

PERSON_JIA = "person_jia"
PERSON_YI = "person_yi"
COURSE_ID = TWO_STEP_CONTRACT["course_id"]
STEP_REFS = ["step_0", "step_1"]


def _digest(sample: dict[str, Any]) -> str:
    return canonical_digest(sample)


def _real_chain_from_bench(sample: dict[str, Any]) -> dict[str, Any]:
    """根据台次真实样件读数重建每一步收尾摘要与前置摘要。"""
    checkpoints = []
    prev_hash: str | None = None
    # 逐张读数回放：每一步的收尾就是把 readings 截断到该步后的样件摘要。
    for idx in range(len(sample["readings"])):
        partial = {
            "sample_code": sample["sample_code"],
            "status": "in_progress",
            "next_step": idx + 1,
            "accumulator": sum(r["reading"] for r in sample["readings"][: idx + 1]),
            "readings": sample["readings"][: idx + 1],
        }
        checkpoints.append(
            {
                "step_index": idx,
                "sample_code": sample["sample_code"],
                "checkpoint_hash": canonical_digest(partial),
                "prev_checkpoint_hash": prev_hash,
            }
        )
        prev_hash = canonical_digest(partial)
    return {"course_id": COURSE_ID, "checkpoints": checkpoints}


def _assert_statement_is_standalone(statement: dict[str, Any]) -> None:
    """单交件不得含姓名、学号、卡号、学校号、持卡器号或两校名册。"""
    # 按字段名/取值精确核对，避免子串误伤（如 sample_code 里的 "name"）。
    forbidden_keys = {"name", "student_local_id", "school_id", "holder_id", "card_id"}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in forbidden_keys:
                    raise AssertionError(f"单交认定席的归属说明包含禁止字段：{key}")
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, str):
            for marker in ("school_a", "school_b", "holder_", "card_", "张伟"):
                if marker in node:
                    raise AssertionError(f"单交认定席的归属说明包含禁止取值：{node}")

    walk(statement)


def _assert_school_privacy(lab: Lab) -> None:
    """分校派送节里不得出现另一校学籍、卡号或另一自然人句柄。

    学校自己的发证记录（含本校卡号）本来就合法，因此只扫描拆分派送节，
    而不是整份导出。
    """
    a_export = json.loads(
        (lab.root / "exports" / "school_a_export.json").read_text(encoding="utf-8")
    )
    b_export = json.loads(
        (lab.root / "exports" / "school_b_export.json").read_text(encoding="utf-8")
    )
    a_split = json.dumps(a_export["skill_archive_split"], ensure_ascii=False)
    b_split = json.dumps(b_export["skill_archive_split"], ensure_ascii=False)
    for marker in ["school_b", "B-", "card_", PERSON_YI]:
        if marker in a_split:
            raise AssertionError(f"A 校拆分派送夹带另一校/另一人标记：{marker}")
    for marker in ["school_a", "A-", "card_", PERSON_JIA]:
        if marker in b_split:
            raise AssertionError(f"B 校拆分派送夹带另一校/另一人标记：{marker}")
    # 两校各自只看到自己的派送箱，且不会收到整份两校人员对照名单。
    if a_export["skill_archive_split"]["school_id"] != "school_a":
        raise AssertionError("A 校导出派送箱归属错误")
    if b_export["skill_archive_split"]["school_id"] != "school_b":
        raise AssertionError("B 校导出派送箱归属错误")


def run_split_scenario(
    root: str | Path,
    *,
    reset: bool = True,
    log=lambda _: None,
) -> dict[str, Any]:
    log("\n=== 学籍误并拆分场景（制度：持卡器具名见证封存） ===")
    lab = Lab.create(root, mode="registry", reset=reset)
    office = lab.split_office
    vault = office.vault

    # ---------- 1. 两名自然人、两张分属两校的真卡、各持一台持卡器 ----------
    holder_jia = HolderDevice.create(lab.root, label="person-jia")
    holder_yi = HolderDevice.create(lab.root, label="person-yi")
    card_jia = lab.graduate(
        "school_a", "A-2001", "张伟", holder=holder_jia,
        course="联轴样件实操", idempotency_key="A-2001:coupling",
    )
    card_yi = lab.graduate(
        "school_b", "B-3001", "张伟", holder=holder_yi,
        course="联轴样件实操", idempotency_key="B-3001:coupling",
    )

    # ---------- 2. 登记处误并：两张异主卡被见证成同一条校际关联 ----------
    mixed_link = lab.registry.witness_link(card_jia, card_yi)
    link_id = mixed_link["link_id"]
    mixed_ids = [card_jia["card_id"], card_yi["card_id"]]
    if lab.registry.find_by_account("school_a", "A-2001")["link_id"] != link_id:
        raise AssertionError("误并关联应可按学籍账号查到")
    log(f"[0] 误并关联 {link_id} 建立：{mixed_ids} 被错记为同一人")

    # ---------- 3. 旧台次：两步工序；第 1 步确为甲，第 2 步只认到混合关联 ----------
    nonce = lab.bench_a.create_challenge("open")
    bundle = lab.registry.issue_bundle(link_id, mixed_ids, bench_id="bench_a", nonce=nonce)
    seat, token = lab.bench_a.open_seat(
        bundle,
        resolve_card=lab.resolve_card,
        verify_identity=lab.verify_identity,
        receipt_book=lab.receipt_book,
    )
    lab.bench_a.start_operation(token, sample_code="coupling-sample-X")
    historical_operation_id = lab.bench_a.read_state()["seats"][seat["seat_id"]][
        "operation"
    ]["operation_id"]

    # 当班签发的私有持有人证明（到场即签，作为旧工序的第二类绑定）。
    duty_proof_0 = holder_jia.issue_presence_proof(
        bench_id="bench_a", nonce=lab.bench_a.create_challenge("duty"), oracle=lab.oracle
    )
    event0, _ = lab.bench_a.operate_next(token)
    sample_after_0 = lab.bench_a.read_state()["seats"][seat["seat_id"]]["operation"]["sample"]
    post0 = _digest(sample_after_0)

    duty_proof_1 = holder_yi.issue_presence_proof(
        bench_id="bench_a", nonce=lab.bench_a.create_challenge("duty"), oracle=lab.oracle
    )
    event1, _ = lab.bench_a.operate_next(token)
    sample_after_1 = lab.bench_a.read_state()["seats"][seat["seat_id"]]["operation"]["sample"]
    post1 = _digest(sample_after_1)
    # 样件两步已做完但操作仍处进行中；先真实中断再放弃退席，符合席位状态机。
    lab.bench_a.interrupt_operation(token, "历史台次封存归档")
    lab.bench_a.exit_seat(token, lab.receipt_book, abandon_interrupted=True)

    # ---------- 4. 操作当时封存具名见证（平时不可读，仅案件内可开启） ----------
    # 第一步：甲本人持卡器封存。
    w_jia_s0 = vault.seal(
        holder=holder_jia, step_ref=STEP_REFS[0], bench_id="bench_a",
        sample_code="coupling-sample-X", step_index=0, checkpoint_hash=post0,
    )
    # 第二步：旧记录只认到混合关联；封存库中分别存在具名甲、乙的竞争见证，
    # 用于演示归属主张改变时认定席如何改判（两份封记都未开启前都不影响入档）。
    w_jia_s1 = vault.seal(
        holder=holder_jia, step_ref=STEP_REFS[1], bench_id="bench_a",
        sample_code="coupling-sample-X", step_index=1, checkpoint_hash=post1,
    )
    w_yi_s1 = vault.seal(
        holder=holder_yi, step_ref=STEP_REFS[1], bench_id="bench_a",
        sample_code="coupling-sample-X", step_index=1, checkpoint_hash=post1,
    )
    # 封存清单不含人名；案件未受理前开启必须被拒绝。
    if any("holder_id" in json.dumps(item) for item in vault.sealed_listing()):
        raise AssertionError("封存清单不得暴露具名内容")
    fake_case = new_id("case")
    denied_before_case = False
    try:
        vault.open(w_jia_s0, fake_case)
    except Exception:
        denied_before_case = True
    if not denied_before_case:
        raise AssertionError("拆分申诉受理前不得开启具名见证")
    log("[1] 两道工序的具名见证已封存；受理前任一信封都无法开启")

    # ---------- 5. 正常入口提交拆分申请：订正关联，但旧工序仍只认混合关联 ----------
    persons_decl = [
        {
            "person_id": PERSON_JIA, "holder_id": holder_jia.holder_id,
            "school_id": "school_a", "student_local_id": "A-2001",
            "card_id": card_jia["card_id"],
        },
        {
            "person_id": PERSON_YI, "holder_id": holder_yi.holder_id,
            "school_id": "school_b", "student_local_id": "B-3001",
            "card_id": card_yi["card_id"],
        },
    ]
    case = office.open_application(
        mixed_link=mixed_link, persons=persons_decl, registry=lab.registry
    )
    case_id = case["case_id"]
    if lab.registry.store.read()["links"][link_id]["status"] != "split":
        raise AssertionError("拆分受理后旧关联应置为 split 且历史保留")
    if lab.registry.find_by_account("school_a", "A-2001") is not None:
        raise AssertionError("拆分后学籍账号到旧关联的当前索引应解除")

    # 四类绑定原样入档，初始归属都是 mixed_link（自然人空缺）。
    office.import_historical_step(
        case_id, step_ref=STEP_REFS[0], course_id=COURSE_ID, step_index=0,
        session_ref=seat["seat_id"], bench_id="bench_a", seat_id=seat["seat_id"],
        operation_id=historical_operation_id, card_ids_at_time=mixed_ids,
        on_duty_proof_ids=[duty_proof_0["proof_id"]], legacy_link_id=link_id,
        sample_code="coupling-sample-X", checkpoint_hash=post0, prev_checkpoint_hash=None,
    )
    office.import_historical_step(
        case_id, step_ref=STEP_REFS[1], course_id=COURSE_ID, step_index=1,
        session_ref=seat["seat_id"], bench_id="bench_a", seat_id=seat["seat_id"],
        operation_id=historical_operation_id, card_ids_at_time=mixed_ids,
        on_duty_proof_ids=[duty_proof_1["proof_id"]], legacy_link_id=link_id,
        sample_code="coupling-sample-X", checkpoint_hash=post1, prev_checkpoint_hash=post0,
    )
    for ref in STEP_REFS:
        if office.get_step(ref)["attribution"]["basis"] != "mixed_link":
            raise AssertionError("未开启见证前，旧工序只能认到混合关联")
    log("[2] 拆分申请受理，旧关联置 split；两条旧工序四类绑定入档，自然人暂缺")

    real_chain = _real_chain_from_bench(sample_after_1)
    assessor = AssessmentSeat("assessment_seat", TWO_STEP_CONTRACT, receipt_book=lab.receipt_book)
    statement = office.statement_for_assessor(case_id, COURSE_ID)
    _assert_statement_is_standalone(statement)

    # ---------- 6a. 补第二步归属甲的证据：首尾相接，甲获整项 ----------
    office.apply_witness(case_id, STEP_REFS[0], w_jia_s0)
    office.apply_witness(case_id, STEP_REFS[1], w_jia_s1)
    statement = office.statement_for_assessor(case_id, COURSE_ID)
    _assert_statement_is_standalone(statement)
    decision_a = assessor.adjudicate(statement, real_chain, [PERSON_JIA, PERSON_YI])
    if decision_a[PERSON_JIA]["outcome"] != "grant_full":
        raise AssertionError("两步均归甲且检查点首尾相接，应授整项")
    if decision_a[PERSON_YI]["outcome"] != "redo_required" or decision_a[PERSON_YI]["redo_steps"] != [0, 1]:
        raise AssertionError("乙没有任何本人工序，应要求两道复做")
    log("[3a] 第二步见证归甲：甲 grant_full，乙 redo_required[0,1]")

    # ---------- 6b. 只改第二步归乙：两人各记一步，均不获整项 ----------
    office.apply_witness(case_id, STEP_REFS[1], w_yi_s1)
    step1 = office.get_step(STEP_REFS[1])
    if step1["attribution"]["person_id"] != PERSON_YI:
        raise AssertionError("新见证应取代旧归属，当前归乙")
    if len(step1["attribution_history"]) != 3:
        raise AssertionError("归属变更必须保留全部历史版本")
    statement = office.statement_for_assessor(case_id, COURSE_ID)
    decision_b = assessor.adjudicate(statement, real_chain, [PERSON_JIA, PERSON_YI])
    if decision_b[PERSON_JIA]["outcome"] != "partial_segment" or decision_b[PERSON_JIA]["recognized_steps"] != [0]:
        raise AssertionError("甲只保留第一步，应 partial_segment")
    if decision_b[PERSON_YI]["outcome"] != "partial_segment" or decision_b[PERSON_YI]["recognized_steps"] != [1]:
        raise AssertionError("乙只记第二步，应 partial_segment")
    if any(d["outcome"] == "grant_full" for d in decision_b.values()):
        raise AssertionError("两人各一步时不得授整项")
    log("[3b] 第二步改归乙：两人各 partial_segment，均未获整项")

    # ---------- 6c. 恢复两步归甲，但第二步前置摘要改指别件 ----------
    office.apply_witness(case_id, STEP_REFS[1], w_jia_s1)
    foreign_sample = {
        "sample_code": "coupling-sample-OTHER",
        "status": "in_progress",
        "next_step": 1,
        "accumulator": 999,
        "readings": [{"step_index": 0, "code": "inspect", "title": "别件", "reading": 999,
                      "at": utc_now()}],
    }
    foreign_prev = canonical_digest(foreign_sample)
    office.tamper_prev_checkpoint_for_demo(case_id, STEP_REFS[1], foreign_prev)
    # 认定席始终拿台次地面真值链条核对；归属说明里的前置摘要与之不符即判断裂，
    # 而不是按被篡改的记录重新构造“真值”。
    statement = office.statement_for_assessor(case_id, COURSE_ID)
    decision_c = assessor.adjudicate(statement, real_chain, [PERSON_JIA, PERSON_YI])
    if decision_c[PERSON_JIA]["recognized_steps"] != [0, 1]:
        raise AssertionError("甲仍保留两条本人操作记录")
    if decision_c[PERSON_JIA]["chain_ok"]:
        raise AssertionError("前置摘要改指别件后检查点衔接必须判为断裂")
    if 1 not in decision_c[PERSON_JIA]["redo_steps"]:
        raise AssertionError("前置摘要指向别件，原样件课程须复做断裂工序后重新接续")
    if decision_c[PERSON_JIA]["outcome"] != "partial_segment":
        raise AssertionError("本人记录保留但整项不成立，应只承认一段并安排复做")
    log("[3c] 前置摘要改指别件：甲保留两条记录，但链条断裂，须复做第 2 步")

    # ---------- 6d. 复做走正常入口：重新取号、重新示证，复做后重新接续 ----------
    order = office.order_redo(
        case_id, PERSON_JIA, [1], "原样件第二步前置摘要改指别件，检查点衔接断裂"
    )
    redo_nonce = assessor.create_challenge()
    redo_ticket = holder_jia.issue_presence_proof(
        bench_id="assessment_seat", nonce=redo_nonce, oracle=lab.oracle
    )
    if not assessor.verify_presence(redo_ticket, redo_nonce, lab.oracle):
        raise AssertionError("复做必须在正常入口重新示证且一次性有效")
    # 复做回到原样件 X 的真实衔接：前置仍是第一步真实收尾 post0。
    completion = office.file_redo_completion(
        case_id=case_id, redo_order_id=order["redo_order_id"], person_id=PERSON_JIA,
        step_index=1, course_id=COURSE_ID, sample_code="coupling-sample-X",
        checkpoint_hash=post1, prev_checkpoint_hash=post0,
        presence_proof_id=redo_ticket["proof_id"],
    )
    statement = office.statement_for_assessor(case_id, COURSE_ID)
    decision_d = assessor.adjudicate(statement, real_chain, [PERSON_JIA, PERSON_YI])
    if decision_d[PERSON_JIA]["outcome"] != "grant_full":
        raise AssertionError("复做补齐并与真实链条吻合后，应重新接续并授整项")
    if decision_d[PERSON_JIA]["reconnected_steps"] != [1]:
        raise AssertionError("应记录第二步经复做重新接续")
    log("[3d] 正常入口复做第 2 步后链条恢复，甲重新获整项；复做回单入 A 校派送")

    # ---------- 7. 换卡不把旧工序自动记到新卡 ----------
    new_jia_card = lab.reissue_card(card_jia["card_id"], holder=holder_jia)
    for ref in STEP_REFS:
        bound = office.get_step(ref)["bindings"]["cards_at_time"]
        if new_jia_card["card_id"] in bound:
            raise AssertionError("事后换卡不得改写旧工序当时绑定的卡号")
    if card_jia["card_id"] not in office.get_step(STEP_REFS[0])["bindings"]["cards_at_time"]:
        raise AssertionError("旧工序必须保留操作当时的旧卡绑定")
    log("[4] 甲换卡后，两条旧工序仍绑定旧卡；新卡不自动继承历史工序")

    # ---------- 8. 结案后封存库关闭，信封不可再开启 ----------
    office.close_case(case_id)
    reopen_denied = False
    try:
        vault.open(w_yi_s1, case_id)
    except Exception:
        reopen_denied = True
    if not reopen_denied:
        raise AssertionError("案件结案后具名见证必须不可再开启")

    # ---------- 9. 另立一次新拆分申请（复核），从两校正常导出核对 ----------
    current_link = lab.registry.store.read()["links"][link_id]
    review_case = office.open_application(
        mixed_link=current_link, persons=persons_decl, registry=lab.registry,
        related_case_id=case_id,
    )
    if review_case["correction"] != "review_only":
        raise AssertionError("复核申请不得再次订正已 split 的关联")
    office.close_case(review_case["case_id"])
    lab.export_schools(lab.root / "exports")

    a_export = json.loads((lab.root / "exports" / "school_a_export.json").read_text(encoding="utf-8"))
    b_export = json.loads((lab.root / "exports" / "school_b_export.json").read_text(encoding="utf-8"))
    a_kinds = {f["kind"] for f in a_export["skill_archive_split"]["filings"]}
    b_kinds = {f["kind"] for f in b_export["skill_archive_split"]["filings"]}
    if "redo_completion" not in a_kinds or "redo_order" not in a_kinds:
        raise AssertionError("A 校正常导出应含甲的复做派工与补做记录")
    if "redo_completion" in b_kinds:
        raise AssertionError("B 校导出不得包含甲（另一校人员）的补做记录")
    _assert_school_privacy(lab)
    log("[5] 新拆分申请仅复核；两校各自正常导出，入档/补做记录按校隔离，无跨校名单")

    # 公开回单不得出现任何可追踪身份/行程的标记。
    public_text = "\n".join(
        json.dumps(r, ensure_ascii=False, sort_keys=True) for r in lab.receipt_book.all()
    )
    for marker in ["张伟", "A-2001", "B-3001", link_id, holder_jia.holder_id, holder_yi.holder_id,
                   PERSON_JIA, PERSON_YI, "bench_a", "assessment_seat"]:
        if marker in public_text:
            raise AssertionError(f"公开回单包含可追踪标记：{marker}")

    return {
        "lab": lab,
        "case_id": case_id,
        "review_case_id": review_case["case_id"],
        "decisions": {
            "a_jia_full": decision_a,
            "b_each_one_step": decision_b,
            "c_chain_broken": decision_c,
            "d_reconnected": decision_d,
        },
        "witness_ids": [w_jia_s0, w_jia_s1, w_yi_s1],
        "redo_completion_id": completion["redo_completion_id"],
        "new_jia_card_id": new_jia_card["card_id"],
    }
