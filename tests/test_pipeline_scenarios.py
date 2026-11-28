"""端到端场景测试：样本基线 + 题目点名的跨域/窗口外/迟到副本场景。"""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from assist.events import CaseStatus, IngestionStatus
from assist.identity import AccountId
from assist.pipeline import build_sample_pipeline, sample_raw_requests
from assist.routing import OrderState
from assist.scheduling import OrderKind, Window

BASE = Path(__file__).resolve().parent.parent


class BaselineTests(unittest.TestCase):

    def _run(self, mode):
        pipeline = build_sample_pipeline(BASE, mode=mode)
        return pipeline, pipeline.run(sample_raw_requests(BASE))

    def test_baseline_voucher_and_live(self):
        for mode in ("voucher", "live"):
            with self.subTest(mode=mode):
                pipeline, summary = self._run(mode)
                statuses = [(o, r, s) for o, r, s, _ in summary.ingestion]

                # J2 是 M1 的迟到副本：只处理一次。
                self.assertIn(
                    ("J", "M1", IngestionStatus.ACCEPTED), statuses
                )
                self.assertIn(
                    ("J2", "M1", IngestionStatus.MERGED), statuses
                )
                # M0 引用已完成的 April-closed：绝不重排。
                self.assertIn(
                    ("J3", "M0", IngestionStatus.CLOSED), statuses
                )

                cases = {c.request_id: c for c in summary.cases}
                self.assertEqual(cases["M0"].status, CaseStatus.CLOSED)
                self.assertEqual(cases["M0"].closed_under, "April-closed")
                self.assertEqual(cases["M1"].origins, {"J", "J2"})

                # 全样本只产生两趟上门：M1 普通 + M2 法语。
                self.assertEqual(len(summary.visits), 2)
                by_id = {o.order_id: o for o in summary.orders}
                self.assertEqual(
                    by_id["M1:normal"].state, OrderState.ASSIGNED
                )
                self.assertEqual(by_id["M1:normal"].team, "普通组")
                self.assertEqual(
                    by_id["M2:language"].state, OrderState.ASSIGNED
                )
                self.assertEqual(by_id["M2:language"].team, "法语组")
                # M0 根本不进路由。
                self.assertNotIn("M0:normal", by_id)

                # 每班限一次上门：两个班次都恰好占 1。
                self.assertEqual(
                    summary.shift_usage,
                    {("普通组", 18): 1, ("法语组", 20): 1},
                )

                # J2 迟到副本没有产生第二个容量占用。
                m1_visits = [
                    o for o in summary.visits if o.request_id == "M1"
                ]
                self.assertEqual(len(m1_visits), 1)

    def test_normal_request_books_and_returns_missing_materials(self):
        """初始一笔普通请求在两种服务中都真实预约并给出材料清单。"""
        for mode in ("voucher", "live"):
            with self.subTest(mode=mode):
                pipeline, summary = self._run(mode)
                normal = pipeline.submission("M1", OrderKind.NORMAL)
                self.assertEqual(
                    normal.missing,
                    ["身份凭证", "现场签到回执", "设备事件任务号"],
                )
                self.assertTrue(normal.receipt_id)

    def test_french_team_capacity_not_taken_by_normal_order(self):
        """M2 的法语支援班次留给真实法语申请，普通单不抢法语队。"""
        pipeline, summary = self._run("voucher")
        by_id = {o.order_id: o for o in summary.orders}
        self.assertEqual(by_id["M2:normal"].state, OrderState.SIGNED)
        self.assertIsNone(by_id["M2:normal"].team)
        self.assertEqual(
            by_id["M2:language"].team, "法语组"
        )

    def test_delivered_seats_distinct_from_request_records(self):
        """上门真实发生后名额转为已取用，与仅请求记录分栏。"""
        pipeline, summary = self._run("voucher")
        self.assertTrue(pipeline.scheduler.deliver("M1"))
        self.assertEqual(pipeline.scheduler.consumed_ids(), {"M1"})
        self.assertEqual(pipeline.scheduler.request_only_ids(), set())


class ScenarioBForeignDomainTests(unittest.TestCase):
    """只把 M2 的同域申请身份换成另域发行事件：支持队不派该单。"""

    def test_foreign_domain_m2_not_dispatched(self):
        pipeline = build_sample_pipeline(BASE, mode="live")
        # 认证请求保持原样，只把 M2 引用的设备事件换成另域发行的 X3。
        raws = [
            replace(r, auth_event_id="X3")
            if r.request_id == "M2" else r
            for r in sample_raw_requests(BASE)
        ]
        summary = pipeline.run(raws)
        m2_results = [
            s for o, r, s, _ in summary.ingestion if r == "M2"
        ]
        self.assertEqual(m2_results, [IngestionStatus.FOREIGN_DOMAIN])
        self.assertEqual(
            [o.request_id for o in summary.orders], ["M1"]
        )
        # 只有 M1 一趟上门，法语班次完全空出。
        self.assertEqual(len(summary.visits), 1)
        self.assertEqual(
            summary.shift_usage, {("普通组", 18): 1}
        )


class ScenarioCWindowOutsideTests(unittest.TestCase):
    """仅把法语支持时段后移到窗口之外：普通单照签，法语单保留未协助；
    客户改约后凭未派回单办理新的合规时间。"""

    def _pipeline_with_early_window(self):
        pipeline = build_sample_pipeline(BASE, mode="live")
        # 认证请求保持正确，只改 M2 的承诺窗口为法语队班次（20）之外。
        raws = [
            replace(r, window=(14, 16)) if r.request_id == "M2" else r
            for r in sample_raw_requests(BASE)
        ]
        return pipeline, raws

    def test_language_order_unassigned_normal_signed(self):
        pipeline, raws = self._pipeline_with_early_window()
        summary = pipeline.run(raws)
        by_id = {o.order_id: o for o in summary.orders}
        self.assertEqual(by_id["M2:normal"].state, OrderState.SIGNED)
        self.assertEqual(
            by_id["M2:language"].state, OrderState.UNASSIGNED
        )
        self.assertIsNone(by_id["M2:language"].team)
        # 法语队 20 分班次未被占用，容量留给真实合规申请。
        self.assertNotIn(("法语组", 20), summary.shift_usage)
        # M1 的普通上门不受影响。
        self.assertEqual(len(summary.visits), 1)

    def test_reschedule_unassigned_receipt_to_compliant_time(self):
        pipeline, raws = self._pipeline_with_early_window()
        summary = pipeline.run(raws)
        language_order = next(
            o for o in summary.orders if o.order_id == "M2:language"
        )
        self.assertEqual(language_order.state, OrderState.UNASSIGNED)
        old_receipt = language_order.receipt_id

        # 客户改约到法语队班次可达的合规窗口。
        moved = pipeline.router.reschedule(
            language_order, Window(20, 22), pipeline.scheduler
        )
        self.assertEqual(moved.state, OrderState.ASSIGNED)
        self.assertEqual(moved.team, "法语组")
        self.assertEqual(moved.shift_minute, 20)
        self.assertNotEqual(moved.receipt_id, old_receipt)
        self.assertEqual(
            pipeline.router.shift_usage().get(("法语组", 20)), 1
        )

    def test_voucher_mode_cannot_borrow_seat_for_reschedule(self):
        """凭单模式：目标窗口没有预划名额时改约失败，原名额保留不外借。"""
        from assist.scheduling import ReservationState

        pipeline = build_sample_pipeline(BASE, mode="voucher")
        raws = [
            replace(r, window=(14, 16)) if r.request_id == "M2" else r
            for r in sample_raw_requests(BASE)
        ]
        summary = pipeline.run(raws)
        language_order = next(
            o for o in summary.orders if o.order_id == "M2:language"
        )
        self.assertEqual(language_order.state, OrderState.UNASSIGNED)
        self.assertIn("M2", pipeline.scheduler.request_log)

        # 样本凭单只预划了 M1 的 [18,20) 与 M2 的 [20,22)；
        # M2 原在 [14,16) 无凭单，向 [20,22) 改约不得借用别人窗口的名额。
        w22 = Window(20, 22)
        free_before = pipeline.scheduler.ledger.free_seats(w22)
        change = pipeline.scheduler.change_window("M2", w22)
        self.assertEqual(change.state, ReservationState.RECORDED_ONLY)
        self.assertIn("未持有凭单预约", change.detail)
        # [20,22) 的预划名额原封不动，没有被这次改约借走。
        self.assertEqual(
            pipeline.scheduler.ledger.free_seats(w22), free_before
        )
        self.assertEqual(
            pipeline.scheduler.ledger.reserved_requests(w22), set()
        )


class FrenchCapacityReservationTests(unittest.TestCase):
    """M2 的法语支援应留给另一位有真实申请的人。"""

    def test_french_shift_goes_to_real_french_application(self):
        from assist.events import RawRequest
        from assist.scheduling import OrderKind

        pipeline = build_sample_pipeline(BASE, mode="live")
        raws = list(sample_raw_requests(BASE))
        # 另一位真实申请人“樊”，同样需要法语支援（同窗口、紧俏班次）。
        raws.append(
            RawRequest(
                request_id="M5",
                account=AccountId("一区", "09"),
                person="樊",
                origin="K",
                minute=19,
                want_support=True,
                auth_event_id="X2",
                language="fr",
                location=7,
                window=(20, 22),
                ticket="fr-local",
            )
        )
        # X2 原属一区/08，为 M5 补一个一区/09 的设备事件。
        from assist.events import DeviceOutcome
        pipeline.intake.register_outcome(
            DeviceOutcome(
                "X5", AccountId("一区", "09"), "verifiable"
            )
        )
        raws[-1] = replace(raws[-1], auth_event_id="X5")
        pipeline.scheduler.configure_window(Window(20, 22), seats=2)
        # 法语组每班限 1 次上门，为窗口补一个 21 分的第二班次。
        french = next(t for t in pipeline.router.teams if t.name == "法语组")
        pipeline.router.teams[
            pipeline.router.teams.index(french)
        ] = replace(french, available_minutes=(20, 21))

        summary = pipeline.run(raws)
        french_orders = [
            o for o in summary.orders if o.kind == OrderKind.LANGUAGE
        ]
        self.assertEqual(
            sorted(o.request_id for o in french_orders), ["M2", "M5"]
        )
        # 两个真实法语申请都能排上（两个班次各 1 次），且都由法语资格队承接。
        for order in french_orders:
            self.assertEqual(order.state, OrderState.ASSIGNED)
            self.assertEqual(order.team, "法语组")
        self.assertEqual(
            pipeline.router.shift_usage(),
            {
                ("普通组", 18): 1,
                ("法语组", 20): 1,
                ("法语组", 21): 1,
            },
        )


class StaleFailureEndToEndTests(unittest.TestCase):

    def test_late_old_failure_after_help_does_not_add_visit(self):
        """已办人工协助后，原设备迟到上报的旧失败不产生第二辆车。"""
        pipeline = build_sample_pipeline(BASE, mode="voucher")
        raws = list(sample_raw_requests(BASE))
        # 模拟原设备在 18 分补报 M0 的旧失败（新来源 J4）。
        m0 = next(r for r in raws if r.request_id == "M0")
        raws.append(replace(m0, origin="J4", minute=18))
        summary = pipeline.run(raws)
        m0_statuses = [
            s for o, r, s, _ in summary.ingestion if r == "M0"
        ]
        self.assertTrue(
            all(s == IngestionStatus.CLOSED for s in m0_statuses)
        )
        self.assertEqual(len(summary.visits), 2)
        self.assertNotIn(
            "M0", [o.request_id for o in summary.orders]
        )


if __name__ == "__main__":
    unittest.main()
