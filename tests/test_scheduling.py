"""两条排班路线测试：真实预约、欠缺材料、名额与请求记录分离、
离线承诺、凭单不可转借、实时改窗。"""

from __future__ import annotations

import unittest

from assist.scheduling import (
    LiveScheduler,
    OrderKind,
    ReservationState,
    ServiceRequest,
    VoucherScheduler,
    Window,
    missing_materials,
)

W18 = Window(18, 20)
W20 = Window(20, 22)
W22 = Window(22, 24)
DATE = "2026-11-28"


def req(request_id="M1", kind=OrderKind.NORMAL, window=W18,
        materials=frozenset()) -> ServiceRequest:
    return ServiceRequest(request_id, kind, window,
                          language="fr" if kind == OrderKind.LANGUAGE else None,
                          submitted_materials=materials)


class MissingMaterialsTests(unittest.TestCase):

    def test_normal_request_gets_checklist(self):
        """初始普通请求返回欠缺材料清单。"""
        missing = missing_materials(OrderKind.NORMAL, set())
        self.assertEqual(
            missing,
            ["身份凭证", "现场签到回执", "设备事件任务号"],
        )

    def test_language_request_requires_interpreter_materials(self):
        missing = missing_materials(OrderKind.LANGUAGE, set())
        self.assertIn("语种确认单", missing)
        self.assertIn("翻译窗口确认", missing)

    def test_submitted_materials_not_relisted(self):
        missing = missing_materials(
            OrderKind.NORMAL, {"身份凭证", "设备事件任务号"}
        )
        self.assertEqual(missing, ["现场签到回执"])


class VoucherSchedulerTests(unittest.TestCase):

    def test_offline_still_reserves_with_voucher(self):
        """凭单模式后端掉线仍可预约。"""
        scheduler = VoucherScheduler(DATE)
        scheduler.issue_voucher(W18, seats=1)
        result = scheduler.submit(req())
        self.assertEqual(result.state, ReservationState.RESERVED)
        self.assertTrue(result.receipt_id.startswith("VC-"))
        self.assertEqual(result.missing, missing_materials(OrderKind.NORMAL, set()))

    def test_window_seats_cannot_be_lent_elsewhere(self):
        """时段调换后，原凭单名额不能提前借给别的窗口。"""
        scheduler = VoucherScheduler(DATE)
        scheduler.issue_voucher(W18, seats=1)
        # W20 没有任何预划名额。
        first = scheduler.submit(req("M1"))
        self.assertEqual(first.state, ReservationState.RESERVED)
        moved = scheduler.change_window("M1", W20)
        self.assertEqual(moved.state, ReservationState.RESERVED)
        self.assertEqual(moved.window, W18)  # 原窗口名额保留
        self.assertIn("禁止跨窗口转借", moved.detail)
        # 原窗口名额仍被本人占用，后来者无法借座。
        other = scheduler.submit(req("M7", window=W18))
        self.assertEqual(other.state, ReservationState.REJECTED)

    def test_change_window_uses_target_separate_voucher(self):
        """目标窗口本身有预划空名额时允许改窗，原名额释放。"""
        scheduler = VoucherScheduler(DATE)
        scheduler.issue_voucher(W18, seats=1)
        scheduler.issue_voucher(W20, seats=1)
        scheduler.submit(req("M1"))
        moved = scheduler.change_window("M1", W20)
        self.assertEqual(moved.window, W20)
        self.assertEqual(scheduler.ledger.free_seats(W18), 1)
        self.assertEqual(scheduler.ledger.free_seats(W20), 0)

    def test_same_request_two_order_kinds_hold_one_seat(self):
        """普通单与法语单是同一趟上门，同窗口只占一个名额。"""
        scheduler = VoucherScheduler(DATE)
        scheduler.issue_voucher(W20, seats=1)
        normal = scheduler.submit(req("M2", OrderKind.NORMAL, W20))
        language = scheduler.submit(req("M2", OrderKind.LANGUAGE, W20))
        self.assertEqual(normal.state, ReservationState.RESERVED)
        self.assertEqual(language.state, ReservationState.RESERVED)
        self.assertEqual(normal.receipt_id, language.receipt_id)
        self.assertEqual(scheduler.ledger.free_seats(W20), 0)

    def test_consumed_seats_distinct_from_request_log(self):
        """人已取用的名额与仅留过请求的记录严格区分。"""
        scheduler = VoucherScheduler(DATE)
        scheduler.issue_voucher(W18, seats=2)
        scheduler.submit(req("M1"))
        self.assertTrue(scheduler.deliver("M1"))  # 上门真实发生
        self.assertEqual(scheduler.consumed_ids(), {"M1"})
        self.assertEqual(scheduler.request_only_ids(), set())
        refused = scheduler.submit(req("M5", window=W22))
        self.assertEqual(refused.state, ReservationState.REJECTED)
        # 被拒请求仍留痕，但绝不计入取用名额。
        self.assertIn("M5", scheduler.request_log)
        self.assertNotIn("M5", scheduler.consumed_ids())


class LiveSchedulerTests(unittest.TestCase):

    def test_live_reserves_only_with_real_application(self):
        scheduler = LiveScheduler(DATE, hub_online=True)
        scheduler.configure_window(W18, seats=1)
        result = scheduler.submit(req())
        self.assertEqual(result.state, ReservationState.RESERVED)
        self.assertEqual(scheduler.ledger.free_seats(W18), 0)

    def test_offline_cannot_promise_new_visit(self):
        """后端不在线：只登记请求，不承诺上门、不占名额。"""
        scheduler = LiveScheduler(DATE, hub_online=False)
        scheduler.configure_window(W18, seats=1)
        result = scheduler.submit(req())
        self.assertEqual(result.state, ReservationState.RECORDED_ONLY)
        self.assertEqual(scheduler.request_only_ids(), {"M1"})
        self.assertEqual(scheduler.ledger.free_seats(W18), 1)
        self.assertEqual(scheduler.consumed_ids(), set())

    def test_live_absorbs_same_day_window_change(self):
        """实时模式可吸收当天时段更改。"""
        scheduler = LiveScheduler(DATE, hub_online=True)
        scheduler.configure_window(W18, seats=1)
        scheduler.configure_window(W20, seats=1)
        scheduler.submit(req("M1"))
        moved = scheduler.change_window("M1", W20)
        self.assertEqual(moved.state, ReservationState.RESERVED)
        self.assertEqual(moved.window, W20)
        self.assertEqual(scheduler.ledger.free_seats(W18), 1)

    def test_offline_change_keeps_record_without_promise(self):
        scheduler = LiveScheduler(DATE, hub_online=False)
        scheduler.configure_window(W18, seats=1)
        scheduler.submit(req("M1"))
        moved = scheduler.change_window("M1", W20)
        self.assertEqual(moved.state, ReservationState.RECORDED_ONLY)
        self.assertIn("离线", moved.detail)

    def test_resubmit_is_idempotent(self):
        scheduler = LiveScheduler(DATE, hub_online=True)
        scheduler.configure_window(W18, seats=2)
        first = scheduler.submit(req("M1"))
        second = scheduler.submit(req("M1"))
        self.assertEqual(first.receipt_id, second.receipt_id)
        self.assertEqual(scheduler.ledger.free_seats(W18), 1)


if __name__ == "__main__":
    unittest.main()
