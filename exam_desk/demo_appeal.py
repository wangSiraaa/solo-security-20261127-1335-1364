"""Walkthrough: submission receipt + single-question local re-evaluation.

A two-question mock exam (练春):
  * Q1 formal answer is ordinary text;
  * Q2 has a *draft* page 南桥 and a *formal* page 北桥 (same length, 2 chars).
The grader mistakenly scores the *old draft* 南桥 and gives 1; the rule says the
formal 北桥 is worth 2.

Run:
    python -m exam_desk.demo_appeal
    python -m exam_desk.demo_appeal --json
"""
from __future__ import annotations

import argparse
import json
from typing import Any

from .appeal import (
    ArbitrationDesk,
    CustodianDesk,
    DraftBook,
    ExamRoom,
    ExamVenue,
    GradingDesk,
    OrdinaryEntrance,
    version_id,
)
from .loader import (
    build_desk,
    load_paper,
    load_presenters,
    load_proofs,
    load_request,
    load_requests,
)
from .model import AnswerView, IssuerKind, Right, SingleUseIssuanceRequest

Q1_TEXT = "第一题的正式作答"
Q2_DRAFT = "南桥"
Q2_FORMAL = "北桥"


def _rule(question: int, text: str) -> int:
    # The published rule: the formal 北桥 is worth 2; anything else on Q2 is 1.
    if question == 2:
        return 2 if text == Q2_FORMAL else 1
    return 0


def _hr(title: str) -> None:
    print("\n" + "=" * 70)
    print(title)
    print("=" * 70)


def run(as_json: bool = False) -> dict[str, Any]:
    paper = load_paper()
    presenters = load_presenters()
    proofs = load_proofs()
    desk, issuer, publisher, _ = build_desk(
        IssuerKind.SINGLE_USE, proofs=proofs, presenters=presenters
    )

    custodian = CustodianDesk()
    room = ExamRoom(paper, room="南一", custodian=custodian)
    venue = ExamVenue(desk, room)
    grading = GradingDesk()
    arbiter = ArbitrationDesk(room, custodian, grading, _rule)
    entrance = OrdinaryEntrance()

    trace: dict[str, Any] = {"exam": paper.exam, "room": "南一"}

    # ---- 1. qualification + draft pages + ONE formal confirmation -------- #
    req = load_request(load_requests()[0])
    session = venue.check_in(req)

    drafts = DraftBook()
    drafts.write(1, Q1_TEXT)            # Q1: one page suffices
    drafts.write(2, Q2_DRAFT)           # Q2 earlier page = old draft 南桥
    drafts.write(2, Q2_FORMAL)          # Q2 latest page = formal 北桥

    proof = issuer.issue(
        SingleUseIssuanceRequest(
            alias=req.alias, room=req.room, right=Right.QUESTION_VIEW,
            reader=req.reader, item="AQ",
        )
    )
    receipt = venue.confirm(
        session, drafts, presenter_id=req.reader,
        requested=[Right.QUESTION_VIEW], proofs=[proof],
    )
    trace["receipt"] = receipt.to_dict()
    trace["draft_versions"] = {
        "q1": drafts.versions(1),
        "q2": drafts.versions(2),
    }
    trace["submission_count"] = room.submission_count

    if not as_json:
        _hr("一、本场资格 + 若干草稿页 + 一次正式交卷")
        print(f"考试 {paper.exam} / 考场 南一 / 别名 {req.alias}（无姓名、无理由）")
        print(f"第1题草稿页：{Q1_TEXT!r}")
        print(f"第2题草稿页：{drafts.pages[2]!r}   （旧稿 {Q2_DRAFT}，正式稿 {Q2_FORMAL}）")
        print(f"正式交卷收据：{receipt.receipt_id}（考生离场只带这一张收据）")
        print(f"本场交卷次数：{room.submission_count}（此后不可再制造第二份）")
        print(f"保管席按题封存：{custodian.sealed_questions(receipt.receipt_id)}")

    # ---- 2. terminal width is independent of the submission -------------- #
    r1_packet = venue.present(session, "r1")            # width 4 (original)
    r1_narrow = venue.present(session, "r1", width=3)   # same terminal, width 3
    trace["terminal"] = {
        "r1_width4_q2_pages": [
            p.text for p in r1_packet.pages_for_question(2)
        ],
        "r1_width3_q2_pages": [
            p.text for p in r1_narrow.pages_for_question(2)
        ],
    }
    if not as_json:
        _hr("二、原终端换一个页面宽度再交卷（不重验凭据、不产生第二份交卷）")
        print(f"原终端 r1 每页 4 字符，第2题页：{trace['terminal']['r1_width4_q2_pages']}")
        print(f"同一终端 r1 改成每页 3 字符，第2题页："
              f"{trace['terminal']['r1_width3_q2_pages']}")
        print(f"交卷次数仍为：{room.submission_count}")

    # ---- 3. grader binds Q2 score to the OLD draft ----------------------- #
    grading.record(
        receipt_id=receipt.receipt_id, question=1,
        answer=AnswerView(1, version_id(Q1_TEXT), Q1_TEXT), score=3,
    )
    old_q2 = AnswerView(2, version_id(Q2_DRAFT), Q2_DRAFT)
    grading.record(
        receipt_id=receipt.receipt_id, question=2,
        answer=old_q2, score=1,
    )
    trace["transcript_before"] = grading.transcript(receipt.receipt_id)
    if not as_json:
        _hr("三、阅卷席独立记分：第2题误绑旧稿 南桥 → 1 分")
        print("成绩单（复评前）：")
        for row in trace["transcript_before"]["questions"]:
            f = row["final"]
            print(f"  第{row['question']}题  版本 {f['version']}  分数 {f['score']}"
                  f"  作答 {f['scored_text']!r}")

    # ---- 4. candidate appeals ONE question from the ordinary entrance ---- #
    appeal_req = entrance.file(receipt, question=2, grounds="第二题评了旧稿")
    packet, outcome = arbiter.adjudicate(appeal_req)
    trace["arbitration_packet"] = packet.to_dict()
    trace["outcome"] = outcome.to_dict()
    if not as_json:
        _hr("四、考生凭收据从普通入口只申诉第2题")
        print("仲裁包内容（只含争议题）：")
        print(json.dumps(packet.to_dict(), ensure_ascii=False, indent=2))
        print(f"\n第1题正文是否出现在仲裁包：{Q1_TEXT in json.dumps(packet.to_dict(), ensure_ascii=False)}")
        print(f"受理结果：{outcome.kind}  {outcome.old_score} → {outcome.new_score}"
              f"（generation {outcome.generation}）")

    trace["custodian_openings"] = list(custodian.openings)
    if not as_json:
        _hr("五、保管席只开了一格（并留下取件时间）")
        for o in custodian.openings:
            print(f"  开格：收据 {o['receipt_id']} 第{o['question']}题  时间 {o['at']:.3f}")

    trace["transcript_after"] = grading.transcript(receipt.receipt_id)
    if not as_json:
        _hr("六、成绩单：复评前后的原记录与最终结果（同一份成绩单）")
        for row in trace["transcript_after"]["questions"]:
            print(f"  第{row['question']}题：")
            for h in row["history"]:
                print(f"    第{h['generation']}代 [{h['source']}] 版本 {h['version']}"
                      f" 分数 {h['score']} 作答 {h['scored_text']!r}")
            print(f"    → 最终：{row['final']['score']} 分")
        print(f"本场交卷次数仍为：{room.submission_count}")

    # ---- 7. counterfactuals --------------------------------------------- #
    trace["counterfactuals"] = _counterfactuals(paper, presenters, proofs)
    if not as_json:
        _hr("七、反事实对照（字数和匿名题号都相同也能办对）")
        for line in trace["counterfactuals"]["lines"]:
            print("  " + line)

    return trace


def _counterfactuals(paper, presenters, proofs) -> dict[str, Any]:
    """Four scenarios proving stale-vs-correct can be told apart."""

    def fresh(*, formal_q2: str = Q2_FORMAL, prior_pages=()):
        """Build a whole exam with a given formal Q2 answer.

        ``prior_pages`` are extra draft pages written before the formal one,
        so the formal answer can be preceded by a stale draft.
        """
        desk, issuer, _, _ = build_desk(
            IssuerKind.SINGLE_USE, proofs=proofs, presenters=presenters
        )
        custodian = CustodianDesk(clock=lambda: 0.0)
        room = ExamRoom(paper, "南一", custodian)
        venue = ExamVenue(desk, room)
        req = load_request(load_requests()[0])
        sess = venue.check_in(req)
        drafts = DraftBook()
        drafts.write(1, Q1_TEXT)
        for page in prior_pages:
            drafts.write(2, page)
        drafts.write(2, formal_q2)
        proof = issuer.issue(
            SingleUseIssuanceRequest(
                alias=req.alias, room=req.room, right=Right.QUESTION_VIEW,
                reader=req.reader, item="AQ",
            )
        )
        receipt = venue.confirm(
            sess, drafts, presenter_id=req.reader,
            requested=[Right.QUESTION_VIEW], proofs=[proof],
        )
        return receipt, room, custodian, GradingDesk()

    def score_q2(receipt, grading, text, points):
        grading.record(
            receipt_id=receipt.receipt_id, question=2,
            answer=AnswerView(2, version_id(text), text), score=points,
        )

    def arb(room, custodian, grading):
        return ArbitrationDesk(room, custodian, grading, _rule)

    lines: list[str] = []
    out: dict[str, Any] = {}

    # (a) The *true* formal submission really was 南桥 (e.g. the earlier record
    #     is restored to it).  The old score (1) must stand: the formal version
    #     and the scored version coincide, so nothing is added.
    receipt_a, room_a, cust_a, grading_a = fresh(formal_q2=Q2_DRAFT)
    score_q2(receipt_a, grading_a, Q2_DRAFT, 1)
    _, outcome_a = arb(room_a, cust_a, grading_a).adjudicate(
        OrdinaryEntrance().file(receipt_a, 2)
    )
    out["restore_true_submission_nanqiao"] = outcome_a.to_dict()
    lines.append(
        f"恢复真实交卷为 {Q2_DRAFT}（正式即南桥）：{outcome_a.kind} → "
        f"分数 {outcome_a.new_score}（旧分维持）"
    )

    # (b) The effective record has ALREADY been corrected onto the same formal
    #     北桥 version with 2 (generation 2).  A fresh appeal this time must
    #     confirm it, never add +1 again.
    receipt_b, room_b, cust_b, grading_b = fresh()  # formal 北桥
    score_q2(receipt_b, grading_b, Q2_DRAFT, 1)      # initial: stale draft 1
    arb_b = arb(room_b, cust_b, grading_b)
    _, first = arb_b.adjudicate(OrdinaryEntrance().file(receipt_b, 2))
    _, again = arb_b.adjudicate(OrdinaryEntrance().file(receipt_b, 2))
    out["restore_formal_beiqiao"] = [first.to_dict(), again.to_dict()]
    lines.append(
        f"阅卷端已生效记录为同一版 {Q2_FORMAL} 已给 2 分："
        f"再次申诉 → {again.kind}（最终 {again.new_score}，不再加 1）"
    )

    # (c) Same length + same anonymous question number, different wording:
    #     both are 2 chars on Q2, yet versions differ and adjudication is right.
    receipt_c, room_c, cust_c, grading_c = fresh(prior_pages=(Q2_DRAFT,))
    other = "东桥"  # 2 chars, same question number, different text
    score_q2(receipt_c, grading_c, other, 1)
    packet_c, outcome_c = arb(room_c, cust_c, grading_c).adjudicate(
        OrdinaryEntrance().file(receipt_c, 2)
    )
    out["equal_length_same_qnum"] = {
        "scored_version": packet_c.scored.version,
        "formal_version": packet_c.formal.version,
        "scored_is_stale": packet_c.scored_is_stale,
        "outcome": outcome_c.to_dict(),
    }
    lines.append(
        "同长同题号不同字（'东桥' vs '北桥'）："
        f"版本 {packet_c.scored.version}≠{packet_c.formal.version}，"
        f"判定 {outcome_c.kind}，{outcome_c.old_score}→{outcome_c.new_score}"
    )

    # (d) A later review must not be overwritten by an earlier staged appeal.
    receipt_d, room_d, cust_d, grading_d = fresh()
    score_q2(receipt_d, grading_d, Q2_DRAFT, 1)
    arb_d = arb(room_d, cust_d, grading_d)
    staged = arb_d.admit(OrdinaryEntrance().file(receipt_d, 2))
    # A different review takes effect first (generation 2).
    from .model import ScoreRecord
    grading_d.apply_appeal(receipt_d.receipt_id, ScoreRecord(
        question=2, version=version_id(Q2_FORMAL), score=2, generation=2,
        source="appeal", scored_text=Q2_FORMAL, note="另一次复核先生效"))
    # Now the staged (older) appeal is applied: must be superseded.
    outcome_d = arb_d.apply(staged)
    out["later_review_not_overwritten"] = outcome_d.to_dict()
    lines.append(
        f"之后已生效的复核：旧申诉 Apply → {outcome_d.kind}"
        f"（最终仍 {grading_d.effective_for(receipt_d.receipt_id, 2).score} 分）"
    )
    out["lines"] = lines
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)
    trace = run(as_json=args.json)
    if args.json:
        print(json.dumps(trace, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
