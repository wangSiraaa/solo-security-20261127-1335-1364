from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from museum_update import controller, emergency


ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "packages" / "gen6"


class EmergencyBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = emergency.Store(Path(self.tmp.name) / "state")
        self.state = controller.initialize_state(
            self.store, force=True, package_dir=PACKAGE
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def reload(self):
        self.state = self.store.load()
        return self.state

    def mint(self, *, service="frontdesk:M2", material=emergency.MATERIAL_FAULT):
        return emergency.mint_emergency_voucher(
            self.store,
            self.state,
            cause_kind="service_interrupted",
            service=service,
            evidence={"receipt_id": "R-TEST"},
            material_class=material,
        )


class FailureVoucherTests(EmergencyBase):
    def test_boot_failure_mints_traceable_voucher(self):
        controller.install_order(
            self.store,
            self.state,
            {
                "order_id": "TICKET-M3",
                "package_order_id": "ORD-G6-001",
                "machine": "M3",
                "package": str(PACKAGE),
                "target_slot": "b",
            },
        )
        controller.boot_machine(self.store, self.state, "M3", "pass", note="first")
        # Burn the bridge after the first good receipt, then fail: the service
        # cannot roll back and is interrupted with a receipt-backed cause.
        controller.burn_bridge(
            self.store, self.state, "M3", by="test", reason="early",
            accept_early_risk=True,
        )
        controller.boot_machine(self.store, self.state, "M3", "fail", note="probe")
        created = emergency.mint_vouchers_from_failures(self.store, self.state)
        self.state = self.reload()
        self.assertTrue(created)
        voucher = next(v for v in created if v["cause"]["kind"] == "service_interrupted")
        self.assertTrue(voucher["cause"]["traceable"])
        self.assertIn("receipt_id", voucher["cause"]["evidence"])
        # Idempotent: no duplicate vouchers on a second pass.
        again = emergency.mint_vouchers_from_failures(self.store, self.state)
        self.assertEqual(again, [])

    def test_failed_order_mints_voucher_with_private_material(self):
        self.state["orders"]["ORD-PRIVATE"] = {
            "id": "ORD-PRIVATE",
            "status": "rejected",
            "contains_private": True,
            "service": "backoffice",
        }
        created = emergency.mint_vouchers_from_failures(self.store, self.state)
        self.state = self.reload()
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["material_class"], emergency.MATERIAL_PRIVATE)


class PrivateArchiveScopeTests(EmergencyBase):
    def test_private_archive_never_handed_to_unscoped_duty_post(self):
        token = "tok-private"
        emergency.register_appointment(
            self.store,
            self.state,
            appointment_id="AP-PRIV",
            name="私单申请人",
            ticket_rank=1,
            subject_token=token,
            delegation={"complete": True, "scope": [emergency.MATERIAL_PRIVATE]},
        )
        proof = emergency.issue_rank_proof(self.store, self.state, token=token)
        voucher = self.mint(material=emergency.MATERIAL_PRIVATE)
        # Duty post has capacity but no delegated scope for private material.
        emergency.add_delegate(
            self.store,
            self.state,
            delegate_id="DUTY-NOSCOPE",
            capacity=5,
            accepts=[emergency.MATERIAL_PUBLIC, emergency.MATERIAL_PRIVATE],
            scope=[emergency.MATERIAL_PUBLIC],
        )
        outcome = emergency.appoint(
            self.store,
            self.state,
            voucher_id=voucher["voucher_id"],
            proof=proof,
            delegate_id="DUTY-NOSCOPE",
        )
        self.assertEqual(outcome["status"], "refused")
        self.assertIn("scope-missing", outcome["reason"])


class DeidentifiedOrderingTests(EmergencyBase):
    def test_dispatch_never_receives_confidential_fields(self):
        tokens = {}
        for name, rank, prec, special in (
            ("甲", 1, 1, False),
            ("乙", 2, 0, False),
            ("丙", 3, 1, False),
        ):
            tokens[name] = f"tok-{name}"
            emergency.register_appointment(
                self.store,
                self.state,
                appointment_id=f"AP-{name}",
                name=name,
                ticket_rank=rank,
                precedence=prec,
                precedence_reason="独立先行代办资格" if name == "乙" else "",
                special_protection=special,
                subject_token=tokens[name],
            )
            emergency.issue_rank_proof(self.store, self.state, token=tokens[name])
        self.state = self.reload()
        # Proofs carry only ordering, never the reason or the name.
        for proof in self.state["emergency"]["eligibility"]["proofs"].values():
            self.assertNotIn("name", proof)
            self.assertNotIn("precedence_reason", proof)
            self.assertEqual(set(proof["ordering"]), {"precedence", "ticket_rank"})
        # Queue order is 乙, 甲, 丙 from the de-identified ordering only.
        queue = emergency.order_pending_queue(self.state)
        self.assertEqual([q["token"] for q in queue], ["tok-乙", "tok-甲", "tok-丙"])
        emergency.assert_no_confidential_leak(self.state)

    def test_public_rank_table_hides_special_protection(self):
        emergency.register_appointment(
            self.store,
            self.state,
            appointment_id="AP-SPECIAL",
            name="受保护者",
            ticket_rank=1,
            special_protection=True,
            subject_token="tok-special",
        )
        emergency.register_appointment(
            self.store,
            self.state,
            appointment_id="AP-OPEN",
            name="公开者",
            ticket_rank=2,
            subject_token="tok-open",
        )
        table = emergency.public_rank_table(self.state)
        numbers = {row["public_number"] for row in table}
        self.assertIn("AP-OPEN", numbers)
        self.assertNotIn("AP-SPECIAL", numbers)

    def test_subject_view_only_shows_own_number(self):
        emergency.register_appointment(
            self.store,
            self.state,
            appointment_id="AP-A",
            name="甲",
            ticket_rank=1,
            subject_token="tok-a",
        )
        view = emergency.subject_view(self.state, "tok-a")
        self.assertEqual(set(view), {"public_number", "service", "status"})
        self.assertEqual(view["public_number"], "AP-A")


class MainScenarioTests(EmergencyBase):
    """Paragraph 3: priority ordering, misassignment, preservation, review."""

    def _setup_three(self):
        info = {
            "甲": {"token": "tok-甲", "rank": 1, "prec": 1, "ap": "AP-JIA"},
            "乙": {"token": "tok-乙", "rank": 2, "prec": 0, "ap": "AP-YI"},
            "丙": {"token": "tok-丙", "rank": 3, "prec": 1, "ap": "AP-BING"},
        }
        for name, meta in info.items():
            emergency.register_appointment(
                self.store,
                self.state,
                appointment_id=meta["ap"],
                name=name,
                ticket_rank=meta["rank"],
                precedence=meta["prec"],
                precedence_reason="独立先行代办资格" if name == "乙" else "",
                failure={"kind": "whole_machine_down", "has_acceptance_cert": False},
                subject_token=meta["token"],
            )
            emergency.issue_rank_proof(self.store, self.state, token=meta["token"])
        emergency.add_delegate(
            self.store,
            self.state,
            delegate_id="D1",
            capacity=4,
            accepts=[emergency.MATERIAL_FAULT, emergency.MATERIAL_PUBLIC],
            scope=[emergency.MATERIAL_FAULT, emergency.MATERIAL_PUBLIC],
        )
        emergency.add_delegate(
            self.store,
            self.state,
            delegate_id="D2",
            capacity=4,
            accepts=[emergency.MATERIAL_FAULT, emergency.MATERIAL_PUBLIC],
            scope=[emergency.MATERIAL_FAULT, emergency.MATERIAL_PUBLIC],
        )
        return info

    def test_priority_queue_and_misassignment_review(self):
        info = self._setup_three()
        state = self.state
        # Two slots: 乙 (proven priority) and 甲 take them; 丙 waits.
        queue = emergency.order_pending_queue(state)
        self.assertEqual([q["token"] for q in queue], ["tok-乙", "tok-甲", "tok-丙"])
        voucher_yi = self.mint()
        voucher_jia = self.mint()
        pickup = queue[:2]
        a = emergency.appoint(
            self.store,
            state,
            voucher_id=voucher_yi["voucher_id"],
            proof=state["emergency"]["eligibility"]["proofs"][
                state["emergency"]["dispatch"]["entries"][pickup[0]["token"]]["proof_id"]
            ],
            delegate_id="D1",
        )
        b = emergency.appoint(
            self.store,
            state,
            voucher_id=voucher_jia["voucher_id"],
            proof=state["emergency"]["eligibility"]["proofs"][
                state["emergency"]["dispatch"]["entries"][pickup[1]["token"]]["proof_id"]
            ],
            delegate_id="D2",
        )
        self.assertEqual(a["token"], "tok-乙")
        self.assertEqual(b["token"], "tok-甲")
        # 丙 still waiting and can query.
        self.assertEqual(state["emergency"]["eligibility"]["records"]["tok-丙"]["status"], "proof_issued")
        self.assertIn("tok-丙", [q["token"] for q in emergency.order_pending_queue(state)])

        # 乙 completes at a temporary point; must be preserved.
        done_yi = emergency.complete_at_temporary_terminal(
            self.store,
            state,
            delegate_id="D1",
            token="tok-乙",
            service="backoffice",
        )
        self.assertEqual(done_yi["status"], "completed")

        # Staff send the first dispatch to a namesake impostor of 甲.
        emergency.register_appointment(
            self.store,
            state,
            appointment_id="AP-IMP",
            name="甲",
            ticket_rank=99,
            subject_token="tok-impostor",
        )
        mis = emergency.simulate_wrong_assignment(
            self.store, state, token="tok-甲", impostor_token="tok-impostor", delegate_id="D2"
        )
        self.assertEqual(mis["status"], "misassigned")

        # 甲 never comes back; 丙 asks eligibility to review the error.
        review = emergency.review_error(
            self.store, state, about_token="tok-甲", requester_token="tok-丙", note="丙申诉"
        )
        self.assertEqual(review["outcome"], "pending_evidence")
        self.assertTrue(review["refused_to_name"])
        self.assertIn("tok-impostor", review["voided_tokens"])
        # 乙's actual completion is preserved.
        accs = emergency.lookup_temporary_acceptance(state, token="tok-乙")
        self.assertEqual(len(accs), 1)
        self.assertEqual(accs[0]["holder_name"], "乙")
        # Responsibility scope shown to authorised role.
        self.assertIn("tok-甲", review["accountability"]["affected_tokens"])
        # No confidential leakage into dispatch.
        emergency.assert_no_confidential_leak(state)

    def test_original_brought_reprocesses_and_recovers_rank(self):
        info = self._setup_three()
        state = self.state
        proofs = state["emergency"]["eligibility"]["proofs"]
        entries = state["emergency"]["dispatch"]["entries"]
        v1 = self.mint()
        v2 = self.mint()
        emergency.appoint(
            self.store, state, voucher_id=v1["voucher_id"],
            proof=proofs[entries["tok-乙"]["proof_id"]], delegate_id="D1",
        )
        emergency.appoint(
            self.store, state, voucher_id=v2["voucher_id"],
            proof=proofs[entries["tok-甲"]["proof_id"]], delegate_id="D2",
        )
        emergency.complete_at_temporary_terminal(
            self.store, state, delegate_id="D1", token="tok-乙", service="backoffice"
        )
        emergency.register_appointment(
            self.store, state, appointment_id="AP-IMP", name="甲",
            ticket_rank=99, subject_token="tok-impostor",
        )
        emergency.simulate_wrong_assignment(
            self.store, state, token="tok-甲", impostor_token="tok-impostor", delegate_id="D2"
        )
        # Now 甲 brings the original appointment to eligibility -> re-process.
        out = emergency.reconcile_by_original_appointment(
            self.store,
            state,
            token="tok-甲",
            original_appointment_id="AP-JIA",
            brought_original=True,
        )
        self.assertEqual(out["outcome"], "reprocessed")
        self.assertIn("tok-impostor", out["voided_tokens"])
        fresh_token = out["new_token"]
        self.assertEqual(
            state["emergency"]["dispatch"]["entries"][fresh_token]["ordering"],
            {"precedence": 1, "ticket_rank": 1},
        )
        # 乙 preserved.
        self.assertEqual(
            len(emergency.lookup_temporary_acceptance(state, token="tok-乙")), 1
        )
        emergency.assert_no_confidential_leak(state)

    def test_ordinary_named_order_both_dispositions_work(self):
        # Ample capacity, real named failure, complete delegation.
        emergency.register_appointment(
            self.store, self.state, appointment_id="AP-ORD", name="普通正单",
            ticket_rank=1, subject_token="tok-ord",
            delegation={"complete": True, "scope": [emergency.MATERIAL_FAULT]},
            failure={"kind": "whole_machine_down", "has_acceptance_cert": False},
        )
        emergency.issue_rank_proof(self.store, self.state, token="tok-ord")
        emergency.add_delegate(
            self.store, self.state, delegate_id="D9", capacity=5,
            accepts=[emergency.MATERIAL_FAULT], scope=[emergency.MATERIAL_FAULT],
        )
        # Path A: brought original -> re-process succeeds.
        pending = emergency.reconcile_by_original_appointment(
            self.store, self.state, token="tok-ord",
            original_appointment_id="AP-ORD", brought_original=False,
        )
        self.assertEqual(pending["outcome"], "pending_evidence")
        self.assertTrue(pending["refused_to_name"])
        out = emergency.reconcile_by_original_appointment(
            self.store, self.state, token="tok-ord",
            original_appointment_id="AP-ORD", brought_original=True,
        )
        self.assertEqual(out["outcome"], "reprocessed")
        token2 = out["new_token"]
        voucher = self.mint(material=emergency.MATERIAL_FAULT)
        proof = emergency.issue_rank_proof(self.store, self.state, token=token2)
        appt = emergency.appoint(
            self.store, self.state, voucher_id=voucher["voucher_id"],
            proof=proof, delegate_id="D9",
        )
        self.assertEqual(appt["status"], "scheduled")


class UnknownBookingObservationTests(EmergencyBase):
    """Paragraph 4: observation changes delegate eligibility; scope refusal; reopen lookup."""

    def test_observation_change_flips_delegate_eligibility(self):
        # Produce real causes through the boot and field-ticket entries.
        controller.install_order(
            self.store, self.state,
            {"order_id": "TICKET-M2", "package_order_id": "ORD-G6-001",
             "machine": "M2", "package": str(PACKAGE), "target_slot": "b"},
        )
        controller.boot_machine(self.store, self.state, "M2", "fail", note="整机停")
        emergency.record_field_ticket(
            self.store, self.state, ticket_id="FT-1", service="backoffice",
            result="fail", operator="clerk",
        )
        emergency.mint_vouchers_from_failures(self.store, self.state)

        # An unknown booking whose initial failure is not whole-machine-down.
        emergency.register_appointment(
            self.store, self.state, appointment_id="AP-UNK", name=None,
            ticket_rank=1, subject_token="tok-unk", unknown=True,
            failure={"kind": "partial-degraded", "has_acceptance_cert": False},
        )
        before = emergency.evaluate_delegate_eligibility(self.state, "tok-unk")
        self.assertFalse(before["eligible"])

        # Change ONLY the failure observation to whole-machine-down, no cert.
        emergency.set_failure_observation(
            self.store, self.state, token="tok-unk",
            kind="whole_machine_down", has_acceptance_cert=False,
        )
        after = emergency.evaluate_delegate_eligibility(self.state, "tok-unk")
        self.assertTrue(after["eligible"])
        self.assertIn("whole-machine-down", after["reason"])

    def test_target_scope_refusal_even_with_capacity(self):
        emergency.register_appointment(
            self.store, self.state, appointment_id="AP-X", name="X",
            ticket_rank=1, subject_token="tok-x",
            failure={"kind": "whole_machine_down", "has_acceptance_cert": False},
        )
        emergency.add_delegate(
            self.store, self.state, delegate_id="SRC", capacity=5,
            accepts=[emergency.MATERIAL_FAULT], scope=[emergency.MATERIAL_FAULT],
        )
        emergency.add_delegate(
            self.store, self.state, delegate_id="TGT-NO", capacity=10,
            accepts=[emergency.MATERIAL_PUBLIC],  # does not accept fault archive
            scope=[emergency.MATERIAL_PUBLIC],
        )
        proof = emergency.issue_rank_proof(self.store, self.state, token="tok-x")
        voucher = self.mint(material=emergency.MATERIAL_FAULT)
        appt = emergency.appoint(
            self.store, self.state, voucher_id=voucher["voucher_id"],
            proof=proof, delegate_id="SRC",
        )
        self.assertEqual(appt["status"], "scheduled")
        refused = emergency.transfer(
            self.store, self.state, token="tok-x", delegate_id="TGT-NO"
        )
        self.assertEqual(refused["status"], "refused")
        self.assertEqual(refused["reason"], "delegate-does-not-accept-this-material")

    def test_reopen_lookup_by_old_order(self):
        emergency.register_appointment(
            self.store, self.state, appointment_id="AP-OLD", name="老单主人",
            ticket_rank=1, subject_token="tok-old",
            failure={"kind": "whole_machine_down", "has_acceptance_cert": False},
        )
        emergency.add_delegate(
            self.store, self.state, delegate_id="D-OLD", capacity=3,
            accepts=[emergency.MATERIAL_FAULT], scope=[emergency.MATERIAL_FAULT],
        )
        proof = emergency.issue_rank_proof(self.store, self.state, token="tok-old")
        voucher = self.mint(material=emergency.MATERIAL_FAULT)
        emergency.appoint(
            self.store, self.state, voucher_id=voucher["voucher_id"],
            proof=proof, delegate_id="D-OLD",
        )
        emergency.complete_at_temporary_terminal(
            self.store, self.state, delegate_id="D-OLD",
            token="tok-old", service="read-archive-card CARD-9",
        )
        self.state = self.reload()
        found = emergency.lookup_temporary_acceptance(self.state, order_id="AP-OLD")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["delegate_id"], "D-OLD")
        self.assertEqual(found[0]["holder_name"], "老单主人")
        self.assertEqual(found[0]["service"], "read-archive-card CARD-9")


if __name__ == "__main__":
    unittest.main()
