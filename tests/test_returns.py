"""Tests for sealed evidence returns, witness independence and custody."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from duty_tape.attestation import (
    AttestationAuthority,
    AttestationError,
    CH_ONE_SIDED,
    CH_SAME_PERSON,
    CH_WINDOW_EXPIRED,
)
from duty_tape.custody import (
    CustodyError,
    CustodyPost,
    WINDOW_DUAL,
    WINDOW_NORMAL,
    WINDOW_RETAIN,
    build_evidence_body,
)
from duty_tape.protocol import artifact_records, build_artifact, seal_artifact
from duty_tape.receiver import RecoveryTerminal
from duty_tape.returns import (
    AUTH_KIND,
    ReturnDesk,
    ReturnDeskError,
    return_id_for,
)
from duty_tape.sealer import TestSealer
from duty_tape.witness import (
    POLICY_ANTI_LOSS,
    POLICY_NORMAL,
    Delegation,
    Post,
    Signature,
    analyze_return,
)

NOW = "2026-11-27T22:00:00+00:00"
TONIGHT_END = "2026-11-28T06:00:00+00:00"
SEALER = TestSealer()


def posts_ab():
    return [
        Post(post="A", person_id="jia", location="SITE-1", name="Jia"),
        Post(post="B", person_id="yi", location="SITE-1", name="Yi"),
    ]


class WitnessTests(unittest.TestCase):
    def test_two_real_self_signatures_ok(self):
        sigs = [
            Signature(signer="A", role="self", person_id="jia", slip="S1", shift="night", batch="B1"),
            Signature(signer="B", role="self", person_id="yi", slip="S1", shift="night", batch="B1"),
        ]
        a = analyze_return(sigs, posts=posts_ab(), slip="S1", shift="night", batch="B1")
        self.assertTrue(a.ok, a.reasons)
        self.assertEqual(a.persons, ["jia", "yi"])

    def test_one_person_self_plus_proxy_same_slip_is_one_witness(self):
        # Jia signs own post and also proxies Yi's post: still one person.
        dlg = [
            Delegation(
                delegator_person_id="yi",
                proxy_person_id="jia",
                slip="S1",
                shift="night",
                batch="B1",
                delegation_id="D1",
            )
        ]
        sigs = [
            Signature(signer="A", role="self", person_id="jia", slip="S1", shift="night", batch="B1"),
            Signature(
                signer="B",
                role="proxy",
                person_id="jia",
                delegator_person_id="yi",
                slip="S1",
                shift="night",
                batch="B1",
            ),
        ]
        a = analyze_return(sigs, posts=posts_ab(), delegations=dlg, slip="S1", shift="night", batch="B1")
        self.assertFalse(a.ok)
        self.assertIn("duplicate_person", a.reasons)
        self.assertIn("insufficient_independent_persons", a.reasons)

    def test_proxy_alone_for_other_post_is_independent(self):
        dlg = [
            Delegation(
                delegator_person_id="yi",
                proxy_person_id="ming",
                slip="S1",
                shift="night",
                batch="B1",
                delegation_id="D1",
            )
        ]
        sigs = [
            Signature(signer="A", role="self", person_id="jia", slip="S1", shift="night", batch="B1"),
            Signature(
                signer="B",
                role="proxy",
                person_id="ming",
                delegator_person_id="yi",
                slip="S1",
                shift="night",
                batch="B1",
            ),
        ]
        a = analyze_return(sigs, posts=posts_ab(), delegations=dlg, slip="S1", shift="night", batch="B1")
        self.assertTrue(a.ok, a.reasons)
        self.assertEqual(a.persons, ["jia", "ming"])

    def test_reassigned_delegation_cannot_support_return(self):
        # Ming was reassigned off; old delegation inactive.
        dlg = [
            Delegation(
                delegator_person_id="yi",
                proxy_person_id="ming",
                slip="S1",
                shift="night",
                batch="B1",
                delegation_id="D1",
                active=False,
            )
        ]
        sigs = [
            Signature(signer="A", role="self", person_id="jia", slip="S1", shift="night", batch="B1"),
            Signature(
                signer="B",
                role="proxy",
                person_id="ming",
                delegator_person_id="yi",
                slip="S1",
                shift="night", batch="B1",
            ),
        ]
        a = analyze_return(sigs, posts=posts_ab(), delegations=dlg, slip="S1", shift="night", batch="B1")
        self.assertFalse(a.ok)

    def test_same_person_two_locations_via_employee_ids_is_one_person(self):
        # Jia at site 1 (self) and Jia at site 2 with a different clock-in number
        # claiming to be a second witness. person_id keeps them one person.
        posts = [
            Post(post="A", person_id="jia", location="SITE-1"),
            Post(post="B", person_id="jia", location="SITE-2"),
        ]
        sigs = [
            Signature(
                signer="A", role="self", person_id="jia", location="SITE-1",
                employee_id="111", employee_batch="L1", slip="S1", shift="night", batch="B1",
            ),
            Signature(
                signer="B", role="self", person_id="jia", location="SITE-2",
                employee_id="999", employee_batch="L2", slip="S1", shift="night", batch="B1",
            ),
        ]
        a = analyze_return(sigs, posts=posts, slip="S1", shift="night", batch="B1")
        self.assertFalse(a.ok)
        self.assertEqual(a.persons, ["jia"])
        self.assertIn("insufficient_independent_persons", a.reasons)

    def test_employee_id_difference_does_not_split_one_person(self):
        # Two proxy seats for the same delegator held by same person via two
        # employee numbers -> still one person, insufficient.
        posts = [
            Post(post="A", person_id="jia", location="SITE-1"),
            Post(post="B", person_id="yi", location="SITE-1"),
        ]
        sigs = [
            Signature(signer="A", role="self", person_id="jia", employee_id="1", employee_batch="X",
                      slip="S", shift="sh", batch="b"),
            Signature(
                signer="B", role="proxy", person_id="ming", delegator_person_id="yi",
                employee_id="2", employee_batch="Y", slip="S", shift="sh", batch="b",
            ),
        ]
        dlg = [Delegation(delegator_person_id="yi", proxy_person_id="ming", slip="S", shift="sh", batch="b")]
        a = analyze_return(sigs, posts=posts, delegations=dlg, slip="S", shift="sh", batch="b")
        self.assertTrue(a.ok)  # jia + ming are truly two people here
        # now make "ming" actually be jia via a second proxy seat
        posts2 = [
            Post(post="A", person_id="jia", location="SITE-1"),
            Post(post="B", person_id="yi", location="SITE-1"),
            Post(post="C", person_id="san", location="SITE-1"),
        ]
        sigs2 = [
            Signature(signer="A", role="self", person_id="jia", employee_id="1", employee_batch="X",
                      slip="S", shift="sh", batch="b"),
            Signature(
                signer="B", role="proxy", person_id="jia", delegator_person_id="yi",
                employee_id="2", employee_batch="Y", slip="S", shift="sh", batch="b",
            ),
            Signature(
                signer="C", role="proxy", person_id="jia", delegator_person_id="san",
                employee_id="3", employee_batch="Z", slip="S", shift="sh", batch="b",
            ),
        ]
        dlg2 = [
            Delegation(delegator_person_id="yi", proxy_person_id="jia", slip="S", shift="sh", batch="b"),
            Delegation(delegator_person_id="san", proxy_person_id="jia", slip="S", shift="sh", batch="b"),
        ]
        a2 = analyze_return(sigs2, posts=posts2, delegations=dlg2, slip="S", shift="sh", batch="b")
        self.assertFalse(a2.ok)
        self.assertEqual(a2.persons, ["jia"])


class IssueTapeTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)
        self.root = self.dir / "terminal"
        self.term = RecoveryTerminal(self.root, sealer=SEALER, clock=lambda: NOW)
        self.desk = ReturnDesk(SEALER, root=self.dir / "desk", clock=lambda: NOW)

    def tearDown(self):
        self._td.cleanup()

    def _normal_sigs(self, slip="S1", shift="night", batch="B1"):
        return [
            Signature(signer="A", role="self", person_id="jia", slip=slip, shift=shift, batch=batch),
            Signature(signer="B", role="self", person_id="yi", slip=slip, shift=shift, batch=batch),
        ]

    def test_authorization_travels_on_tape_and_verifies_on_other_terminal(self):
        res = self.desk.issue(
            slip="S1", box_seal="BOX-1", shift="night", batch="B1",
            posts=posts_ab(), signatures=self._normal_sigs(),
        )
        self.assertTrue(res.granted)
        self.assertEqual(res.artifact["header"]["kind"], AUTH_KIND)
        tape = self.dir / "auth.tape.jsonl"
        from duty_tape.protocol import write_tape
        write_tape(tape, [res.artifact])

        # A *different* custody terminal reads it from the tape.
        custody_term = RecoveryTerminal(self.dir / "custody-term", sealer=SEALER, clock=lambda: NOW)
        fed = custody_term.feed_file(tape)
        self.assertEqual(fed["verified"], [res.artifact["digest"]])
        art = custody_term.get_artifact(res.artifact["digest"])
        self.assertIsNotNone(art)

    def test_environment_employee_ids_irrelevant_to_identity(self):
        sigs = [
            Signature(signer="A", role="self", person_id="jia", employee_id="7", employee_batch="B1",
                      slip="S", shift="n", batch="B1"),
            Signature(signer="B", role="self", person_id="yi", employee_id="7", employee_batch="B1",
                      slip="S", shift="n", batch="B1"),
        ]
        res = self.desk.issue(slip="S", box_seal="X", shift="n", batch="B1", posts=posts_ab(), signatures=sigs)
        self.assertTrue(res.granted)  # same employee id does not make them one

    def test_cross_batch_employee_id_reuse_does_not_bridge(self):
        # jia employee id 7 in B1; a different person "yi" has employee id 7 in
        # B2. They're different natural persons; a return in B2 must not be
        # supported by counting the B1 jia signature.
        sigs = [
            Signature(signer="A", role="self", person_id="jia", employee_id="7", employee_batch="B1",
                      slip="S", shift="n", batch="B2"),
            Signature(signer="B", role="self", person_id="yi", employee_id="7", employee_batch="B2",
                      slip="S", shift="n", batch="B2"),
        ]
        res = self.desk.issue(slip="S", box_seal="X", shift="n", batch="B2", posts=posts_ab(), signatures=sigs)
        # Both signatures are scoped to B2 which matches, but jia is a self
        # signature on post A whose roster person is jia -> allowed; the point
        # is they are two natural persons, not merged by the shared employee id.
        self.assertTrue(res.granted)

    def test_records_query_by_person(self):
        self.desk.issue(slip="S1", box_seal="BOX-1", shift="night", batch="B1",
                        posts=posts_ab(), signatures=self._normal_sigs())
        recs = self.desk.records_for("jia")
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["slip"], "S1")
        self.assertEqual(self.desk.records_for("nobody"), [])

    def test_resubmission_detected_disclosed_not_silent(self):
        first = self.desk.issue(slip="S1", box_seal="BOX-1", shift="night", batch="B1",
                                posts=posts_ab(), signatures=self._normal_sigs())
        # Re-submit with a changed signature set (proxy variant that collapses)
        dlg = [Delegation(delegator_person_id="yi", proxy_person_id="jia", slip="S1", shift="night", batch="B1")]
        sigs = [
            Signature(signer="A", role="self", person_id="jia", slip="S1", shift="night", batch="B1"),
            Signature(signer="B", role="proxy", person_id="jia", delegator_person_id="yi",
                      slip="S1", shift="night", batch="B1"),
        ]
        second = self.desk.issue(slip="S1", box_seal="BOX-1", shift="night", batch="B1",
                                 posts=posts_ab(), delegations=dlg, signatures=sigs)
        self.assertTrue(second.resubmission)  # same return id -> resubmission disclosed
        self.assertFalse(second.granted)
        self.assertEqual(second.return_id, first.return_id)


class CustodyFlowTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)
        self.root = self.dir / "terminal"
        self.term = RecoveryTerminal(self.root, sealer=SEALER, clock=lambda: NOW)
        self.desk = ReturnDesk(SEALER, root=self.dir / "desk", clock=lambda: NOW)
        self.custody = CustodyPost(self.term, clock=lambda: NOW)

    def tearDown(self):
        self._td.cleanup()

    def _feed(self, *artifacts):
        from duty_tape.protocol import write_tape
        for art in artifacts:
            tape = self.dir / f"{art['artifact_id']}.tape"
            write_tape(tape, [art])
            res = self.term.feed_file(tape)
            self.assertFalse(res["rejected"], res["rejected"])
        self.custody = CustodyPost(self.term, clock=lambda: NOW)

    def _evidence(self, **kw):
        body = build_evidence_body(
            return_id=kw["return_id"], slip=kw.get("slip", "S1"), box_seal=kw.get("box_seal", "BOX-1"),
            field_seal=kw.get("field_seal", "BOX-1"), acceptance_no=kw.get("acceptance_no", "ACC-1"),
            item=kw.get("item", "flagged radio"), batch=kw.get("batch", "B1"), shift="night",
            received_at=NOW, custodian="custody-1",
        )
        art = build_artifact(batch=kw.get("batch", "B1"), kind="physical_seal", generation=1,
                             body=body, issued_at=NOW)
        seal_artifact(art, SEALER)
        return art

    def _normal(self, slip="S1", box_seal="BOX-1", batch="B1"):
        return self.desk.issue(
            slip=slip, box_seal=box_seal, shift="night", batch=batch, posts=posts_ab(),
            signatures=[
                Signature(signer="A", role="self", person_id="jia", slip=slip, shift="night", batch=batch),
                Signature(signer="B", role="self", person_id="yi", slip=slip, shift="night", batch=batch),
            ],
        )

    def test_normal_release_then_acceptance_lookup_survives_reopen(self):
        res = self._normal()
        self._feed(res.artifact, self._evidence(return_id=res.return_id))
        record = self.custody.hand_over(res.return_id, now=NOW, claimant="claimant-9")
        self.assertEqual(record["acceptance_no"], "ACC-1")
        # Reopen the whole custody post.
        reopened = CustodyPost(RecoveryTerminal(self.root, sealer=SEALER, clock=lambda: NOW), clock=lambda: NOW)
        found = reopened.lookup_acceptance("ACC-1")
        self.assertIsNotNone(found)
        self.assertEqual(found["return_id"], res.return_id)
        self.assertEqual(found["item"], "flagged radio")

    def test_physical_seal_mismatch_retains(self):
        res = self._normal(box_seal="BOX-1")
        self._feed(res.artifact, self._evidence(return_id=res.return_id, box_seal="BOX-REAL", field_seal="BOX-REAL"))
        decision = self.custody.evaluate(res.return_id, now=NOW)
        self.assertEqual(decision.window, WINDOW_RETAIN)
        self.assertIn("box_seal_mismatch", decision.reasons)
        with self.assertRaises(CustodyError):
            self.custody.hand_over(res.return_id, now=NOW)

    def test_witness_collapse_retains(self):
        # Authorization built with a signer set that the custody post's own
        # independent analysis must reject.
        dlg = [Delegation(delegator_person_id="yi", proxy_person_id="jia", slip="S1", shift="night", batch="B1")]
        sigs = [
            Signature(signer="A", role="self", person_id="jia", slip="S1", shift="night", batch="B1"),
            Signature(signer="B", role="proxy", person_id="jia", delegator_person_id="yi",
                      slip="S1", shift="night", batch="B1"),
        ]
        res = self.desk.issue(slip="S1", box_seal="BOX-1", shift="night", batch="B1",
                              posts=posts_ab(), delegations=dlg, signatures=sigs)
        self.assertFalse(res.granted)
        self._feed(res.artifact, self._evidence(return_id=res.return_id))
        decision = self.custody.evaluate(res.return_id, now=NOW)
        self.assertEqual(decision.window, WINDOW_RETAIN)
        self.assertIn("witness_authorization_invalid", decision.reasons)

    def test_record_shows_whether_rechecking_witnesses_or_evidence(self):
        res = self._normal()
        self._feed(res.artifact, self._evidence(return_id=res.return_id, box_seal="BOX-X", field_seal="BOX-X"))
        decision = self.custody.evaluate(res.return_id, now=NOW)
        # evidence mismatch -> evidence reasons, witness_ok true
        self.assertTrue(decision.witness_ok)
        self.assertFalse(decision.physical_ok)
        self.assertIn("box_seal_mismatch", decision.reasons)
        d = decision.to_dict()
        self.assertIn("analysis", d)
        self.assertIn("evidence", d)


class TwoLocationTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)
        self.root = self.dir / "terminal"
        self.term = RecoveryTerminal(self.root, sealer=SEALER, clock=lambda: NOW)
        self.desk = ReturnDesk(SEALER, root=self.dir / "desk", clock=lambda: NOW)
        self.att = AttestationAuthority(SEALER)
        self.custody = CustodyPost(self.term, attester=self.att, clock=lambda: NOW)

    def tearDown(self):
        self._td.cleanup()

    def _feed(self, *artifacts):
        from duty_tape.protocol import write_tape
        for art in artifacts:
            tape = self.dir / f"{art['artifact_id']}.tape"
            write_tape(tape, [art])
            self.term.feed_file(tape)
        self.custody = CustodyPost(self.term, attester=self.att, clock=lambda: NOW)

    def _anti_loss(self, box_seal="BOX-1", slip="S1", return_id_hint=""):
        posts = [
            Post(post="A", person_id="resident", location="SITE-1"),
            Post(post="B", person_id="trustee", location="SITE-2"),
        ]
        sigs = [
            Signature(signer="A", role="self", person_id="resident", location="SITE-1",
                      slip=slip, shift="night", batch="B1"),
            Signature(signer="B", role="self", person_id="trustee", location="SITE-2",
                      slip=slip, shift="night", batch="B1"),
        ]
        return self.desk.issue(slip=slip, box_seal=box_seal, shift="night", batch="B1",
                               policy=POLICY_ANTI_LOSS, posts=posts, signatures=sigs,
                               field_seal=box_seal)

    def _evidence(self, res, box_seal="BOX-1", field_seal=None):
        body = build_evidence_body(
            return_id=res.return_id, slip="S1", box_seal=box_seal,
            field_seal=field_seal if field_seal is not None else box_seal,
            acceptance_no="ACC-1", item="lost bag", batch="B1", shift="night",
            received_at=NOW, custodian="custody-1",
        )
        art = build_artifact(batch="B1", kind="physical_seal", generation=1, body=body, issued_at=NOW)
        seal_artifact(art, SEALER)
        return art

    def _receipt(self, loc, custodian, slot, role, person, challenge, res, delegation_id=""):
        return self.att.issue_receipt(
            location=loc, custodian=custodian, slot=slot, role=role, person_id=person,
            slip="S1", box_seal="BOX-1", shift="night", batch="B1", delegation_id=delegation_id,
            challenge=challenge, return_id=res.return_id, issued_at=NOW, valid_until=TONIGHT_END,
        )

    def test_two_locations_online_release(self):
        res = self._anti_loss()
        self.assertTrue(res.granted)
        self.assertTrue(res.body["requires_attestation"])
        self._feed(res.artifact, self._evidence(res))
        r1 = self._receipt("SITE-1", "book-1", "A", "self", "resident", "CH-1", res)
        r2 = self._receipt("SITE-2", "book-2", "B", "self", "trustee", "CH-1", res)
        conclusion = self.att.co_verify([r1, r2], now=NOW, slip="S1", box_seal="BOX-1",
                                        shift="night", batch="B1", delegation_id="",
                                        expected_return_id=res.return_id)
        self.assertTrue(conclusion["ok"])
        self.assertEqual(conclusion["person_count"], 2)
        record = self.custody.hand_over(res.return_id, now=NOW, attestation=conclusion)
        self.assertTrue(record["attested"])
        self.assertEqual(record["acceptance_no"], "ACC-1")

    def test_one_location_offline_cannot_form_conclusion(self):
        res = self._anti_loss()
        self._feed(res.artifact, self._evidence(res))
        r1 = self._receipt("SITE-1", "book-1", "A", "self", "resident", "CH-1", res)
        with self.assertRaises(AttestationError) as ctx:
            self.att.co_verify([r1], now=NOW, slip="S1", box_seal="BOX-1", shift="night",
                               batch="B1", delegation_id="", expected_return_id=res.return_id)
        self.assertIn(CH_ONE_SIDED, str(ctx.exception))
        decision = self.custody.evaluate(res.return_id, now=NOW, attestation_receipts=[r1.to_dict()])
        self.assertEqual(decision.window, WINDOW_DUAL)
        self.assertNotEqual(decision.window, WINDOW_NORMAL)
        self.assertIn("only_one_location_online", decision.reasons)

    def test_same_person_via_other_location_number_busted(self):
        res = self._anti_loss()
        self._feed(res.artifact, self._evidence(res))
        # same natural person "resident" files at both locations w/ distinct
        # employee numbers -> same commitment at base; but each location key
        # differs so we must compare commitments derived from the same challenge.
        r1 = self._receipt("SITE-1", "book-1", "A", "self", "resident", "CH-1", res)
        r2 = self._receipt("SITE-2", "book-2", "B", "self", "resident", "CH-1", res)
        with self.assertRaises(AttestationError) as ctx:
            self.att.co_verify([r1, r2], now=NOW, slip="S1", box_seal="BOX-1", shift="night",
                               batch="B1", delegation_id="", expected_return_id=res.return_id)
        self.assertIn(CH_SAME_PERSON, str(ctx.exception))

    def test_receipt_scope_replay_rejected(self):
        res = self._anti_loss()
        self._feed(res.artifact, self._evidence(res))
        # Receipts bound to a *different* return id cannot certify this one.
        r1 = self.att.issue_receipt(location="SITE-1", custodian="b1", slot="A", role="self",
                                    person_id="resident", slip="S1", box_seal="BOX-1",
                                    shift="night", batch="B1", delegation_id="",
                                    challenge="CH-9", return_id="RT-OTHER", issued_at=NOW,
                                    valid_until=TONIGHT_END)
        r2 = self.att.issue_receipt(location="SITE-2", custodian="b2", slot="B", role="self",
                                    person_id="trustee", slip="S1", box_seal="BOX-1",
                                    shift="night", batch="B1", delegation_id="",
                                    challenge="CH-9", return_id="RT-OTHER", issued_at=NOW,
                                    valid_until=TONIGHT_END)
        with self.assertRaises(AttestationError):
            self.att.co_verify([r1, r2], now=NOW, slip="S1", box_seal="BOX-1", shift="night",
                               batch="B1", delegation_id="", expected_return_id=res.return_id)

    def test_expired_night_window_rejected(self):
        res = self._anti_loss()
        self._feed(res.artifact, self._evidence(res))
        r1 = self._receipt("SITE-1", "book-1", "A", "self", "resident", "CH-1", res)
        r2 = self._receipt("SITE-2", "book-2", "B", "self", "trustee", "CH-1", res)
        later = "2026-11-28T09:00:00+00:00"
        with self.assertRaises(AttestationError) as ctx:
            self.att.co_verify([r1, r2], now=later, slip="S1", box_seal="BOX-1", shift="night",
                               batch="B1", delegation_id="", expected_return_id=res.return_id)
        self.assertIn(CH_WINDOW_EXPIRED, str(ctx.exception))

    def test_challenge_single_use_one_night(self):
        res = self._anti_loss()
        self._feed(res.artifact, self._evidence(res))
        r1 = self._receipt("SITE-1", "book-1", "A", "self", "resident", "CH-1", res)
        r2 = self._receipt("SITE-2", "book-2", "B", "self", "trustee", "CH-1", res)
        c = self.att.co_verify([r1, r2], now=NOW, slip="S1", box_seal="BOX-1",
                               shift="night", batch="B1", delegation_id="",
                               expected_return_id=res.return_id)
        self.att.consume(c, return_id=res.return_id)
        # reuse for another return -> refused
        with self.assertRaises(AttestationError):
            self.att.co_verify([r1, r2], now=NOW, slip="S1", box_seal="BOX-1",
                               shift="night", batch="B1", delegation_id="",
                               expected_return_id="RT-OTHER")


class FullScenarioTests(unittest.TestCase):
    """The two same-box, separate-processing scenarios from the brief."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)
        self.root = self.dir / "terminal"
        self.term = RecoveryTerminal(self.root, sealer=SEALER, clock=lambda: NOW)
        self.desk = ReturnDesk(SEALER, root=self.dir / "desk", clock=lambda: NOW)
        self.att = AttestationAuthority(SEALER)
        self.custody = CustodyPost(self.term, attester=self.att, clock=lambda: NOW)

    def tearDown(self):
        self._td.cleanup()

    def _feed(self, *artifacts):
        from duty_tape.protocol import write_tape
        for art in artifacts:
            tape = self.dir / f"{art['artifact_id']}.tape"
            write_tape(tape, [art])
            self.term.feed_file(tape)
        self.custody = CustodyPost(self.term, attester=self.att, clock=lambda: NOW)

    def _evidence(self, res, field_seal="BOX-1"):
        body = build_evidence_body(
            return_id=res.return_id, slip=res.body["slip"], box_seal=res.body["box_seal"],
            field_seal=field_seal, acceptance_no="ACC-" + res.return_id[-4:],
            item="dual-witness box", batch="B1", shift="night", received_at=NOW,
            custodian="custody-1",
        )
        art = build_artifact(batch="B1", kind="physical_seal", generation=1, body=body, issued_at=NOW)
        seal_artifact(art, SEALER)
        return art

    def _anti_loss(self, slip):
        posts = [
            Post(post="A", person_id="resident", location="SITE-1"),
            Post(post="B", person_id="trustee", location="SITE-2"),
        ]
        sigs = [
            Signature(signer="A", role="self", person_id="resident", location="SITE-1",
                      slip=slip, shift="night", batch="B1"),
            Signature(signer="B", role="self", person_id="trustee", location="SITE-2",
                      slip=slip, shift="night", batch="B1"),
        ]
        return self.desk.issue(slip=slip, box_seal="BOX-1", shift="night", batch="B1",
                               policy=POLICY_ANTI_LOSS, posts=posts, signatures=sigs)

    def _receipt(self, loc, custodian, slot, person, challenge, res):
        return self.att.issue_receipt(location=loc, custodian=custodian, slot=slot, role="self",
                                      person_id=person, slip=res.body["slip"], box_seal="BOX-1",
                                      shift="night", batch="B1", delegation_id="",
                                      challenge=challenge, return_id=res.return_id,
                                      issued_at=NOW, valid_until=TONIGHT_END)

    def test_scenario_one_offline_and_two_online(self):
        # Ticket 1: agreed before closures, but only one station reachable at
        # handover -> cannot combine -> retained with a queryable missing item.
        r1 = self._anti_loss("S-OFFLINE")
        self._feed(r1.artifact, self._evidence(r1))
        one = self._receipt("SITE-1", "b1", "A", "resident", "CH-1", r1)
        dec1 = self.custody.evaluate(r1.return_id, now=NOW, attestation_receipts=[one.to_dict()])
        self.assertEqual(dec1.window, WINDOW_DUAL)
        self.assertIn("only_one_location_online", dec1.reasons)
        with self.assertRaises(CustodyError):
            self.custody.hand_over(r1.return_id, now=NOW, attestation_receipts=[one.to_dict()])

        # Ticket 2: both online tonight, witnesses only authorise a one-night
        # distinctness confirmation.
        r2 = self._anti_loss("S-ONLINE")
        self._feed(r2.artifact, self._evidence(r2))
        a = self._receipt("SITE-1", "b1", "A", "resident", "CH-2", r2)
        b = self._receipt("SITE-2", "b2", "B", "trustee", "CH-2", r2)
        conclusion = self.att.co_verify([a, b], now=NOW, slip="S-ONLINE", box_seal="BOX-1",
                                        shift="night", batch="B1", delegation_id="",
                                        expected_return_id=r2.return_id)
        rec = self.custody.hand_over(r2.return_id, now=NOW, attestation=conclusion)
        self.assertTrue(rec["attested"])

        # Query the retained one by acceptance number: what is missing?
        inv = self.custody.inventory()
        self.assertIn(r1.return_id, inv["awaiting"])
        self.assertNotIn(r2.return_id, inv["awaiting"])
        self.assertIn("ACC-" + r2.return_id[-4:], inv["released_acceptance_nos"])

        # No mass pre-retention of names: conclusions carry commitments only.
        self.assertNotIn("resident", json.dumps(conclusion))

    def test_scenario_two_same_person_via_other_location_stops(self):
        r = self._anti_loss("S-SAME")
        self._feed(r.artifact, self._evidence(r))
        # Both receipts are apparently "two people" but commitment collapses.
        a = self._receipt("SITE-1", "b1", "A", "resident", "CH-3", r)
        b = self._receipt("SITE-2", "b2", "B", "resident", "CH-3", r)
        with self.assertRaises(AttestationError):
            self.att.co_verify([a, b], now=NOW, slip="S-SAME", box_seal="BOX-1",
                               shift="night", batch="B1", delegation_id="",
                               expected_return_id=r.return_id)
        dec = self.custody.evaluate(r.return_id, now=NOW, attestation_receipts=[a.to_dict(), b.to_dict()])
        self.assertNotEqual(dec.window, WINDOW_NORMAL)

    def test_redo_with_new_trustee_and_new_field_seal(self):
        r = self._anti_loss("S-REDO")
        self._feed(r.artifact, self._evidence(r))
        a = self._receipt("SITE-1", "b1", "A", "resident", "CH-4", r)
        b = self._receipt("SITE-2", "b2", "B", "resident", "CH-4", r)
        # original stopped
        with self.assertRaises(AttestationError):
            self.att.co_verify([a, b], now=NOW, slip="S-REDO", box_seal="BOX-1",
                               shift="night", batch="B1", delegation_id="",
                               expected_return_id=r.return_id)
        # segmented recovery: clear tmp does not lose committed evidence
        self.term.clear_temporary_area()
        reopened = CustodyPost(RecoveryTerminal(self.root, sealer=SEALER, clock=lambda: NOW),
                               attester=self.att, clock=lambda: NOW)
        self.assertTrue(reopened.evidence_for(r.return_id))

        # Fresh authorization for the *new* trustee + new physical field seal.
        posts = [
            Post(post="A", person_id="resident", location="SITE-1"),
            Post(post="B", person_id="newtrustee", location="SITE-2"),
        ]
        sigs = [
            Signature(signer="A", role="self", person_id="resident", location="SITE-1",
                      slip="S-REDO", shift="night", batch="B1"),
            Signature(signer="B", role="self", person_id="newtrustee", location="SITE-2",
                      slip="S-REDO", shift="night", batch="B1"),
        ]
        r2 = self.desk.issue(slip="S-REDO", box_seal="BOX-NEW", shift="night", batch="B1",
                             policy=POLICY_ANTI_LOSS, posts=posts, signatures=sigs)
        self.assertTrue(r2.granted)
        ev2 = build_evidence_body(return_id=r2.return_id, slip="S-REDO", box_seal="BOX-NEW",
                                  field_seal="BOX-NEW", acceptance_no="ACC-NEW", item="dual-witness box",
                                  batch="B1", shift="night", received_at=NOW, custodian="custody-1")
        art2 = build_artifact(batch="B1", kind="physical_seal", generation=2, body=ev2, issued_at=NOW)
        seal_artifact(art2, SEALER)
        self._feed(r2.artifact, art2)
        a2 = self.att.issue_receipt(location="SITE-1", custodian="b1", slot="A", role="self",
                                    person_id="resident", slip="S-REDO", box_seal="BOX-NEW",
                                    shift="night", batch="B1", delegation_id="", challenge="CH-5",
                                    return_id=r2.return_id, issued_at=NOW, valid_until=TONIGHT_END)
        b2 = self.att.issue_receipt(location="SITE-2", custodian="b2", slot="B", role="self",
                                    person_id="newtrustee", slip="S-REDO", box_seal="BOX-NEW",
                                    shift="night", batch="B1", delegation_id="", challenge="CH-5",
                                    return_id=r2.return_id, issued_at=NOW, valid_until=TONIGHT_END)
        concl = self.att.co_verify([a2, b2], now=NOW, slip="S-REDO", box_seal="BOX-NEW",
                                   shift="night", batch="B1", delegation_id="",
                                   expected_return_id=r2.return_id)
        rec = self.custody.hand_over(r2.return_id, now=NOW, attestation=concl,
                                     expected_acceptance_no="ACC-NEW")
        self.assertEqual(rec["acceptance_no"], "ACC-NEW")


if __name__ == "__main__":
    unittest.main()


class CliReturnsSmokeTest(unittest.TestCase):
    def test_cli_end_to_end_normal_and_collapse(self):
        import subprocess
        import sys

        workspace = Path(__file__).resolve().parents[1]
        ex = workspace / "examples" / "returns"
        with tempfile.TemporaryDirectory() as td:
            base_dir = Path(td)
            root = base_dir / "term"
            desk = base_dir / "desk"
            base = [sys.executable, "-m", "duty_tape", "--root", str(root)]

            def run(*args, expect=0):
                proc = subprocess.run(
                    base + list(args),
                    cwd=workspace,
                    text=True,
                    capture_output=True,
                    check=False,
                    env={**__import__("os").environ, "PYTHONPATH": str(workspace)},
                )
                self.assertEqual(proc.returncode, expect, proc.stderr + proc.stdout)
                return proc.stdout

            now = "2026-11-27T22:00:00+00:00"
            # Normal: two genuine self witnesses.
            issue = json.loads(run(
                "return-issue", "--slip", "S-1", "--box-seal", "BOX-1", "--shift", "night",
                "--batch", "B-1", "--posts", str(ex / "posts_two.csv"),
                "--signatures", str(ex / "signatures_self.csv"),
                "--out", str(base_dir / "auth.tape"), "--desk-state", str(desk), "--now", now,
            ))
            self.assertTrue(issue["granted"])
            rid = issue["return_id"]

            run("feed", "--tape", str(base_dir / "auth.tape"))
            run(
                "evidence-issue", "--return-id", rid, "--slip", "S-1", "--box-seal", "BOX-1",
                "--field-seal", "BOX-1", "--acceptance-no", "ACC-1", "--item", "radio",
                "--batch", "B-1", "--shift", "night", "--out", str(base_dir / "ev.tape"), "--now", now,
            )
            run("feed", "--tape", str(base_dir / "ev.tape"))
            ev = json.loads(run("custody-evaluate", "--return-id", rid, "--now", now))
            self.assertEqual(ev["window"], "normal")
            ho = json.loads(run(
                "custody-handover", "--return-id", rid, "--claimant", "clerk",
                "--now", now,
            ))
            self.assertEqual(ho["record"]["acceptance_no"], "ACC-1")
            # Reopen and look up by acceptance number.
            found = json.loads(run("custody-lookup", "--acceptance-no", "ACC-1"))
            self.assertTrue(found["found"])
            self.assertEqual(found["record"]["return_id"], rid)

            # Records query for the shift leader.
            recs = json.loads(run("return-records", "--person", "jia", "--desk-state", str(desk)))
            self.assertEqual(len(recs["records"]), 1)

            # Collapse: same natural person on both seats -> authorization withheld.
            out = run(
                "return-issue", "--slip", "S-2", "--box-seal", "BOX-2", "--shift", "night",
                "--batch", "B-1", "--posts", str(ex / "posts_two.csv"),
                "--delegations", str(ex / "delegations_collapse.csv"),
                "--signatures", str(ex / "signatures_collapse.csv"),
                "--out", str(base_dir / "auth2.tape"), "--desk-state", str(desk), "--now", now,
                expect=3,
            )
            withheld = json.loads(out)
            self.assertFalse(withheld["granted"])


class FieldSealVsWitnessTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)
        self.root = self.dir / "terminal"
        self.term = RecoveryTerminal(self.root, sealer=SEALER, clock=lambda: NOW)
        self.desk = ReturnDesk(SEALER, root=self.dir / "desk", clock=lambda: NOW)

    def tearDown(self):
        self._td.cleanup()

    def _feed(self, *artifacts):
        from duty_tape.protocol import write_tape
        for art in artifacts:
            tape = self.dir / f"{art['artifact_id']}.tape"
            write_tape(tape, [art])
            self.term.feed_file(tape)

    def _ev(self, res, field_seal, gen=1):
        body = build_evidence_body(
            return_id=res.return_id, slip=res.body["slip"], box_seal=res.body["box_seal"],
            field_seal=field_seal, acceptance_no="ACC-X", item="tray", batch="B1",
            shift="night", received_at=NOW, custodian="c",
        )
        art = build_artifact(batch="B1", kind="physical_seal", generation=gen, body=body, issued_at=NOW)
        seal_artifact(art, SEALER)
        return art

    def test_valid_authorization_swapped_field_seal_retains_and_reports_evidence(self):
        res = self.desk.issue(slip="S1", box_seal="BOX-1", field_seal="BOX-1", shift="night",
                              batch="B1", posts=posts_ab(), signatures=[
                                  Signature(signer="A", role="self", person_id="jia", slip="S1", shift="night", batch="B1"),
                                  Signature(signer="B", role="self", person_id="yi", slip="S1", shift="night", batch="B1"),
                              ])
        self.assertTrue(res.granted)
        self._feed(res.artifact, self._ev(res, "BOX-TAMPERED"))
        post = CustodyPost(self.term, clock=lambda: NOW)
        decision = post.evaluate(res.return_id, now=NOW)
        self.assertEqual(decision.window, WINDOW_RETAIN)
        # The record shows it is evidence re-checked, not witness re-checked.
        self.assertTrue(decision.witness_ok)
        self.assertFalse(decision.physical_ok)
        self.assertIn("field_seal_mismatch", decision.reasons)
        with self.assertRaises(CustodyError):
            post.hand_over(res.return_id, now=NOW)

    def test_unsolicited_evidence_for_other_return_ignored_for_this_ticket(self):
        res = self.desk.issue(slip="S1", box_seal="BOX-1", shift="night", batch="B1",
                              posts=posts_ab(), signatures=[
                                  Signature(signer="A", role="self", person_id="jia", slip="S1", shift="night", batch="B1"),
                                  Signature(signer="B", role="self", person_id="yi", slip="S1", shift="night", batch="B1"),
                              ])
        # Evidence for a *different* return id must not satisfy this one.
        from duty_tape.custody import build_evidence_body as _b
        body = _b(return_id="RT-OTHER", slip="S1", box_seal="BOX-1", field_seal="BOX-1",
                  acceptance_no="ACC-Z", item="tray", batch="B1", shift="night", received_at=NOW)
        art = build_artifact(batch="B1", kind="physical_seal", generation=1, body=body, issued_at=NOW)
        seal_artifact(art, SEALER)
        self._feed(res.artifact, art)
        post = CustodyPost(self.term, clock=lambda: NOW)
        decision = post.evaluate(res.return_id, now=NOW)
        self.assertEqual(decision.window, WINDOW_RETAIN)
        self.assertIn("physical_evidence_missing", decision.reasons)


class DelegationReassignmentTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)
        self.desk = ReturnDesk(SEALER, root=self.dir / "desk", clock=lambda: NOW)

    def tearDown(self):
        self._td.cleanup()

    def test_reassigned_post_rejects_old_proxy_accepts_new(self):
        posts = [
            Post(post="A", person_id="jia", location="SITE-1"),
            Post(post="B", person_id="yi", location="SITE-1"),
        ]
        dlg = [Delegation(delegator_person_id="yi", proxy_person_id="ming",
                          slip="S", shift="n", batch="B1", delegation_id="D-old")]
        # Ming signs, then Yi's post is temporarily reassigned to Lan.
        dlg2 = ReturnDesk.reassign_delegation(
            dlg, delegator_person_id="yi", new_proxy_person_id="lan",
            slip="S", shift="n", batch="B1", delegation_id="D-new",
        )
        old_sig = [
            Signature(signer="A", role="self", person_id="jia", slip="S", shift="n", batch="B1"),
            Signature(signer="B", role="proxy", person_id="ming", delegator_person_id="yi",
                      slip="S", shift="n", batch="B1"),
        ]
        a_old = analyze_return(old_sig, posts=posts, delegations=dlg2, slip="S", shift="n", batch="B1")
        self.assertFalse(a_old.ok)
        self.assertEqual(a_old.reasons, ["insufficient_independent_persons"])
        self.assertTrue(
            any("delegation" in reason for rej in a_old.rejections for reason in rej["reasons"])
        )

        new_sig = [
            Signature(signer="A", role="self", person_id="jia", slip="S", shift="n", batch="B1"),
            Signature(signer="B", role="proxy", person_id="lan", delegator_person_id="yi",
                      slip="S", shift="n", batch="B1"),
        ]
        a_new = analyze_return(new_sig, posts=posts, delegations=dlg2, slip="S", shift="n", batch="B1")
        self.assertTrue(a_new.ok, a_new.reasons)
        self.assertEqual(a_new.persons, ["jia", "lan"])

    def test_resubmission_after_reassignment_records_supersede(self):
        posts = [
            Post(post="A", person_id="jia", location="SITE-1"),
            Post(post="B", person_id="yi", location="SITE-1"),
        ]
        dlg = [Delegation(delegator_person_id="yi", proxy_person_id="ming",
                          slip="S", shift="n", batch="B1", delegation_id="D-old")]
        first = self.desk.issue(slip="S", box_seal="X", shift="n", batch="B1", posts=posts,
                                delegations=dlg, signatures=[
                                    Signature(signer="A", role="self", person_id="jia", slip="S", shift="n", batch="B1"),
                                    Signature(signer="B", role="proxy", person_id="ming", delegator_person_id="yi",
                                              slip="S", shift="n", batch="B1"),
                                ])
        self.assertTrue(first.granted)
        dlg2 = ReturnDesk.reassign_delegation(
            dlg, delegator_person_id="yi", new_proxy_person_id="lan",
            slip="S", shift="n", batch="B1", delegation_id="D-new",
        )
        second = self.desk.issue(slip="S", box_seal="X", shift="n", batch="B1", posts=posts,
                                 delegations=dlg2, signatures=[
                                     Signature(signer="A", role="self", person_id="jia", slip="S", shift="n", batch="B1"),
                                     Signature(signer="B", role="proxy", person_id="lan", delegator_person_id="yi",
                                               slip="S", shift="n", batch="B1"),
                                 ])
        self.assertEqual(second.return_id, first.return_id)
        self.assertTrue(second.resubmission)
        self.assertEqual(second.artifact["header"]["generation"], 2)
        self.assertTrue(second.body["supersedes_witness_digest"])


class CustodyLatestGenerationTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)
        self.root = self.dir / "terminal"
        self.term = RecoveryTerminal(self.root, sealer=SEALER, clock=lambda: NOW)
        self.desk = ReturnDesk(SEALER, root=self.dir / "desk", clock=lambda: NOW)

    def tearDown(self):
        self._td.cleanup()

    def _feed(self, *artifacts):
        from duty_tape.protocol import write_tape
        for art in artifacts:
            tape = self.dir / f"{art['artifact_id']}.tape"
            write_tape(tape, [art])
            self.term.feed_file(tape)

    def test_custody_uses_latest_generation_and_downgraded_resubmission_retains(self):
        # First submission: valid. Second (resubmission): collapsed -> withheld.
        ok = self.desk.issue(slip="S", box_seal="X", shift="n", batch="B1", posts=posts_ab(),
                             signatures=[
                                 Signature(signer="A", role="self", person_id="jia", slip="S", shift="n", batch="B1"),
                                 Signature(signer="B", role="self", person_id="yi", slip="S", shift="n", batch="B1"),
                             ])
        self.assertTrue(ok.granted)
        dlg = [Delegation(delegator_person_id="yi", proxy_person_id="jia", slip="S", shift="n", batch="B1")]
        bad = self.desk.issue(slip="S", box_seal="X", shift="n", batch="B1", posts=posts_ab(),
                              delegations=dlg, signatures=[
                                  Signature(signer="A", role="self", person_id="jia", slip="S", shift="n", batch="B1"),
                                  Signature(signer="B", role="proxy", person_id="jia", delegator_person_id="yi",
                                            slip="S", shift="n", batch="B1"),
                              ])
        self.assertEqual(bad.return_id, ok.return_id)
        self.assertFalse(bad.granted)
        self._feed(ok.artifact, bad.artifact)
        post = CustodyPost(self.term, clock=lambda: NOW)
        chosen = post.authorization_for(ok.return_id)
        self.assertEqual(chosen["artifact_id"], bad.artifact["artifact_id"])  # latest wins
        # No evidence yet -> retain regardless; but the key point is latest gen
        # cannot silently fall back to the earlier granted one.
        decision = post.evaluate(ok.return_id, now=NOW)
        self.assertEqual(decision.window, WINDOW_RETAIN)


class DutyGenerationBindingTests(unittest.TestCase):
    def test_authorization_pinned_to_absent_duty_generation_retains(self):
        from duty_tape.protocol import build_artifact as _ba, seal_artifact as _sa, write_tape as _wt

        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        base = Path(td.name)
        root = base / "term"
        term = RecoveryTerminal(root, sealer=SEALER, clock=lambda: NOW)
        desk = ReturnDesk(SEALER, clock=lambda: NOW)

        # A duty artifact the custody terminal will NOT hold.
        duty = _ba(batch="B1", kind="duty", generation=1,
                   body="date,shift,person_id,locker_id\n2026-11-27,night,p1,L1\n", issued_at=NOW)
        _sa(duty, SEALER)

        res = desk.issue(slip="S1", box_seal="BOX-1", shift="night", batch="B1",
                         posts=posts_ab(), signatures=[
                             Signature(signer="A", role="self", person_id="jia", slip="S1", shift="night", batch="B1"),
                             Signature(signer="B", role="self", person_id="yi", slip="S1", shift="night", batch="B1"),
                         ], duty_artifact=duty)
        self.assertTrue(res.granted)
        # Feed only the authorization + evidence, not the pinned duty.
        body = build_evidence_body(return_id=res.return_id, slip="S1", box_seal="BOX-1",
                                   field_seal="BOX-1", acceptance_no="ACC-1", item="tray",
                                   batch="B1", shift="night", received_at=NOW)
        ev = _ba(batch="B1", kind="physical_seal", generation=1, body=body, issued_at=NOW)
        _sa(ev, SEALER)
        for art in (res.artifact, ev):
            tape = base / f"{art['artifact_id']}.tape"
            _wt(tape, [art])
            term.feed_file(tape)
        post = CustodyPost(term, clock=lambda: NOW)
        decision = post.evaluate(res.return_id, now=NOW)
        self.assertEqual(decision.window, WINDOW_RETAIN)
        self.assertIn("authorization_duty_generation_missing", decision.reasons)


class InventoryAfterRefusalTests(unittest.TestCase):
    def test_refused_handover_leaves_queryable_item(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        base = Path(td.name)
        root = base / "term"
        term = RecoveryTerminal(root, sealer=SEALER, clock=lambda: NOW)
        desk = ReturnDesk(SEALER, clock=lambda: NOW)
        res = desk.issue(slip="S1", box_seal="BOX-1", field_seal="BOX-1", shift="night", batch="B1",
                         posts=posts_ab(), signatures=[
                             Signature(signer="A", role="self", person_id="jia", slip="S1", shift="night", batch="B1"),
                             Signature(signer="B", role="self", person_id="yi", slip="S1", shift="night", batch="B1"),
                         ])
        body = build_evidence_body(return_id=res.return_id, slip="S1", box_seal="BOX-1",
                                   field_seal="BOX-TAMPERED", acceptance_no="ACC-77",
                                   item="tray", batch="B1", shift="night", received_at=NOW)
        ev = build_artifact(batch="B1", kind="physical_seal", generation=1, body=body, issued_at=NOW)
        seal_artifact(ev, SEALER)
        from duty_tape.protocol import write_tape
        for art in (res.artifact, ev):
            tape = base / f"{art['artifact_id']}.tape"
            write_tape(tape, [art])
            term.feed_file(tape)
        post = CustodyPost(term, clock=lambda: NOW)
        with self.assertRaises(CustodyError):
            post.hand_over(res.return_id, now=NOW, claimant="clerk")
        ticket = post.ticket(res.return_id)
        self.assertEqual(ticket["status"], "retained")
        self.assertEqual(ticket["acceptance_no"], "ACC-77")
        self.assertIn("field_seal_mismatch", ticket["reasons"])
        inv = post.inventory()
        self.assertIn(res.return_id, inv["awaiting"])
