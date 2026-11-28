"""接入层规则测试：去重、跨域、意愿、已办协助防重排、渠道共用。"""

from __future__ import annotations

import unittest

from assist.events import (
    CaseStatus,
    DeviceOutcome,
    IngestionStatus,
    RawRequest,
    TerminalLabel,
)
from assist.identity import AccountId
from assist.intake import CompletedHelp, IntakeService

A1 = AccountId("一区", "07")
A2 = AccountId("一区", "08")
A2_OTHER = AccountId("二区", "08")


def make_intake() -> IntakeService:
    intake = IntakeService(date="2026-11-28")
    intake.register_outcome(
        DeviceOutcome("X1", A1, TerminalLabel.FACE_REVIEW_PENDING.value,
                      success_of_prior_help="H-closed")
    )
    intake.register_outcome(
        DeviceOutcome("X2", A2, TerminalLabel.VERIFIABLE.value)
    )
    intake.register_outcome(
        DeviceOutcome("X3", A2_OTHER, TerminalLabel.VERIFIABLE.value)
    )
    intake.register_completed_help(
        CompletedHelp("H-closed", person="尚", done_minute=16,
                      covers_request="M0")
    )
    return intake


def raw(request_id="M1", origin="J", minute=17, account=A1,
        event="X1", want=True) -> RawRequest:
    return RawRequest(
        request_id=request_id, account=account, person="尚",
        origin=origin, minute=minute, want_support=want,
        auth_event_id=event,
    )


class IntakeTests(unittest.TestCase):

    def test_two_desks_same_request_merged_into_one_case(self):
        """两处签到台同一请求只立一单，第二张回执并入。"""
        intake = make_intake()
        first = intake.ingest(raw(origin="J"))
        second = intake.ingest(raw(origin="J2"))
        self.assertEqual(first.status, IngestionStatus.ACCEPTED)
        self.assertEqual(second.status, IngestionStatus.MERGED)
        self.assertIs(first.case, second.case)
        self.assertEqual(second.case.origins, {"J", "J2"})
        self.assertEqual(len(intake.open_cases()), 1)

    def test_late_duplicate_receipt_from_same_origin_ignored(self):
        """同一来源迟到重传同一回执，按来源任务号幂等丢弃。"""
        intake = make_intake()
        intake.ingest(raw(origin="J"))
        again = intake.ingest(raw(origin="J"))
        self.assertEqual(again.status, IngestionStatus.DUPLICATE)

    def test_two_login_channels_share_one_help_same_day(self):
        """同账户同日另一个登录渠道的新请求号共用一次人工协助。"""
        intake = make_intake()
        first = intake.ingest(raw(request_id="M1", origin="J"))
        second = intake.ingest(raw(request_id="M9", origin="W"))
        self.assertEqual(second.status, IngestionStatus.MERGED)
        self.assertIs(first.case, second.case)
        self.assertIn("M9", first.case.merged_requests)
        self.assertEqual(len(intake.open_cases()), 1)

    def test_foreign_domain_event_rejects_order(self):
        """同域申请身份换成另域发行事件：不派该单。"""
        intake = make_intake()
        result = intake.ingest(
            raw(request_id="M2", account=A2, event="X3")
        )
        self.assertEqual(result.status, IngestionStatus.FOREIGN_DOMAIN)
        self.assertIsNone(result.case)

    def test_completed_help_covers_request_never_rerouted(self):
        """M0 已被 April-closed 覆盖：接入即关单，不进待办。"""
        intake = make_intake()
        result = intake.ingest(
            raw(request_id="M0", origin="J3", minute=15)
        )
        self.assertEqual(result.status, IngestionStatus.CLOSED)
        self.assertEqual(result.case.status, CaseStatus.CLOSED)
        self.assertEqual(result.case.closed_under, "H-closed")
        self.assertEqual(intake.open_cases(), [])

    def test_stale_device_failure_does_not_revive_closed_request(self):
        """已办协助之后原设备补报的旧失败，不能把 M0 排上第二辆车。"""
        intake = make_intake()
        # 先有关闭记录（等同于早前已办）。
        closed = intake.ingest(
            raw(request_id="M0", origin="J3", minute=15)
        )
        self.assertEqual(closed.status, IngestionStatus.CLOSED)
        # 迟到的同请求旧失败仍然是关闭态，不会重开。
        late = intake.ingest(
            raw(request_id="M0", origin="J4", minute=18)
        )
        self.assertEqual(late.status, IngestionStatus.CLOSED)
        self.assertEqual(late.case.status, CaseStatus.CLOSED)

    def test_prior_help_flag_does_not_block_new_request_on_same_event(self):
        """X1 虽印证已办协助，但新申请 M1 不受 M0 覆盖范围影响。"""
        intake = make_intake()
        result = intake.ingest(raw(request_id="M1", origin="J"))
        self.assertEqual(result.status, IngestionStatus.ACCEPTED)
        self.assertEqual(result.case.status, CaseStatus.OPEN)

    def test_no_willingness_record_only(self):
        """本人未表达协助意愿：只留记录，不立待办、不占名额。"""
        intake = make_intake()
        result = intake.ingest(raw(want=False))
        self.assertEqual(result.status, IngestionStatus.NO_WILLINGNESS)
        self.assertEqual(intake.open_cases(), [])

    def test_unknown_device_task_rejected(self):
        """回执对齐不到设备任务号，拒绝接入。"""
        intake = make_intake()
        result = intake.ingest(raw(event="GHOST"))
        self.assertEqual(result.status, IngestionStatus.UNKNOWN_EVENT)

    def test_same_account_number_different_issuer_is_different_identity(self):
        """一区/08 与二区/08 是两个身份，互不合并。"""
        intake = make_intake()
        r1 = intake.ingest(
            raw(request_id="M2", account=A2, event="X2", origin="W")
        )
        r2 = intake.ingest(
            raw(request_id="M8", account=A2_OTHER, event="X3", origin="K")
        )
        self.assertEqual(r1.status, IngestionStatus.ACCEPTED)
        self.assertEqual(r2.status, IngestionStatus.ACCEPTED)
        self.assertEqual(len(intake.open_cases()), 2)


if __name__ == "__main__":
    unittest.main()
