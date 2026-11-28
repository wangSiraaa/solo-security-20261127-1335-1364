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


if __name__ == "__main__":
    unittest.main(verbosity=2)
