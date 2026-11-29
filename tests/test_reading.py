from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from museum_update import audit as audit_mod
from museum_update import depot as depot_mod
from museum_update import reading as reading_mod
from museum_update.errors import StateError, VerificationError
from museum_update.reading import ReadingStore
from museum_update.security import verify_signature
from museum_update.store import Store

MATERIALS = [
    "archive/negative-master.dat",
    "archive/reading-card-01.dat",
]


class ReadingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.rstore = ReadingStore(Store(Path(self.tmp.name) / "state"))
        self.state = reading_mod.initialize_reading(self.rstore, force=True)
        depot_mod.initialize_depot(self.rstore, self.state)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def reload(self):
        self.state = self.rstore.load()
        return self.state

    def install(self, app, machine, library, mode, *, slot="r", offline=False, dispatched_to=None):
        order = {
            "application_id": app,
            "machine": machine,
            "library": library,
            "mode": mode,
            "slot": slot,
            "offline": offline,
        }
        if dispatched_to:
            order["dispatched_to"] = dispatched_to
        return reading_mod.install_reading(self.rstore, self.state, order)

    def license_of(self, app):
        return self.state["installations"][app]["license_id"]

    # -- 场景 1：独立副本模式，甲先退、乙仍离线用 --------------------------------

    def test_independent_mode_jia_exit_cuts_local_but_yi_keeps_offline(self):
        rec_a = self.install("APP-1", "M1", "LIB-A", reading_mod.MODE_INDEPENDENT)
        rec_b = self.install(
            "APP-1", "M2", "LIB-B", reading_mod.MODE_INDEPENDENT, offline=True
        )
        self.assertTrue(rec_a["readable_copy_present"])
        self.assertTrue(rec_b["readable_copy_present"])

        # 两馆最初都实际读得到。
        reading_mod.read_archive(
            self.rstore, self.state,
            machine_id="M1", slot="r", rel_path=MATERIALS[0],
            license_id=rec_a["license_id"], library_id="LIB-A",
        )
        reading_mod.read_archive(
            self.rstore, self.state,
            machine_id="M2", slot="r", rel_path=MATERIALS[0],
            license_id=rec_b["license_id"], library_id="LIB-B",
        )

        # 甲退馆：本地终端读受资格立即终止；乙的离线许可继续有效。
        reading_mod.exit_library(
            self.rstore, self.state, library_id="LIB-A", application_id="APP-1"
        )
        with self.assertRaises(VerificationError):
            reading_mod.read_archive(
                self.rstore, self.reload(),
                machine_id="M1", slot="r", rel_path=MATERIALS[0],
                license_id=rec_a["license_id"], library_id="LIB-A",
            )
        yi_read = reading_mod.read_archive(
            self.rstore, self.reload(),
            machine_id="M2", slot="r", rel_path=MATERIALS[0],
            license_id=rec_b["license_id"], library_id="LIB-B",
        )
        self.assertEqual(yi_read["source"], "local-slot")

        # 核库席对甲机只能出“资格终止”，字节尚在时不能声称已清除。
        report = audit_mod.audit_machine(
            self.rstore, self.reload(), machine_id="M1", application_id="APP-1"
        )
        self.assertTrue(all(h["conclusion"] == "access_terminated" for h in report["handoffs"]))
        self.assertTrue(all(h["accessible_now"] is False for h in report["handoffs"]))

        # 实际清除甲机槽后，交接件升级为材料实际清除，介质回库。
        reading_mod.wipe_reading_slot(
            self.rstore, self.reload(),
            machine_id="M1", slot="r", application_id="APP-1",
        )
        report = audit_mod.audit_machine(
            self.rstore, self.reload(), machine_id="M1", application_id="APP-1"
        )
        self.assertTrue(all(h["conclusion"] == "material_erased" for h in report["handoffs"]))
        for media_id, media in self.reload()["media"].items():
            if media["loaded_machine"] is None and media["status"] == "returned":
                self.assertEqual(media["holder"], "vault")

    # -- 场景 2：两馆已退，外派同型号机未归；曾真持一份 -> 不能全销 --------------

    def test_dispatched_machine_with_real_copy_blocks_full_certificate(self):
        self.install("APP-2", "M1", "LIB-A", reading_mod.MODE_INDEPENDENT)
        self.install(
            "APP-2", "M2", "LIB-B", reading_mod.MODE_INDEPENDENT,
            offline=True, dispatched_to="外村服务点",
        )
        reading_mod.exit_library(
            self.rstore, self.state, library_id="LIB-A", application_id="APP-2"
        )
        reading_mod.exit_library(
            self.rstore, self.state, library_id="LIB-B", application_id="APP-2"
        )
        reading_mod.wipe_reading_slot(
            self.rstore, self.state, machine_id="M1", slot="r", application_id="APP-2"
        )

        summary = audit_mod.audit_donation(
            self.rstore, self.state, application_id="APP-2"
        )
        self.assertFalse(summary["ready_for_depot_certification"])
        self.assertTrue(any("曾预装可读副本" in r for r in summary["dispatched_open_reasons"]))

        # 即使把原件介质都送到报废库，也不能按原件已收到出全销凭据。
        depot_mod.receive_media(
            self.rstore, self.state,
            media_ids=sorted(self.state["media"]), application_id="APP-2",
        )
        cert = depot_mod.request_certification(
            self.rstore, self.state,
            application_id="APP-2", audit_summary=summary,
        )
        self.assertEqual(cert["kind"], depot_mod.CERT_PARTIAL)
        self.assertTrue(any("外派" in b for b in cert["blockers"]))

        # 外派机归库、实地清除并复核后，才能全销。
        reading_mod.return_machine(
            self.rstore, self.state, machine_id="M2", note="外村机归库"
        )
        reading_mod.wipe_reading_slot(
            self.rstore, self.state, machine_id="M2", slot="r", application_id="APP-2"
        )
        summary2 = audit_mod.audit_donation(
            self.rstore, self.state, application_id="APP-2"
        )
        self.assertTrue(summary2["ready_for_depot_certification"])
        cert2 = depot_mod.request_certification(
            self.rstore, self.state,
            application_id="APP-2", audit_summary=summary2,
        )
        self.assertEqual(cert2["kind"], depot_mod.CERT_FULL)
        self.assertTrue(depot_mod.verify_certificate(self.reload(), cert2))
        for media_id in self.reload()["media"]:
            self.assertFalse(self.rstore.media_is_accessible(media_id))
            self.assertEqual(self.reload()["media"][media_id]["status"], "destroyed")

    # -- 场景 2b：外派机从未存放可读内容，不能只凭设备在外断言还存一份 -----------

    def test_dispatched_machine_without_copy_is_not_assumed_to_hold_one(self):
        # 共享模式：M1 持有可读原件，M3 仅共享许可且外派，槽内从未写入字节。
        self.install("APP-3", "M1", "LIB-A", reading_mod.MODE_SHARED)
        rec = self.install("APP-3", "M3", "LIB-B", reading_mod.MODE_SHARED,
                           dispatched_to="外村服务点")
        self.assertFalse(rec["readable_copy_present"])
        self.assertEqual(self.rstore.slot_material_digests("M3", "r"), {})

        report = audit_mod.audit_machine(
            self.rstore, self.state, machine_id="M3", application_id="APP-3"
        )
        self.assertTrue(report["summary"]["open_reason"])
        self.assertIn("从未在该机存放可读内容", report["summary"]["open_reason"])
        # 待核件不得断言仍存一份。
        self.assertTrue(all(h["conclusion"] == "pending_verification" for h in report["handoffs"]))

        # 归库后零字节复核即可闭环，不要求“清除”一个从未存在的副本。
        reading_mod.return_machine(self.rstore, self.state, machine_id="M3")
        report2 = audit_mod.audit_machine(
            self.rstore, self.reload(), machine_id="M3", application_id="APP-3"
        )
        self.assertIsNone(report2["summary"]["open_reason"])
        self.assertTrue(all(h["conclusion"] == "access_terminated" for h in report2["handoffs"]))

    # -- 共享模式：乙仍有效时，共享件不能证明甲已单独撤读 ------------------------

    def test_shared_mode_cannot_prove_single_exit_while_other_library_active(self):
        self.install("APP-4", "M1", "LIB-A", reading_mod.MODE_SHARED)
        rec_b = self.install("APP-4", "M2", "LIB-B", reading_mod.MODE_SHARED)
        reading_mod.exit_library(
            self.rstore, self.state, library_id="LIB-A", application_id="APP-4"
        )
        # M2 槽内无字节，凭共享许可现场连原件读取。
        got = reading_mod.read_archive(
            self.rstore, self.state,
            machine_id="M2", slot="r", rel_path=MATERIALS[1],
            license_id=rec_b["license_id"], library_id="LIB-B",
        )
        self.assertTrue(got["source"].startswith("shared-master:"))

        # 原件仍可被乙读到：甲的退出不能被包装成“共享读件已撤”。
        yi = reading_mod.read_archive(
            self.rstore, self.reload(),
            machine_id="M2", slot="r", rel_path=MATERIALS[1],
            license_id=rec_b["license_id"], library_id="LIB-B",
        )
        self.assertTrue(yi["ok"])

        summary = audit_mod.audit_donation(
            self.rstore, self.reload(), application_id="APP-4"
        )
        self.assertIn("LIB-B", summary["active_libraries"])
        self.assertFalse(summary["ready_for_depot_certification"])

        # 两馆都退后，从原件和历次安装边界可证明真实复制范围只有一份
        # （边界是历史事实，不因后来擦除槽位而改变）。
        reading_mod.exit_library(
            self.rstore, self.reload(), library_id="LIB-B", application_id="APP-4"
        )
        boundaries = audit_mod.explain_installation_boundaries(self.reload())
        copies = [b for b in boundaries if b["readable_copy_present"]]
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0]["machine"], "M1")
        reading_mod.wipe_reading_slot(
            self.rstore, self.reload(), machine_id="M1", slot="r", application_id="APP-4"
        )
        summary2 = audit_mod.audit_donation(
            self.rstore, self.reload(), application_id="APP-4"
        )
        self.assertTrue(summary2["ready_for_depot_certification"])

    # -- 正常单：独享一笔、受托凭据全结束、设备全归库，两种模式都能兑现 -----------

    def test_clean_order_full_certification_both_modes(self):
        for mode in (reading_mod.MODE_INDEPENDENT, reading_mod.MODE_SHARED):
            with self.subTest(mode=mode):
                tmp = tempfile.TemporaryDirectory()
                rstore = ReadingStore(Store(Path(tmp.name) / "state"))
                state = reading_mod.initialize_reading(
                    rstore, force=True, donation_id=f"DON-{mode}"
                )
                depot_mod.initialize_depot(rstore, state)
                app = f"APP-CLEAN-{mode}"
                reading_mod.install_reading(
                    rstore, state,
                    {"application_id": app, "machine": "M1", "library": "LIB-A",
                     "mode": mode, "slot": "r"},
                )
                reading_mod.install_reading(
                    rstore, state,
                    {"application_id": app, "machine": "M2", "library": "LIB-B",
                     "mode": mode, "slot": "r"},
                )
                for lib in ("LIB-A", "LIB-B"):
                    reading_mod.exit_library(
                        rstore, state, library_id=lib, application_id=app
                    )
                for mid, m in state["machines"].items():
                    if rstore.slot_material_digests(mid, "r"):
                        reading_mod.wipe_reading_slot(
                            rstore, state, machine_id=mid, slot="r", application_id=app
                        )
                summary = audit_mod.audit_donation(rstore, state, application_id=app)
                self.assertTrue(summary["ready_for_depot_certification"])
                depot_mod.receive_media(
                    rstore, state, media_ids=sorted(state["media"]), application_id=app
                )
                cert = depot_mod.request_certification(
                    rstore, state, application_id=app, audit_summary=summary
                )
                self.assertEqual(cert["kind"], depot_mod.CERT_FULL)
                depot_mod.close_custody(rstore, state, application_id=app)
                self.assertFalse(state["donation"]["custody_active"])
                tmp.cleanup()

    # -- 验收：旧启动槽从不可读恢复为仍有可读授权时，不得继续声称全清除 -----------

    def test_revived_old_slot_blocks_full_cleared_claim(self):
        app = "APP-ACC"
        self.install(app, "M1", "LIB-A", reading_mod.MODE_INDEPENDENT)
        self.install(app, "M2", "LIB-B", reading_mod.MODE_INDEPENDENT)
        reading_mod.exit_library(
            self.rstore, self.state, library_id="LIB-A", application_id=app
        )
        reading_mod.exit_library(
            self.rstore, self.state, library_id="LIB-B", application_id=app
        )
        for mid in ("M1", "M2"):
            reading_mod.wipe_reading_slot(
                self.rstore, self.state, machine_id=mid, slot="r", application_id=app
            )
        summary = audit_mod.audit_donation(
            rstore=self.rstore, state=self.state, application_id=app
        )
        self.assertTrue(summary["ready_for_depot_certification"])

        # 证件形成前：先前未结束的旧启动槽被恢复成仍有可读授权。
        # 资料室重新受理该馆（新受托关系、新 epoch），并向 r-old 槽预装可读副本。
        self.state["libraries"]["LIB-A"]["status"] = "active"
        self.state["libraries"]["LIB-A"]["read_epoch"] += 1
        self.rstore.save(self.state)
        revived = reading_mod.install_reading(
            self.rstore, self.reload(),
            {"application_id": "APP-ACC-REVIVED", "machine": "M1", "library": "LIB-A",
             "mode": reading_mod.MODE_INDEPENDENT, "slot": "r-old"},
        )
        self.assertTrue(revived["readable_copy_present"])
        # 新许可真实有效：旧槽此刻确实读得到。
        reading_mod.read_archive(
            self.rstore, self.reload(),
            machine_id="M1", slot="r-old", rel_path=MATERIALS[0],
            license_id=revived["license_id"], library_id="LIB-A",
        )

        summary2 = audit_mod.audit_donation(
            self.rstore, self.reload(), application_id=app
        )
        self.assertFalse(summary2["ready_for_depot_certification"])
        self.assertTrue(summary2["still_readable_copies"])
        handoffs = audit_mod.audit_machine(
            self.rstore, self.reload(), machine_id="M1", application_id=app
        )["handoffs"]
        self.assertTrue(any(h["conclusion"] == "still_readable" for h in handoffs))

    # -- 验收：恢复真实清除后少送一件登记介质，报废库不能签证 ---------------------

    def test_missing_registered_media_prevents_certificate_until_reopened(self):
        app = "APP-MISS"
        self.install(app, "M1", "LIB-A", reading_mod.MODE_INDEPENDENT)
        reading_mod.exit_library(
            self.rstore, self.state, library_id="LIB-A", application_id=app
        )
        reading_mod.wipe_reading_slot(
            self.rstore, self.state, machine_id="M1", slot="r", application_id=app
        )
        audit_mod.audit_donation(self.rstore, self.state, application_id=app)

        all_media = sorted(self.state["media"])
        depot_mod.receive_media(
            self.rstore, self.state, media_ids=all_media[:-1], application_id=app
        )
        cert = depot_mod.request_certification(
            self.rstore, self.state, application_id=app
        )
        self.assertEqual(cert["kind"], depot_mod.CERT_PARTIAL)
        self.assertEqual(cert["missing_media_ids"], all_media[1:])
        self.assertEqual(self.reload()["media"][all_media[-1]]["status"], "missing")

        # 一件都不送时只能暂存，不能签证。
        hold = depot_mod.request_certification(
            self.rstore, self.state, application_id="APP-NOTHING"
        )
        self.assertEqual(hold["kind"], depot_mod.CERT_HOLD)

        # 按原申请号追查：少件状态和已销毁件都有去向。
        trace = depot_mod.reopen_application(
            self.rstore, self.state, application_id=app
        )
        statuses = {row["media_id"]: row["status"] for row in trace["media_trace"]}
        self.assertEqual(statuses[all_media[-1]], "missing")
        self.assertEqual(statuses[all_media[0]], "destroyed")

        # 补送少件后可追加成全销。
        depot_mod.receive_media(
            self.rstore, self.state, media_ids=all_media[1:], application_id=app
        )
        summary = audit_mod.audit_donation(
            self.rstore, self.reload(), application_id=app
        )
        cert2 = depot_mod.request_certification(
            self.rstore, self.reload(), application_id=app, audit_summary=summary
        )
        self.assertEqual(cert2["kind"], depot_mod.CERT_FULL)

    # -- 共享模式零字节外派机归库后，正常单可闭环全销 ---------------------------

    def test_zero_copy_dispatched_machine_closes_after_return(self):
        app = "APP-ZERO"
        self.install(app, "M1", "LIB-A", reading_mod.MODE_SHARED)
        self.install(app, "M3", "LIB-B", reading_mod.MODE_SHARED,
                     dispatched_to="外村服务点")
        for lib in ("LIB-A", "LIB-B"):
            reading_mod.exit_library(
                self.rstore, self.state, library_id=lib, application_id=app
            )
        reading_mod.wipe_reading_slot(
            self.rstore, self.state, machine_id="M1", slot="r", application_id=app
        )
        reading_mod.return_machine(self.rstore, self.state, machine_id="M3")
        summary = audit_mod.audit_donation(
            self.rstore, self.reload(), application_id=app
        )
        self.assertTrue(summary["ready_for_depot_certification"])
        depot_mod.receive_media(
            self.rstore, self.reload(),
            media_ids=sorted(self.reload()["media"]), application_id=app,
        )
        cert = depot_mod.request_certification(
            self.rstore, self.reload(), application_id=app, audit_summary=summary
        )
        self.assertEqual(cert["kind"], depot_mod.CERT_FULL)

    # -- 安装阶段承诺：独立模式的外派字段同样把设备标记为外派 -------------------

    def test_independent_mode_dispatch_field_marks_machine_dispatched(self):
        rec = reading_mod.install_reading(
            self.rstore,
            self.state,
            {
                "application_id": "APP-DISP",
                "machine": "M2",
                "library": "LIB-B",
                "mode": reading_mod.MODE_INDEPENDENT,
                "slot": "r",
                "offline": True,
                "dispatched_to": "外村服务点",
            },
        )
        self.assertTrue(rec["readable_copy_present"])
        self.assertEqual(self.state["machines"]["M2"]["location"], "dispatched")
        self.assertEqual(self.state["machines"]["M2"]["dispatched_to"], "外村服务点")
        # 外派机上的许可在馆退出后仍受 epoch/撤销登记册约束。
        reading_mod.exit_library(
            self.rstore, self.state, library_id="LIB-B", application_id="APP-DISP"
        )
        with self.assertRaises(VerificationError):
            reading_mod.verify_license(
                self.reload(), rec["license_id"], machine_id="M2", library_id="LIB-B"
            )

    # -- 防止退出后拿旧保留凭据重领材料 -----------------------------------------

    def test_old_retained_license_cannot_reclaim_material(self):
        app = "APP-REPLAY"
        rec = self.install(app, "M1", "LIB-A", reading_mod.MODE_INDEPENDENT)
        old_license_id = rec["license_id"]
        old_license = dict(self.state["licenses"][old_license_id])
        reading_mod.exit_library(
            self.rstore, self.state, library_id="LIB-A", application_id=app
        )
        # 旧许可原件即便被人保留并再次出示，epoch 核对即拒。
        with self.assertRaises(VerificationError):
            reading_mod.verify_license(
                self.reload(), old_license_id, machine_id="M1", library_id="LIB-A"
            )
        # 篡改后重签也过不了设备密钥；换台设备出示同样被具名绑定拒绝。
        with self.assertRaises(VerificationError):
            reading_mod.verify_license(self.state, old_license_id, machine_id="M2")
        self.assertTrue(verify_signature(
            self.state["machines"]["M1"]["device_secret"], old_license
        ))

        # 同申请号已全销后，重领请求被登记册拒绝。
        reading_mod.wipe_reading_slot(
            self.rstore, self.state, machine_id="M1", slot="r", application_id=app
        )
        summary = audit_mod.audit_donation(
            self.rstore, self.reload(), application_id=app
        )
        depot_mod.receive_media(
            self.rstore, self.reload(), media_ids=sorted(self.reload()["media"]), application_id=app
        )
        cert = depot_mod.request_certification(
            self.rstore, self.reload(), application_id=app, audit_summary=summary
        )
        self.assertEqual(cert["kind"], depot_mod.CERT_FULL)
        with self.assertRaises(StateError):
            depot_mod.request_certification(
                self.rstore, self.state, application_id=app
            )


if __name__ == "__main__":
    unittest.main()
