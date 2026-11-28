"""Rule-level unit tests for the offline review/renewal kit."""

from __future__ import annotations

import unittest
from pathlib import Path

from jointregistry.intervals import Interval, merge_intervals, uncovered
from jointregistry.model import (
    ReviewRequest,
    Route,
    Status,
    Task,
)
from jointregistry.registry import Registry, StitchAttemptError
from jointregistry.runner import (
    run_all,
    run_base_scenario,
    run_dispatch_exercises,
    run_registry_exercise,
)
from jointregistry.scheduler import Scheduler
from jointregistry.store import load_store, apply_overlay
import json

ROOT = Path(__file__).resolve().parent.parent
EXERCISES = ROOT / "exercises" / "exercises.json"


class IntervalTests(unittest.TestCase):
    def test_intersection_and_gaps(self):
        self.assertEqual(
            uncovered(Interval(1, 10), [Interval(2, 4), Interval(6, 8)]),
            [Interval(1, 2), Interval(4, 6), Interval(8, 10)],
        )
        self.assertEqual(
            merge_intervals([Interval(1, 4), Interval(4, 6), Interval(9, 10)]),
            [Interval(1, 6), Interval(9, 10)],
        )
        self.assertIsNone(Interval(1, 3).intersect(Interval(3, 5)))

    def test_contains_is_half_open(self):
        self.assertTrue(Interval(3, 5).contains(Interval(3, 5)))
        self.assertFalse(Interval(3, 5).contains(Interval(4, 6)))


class BaseDatasetTests(unittest.TestCase):
    def setUp(self):
        self.store = load_store(ROOT)

    def test_dual_witness_base_outcomes(self):
        result = run_base_scenario(ROOT, Route.DUAL_WITNESS)
        by_point = {}
        for d in result["decisions"]:
            by_point.setdefault(d["point"], []).append(d)

        g = [d for d in by_point["G"] if d["status"] == "issued"]
        self.assertEqual(len(g), 1)
        self.assertEqual(g[0]["segment"], [3, 5])
        self.assertEqual(g[0]["profile"], "O")

        # T has complete filing but no paired witness on the dual route.
        self.assertTrue(all(d["status"] != "issued" for d in by_point["T"]))

        # Only real long certs feed dispatch; 甲 gets G on R period,
        # 乙's exclusive T order cannot be placed.
        allocations = result["dispatch"]["allocations"]
        first, second = allocations
        self.assertEqual((first["point"], first["period"]), ("G", "R"))
        self.assertIsNone(second["point"])
        self.assertEqual(second["status"], "denied")

    def test_inspector_route_accepts_later_half_of_t(self):
        result = run_base_scenario(ROOT, Route.INSPECTOR_LOG)
        t = [d for d in result["decisions"] if d["point"] == "T"]
        issued = [d for d in t if d["status"] == "issued"]
        suspended = [d for d in t if d["status"] == "suspended"]
        self.assertEqual([d["segment"] for d in issued], [[6, 7]])
        self.assertEqual(issued[0]["profile"], "P")
        self.assertTrue(all(d["segment"] == [3, 5] for d in suspended))

        # Dispute hand-off is scope proof + audit id only.
        self.assertIsNotNone(issued[0]["range_proof"])
        self.assertEqual(issued[0]["range_proof"]["audit_id"], "登记T")

        # 乙's exclusive order now lands on T in period S.
        second = result["dispatch"]["allocations"][1]
        self.assertEqual((second["point"], second["period"]), ("T", "S"))

    def test_dual_manifest_discloses_receipts_not_dossier(self):
        result = run_base_scenario(ROOT, Route.DUAL_WITNESS)
        manifest = result["registry"].issuance_manifest()
        self.assertTrue(all(
            entry["disclosure"] == "receipts_only"
            for entry in manifest["dual_witness_orders"]
        ))
        self.assertTrue(all(
            entry["disclosure"] == "scope_proof_and_audit_id"
            for entry in manifest["inspector_orders"]
        ))


class ExerciseContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        doc = json.loads(EXERCISES.read_text())
        cls.doc = doc
        cls.results = {
            r["id"]: r for r in run_all(ROOT, EXERCISES)
        }
        cls.dispatch = {
            r["id"]: r for r in run_dispatch_exercises(ROOT, EXERCISES)
        }

    def test_all_registry_exercises_pass(self):
        failed = {k: v["errors"] for k, v in self.results.items() if not v["passed"]}
        self.assertEqual(failed, {})

    def test_all_dispatch_exercises_pass(self):
        failed = {k: v["errors"] for k, v in self.dispatch.items() if not v["passed"]}
        self.assertEqual(failed, {})

    def test_same_source_is_one_witness_and_backup_gets_reissue(self):
        r = self.results["g_same_source_dual"]
        g = [d for d in r["decisions"] if d["point"] == "G"]
        self.assertTrue(all(d["status"] == "suspended" for d in g))
        self.assertIn("SAME_SOURCE", g[0]["reason"])

        h = [d for d in r["decisions"] if d["point"] == "H"][0]
        self.assertEqual(h["status"], "reissued")
        cert = h["cert"]
        self.assertEqual(cert["supersedes"], "DW-G")
        self.assertTrue(cert["serial"].endswith("-R"))
        # Original receipts remain on record.
        store = load_store(ROOT)
        apply_overlay(store, self._overlay("g_same_source_dual"))
        self.assertIn("gx1", {rc.receipt_id for rc in store.receipts})

    def test_t_dual_suspends_inspector_issues_later_half(self):
        r = self.results["t_route_distinction"]
        dw = [d for d in r["decisions"] if d["route"] == "dual_witness"]
        il = [d for d in r["decisions"] if d["route"] == "inspector_log"]
        self.assertTrue(all(d["status"] == "suspended" for d in dw))
        self.assertEqual(
            [(d["segment"], d["status"]) for d in il],
            [([3, 6], "suspended"), ([6, 7], "issued")],
        )

    def test_midrun_change_certs_cover_only_real_segments(self):
        r = self.results["midrun_change"]
        dw = [d for d in r["decisions"] if d["route"] == "dual_witness"]
        self.assertEqual(
            [(d["segment"], d["profile"]) for d in dw],
            [([1, 3], "X1"), ([3, 5], "X2")],
        )

    def test_hazy_boundary_suspends_instead_of_guessing(self):
        r = self.results["midrun_change_hazy"]
        self.assertEqual(
            [(d["segment"], d["status"]) for d in r["decisions"]],
            [([1, 3], "issued"), ([3, 5], "suspended")],
        )

    def test_stitching_two_profiles_is_refused(self):
        r = self.results["stitched_proof"]
        self.assertEqual(r["decisions"][0]["status"], "denied")
        self.assertIn("STITCHED", r["decisions"][0]["reason"])

    def test_forwarded_copy_does_not_count_as_second_witness(self):
        r = self.results["missing_window_forwarded"]
        reasons = {d["reason"].split(":")[0] for d in r["decisions"]}
        self.assertEqual(reasons, {"SAME_SOURCE", "NO_PAIRED_WITNESS"})

    def test_no_perpetual_renewal_on_unchanged_config(self):
        r = self.results["no_perpetual_renewal"]
        statuses = [(d["segment"], d["status"]) for d in r["decisions"]]
        self.assertIn(([3, 5], "issued"), statuses)
        denied = [d for d in r["decisions"] if d["status"] == "denied"][0]
        self.assertIn("STALE_EVIDENCE", denied["reason"])

    def test_practice_token_never_grants_access(self):
        r = self.results["practice_token_never_grants"]
        self.assertEqual(len(r["practice_tokens"]), 1)
        self.assertFalse(r["practice_tokens"][0]["long_access"])
        # Build a scheduler and confirm the temp token cannot cover a slot.
        scenario = run_registry_exercise(ROOT, self._exercise("practice_token_never_grants"))
        store = load_store(ROOT)
        registry = Registry(store)
        token = registry.issue_practice_token("S", Interval(6, 7))
        self.assertIsNone(registry.cert_covers("S", Interval(6, 7)))
        scheduler = Scheduler(registry)
        allocation = scheduler.dispatch(Task(
            owner="甲", task="probe", range=Interval(6, 7),
            options=("S",), movable=False,
        ))
        self.assertEqual(allocation.status, Status.DENIED)
        self.assertIn("NO_QUALIFIED_WINDOW", allocation.reason)

    def test_period_switch_requires_s_cert(self):
        r = self.dispatch["period_switch_s"]
        sub = r["substitutions"][0]
        self.assertTrue(sub["accepted"])
        self.assertTrue(sub["cert_serial"].startswith("LC-IL-S"))
        self.assertEqual(sub["slot"], [6, 7])

    def test_substitution_guard_requires_all_three_changes(self):
        r = self.dispatch["substitution_guard"]
        sub = r["substitutions"][0]
        self.assertFalse(sub["accepted"])
        self.assertFalse(sub["start_change"])
        self.assertNotEqual(sub["from_point"], sub["to_point"])
        self.assertTrue(sub["department_change"])

    def _overlay(self, exercise_id: str) -> dict:
        return self._exercise(exercise_id)["overlay"]

    def _exercise(self, exercise_id: str) -> dict:
        return next(e for e in self.doc["registry_exercises"]
                    if e["id"] == exercise_id)


class SchedulerRuleTests(unittest.TestCase):
    def test_periods_must_be_disjoint(self):
        store = load_store(ROOT)
        registry = Registry(store)
        with self.assertRaises(ValueError):
            Scheduler(registry, periods={"R": Interval(1, 4), "S": Interval(3, 6)})

    def test_window_outside_any_period_is_refused(self):
        scenario = run_base_scenario(ROOT, Route.INSPECTOR_LOG)
        scheduler = scenario["scheduler"]
        allocation = scheduler.dispatch(Task(
            owner="甲", task="odd", range=Interval(5, 7),
            options=tuple(scenario["registry"].store.points),
        ))
        self.assertEqual(allocation.status, Status.DENIED)
        self.assertIn("OUTSIDE_PERIOD", allocation.reason)

    def test_capacity_blocks_double_booking(self):
        registry = Registry(load_store(ROOT))
        registry.review(ReviewRequest(
            order_id="DW-G", point="G", window=Interval(3, 8),
            route=Route.DUAL_WITNESS, evidence_batch="base",
        ))
        scheduler = Scheduler(registry)
        task = Task(owner="甲", task="a", range=Interval(4, 5), options=("G",))
        first = scheduler.dispatch(task)
        second = scheduler.dispatch(
            Task(owner="丙", task="b", range=Interval(4, 5), options=("G",))
        )
        self.assertEqual(first.point, "G")
        self.assertEqual(second.status, Status.DENIED)
        self.assertIn("NO_QUALIFIED_WINDOW", second.reason)


class StitchGuardTests(unittest.TestCase):
    def test_combined_proof_needs_two_distinct_profiles(self):
        store = load_store(ROOT)
        registry = Registry(store)
        req = ReviewRequest("X", "G", Interval(3, 5), Route.DUAL_WITNESS, "base")
        with self.assertRaises(StitchAttemptError):
            registry.prohibit_combined_proof(req, "O", "O")


if __name__ == "__main__":
    unittest.main()
