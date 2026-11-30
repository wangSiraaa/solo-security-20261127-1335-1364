"""进度合同与值班台监督的单元测试。

覆盖题目四条主线：
1. 分析席从模式/关键事件/开放点/有限等待上界，为每张样单生成可执行合同；
2. 正单在两次进度确认之间按预约等待，固定期限内确实完成，不触发复位；
3. 抽掉低级任务可推进到位的证据（保留高级回声）：到期停发该样单并请求
   有限复位，另一展演继续把样本交给另一名领件员；
4. 同一故障条件但部位维修权限锁定：只能挂维修，不能擅动相邻展演。
另含两种证法（固件记账 vs 外部监督）与两格采样预算的会计测试。
"""
import json
import os
import tempfile
import unittest

from fwstack.analyzer import analyze
from fwstack.contract import (
    ACCEPT,
    ALLOWED_WAITS,
    BUDGET_SLOTS_PER_TICKET,
    SUBMIT,
    WAIT,
    WORK,
    build_contracts,
    load_contracts,
)
from fwstack.deliver import build_config
from fwstack.model import SHARED
from fwstack.monitor import run_external, run_firmware
from fwstack.parser import parse_board_file, parse_program_file
from fwstack.supervisor import (
    COMPLETED,
    RUNNING,
    STUCK_MAINTENANCE_ONLY,
    STUCK_RESET_REQUESTED,
    WAITING_ALLOWED,
    CLERK_NAMES,
    DutyDesk,
    FirmwareProbe,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROG = os.path.join(ROOT, "examples/programs/sampler.fw")
BOARDS = os.path.join(ROOT, "examples/boards/boards.fwboard")
POS_EVENTS = os.path.join(ROOT, "examples/events_contract_positive.json")
FAULT_EVENTS = os.path.join(ROOT, "examples/events_contract_fault.json")


class ContractTests(unittest.TestCase):
    def setUp(self):
        prog = parse_program_file(PROG)
        board = parse_board_file(BOARDS, "NANO")
        self.contracts = build_contracts(analyze(prog, board), "SAMPLE")

    def test_one_ticket_per_level_with_ordered_milestones(self):
        self.assertEqual(set(self.contracts.tickets), {"high", "low"})
        # 样单命名：高级回声 echo，低级采样 sample
        self.assertEqual(self.contracts.tickets["high"].ticket, "echo")
        self.assertEqual(self.contracts.tickets["low"].ticket, "sample")
        for tc in self.contracts.tickets.values():
            kinds = [m.kind for m in tc.milestones]
            self.assertEqual(kinds[0], ACCEPT)
            self.assertEqual(kinds[-1], SUBMIT)
            # 受资写点恰好是受理与提交两个
            self.assertEqual([m.kind for m in tc.milestones if m.funded],
                             [ACCEPT, SUBMIT])
            self.assertEqual(tc.budget_slots, BUDGET_SLOTS_PER_TICKET)
            self.assertEqual(tc.allowed_waits, ALLOWED_WAITS)

    def test_wait_milestone_carries_closed_window_bound(self):
        # 等待上界取静态分析的最长封闭区间 W_L：high 为 950us
        hi = self.contracts.tickets["high"]
        waits = hi.wait_milestones()
        self.assertTrue(waits)
        self.assertEqual({m.max_wait_us for m in waits}, {950})
        # 固定期限取板卡 deadline
        self.assertEqual(hi.term_us, 1400)
        self.assertEqual(self.contracts.tickets["low"].term_us, 3000)

    def test_contract_round_trip_json(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.json")
            self.contracts.save(path)
            again = load_contracts(path)
            self.assertEqual(again.mode, "SAMPLE")
            self.assertEqual(
                [m.kind for m in again.tickets["low"].milestones],
                [m.kind for m in self.contracts.tickets["low"].milestones],
            )
            self.assertEqual(again.supervision_period_us, 20000)


class _BaseScenario(unittest.TestCase):
    runner = staticmethod(run_external)

    def setUp(self):
        prog = parse_program_file(PROG)
        board = parse_board_file(BOARDS, "NANO")
        self.result = analyze(prog, board)
        self.contracts = build_contracts(self.result, "SAMPLE")
        self.cfg = build_config(self.result, SHARED)
        with open(POS_EVENTS, encoding="utf-8") as fh:
            self.pos_events = json.load(fh)
        with open(FAULT_EVENTS, encoding="utf-8") as fh:
            self.fault_events = json.load(fh)

    def scenario(self, events, drop=None):
        desk, rep = self.runner(
            self.cfg, self.contracts, events, "SAMPLE",
            base_dir=ROOT, drop_evidence=drop,
        )
        return desk, rep

    @staticmethod
    def latest_states(desk):
        # 终局裁决只发一次，从累计裁决里取每个展演的最新状态
        out = {}
        for v in desk.verdicts:
            out[v.level] = v.state
        return out


class PositiveTicketTests(_BaseScenario):
    def test_waiting_between_confirmations_then_completes(self):
        desk, rep = self.scenario(self.pos_events)
        # 第一次确认落在 high 受理(950)之后、其等待点(1090)上
        first = desk.tick(1090)
        states = {v.level: v.state for v in first}
        if self.runner is run_firmware:
            # 固件记账能直接观测到开放点等待
            self.assertEqual(states["high"], WAITING_ALLOWED)
        else:
            # 外部监督只看受理/提交，等待期间状态是推进中，也不是故障
            self.assertIn(states["high"], (RUNNING, WAITING_ALLOWED))
        # 越过全部固定期限后终局：两张样单都在期限内完成
        desk.tick(4001)
        self.assertEqual(self.latest_states(desk),
                         {"high": COMPLETED, "low": COMPLETED})
        self.assertEqual(desk.reset_log, [])
        self.assertEqual(desk.stop_issue, set())

    def test_clerks_receive_only_their_own_show_samples(self):
        desk, _ = self.scenario(self.pos_events)
        desk.tick(4001)
        # echo_clerk 收 high 两份（含先到先等的那张），sample_clerk 收 low 一份
        self.assertEqual(len(desk.clerks["high"].received), 2)
        self.assertEqual(len(desk.clerks["low"].received), 1)
        self.assertTrue(all(f.level == "high"
                            for f in desk.clerks["high"].received))
        self.assertTrue(all(f.level == "low"
                            for f in desk.clerks["low"].received))
        self.assertEqual(desk.clerks["high"].name, CLERK_NAMES["high"])


class FaultInjectionTests(_BaseScenario):
    def test_withheld_low_submit_stops_only_low_and_requests_reset(self):
        desk, rep = self.scenario(self.fault_events, drop={"low"})
        # 回放里 low 的最后写入证物被抽走，high 回声全部正常
        self.assertEqual(
            [r.state for r in rep.records if r.level == "low"],
            ["evidence_withheld"],
        )
        self.assertTrue(all(r.state == "served"
                            for r in rep.records if r.level == "high"))
        # 期限内（low deadline=4000）不判故障，只算推进中
        self.assertTrue(all(v.state != STUCK_RESET_REQUESTED
                            for v in desk.tick(3999)))
        desk.tick(4001)
        verdict = self.latest_states(desk)
        self.assertEqual(verdict["low"], STUCK_RESET_REQUESTED)
        self.assertEqual(verdict["high"], COMPLETED)
        # 只停发 low，high 回声继续
        self.assertEqual(desk.stop_issue, {"low"})
        self.assertIn("sample_site", desk.reset_log[0])
        # 停发后再派 low 被拒，high 仍可派单
        with self.assertRaises(RuntimeError):
            desk.issue("low", 9, 5000)
        desk.issue("high", 9, 5000)
        # 领件员：high 照常收件，low 一件都没有
        self.assertEqual(len(desk.clerks["high"].received), 2)
        self.assertEqual(len(desk.clerks["low"].received), 0)

    def test_limited_reset_touches_only_the_faulty_show(self):
        desk, _ = self.scenario(self.fault_events, drop={"low"})
        desk.tick(4001)
        msg = desk.apply_limited_reset("low")
        self.assertIn("sample_site", msg)
        self.assertNotIn("low", desk.stop_issue)          # low 恢复派单
        # high 全程未被停发，复位动作没有碰到它
        self.assertNotIn("high", desk.stop_issue)
        self.assertTrue(all("high" not in log for log in desk.reset_log
                            if "RESET-OK" in log))
        desk.issue("low", 9, 5000)                        # 复位后可重新派单

    def test_locked_site_can_only_file_maintenance(self):
        desk, _ = self.scenario(self.fault_events, drop={"low"})
        site = desk.lock_site("low")
        self.assertEqual(site, "sample_site")
        desk.tick(4001)
        states = self.latest_states(desk)
        self.assertEqual(states["low"], STUCK_MAINTENANCE_ONLY)
        self.assertEqual(desk.reset_log, [])              # 没有自行复位
        self.assertTrue(any(t.startswith("MAINT[sample_site]")
                            for t in desk.maintenance_tickets))
        # 维修权限锁定：自行复位被驳回
        reject = desk.apply_limited_reset("low")
        self.assertIn("驳回", reject)
        # 同一份故障条件，旁边那场 high 仍正常完成、未被锁定波及
        self.assertEqual(states["high"], COMPLETED)
        self.assertEqual(len(desk.clerks["high"].received), 2)

    def test_second_supervision_cycle_still_locked_is_idempotent(self):
        desk, _ = self.scenario(self.fault_events, drop={"low"})
        desk.lock_site("low")
        desk.tick(4001)
        # 第二个监督周期再次确认同一故障：继续挂维修，不升级成复位
        desk.tick(8001)
        self.assertEqual(desk.stop_issue, {"low"})
        self.assertTrue(all("RESET[" in t or "RESET-OK" not in t
                            for t in desk.maintenance_tickets))
        self.assertEqual(
            sum(1 for t in desk.maintenance_tickets if "sample_site" in t),
            len(desk.maintenance_tickets),
        )


class FirmwareMethodTests(FaultInjectionTests):
    runner = staticmethod(run_firmware)


class ExternalMethodTests(FaultInjectionTests):
    runner = staticmethod(run_external)


class BudgetAccountingTests(unittest.TestCase):
    def setUp(self):
        prog = parse_program_file(PROG)
        board = parse_board_file(BOARDS, "NANO")
        self.contracts = build_contracts(analyze(prog, board), "SAMPLE")

    def test_two_slots_fund_accept_and_submit_work_is_unseen_wait_free(self):
        probe = FirmwareProbe(self.contracts)
        f_accept = probe.progress(0, "low", ACCEPT, 100)
        f_work = probe.progress(0, "low", WORK, 120)
        f_wait = probe.progress(0, "low", WAIT, 140, open_point="op:x")
        f_submit = probe.progress(0, "low", SUBMIT, 200)
        self.assertTrue(f_accept.visible and f_submit.visible)
        self.assertFalse(f_work.visible)            # 业务节点无预算=未见
        self.assertTrue(f_wait.visible)             # 等待不耗预算
        self.assertEqual(probe.slots[("low", 0)], 0)

    def test_budget_is_per_ticket_not_shared_across_arrivals(self):
        probe = FirmwareProbe(self.contracts)
        # high 一个周期两张样单，各自独立两格，第二张不应被第一张耗尽预算
        for seq in (0, 1):
            self.assertTrue(probe.progress(seq, "high", ACCEPT, seq).visible)
            self.assertTrue(probe.progress(seq, "high", SUBMIT, seq + 1).visible)
        self.assertEqual(probe.slots[("high", 0)], 0)
        self.assertEqual(probe.slots[("high", 1)], 0)

    def test_exhausted_slots_make_funded_write_unseen(self):
        probe = FirmwareProbe(self.contracts)
        probe.progress(0, "low", ACCEPT, 1)
        probe.progress(0, "low", SUBMIT, 2)
        # 预算已空，再来一个受资写点只能未见（写点丢失），值班台据此判缺证
        extra = probe.progress(0, "low", SUBMIT, 3)
        self.assertFalse(extra.visible)


class ReplayBackwardCompatTests(unittest.TestCase):
    def test_replay_without_probe_unchanged(self):
        prog = parse_program_file(PROG)
        board = parse_board_file(BOARDS, "NANO")
        cfg = build_config(analyze(prog, board), SHARED)
        events = [
            {"at": 1000, "level": "low"},
            {"at": 1500, "level": "high"},
            {"at": 1900, "level": "high"},
        ]
        from fwstack.interpreter import replay
        rep = replay(cfg, events, mode="SAMPLE", base_dir=ROOT)
        self.assertTrue(rep.ok, rep.violations)
        self.assertEqual([r.state for r in rep.records],
                         ["served", "served", "served"])
        self.assertEqual(rep.peak_bytes, 624)


if __name__ == "__main__":
    unittest.main()
