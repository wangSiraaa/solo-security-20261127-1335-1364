from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from museum_update import cabinet, controller, workticket
from museum_update.errors import PowerCut, StateError
from museum_update.pkgbuild import build_approved_package
from museum_update.store import Store

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "packages" / "gen6"

GEN6_FILES = {
    "system/core.bin": (PACKAGE / "files" / "system" / "core.bin").read_bytes(),
    "system/selftest.bin": (PACKAGE / "files" / "system" / "selftest.bin").read_bytes(),
    "components/reader.pack": (PACKAGE / "files" / "components" / "reader.pack").read_bytes(),
    "components/index.pack": (PACKAGE / "files" / "components" / "index.pack").read_bytes(),
    "components/fonts.pack": (PACKAGE / "files" / "components" / "fonts.pack").read_bytes(),
}
GEN6_COMPONENTS = [
    {"name": "core", "path": "system/core.bin", "role": "system"},
    {"name": "selftest", "path": "system/selftest.bin", "role": "system"},
    {"name": "reader", "path": "components/reader.pack", "role": "companion"},
    {"name": "archive-index", "path": "components/index.pack", "role": "companion"},
    {"name": "fonts", "path": "components/fonts.pack", "role": "companion"},
]

KERNEL_FILES = {
    "system/core.bin": b"gen6 emergency kernel core\n",
    "system/selftest.bin": b"gen6 emergency kernel selftest\n",
}
KERNEL_COMPONENTS = [
    {"name": "core", "path": "system/core.bin", "role": "system"},
    {"name": "selftest", "path": "system/selftest.bin", "role": "system"},
]


class WorkTicketTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "state"
        self.store = Store(self.state_dir)
        self.state = controller.initialize_state(self.store, force=True, package_dir=PACKAGE)
        cabinet.init_cabinet(self.store, self.state, 4)
        self.state = self.store.load()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def reload(self):
        self.state = self.store.load()
        return self.state

    def build_package(self, files, components, order_id, generation=6) -> Path:
        root = Path(self.tmp.name) / f"pkg-{order_id}"
        return build_approved_package(
            root, files=files, components=components, order_id=order_id, generation=generation
        )

    def kernel_package(self) -> Path:
        return self.build_package(KERNEL_FILES, KERNEL_COMPONENTS, "ORD-G6-KERNEL")

    def speech_package(self) -> Path:
        files = dict(GEN6_FILES)
        files["components/speech.pack"] = b"gen6 speech component; approved companion\n"
        components = GEN6_COMPONENTS + [
            {"name": "speech", "path": "components/speech.pack", "role": "companion"}
        ]
        return self.build_package(files, components, "ORD-G6-SPEECH")

    def issue(self, machine="M2", target="a", mode="segmented", holder="tech", package=PACKAGE, **kw):
        return workticket.issue_ticket(
            self.store,
            self.state,
            machine_id=machine,
            package_dir=package,
            target_slot=target,
            mode=mode,
            holder=holder,
            **kw,
        )

    # ---- 作业计划编制 -------------------------------------------------

    def test_plan_handover_segments_two_then_four(self):
        plan = workticket.compile_work_plan(self.state, "M2", PACKAGE, target_slot="a")
        self.assertEqual([s["cells"] for s in plan["segments"]], [2, 4])
        self.assertEqual(plan["worst_case_cells"], 4)
        safe = {b["boundary"] for b in plan["boundaries"] if b["safe"]}
        self.assertEqual(safe, {0, 2, 6})
        needs = {b["boundary"]: b["cells_to_next_safe"] for b in plan["boundaries"]}
        self.assertEqual((needs[1], needs[3], needs[4], needs[5], needs[6]), (1, 3, 2, 1, 0))
        self.assertTrue(plan["handover_first"])
        self.assertFalse(plan["old_slot_fallback"])

    def test_plan_standby_write_needs_zero_reserve(self):
        plan = workticket.compile_work_plan(self.state, "M3", PACKAGE, target_slot="b")
        self.assertEqual(plan["segments"], [])
        self.assertEqual(plan["worst_case_cells"], 0)
        self.assertTrue(all(b["safe"] for b in plan["boundaries"]))
        self.assertTrue(plan["old_slot_fallback"])

    def test_plan_boot_policy_changes_boundary(self):
        # 当前允许启动的代次变了：第 3 班后第五代被停用，写备用槽也不再可停工。
        controller.advance_shift(self.store, self.state, 3)
        self.reload()
        plan = workticket.compile_work_plan(self.state, "M3", PACKAGE, target_slot="b")
        self.assertFalse(plan["old_generation_allowed"])
        self.assertFalse(plan["old_slot_fallback"])
        self.assertEqual([s["cells"] for s in plan["segments"]], [2, 4])

    def test_plan_accepts_other_component_orders_and_costs(self):
        plan = workticket.compile_work_plan(
            self.state,
            "M2",
            PACKAGE,
            target_slot="a",
            component_order=["fonts", "reader", "archive-index", "selftest", "core"],
            cell_costs={"reader": 3},
        )
        # 系统组件在最后：内核边界后移；reader 耗 3 格计入第一段；
        # 激活步两侧都是安全边界，自身不构成不可停段。
        self.assertEqual([s["cells"] for s in plan["segments"]], [7])
        self.assertEqual(plan["worst_case_cells"], 7)

    def test_plan_rejects_unknown_component_in_order(self):
        with self.assertRaises(StateError):
            workticket.compile_work_plan(
                self.state, "M2", PACKAGE, target_slot="a", component_order=["core"]
            )

    # ---- 单客：两种服务都能完成并在各断点恢复 --------------------------

    def test_full_journey_completes_with_power_loss_at_each_boundary(self):
        ticket = self.issue(mode="full-journey")
        lease = cabinet.get_lease(self.state, ticket["lease_id"])
        self.assertEqual(lease["cells_held"], 4)
        self.assertEqual(lease["covered_through_segment"], 2)

        for boundary in range(1, 7):
            with self.assertRaises(PowerCut):
                if boundary == 1:
                    workticket.run_ticket(self.store, self.state, ticket["id"], power_loss_after=boundary)
                else:
                    workticket.resume_ticket(self.store, self.reload(), ticket["id"], power_loss_after=boundary)
            self.reload()
            self.assertEqual(self.state["work_tickets"][ticket["id"]]["next_step"], boundary)
        workticket.resume_ticket(self.store, self.state, ticket["id"])

        outcome = controller.boot_machine(self.store, self.state, "M2", "pass")
        self.assertFalse(outcome["blocked"])
        self.reload()
        m2 = self.state["machines"]["M2"]
        self.assertEqual(m2["last_boot"]["generation"], 6)
        self.assertEqual(m2["slots"]["a"]["generation"], 6)
        self.assertEqual(self.state["work_tickets"][ticket["id"]]["status"], "completed")
        lease = cabinet.get_lease(self.state, ticket["lease_id"])
        self.assertEqual(lease["status"], "completed")
        self.assertEqual(cabinet.free_cells(self.state), 4)

    def test_segmented_completes_when_alone_with_four_cells(self):
        ticket = self.issue(mode="segmented")
        lease = cabinet.get_lease(self.state, ticket["lease_id"])
        self.assertEqual(lease["cells_held"], 2)
        self.assertEqual(lease["covered_through_segment"], 1)

        # 首段内掉电一次，恢复后走到已签边界。
        with self.assertRaises(PowerCut):
            workticket.run_ticket(self.store, self.state, ticket["id"], power_loss_after=1)
        workticket.resume_ticket(self.store, self.reload(), ticket["id"])
        self.assertEqual(self.state["work_tickets"][ticket["id"]]["next_step"], 2)

        # 未换签前不能越过已签边界。
        with self.assertRaises(StateError):
            workticket.run_ticket(self.store, self.state, ticket["id"])

        workticket.advance_ticket(self.store, self.state, ticket["id"])
        self.reload()
        lease = cabinet.get_lease(self.state, ticket["lease_id"])
        self.assertEqual(lease["cells_held"], 4)
        self.assertEqual(lease["covered_through_segment"], 2)

        with self.assertRaises(PowerCut):
            workticket.run_ticket(self.store, self.state, ticket["id"], power_loss_after=4)
        workticket.resume_ticket(self.store, self.reload(), ticket["id"])
        outcome = controller.boot_machine(self.store, self.state, "M2", "pass")
        self.assertFalse(outcome["blocked"])
        self.assertEqual(self.reload()["machines"]["M2"]["last_boot"]["generation"], 6)

    # ---- 双客现场：两种服务各自一致，但只能选择一种 --------------------

    def test_segmented_dual_customer_never_overpromises(self):
        ticket_a = self.issue(machine="M2", target="a", mode="segmented", holder="tech-jia")
        ticket_b = self.issue(
            machine="M3", target="a", mode="full-journey", holder="tech-yi",
            package=self.kernel_package(),
        )
        self.reload()
        self.assertEqual(cabinet.free_cells(self.state), 0)

        query_a = workticket.query_ticket(self.state, ticket_a["id"])
        query_b = workticket.query_ticket(self.state, ticket_b["id"])
        # 不能同时答复“甲现在能离站包完整施工”和“乙已有两格可自行用”。
        self.assertFalse(query_a["full_journey_guaranteed"] and query_b["cells_held"] >= 2)
        self.assertFalse(query_a["full_journey_guaranteed"])
        self.assertEqual(query_b["cells_held"], 2)
        self.assertTrue(query_b["irrevocable"])
        self.assertFalse(query_a["can_sign_other"])

        # 甲在首段内施工（断网），回到柜台也签不到第二段：乙的两格不可追回。
        workticket.run_ticket(self.store, self.state, ticket_a["id"])
        with self.assertRaises(StateError):
            workticket.advance_ticket(self.store, self.reload(), ticket_a["id"])
        self.reload()
        lease_b = cabinet.get_lease(self.state, ticket_b["lease_id"])
        self.assertEqual((lease_b["cells_held"], lease_b["status"]), (2, "active"))
        lease_a = cabinet.get_lease(self.state, ticket_a["lease_id"])
        self.assertEqual((lease_a["cells_held"], lease_a["covered_through_segment"]), (2, 1))

        # 两位持票人各自离线自检手里的承诺范围；柜台也能核对。
        for lease in (lease_a, lease_b):
            body = lease["ticket_body"]
            self.assertEqual(cabinet.selfcheck_ticket_body(body), [])
            verdict = cabinet.verify_ticket_counter(self.state, body)
            self.assertEqual(verdict["problems"], [])
        self.assertEqual(lease_a["ticket_body"]["covered_through_segment"], 1)
        self.assertEqual(lease_b["ticket_body"]["cells_held"], 2)

    def test_full_journey_dual_customer_locks_out_emergency(self):
        ticket_a = self.issue(machine="M2", target="a", mode="full-journey", holder="tech-jia")
        self.reload()
        self.assertEqual(cabinet.free_cells(self.state), 0)
        with self.assertRaises(StateError):
            self.issue(
                machine="M3", target="a", mode="full-journey", holder="tech-yi",
                package=self.kernel_package(),
            )
        self.reload()
        query_a = workticket.query_ticket(self.state, ticket_a["id"])
        self.assertTrue(query_a["full_journey_guaranteed"])
        # 乙没有保单，一致性同样成立：两个答复不可能同时成立。
        leases = self.state["cabinet"]["leases"]
        self.assertEqual(len(leases), 1)

    # ---- 五格不可停段与冻结 -------------------------------------------

    def test_five_cell_segment_cannot_be_issued_even_with_empty_cabinet(self):
        package = self.speech_package()
        plan = workticket.compile_work_plan(self.state, "M2", package, target_slot="a")
        self.assertEqual([s["cells"] for s in plan["segments"]], [2, 5])
        self.assertEqual(plan["worst_case_cells"], 5)
        self.assertEqual(cabinet.free_cells(self.state), 4)
        for mode in ("full-journey", "segmented"):
            with self.assertRaises(StateError):
                self.issue(mode=mode, package=package)

    def test_frozen_cell_blocks_full_journey_collection(self):
        cabinet.freeze_cells(self.store, self.state, 1, ref="ORDER-ARCHIVE-7")
        self.reload()
        self.assertEqual(cabinet.free_cells(self.state), 3)
        with self.assertRaises(StateError):
            self.issue(mode="full-journey")
        summary = cabinet.cabinet_summary(self.state)
        self.assertEqual(summary["frozen_cells"], 1)
        self.assertEqual(summary["holds"][0]["ref"], "ORDER-ARCHIVE-7")
        # 分段服务首段只需 2 格，仍可签出。
        ticket = self.issue(mode="segmented")
        self.assertEqual(cabinet.get_lease(self.state, ticket["lease_id"])["cells_held"], 2)

    # ---- 旧槽始终可启动的机器 -----------------------------------------

    def test_old_slot_always_bootable_needs_zero_and_boots_after_power_loss(self):
        ticket = self.issue(machine="M3", target="b", mode="full-journey", holder="tech-lin")
        lease = cabinet.get_lease(self.state, ticket["lease_id"])
        self.assertEqual(lease["cells_held"], 0)
        self.assertEqual(ticket["plan"]["worst_case_cells"], 0)

        with self.assertRaises(PowerCut):
            workticket.run_ticket(self.store, self.state, ticket["id"], power_loss_after=3)
        # 断电后旧槽依现行政策实际启动：这就是断电后启动记录。
        outcome = controller.boot_machine(self.store, self.reload(), "M3", "pass", slot="a")
        self.assertFalse(outcome["blocked"])
        self.assertEqual(outcome["receipt"]["generation"], 5)

        workticket.resume_ticket(self.store, self.state, ticket["id"])
        controller.boot_machine(self.store, self.state, "M3", "pass")
        self.reload()
        m3 = self.state["machines"]["M3"]
        self.assertEqual(m3["last_boot"]["generation"], 6)
        generations = [r["generation"] for r in m3["receipts"]]
        self.assertEqual(generations[-2:], [5, 6])

    # ---- 断电保全守卫与凭据防篡改 --------------------------------------

    def test_resume_refuses_uncovered_unstoppable_segment(self):
        ticket = self.issue(mode="segmented")
        workticket.run_ticket(self.store, self.state, ticket["id"])
        self.reload()
        # 构造“停在第二段内但保单只签到第一段”的现场。
        data = (PACKAGE / "files" / "components" / "reader.pack").read_bytes()
        digest = self.store.write_bytes_to_slot("M2", "a", "components/reader.pack", data)
        record = self.state["work_tickets"][ticket["id"]]
        record["written"]["components/reader.pack"] = digest
        record["next_step"] = 3
        self.store.save(self.state)
        with self.assertRaises(StateError):
            workticket.resume_ticket(self.store, self.reload(), ticket["id"])

    def test_tampered_ticket_body_fails_holder_and_counter_checks(self):
        ticket = self.issue(mode="segmented")
        lease = cabinet.get_lease(self.state, ticket["lease_id"])
        body = dict(lease["ticket_body"])
        body["cells_held"] = 99
        self.assertTrue(cabinet.selfcheck_ticket_body(body))
        verdict = cabinet.verify_ticket_counter(self.state, body)
        self.assertTrue(verdict["problems"])

    def test_boot_during_write_is_refused(self):
        ticket = self.issue(mode="full-journey")
        with self.assertRaises(PowerCut):
            workticket.run_ticket(self.store, self.state, ticket["id"], power_loss_after=1)
        with self.assertRaises(StateError):
            controller.boot_machine(self.store, self.reload(), "M2", "pass")

    # ---- 不按固定机名：另一台机器、另一个柜额、另一种顺序 ----------------

    def test_generic_machine_capacity_order_and_costs(self):
        cabinet.init_cabinet(self.store, self.state, 6, force=True)
        self.reload()
        ticket = workticket.issue_ticket(
            self.store,
            self.state,
            machine_id="M1",
            package_dir=PACKAGE,
            target_slot="a",
            mode="segmented",
            holder="tech-bing",
            handover_first=True,
            component_order=["reader", "core", "fonts", "selftest", "archive-index"],
            cell_costs={"fonts": 2},
        )
        plan = ticket["plan"]
        # 顺序 reader,core,fonts(2),selftest → 内核边界 4；段 = (0→4]=5, (4→6]=2
        self.assertEqual([s["cells"] for s in plan["segments"]], [5, 2])
        self.assertEqual(plan["worst_case_cells"], 5)
        lease = cabinet.get_lease(self.state, ticket["lease_id"])
        self.assertEqual(lease["cells_held"], 5)
        workticket.run_ticket(self.store, self.state, ticket["id"])
        workticket.advance_ticket(self.store, self.reload(), ticket["id"])
        workticket.run_ticket(self.store, self.reload(), ticket["id"])
        outcome = controller.boot_machine(self.store, self.state, "M1", "pass")
        self.assertFalse(outcome["blocked"])
        self.assertEqual(self.reload()["machines"]["M1"]["last_boot"]["generation"], 6)


if __name__ == "__main__":
    unittest.main()
