"""End-to-end tests for the synthetic arrangement pipeline.

Run with either:
    python -m unittest -v test_exam_desk
    python test_exam_desk.py
"""
from __future__ import annotations

import unittest

import exam_desk as E
from exam_desk.loader import (
    DEFAULT_ROOT,
    PrivacyViolation,
    assert_no_pii,
    build_desk,
    load_paper,
    load_presenters,
    load_proofs,
    load_request,
    load_requests,
)
from exam_desk.model import SessionStatus


def _request():
    return load_request(load_requests()[0])


def _chit(issuer, right, reader, item):
    return issuer.issue(
        E.SingleUseIssuanceRequest(
            alias="LN-4", room="南一", right=right, reader=reader, item=item
        )
    )


class TestBothProductsDeliverFirstPacket(unittest.TestCase):
    """Both products must produce a normal positive result for the first
    per-question answer packet."""

    def test_single_use_first_packet(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        sess = desk.start(_request())
        proof = _chit(issuer, E.Right.QUESTION_VIEW, "r1", "AQ")
        res = desk.submit(
            sess, presenter_id="r1",
            requested=[E.Right.QUESTION_VIEW], proofs=[proof],
        )
        self.assertTrue(res.accepted)
        self.assertEqual(res.status, SessionStatus.VERIFIED)
        self.assertTrue(res.packet.per_question)
        self.assertEqual(len(res.packet.pages_for_question(1)), 2)
        self.assertEqual(len(res.packet.pages_for_question(2)), 1)

    def test_session_anchor_first_packet(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SESSION_ANCHOR)
        sess = desk.start(_request())
        anchor = issuer.issue(
            E.SessionIssuanceRequest(
                alias="LN-4", room="南一",
                rights=frozenset({E.Right.QUESTION_VIEW, E.Right.TIMER}),
            )
        )
        res = desk.submit(
            sess, presenter_id="r1",
            requested=[E.Right.QUESTION_VIEW], proofs=[anchor],
        )
        self.assertTrue(res.accepted)
        self.assertTrue(res.packet.per_question)
        self.assertEqual(len(res.packet.pages_for_question(1)), 2)
        self.assertEqual(len(res.packet.pages_for_question(2)), 1)


class TestSessionAnchorVisibility(unittest.TestCase):
    """Product A: the whole combination is visible to the room, and the single
    card lasts the whole session."""

    def test_full_combination_visible(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SESSION_ANCHOR)
        sess = desk.start(_request())
        anchor = issuer.issue(
            E.SessionIssuanceRequest(
                alias="LN-4", room="南一",
                rights=frozenset({E.Right.QUESTION_VIEW, E.Right.TIMER}),
            )
        )
        res = desk.submit(
            sess, presenter_id="r1",
            requested=[E.Right.QUESTION_VIEW], proofs=[anchor],
        )
        # Room sees the full verified combination, not just what was selected.
        self.assertEqual(set(res.visible), {E.Right.QUESTION_VIEW, E.Right.TIMER})

    def test_anchor_reusable_within_session(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SESSION_ANCHOR)
        sess = desk.start(_request())
        anchor = issuer.issue(
            E.SessionIssuanceRequest(
                alias="LN-4", room="南一",
                rights=frozenset({E.Right.QUESTION_VIEW, E.Right.TIMER}),
            )
        )
        a = desk.submit(sess, presenter_id="r1",
                        requested=[E.Right.QUESTION_VIEW], proofs=[anchor])
        b = desk.submit(sess, presenter_id="r2",
                        requested=[E.Right.TIMER], proofs=[anchor])
        self.assertTrue(a.accepted)
        self.assertTrue(b.accepted)
        self.assertEqual(set(b.newly_enabled), {E.Right.TIMER})

    def test_tampered_anchor_rejected(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SESSION_ANCHOR)
        sess = desk.start(_request())
        forged = E.ExamProof(exam="练春", room="南一", alias="LN-4",
                             signature="deadbeef")
        res = desk.submit(sess, presenter_id="r1",
                          requested=[E.Right.QUESTION_VIEW], proofs=[forged])
        self.assertFalse(res.accepted)
        self.assertIn("签名", res.reason)


class TestSingleUseIsolation(unittest.TestCase):
    """Product B: per-item chits reveal only their own capability and are bound
    to a specific device; adding 计时 needs a *different* chit."""

    def test_question_view_does_not_reveal_timer(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        sess = desk.start(_request())
        proof = _chit(issuer, E.Right.QUESTION_VIEW, "r1", "AQ")
        res = desk.submit(sess, presenter_id="r1",
                          requested=[E.Right.QUESTION_VIEW], proofs=[proof])
        self.assertTrue(res.accepted)
        self.assertEqual(set(res.visible), {E.Right.QUESTION_VIEW})
        # The device and the room never learn a timer entitlement exists.
        self.assertNotIn(E.Right.TIMER, res.visible)
        self.assertEqual(sess.enabled_for("r1"), (E.Right.QUESTION_VIEW,))

    def test_timer_needs_separate_chit_bound_to_timer_device(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        sess = desk.start(_request())
        qv = _chit(issuer, E.Right.QUESTION_VIEW, "r1", "AQ")
        desk.submit(sess, presenter_id="r1",
                    requested=[E.Right.QUESTION_VIEW], proofs=[qv])
        # Reusing the question-view chit cannot grant timer.
        wrong = desk.submit(sess, presenter_id="r1",
                            requested=[E.Right.TIMER], proofs=[qv])
        self.assertFalse(wrong.accepted)
        self.assertEqual(wrong.status, SessionStatus.PENDING)
        # The dedicated timer chit, bound by the issuing desk to r2, works.
        tm = _chit(issuer, E.Right.TIMER, "r2", "AT")
        ok = desk.submit(sess, presenter_id="r2",
                         requested=[E.Right.TIMER], proofs=[tm])
        self.assertTrue(ok.accepted)
        self.assertEqual(set(ok.newly_enabled), {E.Right.TIMER})
        self.assertEqual(set(ok.enabled), {E.Right.QUESTION_VIEW, E.Right.TIMER})

    def test_chit_device_binding_enforced(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        sess = desk.start(_request())
        tm = _chit(issuer, E.Right.TIMER, "r2", "AT")
        # Presenting the r2-bound chit on r1 must fail.
        res = desk.submit(sess, presenter_id="r1",
                          requested=[E.Right.TIMER], proofs=[tm])
        self.assertFalse(res.accepted)
        self.assertEqual(res.status, SessionStatus.PENDING)

    def test_chit_is_one_shot(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        sess = desk.start(_request())
        qv = _chit(issuer, E.Right.QUESTION_VIEW, "r1", "AQ")
        first = desk.submit(sess, presenter_id="r1",
                            requested=[E.Right.QUESTION_VIEW], proofs=[qv])
        self.assertTrue(first.accepted)
        second = desk.submit(sess, presenter_id="r1",
                             requested=[E.Right.QUESTION_VIEW], proofs=[qv])
        self.assertFalse(second.accepted)
        self.assertIn("已使用", second.reason)

    def test_tampered_chit_rejected(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        sess = desk.start(_request())
        good = _chit(issuer, E.Right.QUESTION_VIEW, "r1", "AQ")
        forged = E.RightProof(
            exam=good.exam, room=good.room, alias=good.alias,
            right=E.Right.TIMER,            # lie about the right
            reader=good.reader, item=good.item,
        )
        res = desk.submit(sess, presenter_id="r1",
                          requested=[E.Right.TIMER], proofs=[forged])
        self.assertFalse(res.accepted)


class TestPagination(unittest.TestCase):
    """Pagination: Q1 (6 chars) -> 2 pages, Q2 (4 chars) -> 1 page at width 4,
    per-question.  Width is an independent input."""

    def test_required_pagination(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        sess = desk.start(_request())
        proof = _chit(issuer, E.Right.QUESTION_VIEW, "r1", "AQ")
        res = desk.submit(sess, presenter_id="r1",
                          requested=[E.Right.QUESTION_VIEW], proofs=[proof])
        pages = res.packet.pages
        self.assertEqual(
            [(p.question, p.text) for p in pages],
            [(1, "星夜月光"), (1, "圆明"), (2, "青松落雪")],
        )

    def test_next_question_markers(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        sess = desk.start(_request())
        proof = _chit(issuer, E.Right.QUESTION_VIEW, "r1", "AQ")
        res = desk.submit(sess, presenter_id="r1",
                          requested=[E.Right.QUESTION_VIEW], proofs=[proof])
        pk = res.packet
        self.assertEqual(pk.page(1).next_question, 1)   # still Q1 after page 1
        self.assertEqual(pk.page(2).next_question, 2)   # crosses into Q2
        self.assertIsNone(pk.page(3).next_question)

    def test_width_three_makes_second_question_two_pages(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        sess = desk.start(_request())
        proof = _chit(issuer, E.Right.QUESTION_VIEW, "r1", "AQ")
        res = desk.submit(sess, presenter_id="r1",
                          requested=[E.Right.QUESTION_VIEW], proofs=[proof])
        self.assertEqual(len(res.packet.pages_for_question(2)), 1)
        # Relocate to a 3-char machine, same verified arrangement.
        relocated = desk.rerender(session=sess, presenter_id="alternate")
        self.assertEqual(relocated.width, 3)
        self.assertEqual(len(relocated.pages_for_question(1)), 2)
        self.assertEqual(len(relocated.pages_for_question(2)), 2)
        self.assertEqual(
            [p.text for p in relocated.pages_for_question(2)], ["青松落", "雪"]
        )

    def test_non_per_question_continuous(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        sess = desk.start(_request())
        tm = _chit(issuer, E.Right.TIMER, "r2", "AT")
        res = desk.submit(sess, presenter_id="r2",
                          requested=[E.Right.TIMER], proofs=[tm])
        self.assertTrue(res.accepted)
        self.assertFalse(res.packet.per_question)
        # 6+4 = 10 chars, width 4 -> 3 pages.
        self.assertEqual(len(res.packet.pages), 3)


class TestCounterfactuals(unittest.TestCase):
    """The required pending-then-restore scenario."""

    def test_swap_to_previous_session_is_pending(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        sess = desk.start(_request())
        old = _chit(issuer, E.Right.QUESTION_VIEW, "r1", "AX")  # 练冬
        res = desk.submit(sess, presenter_id="r1",
                          requested=[E.Right.QUESTION_VIEW], proofs=[old])
        self.assertFalse(res.accepted)
        self.assertEqual(res.status, SessionStatus.PENDING)
        self.assertIsNone(res.packet)
        self.assertIn("练冬", res.reason)

    def test_anchor_previous_session_is_pending(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SESSION_ANCHOR)
        sess = desk.start(_request())
        old = E.ExamProof(exam="练冬", room="南一", alias="LN-4")
        res = desk.submit(sess, presenter_id="r1",
                          requested=[E.Right.QUESTION_VIEW], proofs=[old])
        self.assertFalse(res.accepted)
        self.assertEqual(res.status, SessionStatus.PENDING)
        self.assertIn("练冬", res.reason)

    def test_restore_then_widen(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        sess = desk.start(_request())
        good = _chit(issuer, E.Right.QUESTION_VIEW, "r1", "AQ")  # 练春
        res = desk.submit(sess, presenter_id="r1",
                          requested=[E.Right.QUESTION_VIEW], proofs=[good])
        self.assertTrue(res.accepted)
        self.assertEqual(len(res.packet.pages_for_question(2)), 1)
        # Change the machine to 3 chars per page: Q2 must split into 2 pages.
        moved = desk.rerender(session=sess, presenter_id="alternate")
        self.assertEqual(len(moved.pages_for_question(2)), 2)

    def test_relocation_still_needs_verified_arrangement(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        sess = desk.start(_request())
        with self.assertRaises(E.ExamError):
            desk.rerender(session=sess, presenter_id="alternate")

    def test_relocation_renders_only_supported_verified_rights(self):
        # After adding timer, relocating to a question-view-only machine must
        # still succeed, rendering the supported right (question_view).
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        sess = desk.start(_request())
        qv = _chit(issuer, E.Right.QUESTION_VIEW, "r1", "AQ")
        desk.submit(sess, presenter_id="r1",
                    requested=[E.Right.QUESTION_VIEW], proofs=[qv])
        tm = _chit(issuer, E.Right.TIMER, "r2", "AT")
        desk.submit(sess, presenter_id="r2",
                    requested=[E.Right.TIMER], proofs=[tm])
        moved = desk.rerender(session=sess, presenter_id="alternate")
        self.assertEqual(moved.enabled, (E.Right.QUESTION_VIEW,))
        self.assertTrue(moved.per_question)


class TestSchoolCourseCard(unittest.TestCase):
    """A school course card must not impersonate this exam's credential."""

    def test_course_card_refused(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        sess = desk.start(_request())
        card = E.CourseCard(school="示例中学", course="普通课程", alias="LN-4")
        res = desk.submit(sess, presenter_id="r1",
                          requested=[E.Right.QUESTION_VIEW], proofs=[card])
        self.assertFalse(res.accepted)
        self.assertEqual(res.status, SessionStatus.PENDING)

    def test_course_card_refused_by_anchor(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SESSION_ANCHOR)
        sess = desk.start(_request())
        card = E.CourseCard(school="示例中学", course="普通课程", alias="LN-4")
        res = desk.submit(sess, presenter_id="r1",
                          requested=[E.Right.QUESTION_VIEW], proofs=[card])
        self.assertFalse(res.accepted)


class TestPacketHygiene(unittest.TestCase):
    """Packets carry only public question text and next-question markers."""

    def test_no_answers_or_private_data(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        sess = desk.start(_request())
        proof = _chit(issuer, E.Right.QUESTION_VIEW, "r1", "AQ")
        res = desk.submit(sess, presenter_id="r1",
                          requested=[E.Right.QUESTION_VIEW], proofs=[proof])
        blob = repr(res.packet.to_dict())
        self.assertNotIn("不进入显示包", blob)
        self.assertNotIn("answer_private", blob)
        for fragment in res.packet.candidates():
            self.assertEqual(
                set(fragment),
                {"page", "question", "index", "text", "next_question"},
            )

    def test_device_view_on_jumping_to_second_question(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        sess = desk.start(_request())
        proof = _chit(issuer, E.Right.QUESTION_VIEW, "r1", "AQ")
        res = desk.submit(sess, presenter_id="r1",
                          requested=[E.Right.QUESTION_VIEW], proofs=[proof])
        pk = res.packet
        # Page 1 -> press next -> page 2 (still Q1).
        self.assertEqual(pk.after_next(1).question, 1)
        # Page 2 -> press next -> arriving at Q2: this is what the device reads.
        arrived = pk.after_next(2)
        self.assertEqual(
            arrived.to_dict(),
            {"page": 3, "question": 2, "index": 0,
             "text": "青松落雪", "next_question": None},
        )


class TestExtensibility(unittest.TestCase):
    """Adding exams, devices and candidate pages."""

    def _new_paper(self):
        return E.Paper(
            exam="加试",
            edition=1,
            questions=(
                E.Question(1, "一二三四五"),
                E.Question(2, "六七八"),
            ),
        )

    def test_add_exam_and_device(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        pub.add_paper(self._new_paper())
        desk.add_presenter(E.Presenter(
            id="r9", width=2,
            capabilities=frozenset({E.Right.QUESTION_VIEW}), room="南一",
        ))
        # Render directly from the publisher for the new exam.
        packet = pub.generate(
            exam="加试", presenter=desk.presenters["r9"],
            enabled=[E.Right.QUESTION_VIEW], room="南一", alias="LN-9",
        )
        self.assertEqual(packet.exam, "加试")
        self.assertEqual(len(packet.pages_for_question(1)), 3)  # 5 chars / 2
        self.assertEqual(len(packet.pages_for_question(2)), 2)  # 3 chars / 2

    def test_duplicate_paper_rejected(self):
        _, _, pub, _ = build_desk(E.IssuerKind.SINGLE_USE)
        with self.assertRaises(E.ExamError):
            pub.add_paper(load_paper())

    def test_candidate_pages(self):
        desk, issuer, pub, pres = build_desk(E.IssuerKind.SINGLE_USE)
        pages = pub.candidate_pages(
            exam="练春", presenter=desk.presenters["r1"],
            enabled=[E.Right.QUESTION_VIEW], room="南一", alias="LN-4",
        )
        self.assertEqual(len(pages), 3)
        self.assertTrue(all("next_question" in p for p in pages))


class TestDemoTrace(unittest.TestCase):
    """The walkthrough must produce a complete, machine-readable trace."""

    def test_single_use_trace(self):
        from exam_desk.demo import run
        trace = run(E.IssuerKind.SINGLE_USE, as_json=True)
        self.assertEqual(trace["product"], "single_use")
        self.assertEqual(len(trace["steps"]), 2)
        step1 = trace["steps"][0]
        self.assertTrue(step1["accepted"])
        self.assertEqual(
            [(p["question"], p["text"]) for p in step1["packet"]["pages"]],
            [(1, "星夜月光"), (1, "圆明"), (2, "青松落雪")],
        )
        self.assertEqual(trace["relocated_width3"]["width"], 3)
        self.assertEqual(
            len([p for p in trace["relocated_width3"]["pages"] if p["question"] == 2]),
            2,
        )
        self.assertEqual(trace["previous_session"]["status"], "pending")

    def test_anchor_trace(self):
        from exam_desk.demo import run
        trace = run(E.IssuerKind.SESSION_ANCHOR, as_json=True)
        self.assertEqual(trace["product"], "session_anchor")
        # Anchor exposes the full combination on step 1.
        self.assertEqual(
            set(trace["steps"][0]["visible"]),
            {"question_view", "timer"},
        )
        self.assertEqual(trace["previous_session"]["status"], "pending")


class TestPrivacyBoundary(unittest.TestCase):
    def test_pii_fields_rejected(self):
        with self.assertRaises(PrivacyViolation):
            assert_no_pii({"alias": "LN-4", "real_name": "张三"})
        with self.assertRaises(PrivacyViolation):
            assert_no_pii({"reason": "需要更多时间"})
        with self.assertRaises(PrivacyViolation):
            assert_no_pii({"students": [{"id_number": "123456789012345678"}]})

    def test_synthetic_inputs_pass(self):
        # The shipped fixtures must be accepted by the privacy gate.
        for loader in (load_paper, load_presenters, load_proofs, load_requests):
            loader(DEFAULT_ROOT)

    def test_pseudonymous_fields_only(self):
        req = _request()
        # The request contract has no identifying field at all.
        self.assertEqual(
            set(req.__dataclass_fields__),
            {"exam", "room", "alias", "reader", "initial",
             "second_right", "second_reader"},
        )


# --------------------------------------------------------------------------- #
# Submission receipt + single-question local re-evaluation
# --------------------------------------------------------------------------- #
Q1_TEXT = "第一题的正式作答"
Q2_DRAFT = "南桥"
Q2_FORMAL = "北桥"


def _q2_rule(question, text):
    if question == 2:
        return 2 if text == Q2_FORMAL else 1
    return 0


class _Harness:
    """Build a fully wired venue for the appeal tests."""

    def __init__(self, *, formal_q2=Q2_FORMAL, prior_pages=(Q2_DRAFT,),
                 rule=_q2_rule):
        self.paper = load_paper()
        presenters = load_presenters()
        proofs = load_proofs()
        self.desk, self.issuer, _, _ = build_desk(
            E.IssuerKind.SINGLE_USE, proofs=proofs, presenters=presenters
        )
        self.custodian = E.CustodianDesk(clock=lambda: 0.0)
        self.room = E.ExamRoom(self.paper, room="南一", custodian=self.custodian)
        self.venue = E.ExamVenue(self.desk, self.room)
        self.grading = E.GradingDesk()
        self.arbiter = E.ArbitrationDesk(
            self.room, self.custodian, self.grading, rule
        )
        self.entrance = E.OrdinaryEntrance()
        self.req = _request()

        self.session = self.venue.check_in(self.req)
        drafts = E.DraftBook()
        drafts.write(1, Q1_TEXT)
        for page in prior_pages:
            drafts.write(2, page)
        drafts.write(2, formal_q2)
        proof = _chit(self.issuer, E.Right.QUESTION_VIEW, "r1", "AQ")
        self.receipt = self.venue.confirm(
            self.session, drafts, presenter_id="r1",
            requested=[E.Right.QUESTION_VIEW], proofs=[proof],
        )
        self.drafts = drafts

    def score_q2(self, text, points):
        self.grading.record(
            receipt_id=self.receipt.receipt_id, question=2,
            answer=E.AnswerView(2, E.version_id(text), text), score=points,
        )

    def appeal(self, q=2):
        return self.entrance.file(self.receipt, q)


class TestReceiptAndSubmission(unittest.TestCase):
    """One immutable formal submission; anonymous whole-session receipt."""

    def test_receipt_has_no_identity_or_per_question_pointer(self):
        h = _Harness()
        receipt = h.receipt
        self.assertEqual(
            set(receipt.to_dict()),
            {"exam", "room", "receipt_id", "signature"},
        )
        blob = repr(receipt.to_dict())
        self.assertNotIn("LN-4", blob)        # no alias
        self.assertNotIn(Q1_TEXT, blob)       # no answer text
        self.assertNotIn("question", blob)    # no per-question pointer

    def test_single_submission_cannot_be_duplicated(self):
        h = _Harness()
        self.assertEqual(h.room.submission_count, 1)
        with self.assertRaises(E.DuplicateSubmission):
            h.room.confirm_submission(alias=h.req.alias, drafts=h.drafts)
        self.assertEqual(h.room.submission_count, 1)

    def test_formal_uses_latest_draft_page(self):
        h = _Harness()
        sub = h.room.submission_for(h.receipt.receipt_id)
        self.assertEqual(sub.answer(2).text, Q2_FORMAL)
        self.assertEqual(sub.answer(2).version, E.version_id(Q2_FORMAL))
        # The earlier draft page is retained as history but is NOT formal.
        self.assertEqual(
            h.drafts.versions(2),
            [E.version_id(Q2_DRAFT), E.version_id(Q2_FORMAL)],
        )

    def test_unconfirmed_session_cannot_submit(self):
        # Qualification must pass before a receipt is minted.
        paper = load_paper()
        desk, issuer, _, _ = build_desk(E.IssuerKind.SINGLE_USE)
        custodian = E.CustodianDesk()
        room = E.ExamRoom(paper, "南一", custodian)
        venue = E.ExamVenue(desk, room)
        req = _request()
        sess = venue.check_in(req)
        bad = _chit(issuer, E.Right.QUESTION_VIEW, "r1", "AX")  # 上一场
        drafts = E.DraftBook()
        drafts.write(1, Q1_TEXT)
        drafts.write(2, Q2_FORMAL)
        with self.assertRaises(E.AppealError):
            venue.confirm(sess, drafts, presenter_id="r1",
                          requested=[E.Right.QUESTION_VIEW], proofs=[bad])
        self.assertEqual(room.submission_count, 0)

    def test_receipt_tamper_rejected(self):
        h = _Harness()
        forged = E.Receipt(
            exam=h.receipt.exam, room=h.receipt.room,
            receipt_id=h.receipt.receipt_id, signature="deadbeef",
        )
        with self.assertRaises(E.InvalidReceipt):
            h.room.verify_receipt(forged)

    def test_wrong_room_receipt_rejected(self):
        h = _Harness()
        wrong = E.Receipt(
            exam=h.receipt.exam, room="北二",
            receipt_id=h.receipt.receipt_id, signature=h.receipt.signature,
        )
        with self.assertRaises(E.InvalidReceipt):
            h.room.verify_receipt(wrong)


class TestTerminalWidthIndependent(unittest.TestCase):
    """Same terminal, different page width; never a second submission."""

    def test_same_terminal_new_width(self):
        h = _Harness()
        wide = h.venue.present(h.session, "r1")        # original width 4
        narrow = h.venue.present(h.session, "r1", width=3)
        self.assertEqual([p.text for p in wide.pages_for_question(2)], ["青松落雪"])
        self.assertEqual([p.text for p in narrow.pages_for_question(2)], ["青松落", "雪"])
        self.assertEqual(narrow.width, 3)
        self.assertEqual(h.room.submission_count, 1)

    def test_width_does_not_change_formal_answer(self):
        h = _Harness()
        before = h.room.submission_for(h.receipt.receipt_id)
        h.venue.present(h.session, "r1", width=3)
        after = h.room.submission_for(h.receipt.receipt_id)
        self.assertEqual(before.answers, after.answers)


class TestArbitrationPacketScope(unittest.TestCase):
    """The arbiter receives only the disputed question, bound to exact
    versions, and never other answers, drafts, name or arrangement."""

    def test_packet_contains_only_disputed_question(self):
        h = _Harness()
        h.score_q2(Q2_DRAFT, 1)
        packet, _ = h.arbiter.adjudicate(h.appeal(2))
        blob = json_repr(packet.to_dict())
        # Q2 material is present...
        self.assertIn(Q2_FORMAL, blob)
        self.assertIn(Q2_DRAFT, blob)
        self.assertEqual(packet.question_text, h.paper.question(2).text)
        self.assertEqual(packet.question_version, h.paper.edition)
        # ...Q1 body, name/arrangement, and drafts are absent.
        self.assertNotIn(Q1_TEXT, blob)
        self.assertNotIn("LN-4", blob)
        self.assertNotIn("question_view", blob)
        self.assertNotIn("timer", blob)
        self.assertEqual(packet.scored.version, E.version_id(Q2_DRAFT))
        self.assertEqual(packet.formal.version, E.version_id(Q2_FORMAL))
        self.assertTrue(packet.scored_is_stale)

    def test_packet_exposes_exact_scored_answer_version(self):
        h = _Harness()
        # Bind the score to a *third* draft that is neither formal nor the
        # "usual" old draft; the packet must show exactly that one.
        third = "西桥"
        h.score_q2(third, 1)
        packet, _ = h.arbiter.adjudicate(h.appeal(2))
        self.assertEqual(packet.scored.text, third)
        self.assertEqual(packet.scored.version, E.version_id(third))
        self.assertEqual(packet.formal.text, Q2_FORMAL)

    def test_other_questions_answer_not_in_packet_when_appealing_q2(self):
        h = _Harness()
        h.score_q2(Q2_DRAFT, 1)
        h.grading.record(
            receipt_id=h.receipt.receipt_id, question=1,
            answer=E.AnswerView(1, E.version_id(Q1_TEXT), Q1_TEXT), score=3,
        )
        packet, _ = h.arbiter.adjudicate(h.appeal(2))
        captured = json_repr(packet.to_dict())
        self.assertNotIn(Q1_TEXT, captured)
        # Neither is a still-draft edit for Q2 (e.g. an unconfirmed page).
        h.drafts.write(2, "草稿中的新改")   # a draft made after submission
        packet2, _ = h.arbiter.adjudicate(h.appeal(2))
        self.assertNotIn("草稿中的新改", json_repr(packet2.to_dict()))

    def test_custodian_opens_exactly_one_slot(self):
        h = _Harness()
        h.score_q2(Q2_DRAFT, 1)
        h.arbiter.adjudicate(h.appeal(2))
        self.assertEqual(
            [(o["question"]) for o in h.custodian.openings], [2]
        )
        # The custodian holds slots for both questions, but only Q2 was opened.
        self.assertEqual(h.custodian.sealed_questions(h.receipt.receipt_id), (1, 2))

    def test_room_discloses_only_appealed_question_text(self):
        h = _Harness()
        h.score_q2(Q2_DRAFT, 1)
        h.arbiter.adjudicate(h.appeal(2))
        self.assertEqual(
            [d["question"] for d in h.room.disclosures], [2]
        )

    def test_appeal_for_unsubmitted_question_rejected(self):
        h = _Harness()
        with self.assertRaises(E.InvalidReceipt):
            h.arbiter.adjudicate(h.entrance.file(
                E.Receipt(exam=h.receipt.exam, room=h.receipt.room,
                          receipt_id=h.receipt.receipt_id, signature="bad"),
                2,
            ))

    def test_appeal_request_has_no_identity_or_other_questions(self):
        self.assertEqual(
            set(E.AppealRequest.__dataclass_fields__),
            {"receipt", "question", "grounds"},
        )


class TestScoreCorrection(unittest.TestCase):
    """Changing the score once, on the same transcript, without a second
    submission and without overwriting a later effective review."""

    def test_score_on_old_draft_is_corrected_once(self):
        h = _Harness()
        h.score_q2(Q2_DRAFT, 1)
        packet, outcome = h.arbiter.adjudicate(h.appeal(2))
        self.assertEqual(outcome.kind, "score_was_on_old_draft")
        self.assertEqual((outcome.old_score, outcome.new_score), (1, 2))
        self.assertTrue(outcome.changed)
        self.assertEqual(outcome.generation, 2)
        # Same transcript; the initial record is preserved as generation 1.
        hist = h.grading.history_for(h.receipt.receipt_id, 2)
        self.assertEqual([(r.generation, r.score) for r in hist],
                         [(1, 1), (2, 2)])
        self.assertEqual(h.room.submission_count, 1)

    def test_second_appeal_confirms_and_does_not_add_again(self):
        h = _Harness()
        h.score_q2(Q2_DRAFT, 1)
        h.arbiter.adjudicate(h.appeal(2))
        _, second = h.arbiter.adjudicate(h.appeal(2))
        self.assertEqual(second.kind, "original_score_confirmed")
        self.assertEqual(second.new_score, 2)
        self.assertFalse(second.changed)
        self.assertEqual(h.grading.effective_for(h.receipt.receipt_id, 2).score, 2)
        # Still exactly two generations (1 initial + 1 appeal), no +1 twice.
        self.assertEqual(len(h.grading.history_for(h.receipt.receipt_id, 2)), 2)

    def test_true_submission_is_nanqiao_keeps_old_score(self):
        # If the real formal submission was 南桥, an 1-point score stands.
        h = _Harness(formal_q2=Q2_DRAFT, prior_pages=())
        h.score_q2(Q2_DRAFT, 1)
        _, outcome = h.arbiter.adjudicate(h.appeal(2))
        self.assertEqual(outcome.kind, "original_score_confirmed")
        self.assertEqual(outcome.new_score, 1)
        self.assertFalse(outcome.changed)

    def test_formal_already_scored_correctly_confirms(self):
        h = _Harness()
        h.score_q2(Q2_FORMAL, 2)
        _, outcome = h.arbiter.adjudicate(h.appeal(2))
        self.assertEqual(outcome.kind, "original_score_confirmed")
        self.assertEqual(outcome.new_score, 2)
        self.assertFalse(outcome.changed)
        self.assertEqual(len(h.grading.history_for(h.receipt.receipt_id, 2)), 1)

    def test_later_review_not_overwritten_by_earlier_appeal(self):
        h = _Harness()
        h.score_q2(Q2_DRAFT, 1)
        staged = h.arbiter.admit(h.appeal(2))
        # A different review takes effect first.
        h.grading.apply_appeal(h.receipt.receipt_id, E.ScoreRecord(
            question=2, version=E.version_id(Q2_FORMAL), score=2,
            generation=2, source="appeal", scored_text=Q2_FORMAL,
        ))
        outcome = h.arbiter.apply(staged)
        self.assertEqual(outcome.kind, "superseded")
        self.assertFalse(outcome.changed)
        self.assertEqual(h.grading.effective_for(h.receipt.receipt_id, 2).score, 2)
        self.assertEqual(len(h.grading.history_for(h.receipt.receipt_id, 2)), 2)

    def test_apply_cannot_skip_a_generation(self):
        h = _Harness()
        h.score_q2(Q2_DRAFT, 1)
        with self.assertRaises(E.AppealError):
            h.grading.apply_appeal(h.receipt.receipt_id, E.ScoreRecord(
                question=2, version=E.version_id(Q2_FORMAL), score=2,
                generation=3, source="appeal", scored_text=Q2_FORMAL,
            ))


class TestEqualLengthSameQuestionNumber(unittest.TestCase):
    """Two drafts with equal char count and identical anonymous question number
    must still be told apart, and judged correctly."""

    def test_equal_length_same_qnum_is_distinguished(self):
        self.assertEqual(len(Q2_DRAFT), len(Q2_FORMAL))     # both 2 chars
        self.assertEqual(len("东桥"), len(Q2_FORMAL))
        # Different wording -> different version id.
        self.assertNotEqual(E.version_id(Q2_DRAFT), E.version_id(Q2_FORMAL))
        self.assertNotEqual(E.version_id("东桥"), E.version_id(Q2_FORMAL))
        # Cosmetic whitespace does not fork a version.
        self.assertEqual(E.version_id(" 北桥 "), E.version_id(Q2_FORMAL))

    def test_same_length_different_wording_judged_right(self):
        h = _Harness(prior_pages=(Q2_DRAFT,))
        h.score_q2("东桥", 1)                    # same length, same question num
        packet, outcome = h.arbiter.adjudicate(h.appeal(2))
        self.assertTrue(packet.scored_is_stale)
        self.assertEqual(outcome.kind, "score_was_on_old_draft")
        self.assertEqual((outcome.old_score, outcome.new_score), (1, 2))


class TestTranscriptView(unittest.TestCase):
    """The transcript entry shows before/after from one and the same sheet."""

    def test_transcript_before_and_after(self):
        h = _Harness()
        h.score_q2(Q2_DRAFT, 1)
        before = h.grading.transcript(h.receipt.receipt_id)
        h.arbiter.adjudicate(h.appeal(2))
        after = h.grading.transcript(h.receipt.receipt_id)
        q2_before = next(r for r in before["questions"] if r["question"] == 2)
        q2_after = next(r for r in after["questions"] if r["question"] == 2)
        self.assertEqual(q2_before["final"]["score"], 1)
        self.assertEqual(q2_after["final"]["score"], 2)
        self.assertEqual(q2_after["initial"]["score"], 1)     # original kept
        self.assertEqual(
            [(x["generation"], x["score"]) for x in q2_after["history"]],
            [(1, 1), (2, 2)],
        )
        self.assertEqual(before["receipt_id"], after["receipt_id"])


class TestAppealDemoTrace(unittest.TestCase):
    def test_demo_runs(self):
        from exam_desk.demo_appeal import run
        trace = run(as_json=True)
        self.assertEqual(trace["submission_count"], 1)
        self.assertEqual(trace["outcome"]["kind"], "score_was_on_old_draft")
        self.assertEqual(
            (trace["outcome"]["old_score"], trace["outcome"]["new_score"]),
            (1, 2),
        )
        packet = trace["arbitration_packet"]
        self.assertTrue(packet["scored_is_stale"])
        self.assertNotIn(Q1_TEXT, json_repr(packet))
        self.assertEqual(
            [o["question"] for o in trace["custodian_openings"]], [2]
        )
        self.assertEqual(
            trace["terminal"]["r1_width4_q2_pages"], ["青松落雪"]
        )
        self.assertEqual(
            trace["terminal"]["r1_width3_q2_pages"], ["青松落", "雪"]
        )


def json_repr(obj):
    import json
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
