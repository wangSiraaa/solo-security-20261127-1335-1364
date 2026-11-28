"""路由层测试：距离优先、每班容量、语种窗口、公示顺序、改派、改约。"""

from __future__ import annotations

import unittest

from assist.events import AssistanceCase, CaseStatus
from assist.identity import AccountId
from assist.routing import OrderState, Router, SupportTeam
from assist.scheduling import (
    OrderKind,
    ReservationState,
    ServiceRequest,
    SubmissionResult,
    VoucherScheduler,
    Window,
)


def team(name, languages, base, minutes, limit, serves, quals):
    return SupportTeam(
        name=name,
        languages=tuple(languages),
        base=base,
        travel_rate=1,
        available_minutes=tuple(minutes),
        visit_limit=limit,
        qualifications=tuple(quals),
        travel_materials=("local_transport",),
        serves=tuple(serves),
    )


NORMAL_TEAM = team(
    "普通组", ["zh"], 1, [18], 1,
    [OrderKind.NORMAL], ["onsite"],
)
FRENCH_TEAM = team(
    "法语组", ["fr"], 6, [20], 1,
    [OrderKind.NORMAL, OrderKind.LANGUAGE],
    ["onsite", "interpreter:fr"],
)
NEAR_FRENCH = team(
    "近郊法语组", ["fr"], 5, [20], 1,
    [OrderKind.NORMAL, OrderKind.LANGUAGE],
    ["onsite", "interpreter:fr"],
)


def case(seq, request_id, language="fr", location=7,
         window=(20, 22), status=CaseStatus.OPEN) -> AssistanceCase:
    return AssistanceCase(
        request_id=request_id,
        account=AccountId("一区", "08"),
        person="楼",
        auth_event_id="X2",
        origins={"W"},
        latest_minute=19,
        want_support=True,
        status=status,
        sequence=seq,
        language=language,
        location=location,
        window=window,
    )


def submission(request_id, kind, window=Window(20, 22)):
    return SubmissionResult(
        request_id=request_id,
        receipt_id=f"R-{request_id}-{kind.value}",
        mode="test",
        state=ReservationState.RESERVED,
        window=window,
        kind=kind,
        missing=[],
        detail="test",
    )


class RoutingTests(unittest.TestCase):

    def test_nearest_qualified_team_wins(self):
        router = Router([FRENCH_TEAM, NEAR_FRENCH])
        # 站点 5：近郊法语组距离 0，法语组距离 1，应选更近的。
        orders = router.build_orders(
            [case(1, "M2", location=5)],
            {
                ("M2", OrderKind.NORMAL): submission("M2", OrderKind.NORMAL),
                ("M2", OrderKind.LANGUAGE): submission("M2", OrderKind.LANGUAGE),
            },
        )
        router.assign(orders)
        language_order = next(o for o in orders if o.kind == OrderKind.LANGUAGE)
        self.assertEqual(language_order.team, "近郊法语组")
        self.assertEqual(language_order.distance, 0)

    def test_visit_limit_enforced_per_shift(self):
        """同一班次上门数不超过 visit_limit，后来的单改走别的班次/队。"""
        small = team(
            "普通组", ["zh"], 1, [18], 1,
            [OrderKind.NORMAL], ["onsite"],
        )
        backup = team(
            "备用组", ["zh"], 9, [18], 1,
            [OrderKind.NORMAL], ["onsite"],
        )
        router = Router([small, backup])
        c1 = case(1, "M1", language=None, location=2, window=(18, 20))
        c2 = case(2, "M3", language=None, location=2, window=(18, 20))
        orders = router.build_orders(
            [c1, c2],
            {
                ("M1", OrderKind.NORMAL): submission("M1", OrderKind.NORMAL, Window(18, 20)),
                ("M3", OrderKind.NORMAL): submission("M3", OrderKind.NORMAL, Window(18, 20)),
            },
        )
        router.assign(orders)
        self.assertEqual(router.shift_usage(), {
            ("普通组", 18): 1,
            ("备用组", 18): 1,
        })

    def test_station_published_order_is_fifo(self):
        """按站点公示顺序（sequence）接件，先到先得紧俏班次。"""
        french_one_seat = team(
            "法语组", ["fr"], 6, [20], 1,
            [OrderKind.NORMAL, OrderKind.LANGUAGE],
            ["onsite", "interpreter:fr"],
        )
        router = Router([french_one_seat])
        first = case(1, "M2")
        later = case(2, "M4")
        orders = router.build_orders(
            [later, first],  # 故意乱序传入
            {
                ("M2", OrderKind.LANGUAGE): submission("M2", OrderKind.LANGUAGE),
                ("M4", OrderKind.LANGUAGE): submission("M4", OrderKind.LANGUAGE),
            },
        )
        router.assign(orders)
        by_request = {o.request_id: o for o in orders}
        self.assertEqual(by_request["M2"].state, OrderState.ASSIGNED)
        self.assertEqual(by_request["M4"].state, OrderState.UNASSIGNED)

    def test_language_order_outside_window_stays_unassisted(self):
        """法语支援时段后移到窗口之外：普通单照签，法语单保留未协助。"""
        router = Router([FRENCH_TEAM])
        c = case(1, "M2", window=(14, 16))  # 法语队 20 分班次在窗口外
        orders = router.build_orders(
            [c],
            {
                ("M2", OrderKind.NORMAL): submission("M2", OrderKind.NORMAL, Window(14, 16)),
                ("M2", OrderKind.LANGUAGE): submission("M2", OrderKind.LANGUAGE, Window(14, 16)),
            },
        )
        router.assign(orders)
        normal = next(o for o in orders if o.kind == OrderKind.NORMAL)
        language = next(o for o in orders if o.kind == OrderKind.LANGUAGE)
        self.assertEqual(normal.state, OrderState.SIGNED)
        self.assertEqual(language.state, OrderState.UNASSIGNED)
        self.assertIn("保留未协助", language.history[-1])

    def test_language_reassign_must_be_actually_feasible(self):
        """换语种必须实际改派：无合格队时维持原单。"""
        english = team(
            "英语组", ["en"], 3, [20], 1,
            [OrderKind.LANGUAGE], ["onsite", "interpreter:en"],
        )
        router = Router([FRENCH_TEAM, english])
        c = case(1, "M2")
        orders = router.build_orders(
            [c],
            {("M2", OrderKind.LANGUAGE): submission("M2", OrderKind.LANGUAGE)},
        )
        router.assign(orders)
        order = orders[0]
        original_team = order.team
        # 没有德语资格队：改派被拒，原班次恢复占用。
        router.reassign_language(order, "de")
        self.assertEqual(order.language, "fr")
        self.assertEqual(order.team, original_team)
        self.assertEqual(router.shift_usage()[(original_team, 20)], 1)
        # 英语有真实资格且有余量：改派成功并释放原班次。
        router.reassign_language(order, "en")
        self.assertEqual(order.language, "en")
        self.assertEqual(order.team, "英语组")
        self.assertEqual(router.shift_usage().get((original_team, 20)), 0)

    def test_reschedule_with_unassigned_receipt(self):
        """未派回单可改约到合规时间并立即重新派班。"""
        scheduler = VoucherScheduler("2026-11-28")
        scheduler.issue_voucher(Window(14, 16), seats=1)
        scheduler.issue_voucher(Window(20, 22), seats=1)
        router = Router([FRENCH_TEAM])
        c = case(1, "M2", window=(14, 16))
        orders = router.build_orders(
            [c],
            {("M2", OrderKind.LANGUAGE): scheduler.submit(
                ServiceRequest("M2", OrderKind.LANGUAGE, Window(14, 16), "fr")
            )},
        )
        router.assign(orders)
        order = orders[0]
        self.assertEqual(order.state, OrderState.UNASSIGNED)
        old_receipt = order.receipt_id
        router.reschedule(order, Window(20, 22), scheduler)
        self.assertEqual(order.state, OrderState.ASSIGNED)
        self.assertEqual(order.shift_minute, 20)
        self.assertNotEqual(order.receipt_id, old_receipt)

    def test_closed_case_never_builds_order(self):
        router = Router([NORMAL_TEAM, FRENCH_TEAM])
        orders = router.build_orders(
            [case(1, "M0", language="zh", status=CaseStatus.CLOSED)],
            {("M0", OrderKind.NORMAL): submission("M0", OrderKind.NORMAL)},
        )
        self.assertEqual(orders, [])


if __name__ == "__main__":
    unittest.main()
