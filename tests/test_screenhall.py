"""screenhall 优先级反转教具的单元测试：python3 -m unittest discover -s tests。

覆盖：
  - 解析期校验（持证名单、占区越界、显示位重叠）
  - 三作业教室：naive 急报违约，PIP/PCP 急报真正渲示且全部按时
  - 阻塞只计入真实工序：急报等待拍数等于低持有人剩余临界区
  - 延堂教室：占区越过急报截止 -> 拒排、除名、不出正式页
  - 嵌套持锁的 LIFO 提级/恢复
  - 无急报开窗：不触发任何提级，其余作业节拍真实保留
  - 值守台：预留内存冲突拒开机；正式页只收录真正完工的作业
"""
import os
import tempfile
import unittest

from screenhall.analyzer import analyze_hall
from screenhall.guard import inspect, write_license, write_page
from screenhall.loader import HallSpecError, load_hall_file
from screenhall.model import NAIVE, PCP, PIP
from screenhall.scheduler import schedule

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HALL = os.path.join(ROOT, "examples/hall")


def hall(name):
    return load_hall_file(os.path.join(HALL, name))


class LoaderTests(unittest.TestCase):
    def test_loads_three_job(self):
        h = hall("three_job.json")
        self.assertEqual(set(h.jobs), {"L", "M", "H"})
        self.assertEqual(h.regions["DISP"].ceiling_rank, 3)  # 急报是天花板
        self.assertEqual(h.regions["DISP"].bit_range_label(),
                         "DISP[0x400,0x420)")

    def test_rejects_unlicensed_reader(self):
        text = """
        {"hall": "bad", "horizon": 20,
         "regions": [{"name": "R", "start": 0, "size": 4, "users": ["meter"]}],
         "jobs": [{"name": "H", "level": "urgent", "release": 0,
                   "deadline": 10, "compute": 2,
                   "ops": [{"at": 0, "region": "R", "hold": 1}]}]}
        """
        with self.assertRaises(HallSpecError):
            from screenhall.loader import load_hall_text
            load_hall_text(text)

    def test_rejects_lock_outside_compute(self):
        text = """
        {"hall": "bad", "horizon": 20,
         "regions": [{"name": "R", "start": 0, "size": 4,
                      "users": ["meter", "urgent"]}],
         "jobs": [{"name": "L", "level": "meter", "release": 0,
                   "deadline": 10, "compute": 2,
                   "ops": [{"at": 1, "region": "R", "hold": 5}]}]}
        """
        with self.assertRaises(HallSpecError):
            from screenhall.loader import load_hall_text
            load_hall_text(text)

    def test_rejects_overlapping_regions(self):
        text = """
        {"hall": "bad", "horizon": 20,
         "regions": [
           {"name": "A", "start": 0, "size": 8, "users": ["meter"]},
           {"name": "B", "start": 4, "size": 8, "users": ["meter"]}],
         "jobs": [{"name": "L", "level": "meter", "release": 0,
                   "deadline": 10, "compute": 2}]}
        """
        with self.assertRaises(HallSpecError):
            from screenhall.loader import load_hall_text
            load_hall_text(text)


class ThreeJobInversionTests(unittest.TestCase):
    def setUp(self):
        self.h = hall("three_job.json")

    def test_naive_lets_medium_starve_urgent(self):
        result = schedule(self.h, NAIVE)
        self.assertFalse(result.schedulable)
        h = result.job("H")
        self.assertEqual(h.state, "missed")          # 急报被挡，未渲示
        m = result.job("M")
        self.assertEqual(m.state, "done")            # 中抄印反而先完工

    def test_pip_boosts_holder_until_release(self):
        result = schedule(self.h, PIP)
        self.assertTrue(result.schedulable)
        h, l, m = result.job("H"), result.job("L"), result.job("M")
        # 急报后来真正渲示，且恰在截止拍兑现
        self.assertEqual(h.state, "done")
        self.assertLessEqual(h.finished, h.job.deadline)
        # 低作业两道工序完整
        self.assertEqual(l.executed, l.job.compute)
        self.assertEqual(l.state, "done")
        # 中抄印也在自己规定时间完工
        self.assertEqual(m.state, "done")
        self.assertLessEqual(m.finished, m.job.deadline)
        # 提级与恢复都真实发生过
        kinds = [e.kind for e in result.trace]
        self.assertIn("boost", kinds)
        self.assertIn("restore", kinds)
        # 急报的入区等待恰为低持有人剩余临界区长度（3 拍），阻塞只算真实工序
        self.assertEqual(h.waits[0].wait_ticks, 3)
        self.assertIsNotNone(h.waits[0].released_at)

    def test_pcp_ceiling_protocol(self):
        result = schedule(self.h, PCP)
        self.assertTrue(result.schedulable)
        self.assertEqual(result.job("H").state, "done")
        # PCP 在拿区瞬间即提级（早于急报到达），不存在“等待后才继承”
        first_boost = next(e for e in result.trace if e.kind == "boost")
        self.assertEqual(first_boost.job, "L")

    def test_naive_never_boosts(self):
        result = schedule(self.h, NAIVE)
        self.assertFalse(any(e.kind == "boost" for e in result.trace))

    def test_static_analysis_marks_naive_undeliverable_only_as_contract(self):
        analysis = analyze_hall(self.h)
        self.assertTrue(analysis.ok)                       # 静态 RTA 全部达标
        self.assertFalse(analysis.contracts[NAIVE].allowed)
        self.assertTrue(analysis.contracts[PIP].allowed)
        self.assertTrue(analysis.contracts[PCP].allowed)
        # 急报的阻塞上界 B 取低持有人最长临界区 3
        self.assertEqual(analysis.job_reports["H"].blocking, 3)


class OverrunTests(unittest.TestCase):
    def setUp(self):
        self.h = hall("overrun.json")
        self.analysis = analyze_hall(self.h)

    def test_overrun_gap_and_no_protocol_rescues(self):
        self.assertFalse(self.analysis.ok)
        lr = self.analysis.job_reports["L"]
        self.assertTrue(lr.critical_overruns_urgent)
        self.assertGreater(lr.critical_section_end,
                           self.h.jobs["H"].deadline)
        for protocol in (NAIVE, PIP, PCP):
            self.assertFalse(self.analysis.simulations[protocol].schedulable)
        self.assertTrue(
            any("不能排课" in g and "除名" in g for g in self.analysis.gaps)
        )

    def test_guard_denies_and_writes_no_page(self):
        guard = inspect(self.h, self.analysis)
        self.assertFalse(guard.admitted)
        with tempfile.TemporaryDirectory() as tmp:
            license_path = os.path.join(tmp, "lic.json")
            page_path = os.path.join(tmp, "page.json")
            write_license(license_path, self.h, self.analysis, guard, PIP)
            self.assertTrue(os.path.exists(license_path))
            self.assertFalse(os.path.exists(page_path))  # 拒排不出正式页


class NestedTests(unittest.TestCase):
    def test_lifo_nested_restore(self):
        result = schedule(hall("nested.json"), PIP)
        self.assertTrue(result.schedulable)
        l = result.job("L")
        # 内层 DISP 先归还（降一级），外层 PAGE 再归还（恢复本征级）
        releases = [e for e in result.trace if e.kind == "release" and e.job == "L"]
        self.assertEqual([e.detail.split()[1] for e in releases],
                         ["DISP[0x400,0x420)", "PAGE[0x480,0x490)"])
        restores = [e for e in result.trace if e.kind == "restore" and e.job == "L"]
        self.assertEqual(len(restores), 2)
        # 最终恢复到低级本征
        self.assertIsNone(l.boost_rank)
        self.assertEqual(l.held, [])


class NoUrgentWindowTests(unittest.TestCase):
    def setUp(self):
        self.h = hall("no_urgent.json")

    def test_pcp_ceiling_never_reaches_urgent(self):
        # 无高级使用者：天花板即中级，没有任何作业被抬到高级急报级
        result = schedule(self.h, PCP)
        self.assertTrue(result.schedulable)
        self.assertEqual(self.h.regions["DISP"].ceiling_rank, 2)
        for ev in result.trace:
            if ev.kind == "boost":
                self.assertIn("中级抄印", ev.detail)
                self.assertNotIn("高级急报", ev.detail)

    def test_pip_only_inherits_to_real_waiter(self):
        # PIP 仅在中抄印真等待时把持有人提到中级；等待消失即恢复
        result = schedule(self.h, PIP)
        self.assertTrue(result.schedulable)
        boosts = [e for e in result.trace if e.kind == "boost"]
        self.assertTrue(all("中级抄印" in e.detail for e in boosts))
        # 其余作业真实完成节拍被保留
        for rt in result.runtimes.values():
            self.assertEqual(rt.state, "done")
            self.assertEqual(rt.executed, rt.job.compute)


class GuardAndPageTests(unittest.TestCase):
    def test_reserved_memory_conflict_denies_boot(self):
        h = hall("three_job.json")
        analysis = analyze_hall(h)
        guard = inspect(h, analysis, reserved_memory=[(0x400, 0x410)])
        self.assertFalse(guard.admitted)
        self.assertFalse(guard.checks[2][1])         # 预留内存项失败

    def test_page_excludes_undone_jobs(self):
        h = hall("three_job.json")
        result = schedule(h, PIP)
        with tempfile.TemporaryDirectory() as tmp:
            import json
            path = os.path.join(tmp, "page.json")
            write_page(path, result)
            with open(path, encoding="utf-8") as fh:
                payload = json.load(fh)
        self.assertEqual(payload["excluded"], [])
        self.assertEqual(len(payload["pages"]), 3)
        self.assertTrue(all(p["on_time"] for p in payload["pages"]))


if __name__ == "__main__":
    unittest.main()
