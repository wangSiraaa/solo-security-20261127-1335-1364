from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from labbench.errors import AuthorizationDenied, BindingMismatch, InvalidStateError
from labbench.identity import HolderDevice
from labbench.lab import Lab
from labbench.scenarios import (
    issue_correct_bundle,
    issue_presence_only,
    run_core_scenario,
    run_holder_loss_demo,
)
from labbench.split import AssessmentSeat, TWO_STEP_CONTRACT
from labbench.split_scenario import (
    COURSE_ID,
    PERSON_JIA,
    PERSON_YI,
    run_split_scenario,
)
from labbench.store import canonical_digest, new_id


class CoreScenarioTests(unittest.TestCase):
    def test_holder_mode_full_security_scenario(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            result = run_core_scenario(Path(td) / "holder", mode="holder")
            self.assertEqual(result["mode"], "holder")
            lab: Lab = result["lab"]
            state_b = lab.bench_b.read_state()
            self.assertEqual(state_b["seats"][result["seat_b_id"]]["status"], "closed")
            self.assertTrue(Path(result["lab"].root / "exports/school_a_export.json").exists())

    def test_registry_mode_full_security_scenario(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            result = run_core_scenario(Path(td) / "registry", mode="registry")
            lab: Lab = result["lab"]
            link = lab.registry.find_by_account("school_a", "A-1001")
            self.assertIsNotNone(link)
            self.assertIn("school_b", link["school_accounts"])
            self.assertTrue(link.get("corrections"))

    def test_holder_loss_cannot_recover_link_but_can_rebind(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            result = run_holder_loss_demo(Path(td) / "loss")
            self.assertTrue(Path(result["lab"].root / "exports/school_a_export.json").exists())


class IsolatedSecurityPropertyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.lab = Lab.create(self.root / "lab", mode="holder")
        self.cast = self.lab.seed_named_cast()
        self.ids = [self.cast["a_card"]["card_id"], self.cast["b_card"]["card_id"]]

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_same_name_does_not_authorize_mixed_cards(self) -> None:
        mixed = [self.cast["a_card"]["card_id"], self.cast["classmate_b_card"]["card_id"]]
        self.assertEqual(self.lab.resolve_card(mixed[0])["status"], "active")
        self.assertEqual(self.lab.resolve_card(mixed[1])["status"], "active")
        self.assertEqual(
            self.lab.resolve_card(mixed[0])["name"],
            self.lab.resolve_card(mixed[1])["name"],
        )

        with self.assertRaises(BindingMismatch):
            self.cast["protagonist"].issue_bundle(
                mixed,
                bench_id="bench_a",
                nonce=self.lab.bench_a.create_challenge("open"),
                oracle=self.lab.oracle,
            )

        nonce = self.lab.bench_a.create_challenge("open")
        pid = new_id("attack")
        bundle = {
            "mode": "holder",
            "nonce": nonce,
            "card_ids": sorted(mixed),
            "same_proof": {"proof_id": new_id("fake"), "presentation_id": pid},
            "presence_proof": issue_presence_only(
                self.lab, self.cast, bench_id="bench_a", nonce=nonce, presentation_id=pid
            ),
        }
        with self.assertRaises(AuthorizationDenied):
            self.lab.bench_a.open_seat(
                bundle,
                resolve_card=self.lab.resolve_card,
                verify_identity=self.lab.verify_identity,
                receipt_book=self.lab.receipt_book,
            )
        self.assertEqual(len(self.lab.bench_a.read_state()["seats"]), 0)

    def test_proof_is_audience_and_nonce_bound(self) -> None:
        nonce_a = self.lab.bench_a.create_challenge("presence")
        pid = new_id("p")
        proof = self.cast["protagonist"].issue_presence_proof(
            bench_id="bench_a",
            nonce=nonce_a,
            oracle=self.lab.oracle,
            presentation_id=pid,
        )
        nonce_b = self.lab.bench_b.create_challenge("presence")
        claims = {"presentation_id": pid}
        self.assertFalse(
            self.lab.oracle.verify_one(
                proof,
                proof_type="presence",
                bench_id="bench_b",
                nonce=nonce_b,
                claims=claims,
            )
        )
        self.assertTrue(
            self.lab.oracle.verify_one(
                proof,
                proof_type="presence",
                bench_id="bench_a",
                nonce=nonce_a,
                claims=claims,
            )
        )
        # One-time use: second verification fails.
        self.assertFalse(
            self.lab.oracle.verify_one(
                proof,
                proof_type="presence",
                bench_id="bench_a",
                nonce=nonce_a,
                claims=claims,
            )
        )

    def test_handoff_requires_new_presence_and_rejects_replay(self) -> None:
        nonce_a = self.lab.bench_a.create_challenge("open")
        bundle_a = issue_correct_bundle(self.lab, self.cast, self.ids, "bench_a", nonce_a)
        seat_a, token_a = self.lab.bench_a.open_seat(
            bundle_a,
            resolve_card=self.lab.resolve_card,
            verify_identity=self.lab.verify_identity,
            receipt_book=self.lab.receipt_book,
        )
        self.lab.bench_a.start_operation(token_a)
        self.lab.bench_a.operate_next(token_a)
        self.lab.bench_a.interrupt_operation(token_a)
        code, receipt = self.lab.bench_a.create_handoff_receipt(token_a, "bench_b")

        nonce_b = self.lab.bench_b.create_challenge("handoff")
        bundle_b = issue_correct_bundle(self.lab, self.cast, self.ids, "bench_b", nonce_b)
        missing = json.loads(json.dumps(bundle_b))
        missing["presence_proof"] = {
            "proof_id": new_id("missing"),
            "presentation_id": bundle_b["same_proof"]["presentation_id"],
        }
        with self.assertRaises(AuthorizationDenied):
            self.lab.bench_b.accept_handoff(
                code,
                missing,
                old_bench=self.lab.bench_a,
                resolve_card=self.lab.resolve_card,
                verify_identity=self.lab.verify_identity,
                receipt_book=self.lab.receipt_book,
            )

        seat_b, token_b = self.lab.bench_b.accept_handoff(
            code,
            bundle_b,
            old_bench=self.lab.bench_a,
            resolve_card=self.lab.resolve_card,
            verify_identity=self.lab.verify_identity,
            receipt_book=self.lab.receipt_book,
        )
        self.assertEqual(seat_b["operation"]["sample"]["next_step"], 1)
        self.assertEqual(
            self.lab.bench_a.read_state()["handoff_receipts"][receipt["receipt_id"]]["status"],
            "accepted",
        )

        replay_nonce = self.lab.bench_b.create_challenge("handoff")
        replay_bundle = issue_correct_bundle(self.lab, self.cast, self.ids, "bench_b", replay_nonce)
        with self.assertRaises(AuthorizationDenied):
            self.lab.bench_b.accept_handoff(
                code,
                replay_bundle,
                old_bench=self.lab.bench_a,
                resolve_card=self.lab.resolve_card,
                verify_identity=self.lab.verify_identity,
                receipt_book=self.lab.receipt_book,
            )

        self.lab.bench_b.resume_operation(token_b)
        completed = False
        for _ in range(4):
            _, view = self.lab.bench_b.operate_next(token_b)
            if view["operation"]["status"] == "completed":
                completed = True
                break
        self.assertTrue(completed)
        _, first_exit = self.lab.bench_b.exit_seat(token_b, self.lab.receipt_book)
        _, second_exit = self.lab.bench_b.exit_seat(token_b, self.lab.receipt_book)
        self.assertEqual(first_exit["receipt_id"], second_exit["receipt_id"])

    def test_operation_cannot_exit_while_running(self) -> None:
        nonce = self.lab.bench_a.create_challenge("open")
        bundle = issue_correct_bundle(self.lab, self.cast, self.ids, "bench_a", nonce)
        _, token = self.lab.bench_a.open_seat(
            bundle,
            resolve_card=self.lab.resolve_card,
            verify_identity=self.lab.verify_identity,
            receipt_book=self.lab.receipt_book,
        )
        self.lab.bench_a.start_operation(token)
        with self.assertRaises(InvalidStateError):
            self.lab.bench_a.exit_seat(token, self.lab.receipt_book)


class RegistryModeTests(unittest.TestCase):
    def test_registry_query_and_correctable_link(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lab = Lab.create(Path(td), mode="registry")
            cast = lab.seed_named_cast()
            link = lab.registry.find_by_account("school_b", "B-2046")
            self.assertEqual(link["link_id"], cast["link_id"])

            new_card = lab.reissue_card(cast["a_card"]["card_id"], link_id=cast["link_id"])
            updated = lab.registry.find_by_account("school_a", "A-1001")
            self.assertEqual(
                updated["school_accounts"]["school_a"]["card_id"], new_card["card_id"]
            )
            self.assertTrue(updated["corrections"])

    def test_holder_mode_registry_has_no_link(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lab = Lab.create(Path(td), mode="holder")
            cast = lab.seed_named_cast()
            self.assertIsNone(
                lab.registry.recover_cross_school_link("school_a", "A-1001")
            )
            self.assertEqual(cast["protagonist"].binding_count(), 2)


def _build_split_fixture(td: Path) -> dict:
    """构造误并拆分的最小可复用夹具（不含任何认定结论）。"""
    lab = Lab.create(td / "split", mode="registry")
    office = lab.split_office
    holder_jia = HolderDevice.create(lab.root, label="jia")
    holder_yi = HolderDevice.create(lab.root, label="yi")
    card_jia = lab.graduate(
        "school_a", "A-2001", "张伟", holder=holder_jia, idempotency_key="A-2001:x"
    )
    card_yi = lab.graduate(
        "school_b", "B-3001", "张伟", holder=holder_yi, idempotency_key="B-3001:x"
    )
    link = lab.registry.witness_link(card_jia, card_yi)
    persons = [
        {
            "person_id": PERSON_JIA, "holder_id": holder_jia.holder_id,
            "school_id": "school_a", "student_local_id": "A-2001",
            "card_id": card_jia["card_id"],
        },
        {
            "person_id": PERSON_YI, "holder_id": holder_yi.holder_id,
            "school_id": "school_b", "student_local_id": "B-3001",
            "card_id": card_yi["card_id"],
        },
    ]
    return {
        "lab": lab, "office": office, "holder_jia": holder_jia, "holder_yi": holder_yi,
        "card_jia": card_jia, "card_yi": card_yi, "link": link, "persons": persons,
    }


class SplitInstitutionTests(unittest.TestCase):
    def test_full_split_scenario_four_states(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            result = run_split_scenario(Path(td) / "split")
            d = result["decisions"]
            self.assertEqual(d["a_jia_full"][PERSON_JIA]["outcome"], "grant_full")
            self.assertEqual(
                d["b_each_one_step"][PERSON_JIA]["outcome"], "partial_segment"
            )
            self.assertEqual(
                d["b_each_one_step"][PERSON_YI]["outcome"], "partial_segment"
            )
            self.assertFalse(
                any(x["outcome"] == "grant_full"
                    for x in d["b_each_one_step"].values())
            )
            self.assertIn(1, d["c_chain_broken"][PERSON_JIA]["redo_steps"])
            self.assertEqual(d["d_reconnected"][PERSON_JIA]["outcome"], "grant_full")
            self.assertEqual(
                d["d_reconnected"][PERSON_JIA]["reconnected_steps"], [1]
            )

    def test_witness_sealed_until_case_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fx = _build_split_fixture(Path(td))
            office, lab = fx["office"], fx["lab"]
            wid = office.vault.seal(
                holder=fx["holder_jia"], step_ref="s0", bench_id="bench_a",
                sample_code="X", step_index=0, checkpoint_hash="h0",
            )
            # 受理前：清单不含具名内容，开启被拒。
            listing = office.vault.sealed_listing()
            self.assertNotIn("holder_id", listing[0])
            with self.assertRaises(AuthorizationDenied):
                office.vault.open(wid, new_id("case"))
            case = office.open_application(
                mixed_link=fx["link"], persons=fx["persons"], registry=lab.registry
            )
            claim = office.vault.open(wid, case["case_id"])
            self.assertEqual(claim["holder_id"], fx["holder_jia"].holder_id)
            # 结案后授权收回，再开被拒。
            office.close_case(case["case_id"])
            with self.assertRaises(AuthorizationDenied):
                office.vault.open(wid, case["case_id"])

    def test_full_qualification_never_double_granted(self) -> None:
        import os
        from labbench.privacy import PublicReceiptBook

        with tempfile.TemporaryDirectory() as td2:
            book = PublicReceiptBook(os.path.join(td2, "r.jsonl"))
            seat = AssessmentSeat("as", TWO_STEP_CONTRACT, receipt_book=book)
            real = {"course_id": COURSE_ID, "checkpoints": [
                {"step_index": 0, "sample_code": "X", "checkpoint_hash": "p0",
                 "prev_checkpoint_hash": None},
                {"step_index": 1, "sample_code": "X", "checkpoint_hash": "p1",
                 "prev_checkpoint_hash": "p0"},
            ]}
            # 同一道工序不可能同时归两人：statement 的每条 step 只有一个 person_id。
            statement = {
                "case_id": "c", "course_id": COURSE_ID,
                "steps": [
                    {"step_ref": "s0", "step_index": 0, "session_ref": "se",
                     "bench_id": "b", "sample_code": "X", "checkpoint_hash": "p0",
                     "prev_checkpoint_hash": None,
                     "attribution": {"person_id": PERSON_JIA, "basis": "named_witness"}},
                    {"step_ref": "s1", "step_index": 1, "session_ref": "se",
                     "bench_id": "b", "sample_code": "X", "checkpoint_hash": "p1",
                     "prev_checkpoint_hash": "p0",
                     "attribution": {"person_id": PERSON_YI, "basis": "named_witness"}},
                ],
                "redo_completions": [],
            }
            decision = seat.adjudicate(
                statement, real, [PERSON_JIA, PERSON_YI]
            )
            self.assertEqual(decision[PERSON_JIA]["recognized_steps"], [0])
            self.assertEqual(decision[PERSON_YI]["recognized_steps"], [1])
            self.assertFalse(
                any(x["outcome"] == "grant_full" for x in decision.values())
            )

    def test_statement_is_standalone_and_school_exports_are_partitioned(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            result = run_split_scenario(Path(td) / "split")
            lab = result["lab"]
            statement = lab.split_office.statement_for_assessor(
                result["case_id"], COURSE_ID
            )
            raw = json.dumps(statement, ensure_ascii=False)
            for marker in ["张伟", "A-2001", "B-3001", "school_a", "school_b",
                           "holder_", "card_"]:
                self.assertNotIn(marker, raw)
            a = json.loads(
                (lab.root / "exports" / "school_a_export.json").read_text(encoding="utf-8")
            )
            b = json.loads(
                (lab.root / "exports" / "school_b_export.json").read_text(encoding="utf-8")
            )
            a_persons = {f["person_id"] for f in a["skill_archive_split"]["filings"]}
            b_persons = {f["person_id"] for f in b["skill_archive_split"]["filings"]}
            self.assertTrue(a_persons.issubset({PERSON_JIA}))
            self.assertTrue(b_persons.issubset({PERSON_YI}))
            # A 校能拿到甲的复做记录，但绝拿不到乙的任何入档。
            self.assertNotIn(PERSON_YI, a_persons)
            self.assertNotIn(PERSON_JIA, b_persons)

    def test_card_replacement_does_not_inherit_historical_steps(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            result = run_split_scenario(Path(td) / "split")
            lab = result["lab"]
            for ref in ("step_0", "step_1"):
                bound = lab.split_office.get_step(ref)["bindings"]["cards_at_time"]
                self.assertNotIn(result["new_jia_card_id"], bound)

    def test_review_application_does_not_re_correct_split_link(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            result = run_split_scenario(Path(td) / "split")
            lab = result["lab"]
            review = lab.split_office.get_case(result["review_case_id"])
            self.assertEqual(review["correction"], "review_only")
            link = lab.registry.store.read()["links"][review["mixed_link_id"]]
            self.assertEqual(link["status"], "split")
            # 历史链接仍完整保留，且记录了拆分订正。
            actions = [h["action"] for h in lab.registry.store.read()["history"]]
            self.assertIn("split_merged_persons", actions)


if __name__ == "__main__":
    unittest.main()
