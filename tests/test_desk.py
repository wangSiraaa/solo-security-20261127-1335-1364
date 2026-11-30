"""事件服务合同与板边受理处的单元测试：python3 -m unittest discover -s tests。"""
import os
import unittest

from fwstack.analyzer import analyze
from fwstack.contract import build_contract
from fwstack.deliver import build_config
from fwstack.desk import (
    ACCEPTED,
    CREDIT,
    PENDING,
    REJECTED,
    SERVED,
    STATIC,
    TOPUP,
    WAITLISTED,
    AcceptanceDesk,
    Request,
)
from fwstack.interpreter import ReplayError, replay
from fwstack.model import SHARED
from fwstack.parser import parse_board_file, parse_program_file

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROG = os.path.join(ROOT, "examples/programs/sampler.fw")
PROG_HEAVY = os.path.join(ROOT, "examples/programs/sampler_heavy.fw")
BOARDS = os.path.join(ROOT, "examples/boards/boards.fwboard")

NANO = parse_board_file(BOARDS, "NANO")
P = NANO.sample_period


def make(prog_path=PROG, policy=STATIC):
    result = analyze(parse_program_file(prog_path), NANO)
    contract = build_contract(result)
    cfg = build_config(result, SHARED)
    desk = AcceptanceDesk(cfg, contract, policy=policy, base_dir=ROOT)
    return desk, contract


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.contract = make()[1]

    def test_contract_levels_match_analysis(self):
        hi, lo = self.contract.level("high"), self.contract.level("low")
        self.assertEqual((hi.arrivals_per_period, hi.queue_slots), (2, 1))
        self.assertEqual((lo.arrivals_per_period, lo.queue_slots), (1, 1))
        self.assertEqual(hi.service_us, 200)
        self.assertEqual(lo.service_us, 600)
        # 从中断开放范围推导的时间关系
        self.assertEqual(hi.worst_response_us, 1150)
        self.assertEqual(lo.worst_response_us, 1950)
        self.assertEqual(hi.deadline_us, 1400)
        self.assertEqual(lo.deadline_us, 3000)

    def test_occupancy_extends_past_period_flip(self):
        # 已应答没完成的请求，其预算保留到 到达+最坏响应，跨格不回收
        lo = self.contract.level("low")
        self.assertEqual(lo.occupies_until(9 * P + 19000), 9 * P + 19000 + 1950)
        self.assertGreater(lo.occupies_until(9 * P + 19000), 10 * P)

    def test_heavy_firmware_marks_contract_gap(self):
        _, contract = make(PROG_HEAVY)
        self.assertTrue(any("响应违约" in g and "high" in g for g in contract.gaps))
        # 加重只动了上游低级处理：low 的最坏响应恰好仍在界限内
        self.assertEqual(contract.level("low").worst_response_us, 3000)
        self.assertEqual(contract.level("high").worst_response_us, 1420)


class MultiPeriodReplayTests(unittest.TestCase):
    def setUp(self):
        result = analyze(parse_program_file(PROG), NANO)
        self.cfg = build_config(result, SHARED)

    def test_idle_tail_arrival_is_served_in_its_period(self):
        # 前台 2180us 就跑完，格尾 19000us 到达的事件在空闲段立即兑付
        rep = replay(self.cfg, [{"at": 19000, "level": "low"}], base_dir=ROOT)
        self.assertTrue(rep.ok, rep.violations)
        rec = rep.records[0]
        self.assertEqual(rec.state, "served")
        self.assertEqual(rec.started, 19000)

    def test_backlog_crosses_period_boundary(self):
        # 第 9 格尾的低级事件处理到第 10 格：积压跨格可被真实观测
        events = [{"at": 9 * P + 19900, "level": "high"}]
        rep = replay(self.cfg, events, periods=11, base_dir=ROOT)
        self.assertTrue(rep.ok, rep.violations)
        rec = rep.records[0]
        self.assertEqual(rec.state, "served")
        self.assertGreater(rec.finished, 10 * P)   # 完成时刻跨过格子边界

    def test_arrival_bound_is_per_period(self):
        # 每格 high 上界 2：同一格 3 个被拒，分散到两格则合法
        with self.assertRaises(ReplayError):
            replay(self.cfg, [{"at": i * 100, "level": "high"} for i in range(3)],
                   periods=2, base_dir=ROOT)
        events = ([{"at": i * 100, "level": "high"} for i in range(2)]
                  + [{"at": P + 100, "level": "high"}])
        rep = replay(self.cfg, events, periods=2, base_dir=ROOT)
        self.assertTrue(rep.ok, rep.violations)

    def test_event_outside_schedule_rejected(self):
        with self.assertRaises(ReplayError):
            replay(self.cfg, [{"at": 2 * P, "level": "low"}], periods=2, base_dir=ROOT)

    def test_credit_allow_extends_bound_per_period(self):
        events = [{"at": 100, "level": "low"}, {"at": 200, "level": "low"}]
        with self.assertRaises(ReplayError):
            replay(self.cfg, events, base_dir=ROOT)
        rep = replay(self.cfg, events, base_dir=ROOT,
                     credit_allow={("low", 0): 1})
        self.assertTrue(rep.ok, rep.violations)
        self.assertEqual([r.state for r in rep.records], ["served", "served"])


class DeskBaselineTests(unittest.TestCase):
    """幕一：跨周期各接一笔普通与一笔紧急并实交。"""

    def test_cross_period_normal_and_urgent_both_delivered(self):
        desk, _ = make()
        desk.register_port("SAMPLE", 9, 10)
        t1 = desk.submit(Request("N-9", "SAMPLE", "low", 9 * P + 19000))
        t2 = desk.submit(Request("U-10", "SAMPLE", "high", 10 * P + 100))
        self.assertEqual(t1.status, ACCEPTED)
        self.assertEqual(t2.status, ACCEPTED)
        self.assertEqual((t1.slot, t2.slot), ("low#0@p9", "high#0@p10"))
        receipts = desk.run()
        self.assertEqual(receipts["N-9"].state, SERVED)
        self.assertEqual(receipts["U-10"].state, SERVED)
        self.assertLessEqual(receipts["N-9"].response, 3000)
        self.assertLessEqual(receipts["U-10"].response, 1400)
        self.assertTrue(desk.replays["SAMPLE"].ok)

    def test_unregistered_source_rejected(self):
        desk, _ = make()
        desk.register_port("SAMPLE", 9)
        tok = desk.submit(Request("X", "SAMPLE", "low", 10 * P + 100))
        self.assertEqual(tok.status, REJECTED)
        self.assertIn("来源未核准", tok.reason)
        tok2 = desk.submit(Request("Y", "CALIB", "low", 9 * P + 100))
        self.assertEqual(tok2.status, REJECTED)   # CALIB 未登记第 9 格


class DeskHeavyBacklogTests(unittest.TestCase):
    """幕二：加重上游低级处理到旧积压跨格，保留急件、挪普通到待办。"""

    def test_heavy_backlog_keeps_urgent_defers_normal(self):
        desk, contract = make(PROG_HEAVY)
        self.assertTrue(contract.gaps)            # 已超出允许的固件界限
        desk.register_port("SAMPLE", 9, 10)
        t_old = desk.submit(Request("N-9", "SAMPLE", "low", 9 * P + 19000))
        t_new = desk.submit(Request("N-10", "SAMPLE", "low", 10 * P + 50))
        t_urg = desk.submit(Request("U-10", "SAMPLE", "high", 10 * P + 100))
        # 旧积压跨期占用没还掉，新来的普通件挪到待办；急件保留独立容量
        self.assertEqual(t_old.status, ACCEPTED)
        self.assertEqual(t_new.status, WAITLISTED)
        self.assertIn("跨期占用", t_new.reason)
        self.assertEqual(t_urg.status, ACCEPTED)
        receipts = desk.run()
        old, new, urg = receipts["N-9"], receipts["N-10"], receipts["U-10"]
        self.assertEqual(old.state, SERVED)
        self.assertGreater(old.finished, 10 * P)  # 旧积压真实跨过边界
        self.assertEqual(urg.state, SERVED)
        self.assertLessEqual(urg.response, 1400)  # 急件独立期限不受影响
        self.assertEqual(new.state, PENDING)      # 普通件在待办
        self.assertTrue(desk.replays["SAMPLE"].ok)


class DeskUrgentSlotTests(unittest.TestCase):
    """幕三：恢复界限后，合法急件先领走余量，第二申请不得收到同一空格。"""

    def test_no_double_promise_of_same_slot(self):
        desk, contract = make()                    # 基线固件：在允许界限内
        self.assertFalse(contract.gaps)
        desk.register_port("SAMPLE", 9, 10)
        t1 = desk.submit(Request("U-9", "SAMPLE", "high", 9 * P + 19900))
        t2 = desk.submit(Request("U-10a", "SAMPLE", "high", 10 * P + 50))
        t3 = desk.submit(Request("U-10b", "SAMPLE", "high", 10 * P + 120))
        self.assertEqual(t1.status, ACCEPTED)      # 合法急件先领走余量
        self.assertEqual(t2.status, ACCEPTED)
        self.assertNotEqual(t1.slot, t2.slot)      # 第二申请领到另一空格
        self.assertEqual(t3.status, WAITLISTED)    # 不得收到同一空格的承诺
        receipts = desk.run()
        self.assertEqual(receipts["U-9"].state, SERVED)
        self.assertEqual(receipts["U-10a"].state, SERVED)
        self.assertEqual(receipts["U-10b"].state, PENDING)
        # 账位上同一保证从不重复出让
        slots = [g.slot for g in desk.guarantees]
        self.assertEqual(len(slots), len(set(slots)))


class DeskPolicyTests(unittest.TestCase):
    """幕四：两种政策按同一课表、板和接件权兑现已受理正单。"""

    def _run(self, policy, urgent=False):
        desk, _ = make(policy=policy)
        desk.register_port("SAMPLE", 11)
        desk.submit(Request("N-reg", "SAMPLE", "low", 11 * P + 100))
        desk.submit(Request("N-top", "SAMPLE", "low", 11 * P + 200, kind=TOPUP))
        if urgent:
            desk.submit(Request("U-a", "SAMPLE", "high", 11 * P + 300))
            desk.submit(Request("U-b", "SAMPLE", "high", 11 * P + 400))
        return desk, desk.run()

    def test_static_policy_defers_topup(self):
        desk, receipts = self._run(STATIC)
        self.assertEqual(receipts["N-reg"].state, SERVED)
        self.assertEqual(receipts["N-top"].state, PENDING)   # 候补多等
        self.assertIsNone(desk.tokens["N-top"].credit)

    def test_credit_policy_serves_topup_same_period(self):
        desk, receipts = self._run(CREDIT)
        self.assertEqual(receipts["N-reg"].state, SERVED)
        self.assertEqual(receipts["N-top"].state, SERVED)    # 借信用即格兑付
        self.assertIsNotNone(desk.tokens["N-top"].credit)
        # 同一课表/板/接件权下，正单 N-reg 在两种政策下同样兑现
        _, static_receipts = self._run(STATIC)
        self.assertEqual(receipts["N-reg"].response,
                         static_receipts["N-reg"].response)

    def test_credit_revoked_when_urgents_arrive(self):
        desk, receipts = self._run(CREDIT, urgent=True)
        self.assertEqual(receipts["U-a"].state, SERVED)
        self.assertEqual(receipts["U-b"].state, SERVED)
        self.assertEqual(receipts["N-reg"].state, SERVED)
        # 紧急件领走抵押的账位，信用被收回，补单回到待办
        self.assertEqual(receipts["N-top"].state, PENDING)
        self.assertNotIn("N-top", desk.credits)

    def test_topup_only_for_normal_level(self):
        desk, _ = make(policy=CREDIT)
        desk.register_port("SAMPLE", 11)
        tok = desk.submit(Request("U-top", "SAMPLE", "high", 11 * P + 100,
                                  kind=TOPUP))
        self.assertEqual(tok.status, REJECTED)   # 紧急件没有补单，只有正单


if __name__ == "__main__":
    unittest.main()
