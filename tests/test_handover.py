"""运行时交班（模式切换）的单元测试。

覆盖用户提出的全部硬约束：
- 边界：高打断低的嵌套状态在切换边界之外，请求只能登记；
- 归属：已受理急报写入原班记录，切换不改写归属，处理函数不属任何模式；
- 两种收尾策略（drain 排空旧班 / early 先上抄录班）的留存资源与在途事件处理；
- 负面 B：只移一个开放点使在途嵌套收尾超过旧交付承诺，旧交接不得办；
- 负面 C：接班人只获巡视（SAMPLE）权限时，到 CALIB 的抄录交付停止；
- 两班对同一组事件各持一份可查留件。
"""
import os
import unittest

from fwstack.analyzer import DRAIN, EARLY, analyze, handover_analysis
from fwstack.deliver import build_config
from fwstack.handover import HandoverError, run_handover
from fwstack.parser import parse_board_file, parse_program_file

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROG = os.path.join(ROOT, "examples/programs/sampler.fw")
PROG_LATE = os.path.join(ROOT, "examples/programs/sampler_late.fw")
BOARDS = os.path.join(ROOT, "examples/boards/boards.fwboard")

# 验收事件列：正常入口接一张巡视低级急报，再插入高级事件，随后提出切换
EVENTS = [
    {"at": 1000, "level": "low"},
    {"at": 1500, "level": "high"},
    {"at": 2900, "level": "high"},
    {"at": 3300, "level": "low"},
]
# 一格 1000us（0 基格号：[0,1000)=第0格，[1000,2000)=第1格，[2000,3000)=第2格……）
SLOT = 1000


def _ctx(board_name):
    prog = parse_program_file(PROG)
    board = parse_board_file(BOARDS, board_name)
    result = analyze(prog, board)
    cfg = build_config(result, "shared")
    report = handover_analysis(result, "SAMPLE", "CALIB")
    return prog, board, cfg, report


class HandoverStaticTests(unittest.TestCase):
    def setUp(self):
        self.prog, self.board, self.cfg, self.report = _ctx("HANDOVER")

    def test_report_has_boundary_resources_and_ownership(self):
        r = self.report
        self.assertTrue(r.permitted)
        self.assertIn("无活动", r.boundary)
        # 嵌套退栈 = 高级处理 200us + 低级处理 600us
        self.assertEqual(r.nested_unwind_us, 800)
        # 排空预算再叠加旧班前台总执行
        self.assertEqual(r.drain_budget_us, 800 + 2180)
        # 留存资源：drain 仅新班前台峰值；early 冻结旧班+新班
        self.assertEqual(r.policies[DRAIN].retained_bytes, 352)
        self.assertEqual(r.policies[EARLY].retained_bytes, 344 + 420 + 352)
        self.assertTrue(self.report.policies[EARLY].fits)
        # 归属规则文本明确：切换不改写已受理事件归属
        self.assertIn("不改写", r.ownership_rule)
        self.assertEqual(r.in_flight["low"]["owner"], "SAMPLE")
        self.assertEqual(r.in_flight["high"]["owner"], "SAMPLE")

    def test_early_policy_does_not_fit_small_board(self):
        board = parse_board_file(BOARDS, "NANO")
        report = handover_analysis(analyze(self.prog, board), "SAMPLE", "CALIB")
        self.assertTrue(report.policies[DRAIN].fits)
        self.assertFalse(report.policies[EARLY].fits)   # 1116B 放不进 896B 连续块

    def test_license_without_target_mode_not_permitted(self):
        report = handover_analysis(analyze(self.prog, self.board),
                                   "SAMPLE", "CALIB", licensed_modes=["SAMPLE"])
        self.assertFalse(report.permitted)
        self.assertTrue(any("CALIB" in x for x in report.reasons))


class DrainPolicyTests(unittest.TestCase):
    def setUp(self):
        self.prog, self.board, self.cfg, self.report = _ctx("HANDOVER")
        self.plan = {"from_mode": "SAMPLE", "to_mode": "CALIB",
                     "policy": DRAIN, "request_at": 1600}

    def test_drain_opens_only_after_nesting_unwinds(self):
        # 请求点 1600 正处在低级被高级嵌套期间：只能登记，开门必须等嵌套退栈
        hr = run_handover(self.cfg, EVENTS, self.plan, self.report,
                          base_dir=ROOT, slot_us=SLOT, prog=self.prog, board=self.board)
        self.assertTrue(hr.ok, hr.violations)
        # 开门时刻晚于最后一个旧班在途事件完成（1910），即嵌套已收尾
        self.assertGreaterEqual(hr.opened_at, 1910)
        self.assertEqual(hr.frozen, [])                 # 排空策略不产生冻结区

    def test_accepted_urgent_goes_to_old_shift_new_material_to_new(self):
        hr = run_handover(self.cfg, EVENTS, self.plan, self.report,
                          base_dir=ROOT, slot_us=SLOT, prog=self.prog, board=self.board)
        by_seq = {r.seq: r for r in hr.records}
        # 切换前已受理的 low(0) 与嵌套 high(1) 归旧班 SAMPLE
        self.assertEqual(by_seq[0].owner, "SAMPLE")
        self.assertEqual(by_seq[1].owner, "SAMPLE")
        # 切换后到达的 high(2)、low(3) 才归抄录班 CALIB
        self.assertEqual(by_seq[2].owner, "CALIB")
        self.assertEqual(by_seq[3].owner, "CALIB")
        # 巡视低级急报最迟第二格返回：1910us 落在第 1 格（0 基），即不晚于第二格
        self.assertLessEqual(hr.slot_of(by_seq[0].finished), 1)
        # drain 排空后才开门，新班材料必然晚于旧班急报（第四格出件由 early 路径保证）
        new_first = min(r.finished for r in hr.records if r.owner == "CALIB")
        self.assertGreater(new_first, by_seq[0].finished)

    def test_early_arriving_calib_request_is_held_until_open(self):
        # 在请求后、开门前再到一个事件：drain 必须先收存，开门后才受理且归新班
        events = EVENTS + [{"at": 2000, "level": "high"}]
        hr = run_handover(self.cfg, events, self.plan, self.report,
                          base_dir=ROOT, slot_us=SLOT, prog=self.prog, board=self.board)
        held = next(r for r in hr.records if r.seq == 4)
        self.assertEqual(held.owner, "CALIB")
        self.assertEqual(held.state, "served")
        self.assertGreaterEqual(held.started, hr.opened_at)

    def test_both_shifts_have_queryable_manifest_of_same_events(self):
        hr = run_handover(self.cfg, EVENTS, self.plan, self.report,
                          base_dir=ROOT, slot_us=SLOT, prog=self.prog, board=self.board)
        manifest = hr.manifest()
        self.assertEqual({r["seq"] for r in manifest["SAMPLE"]}, {0, 1})
        self.assertEqual({r["seq"] for r in manifest["CALIB"]}, {2, 3})
        # 两班留件覆盖同一组事件，且无遗漏
        self.assertEqual(len(manifest["SAMPLE"]) + len(manifest["CALIB"]), len(EVENTS))


class EarlyPolicyTests(unittest.TestCase):
    def setUp(self):
        self.prog, self.board, self.cfg, self.report = _ctx("HANDOVER")
        self.plan = {"from_mode": "SAMPLE", "to_mode": "CALIB",
                     "policy": EARLY, "request_at": 1600}

    def test_legacy_frames_frozen_and_new_events_served_early(self):
        hr = run_handover(self.cfg, EVENTS, self.plan, self.report,
                          base_dir=ROOT, slot_us=SLOT, prog=self.prog, board=self.board)
        self.assertTrue(hr.ok, hr.violations)
        self.assertEqual(len(hr.frozen), 1)            # 旧班帧区被冻结留底
        fr = hr.frozen[0]
        self.assertEqual(fr.owner, "SAMPLE")
        self.assertIn("lo_isr", fr.frames)             # 含在途低级嵌套链
        # 新班事件可早办：CALIB 首件启动早于旧班在途事件最终收尾
        old_finish = max(r.finished for r in hr.records if r.owner == "SAMPLE")
        new_start = min(r.started for r in hr.records if r.owner == "CALIB")
        self.assertLess(new_start, old_finish)
        # 来班抄录最迟第四格出件：新班首件完成落在第 3 格（0 基）
        new_first = min(r.finished for r in hr.records if r.owner == "CALIB")
        self.assertLessEqual(hr.slot_of(new_first), 3)

    def test_frozen_region_owner_preserved_and_not_touched(self):
        hr = run_handover(self.cfg, EVENTS, self.plan, self.report,
                          base_dir=ROOT, slot_us=SLOT, prog=self.prog, board=self.board)
        by_seq = {r.seq: r for r in hr.records}
        # 旧班在途的 low/high 恢复收尾后归属仍是 SAMPLE，未被新班改写
        self.assertEqual(by_seq[0].owner, "SAMPLE")
        self.assertEqual(by_seq[1].owner, "SAMPLE")
        self.assertEqual(by_seq[0].state, "served")
        self.assertEqual(by_seq[1].state, "served")
        # 开门留存 = 冻结旧帧区 + 新班活动栈，不超过静态承诺 1116B
        self.assertLessEqual(hr.retained_bytes,
                             self.report.policies[EARLY].retained_bytes)
        self.assertGreaterEqual(hr.retained_bytes, hr.frozen[0].bytes)


class HandoverNegativeTests(unittest.TestCase):
    def test_moving_single_open_point_breaks_teardown_promise(self):
        board = parse_board_file(BOARDS, "LOOSE")
        base = parse_program_file(PROG)
        late = parse_program_file(PROG_LATE)
        report = handover_analysis(analyze(base, board), "SAMPLE", "CALIB")
        cfg = build_config(analyze(base, board), "shared")
        events = [{"at": 1000, "level": "low"}, {"at": 1500, "level": "high"}]
        plan = {"from_mode": "SAMPLE", "to_mode": "CALIB", "policy": DRAIN,
                "request_at": 1200, "teardown_budget_us": report.nested_unwind_us}
        ok = run_handover(cfg, events, plan, report, prog=base, board=board)
        bad = run_handover(cfg, events, plan, report, prog=late, board=board)
        self.assertTrue(ok.ok)
        self.assertFalse(bad.ok)                      # 旧交接不得办
        self.assertTrue(any("超过旧交付件承诺" in v for v in bad.violations))

    def test_successor_with_only_patrol_license_stops_calib_delivery(self):
        prog, board, cfg, _ = _ctx("HANDOVER")
        report = handover_analysis(analyze(prog, board), "SAMPLE", "CALIB",
                                   licensed_modes=["SAMPLE"])
        plan = {"from_mode": "SAMPLE", "to_mode": "CALIB",
                "policy": DRAIN, "request_at": 1600}
        with self.assertRaises(HandoverError):
            run_handover(cfg, EVENTS, plan, report,
                         base_dir=ROOT, prog=prog, board=board)


if __name__ == "__main__":
    unittest.main()
