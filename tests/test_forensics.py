"""四格取证循环匣的需求级测试。

覆盖：
- 四格环形覆盖、一格一完整封件、封件 HMAC 防篡改；
- 事前合同不可改、不可补签、首次触发后用尽；
- 前史匣（三格前史+失败，能签次序、不能签恢复）；
- 后果匣（一项最近准备+失败+两项后续，较早准备被覆盖，只认真实成功回执）；
- 断电发生在恢复自检前 vs 自检结果已留下；
- 受托席三值（未观察/明确失败/证实成功）与按案号回看；
- 短于四条的一案；
- 事故席独立保单、免赔、错机器保单证据可验但不付；事实说明与赔款分别查询；
- 交错两轮：已售第一件不得被第二轮未签约记录覆盖；
- 清运封套独立验证（不接触原机日志）与跨案失败回执不得拼接。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from museum_update import controller, forensics
from museum_update.errors import PowerCut, StateError
from museum_update.security import canonical_json, sha256_bytes
from museum_update.store import Store

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "packages" / "gen6"


class ForensicsTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "state"
        self.store = Store(self.state_dir)
        self.state = controller.initialize_state(self.store, force=True, package_dir=PACKAGE)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def reload(self):
        self.state = self.store.load()
        return self.state

    def order(self, machine="M2", order_id=None):
        return {
            "order_id": order_id or f"TICKET-{machine}",
            "package_order_id": "ORD-G6-001",
            "machine": machine,
            "package": str(PACKAGE),
            "target_slot": "b",
        }

    def install_and_fail(
        self,
        machine="M2",
        *,
        product=None,
        order_id=None,
        power_loss_after=None,
        note="injected failure",
    ):
        if product is not None:
            forensics.sign_contract(self.state, machine, product, by="dev", order_id=order_id)
        controller.install_order(self.store, self.state, self.order(machine, order_id))
        return controller.boot_machine(
            self.store,
            self.state,
            machine,
            "fail",
            note=note,
            power_loss_after=power_loss_after,
        )

    def case_id(self, machine="M2", n=1):
        return f"CASE-{machine}-{n:03d}"


class RingAndSealTests(ForensicsTestBase):
    def test_four_cells_hold_full_envelopes_and_overwrite_oldest(self):
        forensics.sign_contract(self.state, "M2", forensics.PRODUCT_CONSEQUENCE, by="dev")
        controller.install_order(self.store, self.state, self.order())
        # 手动按序补到“失败触发瞬间”：此时后果匣尚未收到回退/恢复，恰含四封件。
        trigger = forensics.emit_envelope(
            self.state, "M2", forensics.ENTRY_TRIAL_BOOT, {"slot": "b", "generation": 6},
            receipt_id="R-TRIAL",
        )
        forensics.emit_envelope(
            self.state, "M2", forensics.ENTRY_BOOT_FAIL, {"slot": "b", "generation": 6},
            receipt_id="R-TRIAL",
        )
        boxes = forensics.list_boxes(self.state, "M2")
        live = next(b for b in boxes if b["status"] == forensics.BOX_LIVE)
        self.assertEqual(live["capacity"], 4)
        kinds = [c["envelope"]["kind"] for c in live["cells"] if c["envelope"]]
        self.assertEqual(
            kinds,
            [
                forensics.ENTRY_PACKAGE_CHANGE,
                forensics.ENTRY_COMPONENT_REPLACE,
                forensics.ENTRY_TRIAL_BOOT,
                forensics.ENTRY_BOOT_FAIL,
            ],
        )
        # 每个格保存的是完整封件（含 payload 与 seal），不是摘要。
        for cell in live["cells"]:
            env = cell["envelope"]
            self.assertIn("payload", env)
            self.assertIn("seal", env)
            self.assertTrue(forensics.verify_envelope(self.state, env))
        # 再写第五封必然循环覆盖最旧格（换包），印证四格上限。
        forensics.emit_envelope(
            self.state, "M2", forensics.ENTRY_ROLLBACK_SELECT, {"to_slot": "a"}
        )
        kinds_after = [c["envelope"]["kind"] for c in live["cells"] if c["envelope"]]
        self.assertNotIn(forensics.ENTRY_PACKAGE_CHANGE, kinds_after)
        self.assertEqual(len(live["overwrites"]), 1)

    def test_tampered_envelope_seal_fails(self):
        self.install_and_fail(product=forensics.PRODUCT_PREHISTORY)
        box = forensics.list_boxes(self.state, "M2")[0]
        env = box["cells"][0]["envelope"]
        self.assertTrue(forensics.verify_envelope(self.state, env))
        env["payload"]["phase"] = "tampered"  # 改字节不重封
        self.assertFalse(forensics.verify_envelope(self.state, env))
        self.assertFalse(forensics.verify_box_manifest(self.state, box))

    def test_consequence_overwrites_earliest_preparation(self):
        outcome = self.install_and_fail(product=forensics.PRODUCT_CONSEQUENCE)
        self.assertTrue(outcome["rolled_back"])
        case = forensics.get_case(self.state, self.case_id())
        box = self.state["forensics"]["boxes"][case["box_id"]]
        # 后果匣四格 = 最近准备(换组件) + 试启 + 失败 + 回退 + 恢复（最早换包被覆盖）。
        kinds = [c["envelope"]["kind"] for c in box["cells"] if c["envelope"]]
        self.assertNotIn(forensics.ENTRY_PACKAGE_CHANGE, kinds)
        self.assertIn(forensics.ENTRY_RECOVERY_SELF_CHECK, kinds)
        overwritten = [o["overwritten_envelope_id"] for o in box["overwrites"]]
        self.assertTrue(any(eid.startswith("E-M2-00001") for eid in overwritten))


class ContractTests(ForensicsTestBase):
    def test_contract_cannot_be_changed_after_failure(self):
        self.install_and_fail(product=forensics.PRODUCT_PREHISTORY)
        with self.assertRaises(StateError):
            forensics.sign_contract(self.state, "M2", forensics.PRODUCT_CONSEQUENCE, by="late")

    def test_contract_consumed_on_first_trigger_second_round_uncontracted(self):
        self.install_and_fail(
            product=forensics.PRODUCT_PREHISTORY, order_id="TICKET-R1", note="r1"
        )
        # 第二轮工单再失败：合同已用尽，不立案、不封新匣。
        controller.install_order(self.store, self.state, self.order("M2", "TICKET-R2"))
        controller.boot_machine(self.store, self.state, "M2", "fail", note="r2 same-name")
        cases = forensics.list_cases(self.state)
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0]["trigger_envelope_id"], "E-M2-00004")
        # 第二轮的封件仍真实留在在役匣中，可被三值观察。
        obs = forensics.observe_box(self.state, "M2")
        self.assertTrue(obs["observed"])
        self.assertEqual(obs["boot_fail"], forensics.OBS_FAIL)


class PrehistoryStatementTests(ForensicsTestBase):
    def test_prehistory_signs_order_but_never_recovery(self):
        self.install_and_fail(product=forensics.PRODUCT_PREHISTORY)
        case = forensics.get_case(self.state, self.case_id())
        box = self.state["forensics"]["boxes"][case["box_id"]]
        self.assertEqual(box["status"], forensics.BOX_SEALED)
        stmt = forensics.issue_statement(self.state, self.case_id())
        self.assertTrue(stmt["signed"])
        self.assertEqual(stmt["facts"]["package_before_component"], forensics.OBS_SUCCESS)
        self.assertEqual(stmt["facts"]["component_before_trial"], forensics.OBS_SUCCESS)
        # 后续回执在另一只匣，前史匣永不签恢复成功。
        self.assertEqual(stmt["facts"]["recovery_to_allowed_slot"], forensics.OBS_UNOBSERVED)

    def test_statement_is_idempotent_and_replayable_by_case_id(self):
        self.install_and_fail(product=forensics.PRODUCT_PREHISTORY)
        first = forensics.issue_statement(self.state, self.case_id())
        second = forensics.issue_statement(self.state, self.case_id())
        self.assertEqual(first["statement_id"], second["statement_id"])
        listed = [s for s in forensics.list_statements(self.state) if s["case_id"] == self.case_id()]
        self.assertEqual(len(listed), 1)


class ConsequenceStatementTests(ForensicsTestBase):
    def test_consequence_signs_recovery_but_not_early_order(self):
        self.install_and_fail(product=forensics.PRODUCT_CONSEQUENCE)
        stmt = forensics.issue_statement(self.state, self.case_id())
        self.assertTrue(stmt["signed"])
        self.assertEqual(stmt["facts"]["recovery_to_allowed_slot"], forensics.OBS_SUCCESS)
        # 最早两项的换包已被覆盖，次序只能记未观察，不能补发次序证明。
        self.assertEqual(stmt["facts"]["package_before_component"], forensics.OBS_UNOBSERVED)

    def test_recovery_attempt_without_success_receipt_cannot_claim_recovered(self):
        with self.assertRaises(PowerCut):
            self.install_and_fail(
                product=forensics.PRODUCT_CONSEQUENCE,
                power_loss_after="rollback_selected",
            )
        # 断电点在恢复自检前：案件保持 open，匣未封。
        case = forensics.get_case(self.state, self.case_id())
        self.assertEqual(case["status"], forensics.CASE_OPEN)
        box = self.state["forensics"]["boxes"][case["box_id"]]
        self.assertEqual(box["status"], forensics.BOX_LIVE)
        # 清运时如实交出不完整匣，后果合同不得写已恢复。
        bundle = forensics.export_for_clearance(self.state, self.case_id())
        self.assertEqual(bundle["box"]["status"], forensics.BOX_INCOMPLETE)
        self.assertEqual(case["status"], forensics.CASE_UNSEALED_CLEARED)

    def test_power_after_self_check_result_seals_consequence_box(self):
        # 不断电：恢复自检成功回执已留下，后果匣正常封匣。
        self.install_and_fail(product=forensics.PRODUCT_CONSEQUENCE)
        case = forensics.get_case(self.state, self.case_id())
        self.assertEqual(case["status"], forensics.CASE_SEALED)


class ShortCaseAndObservationTests(ForensicsTestBase):
    def test_short_case_with_no_contract_is_observed_but_not_statement(self):
        # 新委托、短于四条：只安装（两条封件），不失败、无合同。
        controller.install_order(self.store, self.state, self.order("M2", "SHORT-1"))
        obs = forensics.observe_box(self.state, "M2")
        self.assertTrue(obs["observed"])
        self.assertEqual(obs["envelope_count"], 2)
        self.assertEqual(obs["boot_fail"], forensics.OBS_UNOBSERVED)
        self.assertEqual(obs["recovery_to_allowed_slot"], forensics.OBS_UNOBSERVED)
        # 没有案件，受托席无法出具路线说明。
        self.assertEqual(forensics.list_cases(self.state), [])

    def test_three_valued_observations_distinguish_fail_and_success(self):
        self.install_and_fail(product=forensics.PRODUCT_CONSEQUENCE)  # 恢复成功
        # 后果案件已封，在役匣已切换；直接对封匣内恢复封件判断三值。
        case = forensics.get_case(self.state, self.case_id())
        box = self.state["forensics"]["boxes"][case["box_id"]]
        verdict, env = forensics._recovery_verdict(box)
        self.assertEqual(verdict, forensics.OBS_SUCCESS)
        self.assertIsNotNone(env)


class ClaimTests(ForensicsTestBase):
    def _sealed_case_with_policy(self, route, policy_machine):
        self.install_and_fail(product=route)
        case_id = self.case_id()
        forensics.register_policy(
            self.state, "POL-1", policy_machine, route=route, deductible=1000, limit=50000
        )
        return case_id

    def test_matching_policy_pays_and_is_separately_queryable(self):
        case_id = self._sealed_case_with_policy(forensics.PRODUCT_CONSEQUENCE, "M2")
        claim = forensics.file_claim(self.state, case_id, "POL-1", loss_amount=20000)
        self.assertEqual(claim["status"], "paid")
        self.assertEqual(claim["paid_amount"], 19000)  # 20000 - 1000 免赔
        self.assertTrue(claim["evidence_verifiable"])
        # 事实说明与已付账分别可查。
        stmt = forensics.issue_statement(self.state, case_id)
        self.assertTrue(stmt["signed"])
        self.assertEqual(len(forensics.list_statements(self.state)), 1)
        self.assertEqual(len(forensics.list_claims(self.state)), 1)

    def test_wrong_machine_policy_evidence_valid_but_no_payment(self):
        case_id = self._sealed_case_with_policy(forensics.PRODUCT_CONSEQUENCE, "M3")
        claim = forensics.file_claim(self.state, case_id, "POL-1", loss_amount=20000)
        self.assertEqual(claim["status"], "denied")
        self.assertEqual(claim["paid_amount"], 0)
        # 同一封存物本身仍可验，只是这张保单不赔。
        self.assertTrue(claim["evidence_verifiable"])
        self.assertFalse(claim["machine_match"])

    def test_route_mismatch_denies_payment(self):
        self.install_and_fail(product=forensics.PRODUCT_PREHISTORY)
        forensics.register_policy(self.state, "POL-C", "M2", route=forensics.PRODUCT_CONSEQUENCE)
        claim = forensics.file_claim(self.state, self.case_id(), "POL-C", loss_amount=9000)
        self.assertEqual(claim["status"], "denied")
        self.assertFalse(claim["route_match"])
        self.assertEqual(claim["paid_amount"], 0)

    def test_deductible_absorbs_small_loss(self):
        self.install_and_fail(product=forensics.PRODUCT_CONSEQUENCE)
        forensics.register_policy(
            self.state, "POL-D", "M2", route=forensics.PRODUCT_CONSEQUENCE, deductible=5000
        )
        claim = forensics.file_claim(self.state, self.case_id(), "POL-D", loss_amount=3000)
        self.assertEqual(claim["status"], "within_deductible")
        self.assertEqual(claim["paid_amount"], 0)


class InterleavingTests(ForensicsTestBase):
    def test_sold_first_exhibit_never_overwritten_by_second_round(self):
        # 第一轮：前史合同，失败即封。
        self.install_and_fail(
            product=forensics.PRODUCT_PREHISTORY, order_id="R1", note="r1 fail"
        )
        first_case = forensics.get_case(self.state, self.case_id("M2"))
        first_box = self.state["forensics"]["boxes"][first_case["box_id"]]
        first_envelopes = [c["envelope"]["envelope_id"] for c in first_box["cells"]]

        # 争议期未清运；第二轮写备用槽后同名失败，并在恢复前断电。
        controller.install_order(self.store, self.state, self.order("M2", "R2"))
        with self.assertRaises(PowerCut):
            controller.boot_machine(
                self.store, self.state, "M2", "fail",
                note="r2 same-name failure", power_loss_after="rollback_selected",
            )
        # 第一件封匣格位与封件原样不动。
        self.assertEqual(first_box["status"], forensics.BOX_SEALED)
        self.assertEqual(
            [c["envelope"]["envelope_id"] for c in first_box["cells"]], first_envelopes
        )
        # 第二轮未签约：没有新案件，封件落在另一只在役匣。
        self.assertEqual(len(forensics.list_cases(self.state)), 1)
        second_box = next(
            b for b in forensics.list_boxes(self.state, "M2") if b["status"] == forensics.BOX_LIVE
        )
        self.assertNotEqual(second_box["box_id"], first_box["box_id"])

        # 临时电源恢复 ≠ 恢复业务；补做恢复自检后才留下成功回执。
        controller.complete_recovery(self.store, self.state, "M2")
        obs = forensics.observe_box(self.state, "M2")
        self.assertEqual(obs["recovery_to_allowed_slot"], forensics.OBS_SUCCESS)
        self.assertEqual(obs["box_id"], second_box["box_id"])

    def test_round2_same_name_failure_separated_from_round1_recovery(self):
        self.install_and_fail(product=forensics.PRODUCT_PREHISTORY, order_id="R1")
        round1_recovery_receipt = self.state["machines"]["M2"]["last_boot"]["receipt_id"]
        controller.install_order(self.store, self.state, self.order("M2", "R2"))
        controller.boot_machine(self.store, self.state, "M2", "fail", note="r2 same-name")
        # 两轮失败回执号不同，案件触发封件只引用本轮失败回执。
        case = forensics.get_case(self.state, self.case_id())
        self.assertNotIn(round1_recovery_receipt, case["trigger_receipt_id"] or "")
        trigger_box = self.state["forensics"]["boxes"][case["box_id"]]
        trigger_envs = [c["envelope"] for c in trigger_box["cells"] if c["envelope"]]
        self.assertTrue(
            all(e["machine"] == "M2" for e in trigger_envs)
        )


class CustodyBundleTests(ForensicsTestBase):
    def test_clearance_bundle_verifies_without_original_logs(self):
        self.install_and_fail(product=forensics.PRODUCT_PREHISTORY)
        bundle = forensics.export_for_clearance(self.state, self.case_id())
        secret = forensics.custody_secret(self.state)
        # 模拟另一进程：只拿到封套与带外交接的保管密钥，不读 controller-state.json。
        result = forensics.verify_custody_bundle(bundle, secret)
        self.assertTrue(result["admissible"])
        self.assertTrue(result["box_manifest_ok"])
        self.assertTrue(result["all_envelope_seals_ok"])

    def test_bundle_digest_detects_mutation(self):
        self.install_and_fail(product=forensics.PRODUCT_PREHISTORY)
        bundle = forensics.export_for_clearance(self.state, self.case_id())
        bundle["box"]["cells"][0]["envelope"]["payload"]["phase"] = "changed"
        result = forensics.verify_custody_bundle(bundle, forensics.custody_secret(self.state))
        self.assertFalse(result["admissible"])

    def test_foreign_failure_receipt_cannot_be_spliced_into_case(self):
        # M2 立案封匣。
        self.install_and_fail(machine="M2", product=forensics.PRODUCT_PREHISTORY, order_id="M2-X")
        # M3 的另一次试启失败（不同机、不同案）。
        controller.install_order(self.store, self.state, self.order("M3", "M3-X"))
        controller.boot_machine(self.store, self.state, "M3", "fail", note="other machine")
        m2_case = forensics.get_case(self.state, "CASE-M2-001")
        m2_box = self.state["forensics"]["boxes"][m2_case["box_id"]]
        m2_envelope_ids = {c["envelope"]["envelope_id"] for c in m2_box["cells"] if c["envelope"]}
        # M3 的封件不属于 M2 的匣；封套机器一致性检查会拒绝混入的它机封件。
        bundle = forensics.export_for_clearance(self.state, "CASE-M2-001")
        m3_env = next(
            c["envelope"]
            for b in self.state["forensics"]["boxes"].values()
            for c in b["cells"]
            if c.get("envelope") and c["envelope"]["machine"] == "M3"
        )
        bundle["box"]["cells"][0]["envelope"] = m3_env
        # 重算封套摘要以隔离“机器一致性”这一检查维度。
        bundle["bundle_digest"] = sha256_bytes(
            canonical_json({"case": bundle["case"], "box": bundle["box"]})
        )
        result = forensics.verify_custody_bundle(bundle, forensics.custody_secret(self.state))
        self.assertFalse(result["machine_consistent"])
        # 原 M2 匣本身仍只含 M2 封件。
        self.assertTrue(all(eid.startswith("E-M2-") for eid in m2_envelope_ids))


if __name__ == "__main__":
    unittest.main()
