from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from duty_tape.inventory.ledger import InventoryError, InventoryLedger
from duty_tape.inventory.model import Bag, MixerCabinet, MoverView
from duty_tape.inventory.plans import (
    evaluate_mixer_public,
    evaluate_mixer_route,
    evaluate_split_route,
)
from duty_tape.inventory.scenarios import build_all
from duty_tape.inventory.verifier import verify
from duty_tape.sealer import TestSealer

WORKSPACE = Path(__file__).resolve().parents[1]
SEALER = TestSealer()


class MixerModelTests(unittest.TestCase):
    def test_equal_weight_bags_are_interchangeable(self):
        mixer = MixerCabinet("m")
        bags = [
            Bag(bag_id="B1", weight=10, seal_id="S", transport_in="B1"),
            Bag(bag_id="B2", weight=10, seal_id="S", transport_in="B2"),
        ]
        self.assertTrue(mixer.interchangeable(bags))
        out, secret, ok = mixer.mix(bags, mix_id="mix-1", shift_id="sh", batch_id="lot")
        self.assertTrue(ok)
        self.assertEqual(set(secret.permutation), {"B1", "B2"})
        self.assertNotEqual(secret.permutation["B1"], "B1", "默认置换应非恒等")
        # bag_id 不被搬运方从出柜号直接看出：transport_out 与 bag_id 解耦。
        self.assertTrue(all(b.transport_out for b in out))

    def test_empty_weight_or_unique_seal_breaks_interchangeability(self):
        mixer = MixerCabinet("m")
        base = dict(seal_id="S", transport_in=None)
        for left, right in (
            (Bag("B1", weight=10, empty=True, **base), Bag("B2", weight=10, **base)),
            (Bag("B1", weight=10, **base), Bag("B2", weight=14, **base)),
            (Bag("B1", weight=10, seal_id="S1", transport_in="B1"),
             Bag("B2", weight=10, seal_id="S2", transport_in="B2")),
        ):
            self.assertFalse(mixer.interchangeable([left, right]))
            _, _, ok = mixer.mix([left, right], mix_id="x", shift_id="s", batch_id="l")
            self.assertFalse(ok)

    def test_mixer_requires_two_bags(self):
        mixer = MixerCabinet("m")
        with self.assertRaises(ValueError):
            mixer.mix([Bag("B1", weight=10, transport_in="B1")], mix_id="x", shift_id="s", batch_id="l")


class MoverViewTests(unittest.TestCase):
    def test_union_requires_same_subject_and_keeps_all_observations(self):
        v1 = MoverView("m1", "M")
        v1.add({"event_id": "e1", "subject": "m1", "event": "pickup"})
        v2 = MoverView("m1", "M")
        v2.add({"event_id": "e2", "subject": "m1", "event": "arrival"})
        merged = MoverView.union_badges([v1, v2])
        self.assertEqual(len(merged.observations), 2)
        # 重复 event_id 去重。
        merged.add({"event_id": "e1", "subject": "m1", "event": "pickup"})
        self.assertEqual(len(merged.observations), 2)
        other = MoverView("m2", "Other")
        with self.assertRaises(ValueError):
            MoverView.union_badges([v1, other])


class ScenarioRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "scenarios"
        self.scenarios = {s.name: s for s in build_all(self.root, SEALER)}

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _ledger(self, name: str, library: str) -> InventoryLedger:
        # 重建对象，证明状态全在磁盘。
        return InventoryLedger(self.root / name / library, library=library, sealer=SEALER)

    def test_baseline_mixer_leaves_two_feasible_maps(self):
        ledger = self._ledger("S0-mixer", "east")
        result = evaluate_mixer_route(ledger.load_view("m1"))
        self.assertTrue(result["signable"])
        self.assertEqual(result["distinct_feasible_maps"], 2)
        # 两种映射给出不同的人柜对应。
        maps = result["feasible_maps"]
        self.assertEqual(len(maps), 2)
        self.assertNotEqual(maps[0], maps[1])

    def test_baseline_split_groups_are_disjoint(self):
        ledger = self._ledger("S0-split", "east")
        views = [ledger.load_view(s) for s in ("a1", "b1")]
        result = evaluate_split_route(views)
        self.assertTrue(result["signable"])
        self.assertTrue(
            set(result["person_side_subjects"]).isdisjoint(result["locker_side_subjects"])
        )

    def test_two_authenticated_movers_do_not_share_observations(self):
        from duty_tape.inventory.verifier import _check_non_collusion

        ledger = self._ledger("S0-split", "east")
        views = {s: ledger.load_view(s) for s in ("a1", "b1")}
        outcome = _check_non_collusion(views)
        self.assertTrue(outcome["non_colluding"])
        # 任一主体视图里都不出现对方主体的条目。
        for subject, view in views.items():
            self.assertTrue(all(o["subject"] == subject for o in view.observations))

    def test_same_natural_person_holds_badges_in_two_libraries_and_views_merge(self):
        from duty_tape.inventory.scenarios import (
            BATCH_A,
            SHIFT_DAY,
            _new_ledger,
            _open_shift,
            issue_batch,
        )

        batch = issue_batch(SEALER, BATCH_A, which="A")
        east = _new_ledger(self.root.parent / "two-lib-east", "east", SEALER)
        west = _new_ledger(self.root.parent / "two-lib-west", "west", SEALER)
        for ledger in (east, west):
            _open_shift(ledger, batch)
            ledger.register_mover("m1", "Solo Carrier")
            badge = ledger.issue_badge("m1", SHIFT_DAY)
            ledger.schedule(SHIFT_DAY, "m1", badge.badge_id, person_id="p1", bag_id="BAG-1")
        # 同一自然人在两馆各持一牌；两馆视图并起来仍是同一个人的完整见闻。
        merged = MoverView.union_badges([east.load_view("m1"), west.load_view("m1")])
        self.assertEqual(len(merged.observations), 2)
        self.assertEqual(merged.subject, "m1")

    def test_single_carrier_split_rejected_but_mixer_signable(self):
        ledger = self._ledger("S3-single-carrier", "east")
        view = ledger.load_view("only")
        split = evaluate_split_route([view])
        mixer = evaluate_mixer_route(view)
        self.assertFalse(split["signable"])
        self.assertTrue(any("同一自然人" in r for r in split["reasons"]))
        self.assertTrue(mixer["signable"])

    def test_distinct_weight_public_evaluation_pins_unique_map(self):
        ledger = self._ledger("S4-distinct-weight", "east")
        mix_event = next(e for e in ledger.events() if e["event"] == "mix")
        a1 = ledger.load_view("a1")
        b1 = ledger.load_view("b1")
        person_to_in = {
            o["person_id"]: o["bag_id"] for o in a1.observations if o.get("event") == "pickup"
        }
        out_to_locker = {
            o["transport_out"]: o["locker_id"]
            for o in b1.observations
            if o.get("event") == "arrival"
        }
        public = evaluate_mixer_public(mix_event, person_to_in, out_to_locker)
        self.assertFalse(public["signable"])
        self.assertEqual(public["distinct_feasible_maps"], 1)
        # 分段路线仍可送。
        self.assertTrue(evaluate_split_route([a1, b1])["signable"])

    def test_disabled_locker_blocks_only_its_bag(self):
        ledger = self._ledger("S2-locker-disabled", "east")
        delivery = json.loads((ledger.delivery_dir / "LOT-2.json").read_text(encoding="utf-8"))
        self.assertFalse(delivery["all_delivered"])
        self.assertTrue(delivery["results"]["BAG-1"]["delivered"])
        self.assertFalse(delivery["results"]["BAG-2"]["delivered"])

    def test_foreign_duty_shift_stays_blocked_without_old_generation_substitute(self):
        ledger = self._ledger("S1-foreign-duty-no-lockers", "west")
        shifts = json.loads(ledger.shifts_path.read_text(encoding="utf-8"))["shifts"]
        shift = shifts["2026-11-29-day"]
        self.assertFalse(shift["open"])
        self.assertTrue(any("missing sealed lockers" in r for r in shift["readiness"]["reasons"]))
        # 旧代（A 批）值班表照常服务，但 B 批值班表绝不能被旧代查询顶替挂载。
        active = ledger.terminal.current_manifest()["artifacts"]
        self.assertNotEqual(active["duty"]["digest"], shift["duty_digest"])
        self.assertEqual(active["duty"]["batch"], "B-INV-A-2026-11-29")

    def test_badge_switch_and_terminal_clear_preserve_observations(self):
        ledger = self._ledger("S5-badge-switch-memory", "west")
        ledger.view_path("m1").unlink()
        rebuilt = InventoryLedger(ledger.root, library="west", sealer=SEALER)
        for event in rebuilt.events():
            if event.get("subject") == "m1":
                rebuilt._refresh_view("m1")
        view = rebuilt.load_view("m1")
        self.assertEqual(len([o for o in view.observations if o["event"] == "pickup"]), 2)
        self.assertEqual(len({o["badge_id"] for o in view.observations}), 2)


class LedgerIntegrityTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "scenarios"
        build_all(self.root, SEALER)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_tampered_observation_breaks_chain_verification(self):
        ledger = InventoryLedger(self.root / "S0-mixer" / "east", library="east", sealer=SEALER)
        lines = ledger.chain_path.read_text(encoding="utf-8").splitlines()
        event = json.loads(lines[0])
        event["person_id"] = "p99"  # 篡改已落链观察
        lines[0] = json.dumps(event, ensure_ascii=False, sort_keys=True)
        ledger.chain_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaises(InventoryError):
            ledger.verify_chain()

    def test_tampered_view_receipt_is_rejected(self):
        ledger = InventoryLedger(self.root / "S0-mixer" / "east", library="east", sealer=SEALER)
        view_file = ledger.view_path("m1")
        envelope = json.loads(view_file.read_text(encoding="utf-8"))
        envelope["observations"][0]["person_id"] = "p99"
        view_file.write_text(json.dumps(envelope, ensure_ascii=False, indent=2), encoding="utf-8")
        with self.assertRaises(Exception):
            ledger.load_view("m1")

    def test_tampered_delivery_receipt_is_rejected(self):
        ledger = InventoryLedger(self.root / "S0-mixer" / "east", library="east", sealer=SEALER)
        # 未篡改时可正常核验。
        self.assertTrue(ledger.load_delivery("LOT-1")["all_delivered"])
        path = ledger.delivery_dir / "LOT-1.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        record["all_delivered"] = False
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        with self.assertRaises(InventoryError):
            ledger.load_delivery("LOT-1")

    def test_closed_shift_rejects_new_operations(self):
        ledger = InventoryLedger(self.root / "S0-mixer" / "east", library="east", sealer=SEALER)
        ledger.close_shift("2026-11-29-day")
        with self.assertRaises(InventoryError):
            ledger.issue_badge("m1", "2026-11-29-day")

    def test_arrival_to_disabled_locker_is_refused_without_receipt(self):
        from duty_tape.inventory.scenarios import (
            BATCH_A,
            SHIFT_DAY,
            _baseline_bags,
            _new_ledger,
            _open_shift,
            issue_batch,
        )

        ledger = _new_ledger(self.root.parent / "integrity-disabled", "east", SEALER)
        batch = issue_batch(SEALER, BATCH_A, which="A")
        _open_shift(ledger, batch)
        ledger.set_locker_status("L2", active=False)
        ledger.register_mover("m9", "Carrier Nine")
        badge = ledger.issue_badge("m9", SHIFT_DAY)
        bags = _baseline_bags()
        ledger.pickup(SHIFT_DAY, "m9", badge.badge_id, person_id="p2", bag=bags["BAG-2"])
        before = len(ledger.events())
        with self.assertRaises(InventoryError):
            ledger.arrival(SHIFT_DAY, "m9", badge.badge_id, bag=bags["BAG-2"], locker_id="L2")
        # 拒收不落任何到柜回条，观察链不增长。
        self.assertEqual(len(ledger.events()), before)


class VerifierProcessTests(unittest.TestCase):
    def test_in_process_verify_passes_all_scenarios(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "scenarios"
            build_all(root, SEALER)
            report = verify(root)
            self.assertTrue(report["passed"], json.dumps(report, ensure_ascii=False, indent=2))

    def test_verifier_as_subprocess_returns_zero(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "scenarios"
            build_all(root, SEALER)
            report_path = Path(td) / "report.json"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "duty_tape.inventory.verifier",
                    "--root",
                    str(root),
                    "--out",
                    str(report_path),
                ],
                cwd=WORKSPACE,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(len(report["scenarios"]), 7)
            self.assertTrue(all(s["passed"] for s in report["scenarios"].values()))

    def test_verifier_fails_when_a_view_is_missing(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "scenarios"
            build_all(root, SEALER)
            (root / "S0-mixer" / "east" / "views" / "m1.json").unlink()
            report = verify(root)
            self.assertFalse(report["passed"])
            self.assertFalse(report["scenarios"]["S0-mixer"]["passed"])
            self.assertIn("从未看到", report["scenarios"]["S0-mixer"]["error"])


if __name__ == "__main__":
    unittest.main()
