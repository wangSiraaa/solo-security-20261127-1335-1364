from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from museum_update import controller, transit as T
from museum_update.store import Store

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "packages" / "gen6"
ROUTE = ("甲", "乙", "丙")


class TransitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "state")
        self.state = controller.initialize_state(self.store, force=True, package_dir=PACKAGE)
        T.ensure_transit(self.state)
        T.publish_registry(self.state)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    # -- pre-flight scope -------------------------------------------------
    def test_initial_path_scope_is_read_only(self):
        scope = T.path_scope(self.state, ROUTE)
        self.assertEqual(scope["delegable_scope"], [T.READ_IN_PERSON])
        by_branch = {leg["branch"]: leg["recognizable_uses"] for leg in scope["legs"]}
        self.assertEqual(by_branch["甲"], [T.READ_IN_PERSON])
        self.assertIn(T.HAND_APPROVED_COPY, by_branch["乙"])
        self.assertIn(T.PLAY_ON_SITE, by_branch["丙"])
        # No order is created by a pre-flight query.
        self.assertNotIn("orders", self.state.get("transit", {}))

    def test_scope_uses_real_generation_not_claims(self):
        # 丙 rolled back to gen5 via a failed trial: it keeps running but its
        # vocabulary still applies. Force it disabled instead to prove a
        # non-running terminal recognises nothing.
        controller.install_order(self.store, self.state, {
            "order_id": "T-M3", "package_order_id": "ORD-G6-001",
            "machine": "M3", "package": str(PACKAGE), "target_slot": "b",
        })
        controller.boot_machine(self.store, self.state, "M3", "fail")
        # Now disable M2 to model an unavailable leg.
        m2 = self.state["machines"]["M2"]
        m2["state"] = "disabled_repair_required"
        scope = T.path_scope(self.state, ROUTE)
        by_branch = {leg["branch"]: leg for leg in scope["legs"]}
        self.assertTrue(by_branch["乙"]["running"] is False)
        self.assertEqual(by_branch["乙"]["recognizable_uses"], [])
        self.assertNotIn(T.HAND_APPROVED_COPY, scope["delegable_scope"])

    # -- independent recognition -----------------------------------------
    def test_recognition_verifies_from_exported_registry(self):
        rec = T.make_recognition(self.state, request_id="R1", route=ROUTE, purpose=T.HAND_APPROVED_COPY)
        self.assertFalse(rec["purpose_supported"])
        exported = json.loads(json.dumps(T.ensure_transit(self.state)["registry"]))
        result = T.verify_recognition(None, rec, registry=exported)
        self.assertTrue(result["ok"])
        self.assertEqual(result["recomputed_delegable_scope"], [T.READ_IN_PERSON])

    def test_tampered_recognition_fails(self):
        rec = T.make_recognition(self.state, request_id="R2", route=ROUTE, purpose=T.READ_IN_PERSON)
        rec["delegable_scope"] = [T.READ_IN_PERSON, T.HAND_APPROVED_COPY]
        self.assertFalse(T.verify_recognition(self.state, rec)["ok"])

    # -- joint ticket -----------------------------------------------------
    def test_joint_ticket_requires_all_three(self):
        with self.assertRaises(ValueError):
            T.create_joint_ticket(self.state, ticket_id="JT", route=ROUTE, signers=["M1", "M2"])

    def test_joint_ticket_rejects_unsupported_purpose(self):
        with self.assertRaises(ValueError):
            T.create_joint_ticket(
                self.state, ticket_id="JT", route=ROUTE, signers=["M1", "M2", "M3"],
                purpose=T.HAND_APPROVED_COPY,
            )

    def test_vocabulary_change_breaks_ticket_version_condition(self):
        ticket = T.create_joint_ticket(
            self.state, ticket_id="JT", route=ROUTE, signers=["M1", "M2", "M3"],
            purpose=T.READ_IN_PERSON,
        )
        self.assertTrue(T.verify_joint_ticket(self.state, ticket)["ok"])
        T.set_machine_vocabulary(self.state, "M2", "old-play-only")
        check = T.verify_joint_ticket(self.state, ticket)
        self.assertFalse(check["ok"])
        self.assertTrue(any("版本条件失效" in p for p in check["problems"]))

    def test_reverting_vocabulary_does_not_revalidate_old_ticket(self):
        ticket = T.create_joint_ticket(
            self.state, ticket_id="JT", route=ROUTE, signers=["M1", "M2", "M3"],
            purpose=T.READ_IN_PERSON,
        )
        T.set_machine_vocabulary(self.state, "M2", "old-play-only")
        T.set_machine_vocabulary(self.state, "M2", "old-read-hand")
        # Epoch bumped twice; the old frozen scope digest no longer matches.
        self.assertFalse(T.verify_joint_ticket(self.state, ticket)["ok"])

    def test_add_joint_purpose_requires_all_three(self):
        T.set_machine_vocabulary(self.state, "M1", "new-read-hand")
        T.set_machine_vocabulary(self.state, "M3", "new-read-hand")
        T.create_joint_ticket(
            self.state, ticket_id="JT", route=ROUTE, signers=["M1", "M2", "M3"],
            purpose=T.READ_IN_PERSON,
        )
        with self.assertRaises(ValueError):
            T.add_joint_purpose(
                self.state, ticket_id="JT", purpose=T.HAND_APPROVED_COPY, signers=["M1", "M2"],
            )
        new = T.add_joint_purpose(
            self.state, ticket_id="JT", purpose=T.HAND_APPROVED_COPY, signers=["M1", "M2", "M3"],
        )
        self.assertEqual(new["purpose"], T.HAND_APPROVED_COPY)
        self.assertIn("supersedes", new)

    # -- final delivery ---------------------------------------------------
    def _enable_hand_everywhere(self):
        T.set_machine_vocabulary(self.state, "M1", "new-read-hand")
        T.set_machine_vocabulary(self.state, "M3", "new-read-hand")
        for b in ROUTE:
            T.set_delegation(self.state, branch=b, customer="CUST-1", active=True)

    def test_delivery_issues_file_with_full_chain(self):
        self._enable_hand_everywhere()
        res = T.run_route(
            self.state, request_id="RQ", purpose=T.HAND_APPROVED_COPY,
            mode="joint-ticket", customer="CUST-1", copy_serial="AUDIO-1",
        )
        self.assertEqual(res["status"], "delivered")
        self.assertEqual(res["released"]["released_to"], "CUST-1")
        escrow = self.state["transit"]["escrow"]["DL-RQ"]
        self.assertEqual(escrow["released_to"], "CUST-1")

    def test_single_copy_cannot_be_delivered_twice(self):
        self._enable_hand_everywhere()
        T.stock_escrow_copy(self.state, delivery_id="DL", request_id="RQ", copy_serial="AUDIO-1")
        t = T.create_joint_ticket(
            self.state, ticket_id="JT", route=ROUTE, signers=["M1", "M2", "M3"],
            purpose=T.HAND_APPROVED_COPY,
        )
        ev = {"via": "joint-ticket", "ticket_id": "JT", "ticket_version": t["version"]}
        first = T.final_chain_check(
            self.state, delivery_id="DL", request_id="RQ", route=ROUTE,
            purpose=T.HAND_APPROVED_COPY, evidence=ev, customer="CUST-1",
        )
        self.assertEqual(first["status"], "delivered")
        second = T.final_chain_check(
            self.state, delivery_id="DL", request_id="RQ", route=ROUTE,
            purpose=T.HAND_APPROVED_COPY, evidence=ev, customer="CUST-1",
        )
        self.assertEqual(second["status"], "refused")
        self.assertTrue(any("已交付" in p for p in second["record"]["problems"]))

    def test_revoking_last_stop_delegation_blocks_delivery(self):
        self._enable_hand_everywhere()
        res = T.run_route(
            self.state, request_id="RQ", purpose=T.HAND_APPROVED_COPY,
            mode="joint-ticket", customer="CUST-1", copy_serial="AUDIO-1",
        )
        self.assertEqual(res["status"], "delivered")
        # Revoke only 丙's delegation; a new request must not get the file.
        T.set_delegation(self.state, branch="丙", customer="CUST-1", active=False)
        res2 = T.run_route(
            self.state, request_id="RQ2", purpose=T.HAND_APPROVED_COPY,
            mode="joint-ticket", customer="CUST-1", copy_serial="AUDIO-2",
        )
        self.assertEqual(res2["status"], "refused")
        self.assertTrue(any("丙 的客户委托不在有效状态" in p for p in res2["record"]["problems"]))

    def test_offline_desk_cannot_emit_leg_declaration(self):
        with self.assertRaises(ValueError):
            T.declare_leg(
                self.state, request_id="RQ", branch="乙", purpose=T.READ_IN_PERSON,
                leg_index=1, desk_online=False,
            )

    def test_stale_leg_declaration_cannot_be_reused(self):
        self._enable_hand_everywhere()
        res = T.run_route(
            self.state, request_id="RQ", purpose=T.HAND_APPROVED_COPY,
            mode="leg-declarations", customer="CUST-1", copy_serial="AUDIO-1",
        )
        self.assertEqual(res["status"], "delivered")
        chain = T.recompose_leg_chain(
            self.state, request_id="RQ", route=ROUTE, purpose=T.HAND_APPROVED_COPY,
        )
        self.assertTrue(chain["ok"])
        # Change 乙's vocabulary; its stored declaration is now stale.
        T.set_machine_vocabulary(self.state, "M2", "old-play-only")
        stale = T.recompose_leg_chain(
            self.state, request_id="RQ", route=ROUTE, purpose=T.HAND_APPROVED_COPY,
        )
        self.assertFalse(stale["ok"])
        self.assertTrue(any("旧词表" in p for p in stale["problems"]))

    # -- contested single copy -------------------------------------------
    def test_pending_claim_is_frozen_but_walkup_on_site_wins(self):
        result = T.contest_copy(self.state, copy_label="C1", claims=[
            {"service": "乙-承诺", "purpose": T.CLAIM_COPY, "arrived": T.CLAIM_PENDING, "signed_at": 1},
            {"service": "来客", "purpose": T.CLAIM_PLAY, "arrived": T.CLAIM_PENDING,
             "has_on_site_order": True, "signed_at": 0},
        ])
        self.assertEqual(result["released_to"], "来客")
        self.assertEqual(result["frozen"][0]["service"], "乙-承诺")
        self.assertIn("尚不可兑现", result["frozen"][0]["reason"])

    def test_arrived_evidence_beats_walkup_and_settles_play(self):
        result = T.contest_copy(self.state, copy_label="C2", claims=[
            {"service": "乙-承诺", "purpose": T.CLAIM_COPY, "arrived": T.CLAIM_EVIDENCE, "signed_at": 1},
            {"service": "来客", "purpose": T.CLAIM_PLAY, "arrived": T.CLAIM_PENDING,
             "has_on_site_order": True, "signed_at": 0},
        ])
        self.assertEqual(result["released_to"], "乙-承诺")
        self.assertEqual(result["onsite_settled"]["outcome"], "settled-play-without-copy")

    def test_expired_permission_is_not_deliverable(self):
        result = T.contest_copy(self.state, copy_label="C3", claims=[
            {"service": "乙-承诺", "purpose": T.CLAIM_COPY, "arrived": T.CLAIM_EXPIRED, "signed_at": 5},
            {"service": "来客", "purpose": T.CLAIM_PLAY, "arrived": T.CLAIM_PENDING,
             "has_on_site_order": True, "signed_at": 0},
        ])
        self.assertEqual(result["released_to"], "来客")
        self.assertEqual(result["frozen"][0]["reason"], "许可已失效")

    def test_both_pending_leaves_copy_frozen_no_double_handout(self):
        result = T.contest_copy(self.state, copy_label="C4", claims=[
            {"service": "乙-承诺", "purpose": T.CLAIM_COPY, "arrived": T.CLAIM_PENDING, "signed_at": 1},
            {"service": "丙-来客", "purpose": T.CLAIM_COPY, "arrived": T.CLAIM_PENDING, "signed_at": 2},
        ])
        self.assertIsNone(result["released_to"])
        self.assertEqual(result["status"], "frozen-pending")

    def test_classify_claim_uses_rollback_floor(self):
        self.state["machines"]["M2"]["min_boot_generation"] = 6
        expired = T.classify_claim(
            self.state, service="乙", arrived=T.CLAIM_EVIDENCE, generation=5,
            purpose=T.CLAIM_COPY,
        )
        self.assertEqual(expired["arrived"], T.CLAIM_EXPIRED)
        signed = T.classify_claim(
            self.state, service="乙", arrived=T.CLAIM_SIGNED, generation=5,
            purpose=T.CLAIM_COPY,
        )
        self.assertEqual(signed["arrived"], T.CLAIM_SIGNED)


if __name__ == "__main__":
    unittest.main()
