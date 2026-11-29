from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from subtitle_studio import (
    CapabilityError,
    DisplayDevice,
    FontStudio,
    ScreenController,
)
from subtitle_studio.controller import COMPOSED, PARTITION
from subtitle_studio.scenarios import (
    BACKUP_AREAS,
    PARTITION_LAYOUT,
    REMINDER_POS,
    SCREEN,
    run_screen_narrative,
)

PACKAGE_DIR = Path(__file__).resolve().parent.parent / "packages"


class ScreenCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="screen-test-")
        root = Path(self.tmp.name)
        self.studio = FontStudio(store_dir=root / "studio")
        self.studio.import_path(PACKAGE_DIR / "fangyuan.json")
        self.studio.import_path(PACKAGE_DIR / "weihu.json")
        self.device = DisplayDevice(SCREEN[0], SCREEN[1], store_dir=root / "device")
        self.controller = ScreenController(self.studio, self.device, store_dir=root / "controller")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _lock(self, text: str, package: str, line_width: int, canvas_width: int) -> dict:
        return self.studio.lock_layout(
            text, package_id=package, line_width=line_width, canvas_width=canvas_width
        )

    def _reminder_app(self, tag: str = "rem-1", update: str = "region") -> dict:
        lock = self._lock("停泵", "weihu", 8, 8)
        return self.studio.apply_for_screen(
            lock["lock_id"],
            applicant="maintenance",
            kind="reminder",
            placement=REMINDER_POS,
            update=update,
            region=[REMINDER_POS[0], REMINDER_POS[1], 8, 6] if update == "region" else None,
            screen=SCREEN,
            request_tag=tag,
        )

    def _host_app(self, text: str, tag: str, *, placement=(0, 0), update="region",
                  region=(0, 0, 16, 6), line_width=16, canvas_width=16, declared=None) -> dict:
        lock = self._lock(text, "fangyuan", line_width, canvas_width)
        return self.studio.apply_for_screen(
            lock["lock_id"],
            applicant="host",
            kind="explanation",
            placement=placement,
            update=update,
            region=list(region) if region else None,
            screen=SCREEN,
            request_tag=tag,
            declared_bbox=declared,
        )


class ImpactProofTest(ScreenCase):
    def test_cells_are_classified_from_real_draw(self) -> None:
        app = self._reminder_app()
        impact = app["impact"]
        # 停 (11) + 泵 (10) really drawn cells, translated to (20, 0).
        self.assertEqual(len(impact["ink_cells"]), 21)
        self.assertIn([20, 0], impact["ink_cells"])
        # The update footprint is 8x6=48: cleared = footprint minus ink.
        self.assertEqual(len(impact["cleared_on_update"]), 48 - 21)
        self.assertNotIn([20, 0], impact["cleared_on_update"])
        # Everything outside the footprint is never written.
        self.assertEqual(len(impact["never_written"]), 30 * 12 - 48)
        self.assertIn([0, 0], impact["never_written"])
        # No overlap between the three classes.
        sets = [set(map(tuple, impact[k])) for k in ("ink_cells", "cleared_on_update", "never_written")]
        self.assertEqual(len(sets[0] & sets[1]), 0)
        self.assertEqual(len(sets[0] & sets[2]), 0)
        self.assertEqual(len(sets[1] & sets[2]), 0)

    def test_substitution_and_branch_map_to_screen_coordinates(self) -> None:
        # line_width 15 selects 永's narrow branch; 13 writes exceed the
        # machine slice, so the approved '?' appears instead — on screen coords.
        lock = self._lock("永", "fangyuan", 15, 15)
        self.assertEqual(lock["glyph_results"][0]["outcome"], "substituted")
        app = self.studio.apply_for_screen(
            lock["lock_id"], applicant="host", kind="explanation",
            placement=(5, 1), update="region", region=[5, 1, 15, 6], screen=SCREEN,
        )
        glyph = app["impact"]["glyphs"][0]
        self.assertEqual(glyph["outcome"], "substituted")
        self.assertEqual(glyph["rendered_char"], "?")
        self.assertEqual(glyph["screen_origin"], [5, 1])
        self.assertIn([5, 1], glyph["cells"])  # builtin '?' top-left square
        self.assertTrue(all(x >= 5 and y >= 1 for x, y in glyph["cells"]))

    def test_verify_application_and_tamper_detection(self) -> None:
        app = self._reminder_app()
        self.assertTrue(self.studio.verify_application(app)["valid"])
        tampered = copy.deepcopy(app)
        tampered["impact"]["ink_cells"] = tampered["impact"]["ink_cells"][:-1]
        self.assertFalse(self.studio.verify_application(tampered)["valid"])
        tampered2 = copy.deepcopy(app)
        tampered2["impact"]["cleared_on_update"] = []
        self.assertFalse(self.studio.verify_application(tampered2)["valid"])

    def test_declared_bounds_cannot_replace_real_draw(self) -> None:
        self.controller.open_shift(PARTITION, layout=PARTITION_LAYOUT)
        app = self._host_app("启明学校", "h1", declared=[0, 0, 4, 6])  # too small
        self.assertFalse(app["declared_covers_actual"])
        rec = self.controller.submit_application(app)
        self.assertEqual(rec["decision"]["action"], "rejected")
        self.assertEqual(rec["decision"]["reason"], "declared_bounds_mismatch")


class DeviceTest(ScreenCase):
    def test_region_capability_bounds_and_epoch(self) -> None:
        cap = self.device.issue_capability("region", "host", region=[0, 0, 4, 6])
        rows = [[1] * 4 for _ in range(6)]
        self.device.write_region(cap["cap_id"], 0, 0, 4, 6, rows)
        self.assertEqual(self.device.read_back()["matrix"][0][0], 1)
        with self.assertRaises(CapabilityError):
            self.device.write_region(cap["cap_id"], 4, 0, 4, 6, rows)  # outside grant
        self.device.revoke_all()
        with self.assertRaises(CapabilityError):
            self.device.write_region(cap["cap_id"], 0, 0, 4, 6, rows)  # stale epoch

    def test_frame_capability_and_persistence(self) -> None:
        cap = self.device.issue_capability("frame", "coordinator")
        rows = [[1 if (x + y) % 2 else 0 for x in range(30)] for y in range(12)]
        receipt = self.device.write_frame(cap["cap_id"], rows)
        self.assertEqual(receipt["seq"], 1)
        store = self.device.store_dir
        reloaded = DisplayDevice(1, 1, store_dir=store)
        self.assertEqual(reloaded.matrix, rows)
        self.assertEqual(reloaded.seq, 1)
        with self.assertRaises(CapabilityError):
            reloaded.write_region(cap["cap_id"], 0, 0, 1, 1, [[1]])  # wrong kind


class PartitionContractTest(ScreenCase):
    def test_partition_flow_and_opening_question(self) -> None:
        self.controller.open_shift(PARTITION, layout=PARTITION_LAYOUT)
        rec_r = self.controller.submit_application(self._reminder_app())
        self.assertEqual(rec_r["decision"]["action"], "accepted")

        # Explanation crossing the protection band -> restricted.
        cross = self._host_app("启明学校永", "h-cross", region=(0, 0, 20, 6),
                               line_width=20, canvas_width=20)
        rec_cross = self.controller.submit_application(cross)
        self.assertEqual(rec_cross["decision"]["action"], "restricted")
        self.assertEqual(rec_cross["decision"]["reason"], "crosses_band")

        # Short version accepted; host gets a real display receipt.
        short = self._host_app("启明学校", "h-short")
        rec_short = self.controller.submit_application(short)
        self.assertEqual(rec_short["decision"]["action"], "accepted")
        self.assertTrue(rec_short["receipt"]["on_screen"])

        # The reminder is still complete after the host's write.
        readback = self.controller.work_order_readback(rec_short["work_order_id"])
        self.assertTrue(readback["warning_intact"])
        self.assertEqual(readback["live_reminders"][0]["text"], "停泵")
        # Both 停 and 泵 cells are on screen (not reduced to 泵 alone).
        cells = readback["screen"]["matrix"]
        self.assertEqual(cells[0][20], 1)  # 停 top-left
        self.assertEqual(cells[0][24], 1)  # 泵 top-left

    def test_reminder_cannot_be_broken_by_host_region_write(self) -> None:
        self.controller.open_shift(PARTITION, layout=PARTITION_LAYOUT)
        self.controller.submit_application(self._reminder_app())
        # Even a maximally in-region host write cannot touch the reminder.
        app = self._host_app("启明学校", "h2", region=(0, 0, 16, 6))
        self.controller.submit_application(app)
        for entry in self.controller.journal["frame_log"]:
            self.assertTrue(entry["warning_intact"], entry["note"])


class ComposedContractTest(ScreenCase):
    def _open_composed(self, online: bool = True) -> None:
        self.controller.open_shift(PARTITION, layout=PARTITION_LAYOUT)
        self.controller.submit_application(self._reminder_app())
        self.controller.open_shift(COMPOSED, backup_areas=BACKUP_AREAS, coordinator_online=online)

    def test_coordinator_offline_restricts_everything(self) -> None:
        self._open_composed(online=False)
        app = self._host_app("启明学校", "h3", update="frame")
        rec = self.controller.submit_application(app)
        self.assertEqual(rec["decision"]["action"], "restricted")
        self.assertEqual(rec["decision"]["reason"], "coordinator_offline")

    def test_move_requires_approval_bound_to_the_reminder(self) -> None:
        self._open_composed()
        long_app = self._host_app("启明学校永王", "h-long", update="frame",
                                  line_width=24, canvas_width=24)
        rec1 = self.controller.submit_application(long_app)
        self.assertEqual(rec1["decision"]["action"], "restricted")
        rem_1 = self.controller._live_reminders()[0]["reminder_id"]
        self.controller.approve_move(rem_1, (20, 6), area_id="backup_row2", approver="maintenance")
        rec2 = self.controller.submit_application(long_app)
        self.assertEqual(rec2["decision"]["action"], "accepted")
        rem = self.controller.journal["reminders"][rem_1]
        self.assertEqual(rem["position"], [20, 6])  # translated, glyphs intact
        self.assertTrue(rec2["receipt"]["on_screen"])

    def test_stale_receipt_cannot_be_reused(self) -> None:
        self.controller.open_shift(PARTITION, layout=PARTITION_LAYOUT)
        app = self._host_app("永王", "h-yw", placement=(0, 6), region=(0, 6, 16, 6))
        rec_ok = self.controller.submit_application(app)
        self.assertEqual(rec_ok["decision"]["action"], "accepted")

        original = json.loads((PACKAGE_DIR / "fangyuan.json").read_text(encoding="utf-8"))
        mutated = copy.deepcopy(original)
        mutated["primitives"]["wang"] += [
            {"op": "square", "x": 3, "y": 0},
            {"op": "square", "x": 3, "y": 4},
        ]
        self.studio.import_dict(mutated)
        # Same settings, but the real draw now overruns: 王 is substituted.
        lock = self._lock("永王", "fangyuan", 16, 16)
        self.assertEqual(lock["glyph_results"][1]["outcome"], "substituted")
        rec_reuse = self.controller.submit_application(app)
        self.assertEqual(rec_reuse["decision"]["action"], "rejected")
        self.assertEqual(rec_reuse["decision"]["reason"], "stale_admission")

        self.studio.import_dict(original)
        rec_restored = self.controller.submit_application(app)
        self.assertEqual(rec_restored["decision"]["action"], "accepted")


class CutScreenTest(ScreenCase):
    def test_narrative_end_to_end(self) -> None:
        result = run_screen_narrative(verbose=False)
        self.assertTrue(result["ok"])
        # Not a single captured frame lost the warning.
        for entry in result["frame_log"]:
            self.assertTrue(entry["warning_intact"], entry["note"])
        handover = result["handover_receipt"]
        self.assertTrue(handover["all_frames_warning_intact"])
        self.assertEqual(handover["live_reminders"][0]["reminder_id"], "rem_2")
        # The long version is deferred, not lost silently.
        self.assertEqual(handover["deferred_applications"][0]["reason"], "new_reminder_pending")
        # Late device receipts exist and were only drained at handover.
        self.assertTrue(handover["late_device_receipts"])
        self.assertTrue(handover["stale_write_rights_clear"])

    def test_urgent_replace_requires_same_position(self) -> None:
        self.controller.open_shift(PARTITION, layout=PARTITION_LAYOUT)
        self.controller.submit_application(self._reminder_app())
        self.controller.open_shift(COMPOSED, backup_areas=BACKUP_AREAS)
        rem_1 = self.controller._live_reminders()[0]["reminder_id"]
        # A "new reminder" somewhere else may not replace the visible one.
        lock = self._lock("停泵", "weihu", 8, 8)
        elsewhere = self.studio.apply_for_screen(
            lock["lock_id"], applicant="maintenance", kind="reminder",
            placement=(0, 6), update="frame", screen=SCREEN, request_tag="rem-else",
        )
        rec = self.controller.urgent_reminder_replace(elsewhere, replaces=rem_1)
        self.assertEqual(rec["decision"]["action"], "restricted")
        self.assertEqual(rec["decision"]["reason"], "new_reminder_must_take_old_position")
        # The original reminder is still fully on screen.
        rb = self.device.read_back()["matrix"]
        rem = self.controller.journal["reminders"][rem_1]
        self.assertTrue(all(rb[y][x] == 1 for x, y in rem["cells"]))


if __name__ == "__main__":
    unittest.main()
