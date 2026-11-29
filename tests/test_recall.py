from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from duty_tape.protocol import artifact_records, build_artifact, seal_artifact
from duty_tape.query import QueryEndpoint
from duty_tape.receiver import RecoveryTerminal
from duty_tape.recall import RecallError, RecallRegistry, RecallSuspended
from duty_tape.sealer import TestSealer, new_recall, new_revocation

CONTACTS_A = """person_id,name,abbr
p1,Lin Zhao,LZ
p2,Chen An,CA
"""

# Same table name/kind, different content -> a different sealed digest.
CONTACTS_B = """person_id,name,abbr
p1,Lin Zhao,LZ
p2,Chen An,CA
p3,Wang Yi,WY
"""


class RecallTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.work = Path(self._tempdir.name)
        self.term_root = self.work / "terminal"
        self.registry_root = self.work / "registry"
        self.sealer = TestSealer()
        self._tick = 0

        def clock() -> str:
            self._tick += 1
            minute = self._tick
            hour = 8 + minute // 60
            return f"2026-11-29T{hour:02d}:{minute % 60:02d}:00+00:00"

        self.term = RecoveryTerminal(self.term_root, sealer=self.sealer, clock=clock)
        self.registry = RecallRegistry(
            self.registry_root, terminal=self.term, clock=clock
        )

    def tearDown(self) -> None:
        self._tempdir.cleanup()

    def reopen(self) -> RecallRegistry:
        """Recreate every object to prove all facts are on disk."""

        def clock() -> str:
            self._tick += 1
            minute = self._tick
            hour = 8 + minute // 60
            return f"2026-11-29T{hour:02d}:{minute % 60:02d}:00+00:00"

        self.term = RecoveryTerminal(self.term_root, sealer=self.sealer, clock=clock)
        self.registry = RecallRegistry(
            self.registry_root, terminal=self.term, clock=clock
        )
        return self.registry

    def issue_contacts(self, body: str, *, generation: int = 1) -> dict:
        art = build_artifact(
            batch="B-LOAN",
            kind="contacts",
            generation=generation,
            body=body,
            issued_at="2026-11-29T08:00:00+00:00",
        )
        seal_artifact(art, self.sealer)
        blob = "".join(
            json.dumps(r, sort_keys=True) + "\n" for r in artifact_records(art)
        ).encode()
        result = self.term.feed_bytes(blob)
        self.assertFalse(result["rejected"], result["rejected"])
        return art

    def export_and_loan(self, art: dict, receiver: str, dest_name: str) -> dict:
        exported = self.term.export_active(
            "contacts", self.work / dest_name, copied_by=f"loan-desk-{receiver}"
        )
        export_event = exported["event"]
        self.assertEqual(export_event["event"], "table_copied")
        self.assertEqual(export_event["digest"], art["digest"])
        loan = self.registry.register_loan(
            export_event_seq=export_event["seq"], receiver=receiver
        )
        self.assertEqual(loan["event"], "loan_registered")
        return loan


class HappyPathRecallTests(RecallTestCase):
    def test_issue_export_loan_chain_then_recall_and_close(self):
        art = self.issue_contacts(CONTACTS_A)
        loan_a = self.export_and_loan(art, "desk-A", "a-copy.csv")
        a_no = loan_a["handoff_no"]

        # B borrows a copy from A; A keeps its own copy.
        requested = self.registry.request_handoff(handoff_no=a_no, to="desk-B")
        b_no = requested["handoff_no"]
        # Request, real shipment and receiver signature are distinct facts.
        self.assertEqual(self.registry.nodes[b_no]["state"], "requested")
        with self.assertRaises(RecallError):
            self.registry.sign_handoff(handoff_no=b_no)
        self.registry.ship_handoff(handoff_no=b_no)
        self.assertEqual(self.registry.nodes[b_no]["state"], "in_transit")
        with self.assertRaises(RecallError):
            self.registry.return_copy(handoff_no=b_no)
        self.registry.sign_handoff(handoff_no=b_no)
        self.assertEqual(self.registry.nodes[b_no]["state"], "signed")
        self.assertEqual(self.registry.nodes[b_no]["holder"], "desk-B")
        # A still holds its own root copy.
        self.assertEqual(self.registry.nodes[a_no]["state"], "signed")
        self.assertEqual(self.registry.nodes[a_no]["holder"], "desk-A")

        receipt = new_recall(
            self.sealer,
            artifact_digest=art["digest"],
            reason="contact table withdrawn",
            issued_at="2026-11-29T09:00:00+00:00",
        )
        opened = self.registry.open_recall(receipt)
        recall_no = opened["recall_no"]

        # Both copies returned against their own handoff numbers.
        self.registry.return_copy(handoff_no=b_no)
        self.registry.return_copy(handoff_no=a_no)
        closed = self.registry.close_recall(recall_no=recall_no)
        self.assertEqual(closed["event"], "recall_closed")
        self.assertEqual(closed["returned"], sorted([a_no, b_no]))

        report = self.registry.recall_report(recall_no)
        self.assertEqual(report["counts"], {
            "total": 2,
            "returned": 2,
            "outstanding": 0,
            "in_transit": 0,
            "held": 0,
            "requested": 0,
        })
        self.assertEqual(report["export_proof"][0]["table_copied_event_seq"], loan_a["export_event_seq"])
        self.assertTrue(Path(report["frozen_snapshot"]).exists())
        self.assertTrue(self.registry.verify_chain()["valid"])
        self.assertTrue(self.term.verify_history()["valid"])

        # Reopened registry gives the same answers from disk.
        reopened = self.reopen()
        self.assertTrue(reopened.verify_chain()["valid"])
        report2 = reopened.recall_report(recall_no)
        self.assertEqual(report2["counts"]["outstanding"], 0)
        self.assertEqual(report2["status"], "closed")

        # Post-closure mutation of the frozen copies is refused.
        with self.assertRaises(RecallError):
            reopened.return_copy(handoff_no=a_no)
        with self.assertRaises(RecallError):
            reopened.request_handoff(handoff_no=b_no, to="desk-C")

    def test_two_loans_same_content_same_desk_are_two_copies(self):
        art = self.issue_contacts(CONTACTS_A)
        first = self.export_and_loan(art, "desk-A", "a-1.csv")
        second = self.export_and_loan(art, "desk-A", "a-2.csv")
        self.assertNotEqual(first["loan_no"], second["loan_no"])
        account = self.registry.account_by_digest(art["digest"])
        self.assertEqual(account["counts"]["total"], 2)
        self.assertEqual(account["counts"]["held"], 2)

        receipt = new_recall(
            self.sealer,
            artifact_digest=art["digest"],
            reason="withdrawn",
            issued_at="2026-11-29T09:00:00+00:00",
        )
        recall_no = self.registry.open_recall(receipt)["recall_no"]
        # Returning one copy cannot clear the other debt.
        self.registry.return_copy(handoff_no=first["handoff_no"])
        with self.assertRaises(RecallSuspended) as ctx:
            self.registry.close_recall(recall_no=recall_no)
        self.assertEqual(ctx.exception.report["counts"]["outstanding"], 1)
        self.assertEqual(
            [n["handoff_no"] for n in ctx.exception.report["outstanding"]],
            [second["handoff_no"]],
        )
        self.registry.return_copy(handoff_no=second["handoff_no"])
        self.registry.close_recall(recall_no=recall_no)


class SuspensionAndCorrectionTests(RecallTestCase):
    def test_retract_ship_restore_and_same_named_other_batch_cannot_clear_debt(self):
        art_a = self.issue_contacts(CONTACTS_A, generation=1)
        loan_a = self.export_and_loan(art_a, "desk-A", "a.csv")
        a_no = loan_a["handoff_no"]

        events = self.registry.register_in_transit(handoff_no=a_no, to="desk-B")
        self.assertEqual([e["event"] for e in events], ["handoff_requested", "handoff_shipped"])
        b_no = events[0]["handoff_no"]
        self.registry.sign_handoff(handoff_no=b_no)

        recall_no = self.registry.open_recall(
            new_recall(
                self.sealer,
                artifact_digest=art_a["digest"],
                reason="withdrawn",
                issued_at="2026-11-29T09:00:00+00:00",
            )
        )["recall_no"]

        # The brief's correction: B's original signature is changed to
        # "still in transit".  A has a dispatch record but nobody can produce
        # B's return, so this one copy must be suspended.
        self.registry.retract_receipt(handoff_no=b_no, note="signature disputed; copy in transit")
        self.assertEqual(self.registry.nodes[b_no]["state"], "in_transit")
        self.assertEqual(self.registry.nodes[b_no]["in_transit_reason"], "retracted")

        with self.assertRaises(RecallSuspended) as ctx:
            self.registry.close_recall(recall_no=recall_no)
        suspended = ctx.exception.report
        self.assertEqual(suspended["counts"]["outstanding"], 2)
        self.assertEqual(
            {n["handoff_no"]: n["state"] for n in suspended["outstanding"]},
            {a_no: "signed", b_no: "in_transit"},
        )
        self.assertTrue(Path(suspended["suspension_snapshots"][0]).exists())
        snap = json.loads(Path(suspended["suspension_snapshots"][0]).read_text(encoding="utf-8"))
        self.assertEqual(snap[0]["counts"]["returned"], 0)
        self.assertEqual(snap[0]["counts"]["outstanding"], 2)

        # A alone returning its own copy still leaves the B copy unaccounted.
        self.registry.return_copy(handoff_no=a_no)
        with self.assertRaises(RecallSuspended) as ctx:
            self.registry.close_recall(recall_no=recall_no)
        self.assertEqual(
            [n["handoff_no"] for n in ctx.exception.report["outstanding"]], [b_no]
        )

        # Restore B's signature: B holds the copy again.
        self.registry.restore_receipt(handoff_no=b_no, note="receipt re-established")
        self.assertEqual(self.registry.nodes[b_no]["state"], "signed")

        # A separately returns another batch of same-named tables (different
        # digest).  It cannot settle the outstanding B copy of the original
        # content, and it cannot invent a return for the recalled digest.
        art_b = self.issue_contacts(CONTACTS_B, generation=2)
        other_loan = self.export_and_loan(art_b, "desk-A", "a-other-batch.csv")
        other_no = other_loan["handoff_no"]
        self.registry.return_copy(handoff_no=other_no)
        with self.assertRaises(RecallSuspended) as ctx:
            self.registry.close_recall(recall_no=recall_no)
        outstanding = ctx.exception.report["outstanding"]
        self.assertEqual([n["handoff_no"] for n in outstanding], [b_no])
        self.assertEqual(outstanding[0]["digest"], art_a["digest"])

        # Once B really hands its copy back, the recall closes; the two
        # contents stay separately accounted.
        self.registry.return_copy(handoff_no=b_no)
        self.registry.close_recall(recall_no=recall_no)
        report = self.registry.recall_report(recall_no)
        self.assertEqual(report["counts"], {
            "total": 2,
            "returned": 2,
            "outstanding": 0,
            "in_transit": 0,
            "held": 0,
            "requested": 0,
        })
        self.assertEqual(self.registry.account_by_digest(art_b["digest"])["counts"]["returned"], 1)

    def test_redelivered_receipt_after_close_changes_nothing(self):
        art = self.issue_contacts(CONTACTS_A)
        loan = self.export_and_loan(art, "desk-A", "a.csv")
        no = loan["handoff_no"]
        recall_no = self.registry.open_recall(
            new_recall(
                self.sealer,
                artifact_digest=art["digest"],
                reason="withdrawn",
                issued_at="2026-11-29T09:00:00+00:00",
            )
        )["recall_no"]
        self.registry.return_copy(handoff_no=no)
        closed = self.registry.close_recall(recall_no=recall_no)

        # A late, redelivered duplicate of the same return receipt cannot be
        # applied again: the copy is already returned.  No debt disappears and
        # none is created.
        with self.assertRaises(RecallError):
            self.registry.return_copy(handoff_no=no)
        report = self.registry.recall_report(recall_no)
        self.assertEqual(report["counts"]["total"], 1)
        self.assertEqual(report["counts"]["returned"], 1)
        self.assertEqual(report["counts"]["outstanding"], 0)

        # The frozen content cannot be re-loaned or re-recalled.
        with self.assertRaises(RecallError):
            self.export_and_loan(art, "desk-A", "a-late.csv")
        late_recall = new_recall(
            self.sealer,
            artifact_digest=art["digest"],
            reason="second attempt",
            issued_at="2026-11-29T10:00:00+00:00",
        )
        with self.assertRaises(RecallError):
            self.registry.open_recall(late_recall)


class RegistryAvailabilityTests(RecallTestCase):
    def test_offline_registry_suspends_lending_but_returns_keep_working(self):
        art = self.issue_contacts(CONTACTS_A)
        loan = self.export_and_loan(art, "desk-A", "a.csv")
        no = loan["handoff_no"]
        self.registry.set_online(False, note="night shift link down")

        with self.assertRaises(RecallError) as ctx:
            self.registry.request_handoff(handoff_no=no, to="desk-B")
        self.assertIn("REGISTRY_OFFLINE", str(ctx.exception))
        with self.assertRaises(RecallError):
            self.registry.register_in_transit(handoff_no=no, to="desk-B")

        recall_no = self.registry.open_recall(
            new_recall(
                self.sealer,
                artifact_digest=art["digest"],
                reason="withdrawn",
                issued_at="2026-11-29T09:00:00+00:00",
            )
        )["recall_no"]
        # Returns and queries are local facts and stay available.
        self.registry.return_copy(handoff_no=no)
        self.registry.close_recall(recall_no=recall_no)

        self.registry.set_online(True, note="link restored")
        reopened = self.reopen()
        self.assertTrue(reopened.online)
        # A fresh loan of a still-open content works again after recovery.
        art2 = self.issue_contacts(CONTACTS_B, generation=2)
        loan2 = self.export_and_loan(art2, "desk-C", "c.csv")
        self.assertEqual(loan2["event"], "loan_registered")


class RevocationInteractionTests(RecallTestCase):
    def test_query_contract_holds_after_terminal_revocation(self):
        art = self.issue_contacts(CONTACTS_A)
        loan_a = self.export_and_loan(art, "desk-A", "a.csv")
        a_no = loan_a["handoff_no"]
        events = self.registry.register_in_transit(handoff_no=a_no, to="desk-B")
        b_no = events[0]["handoff_no"]
        self.registry.sign_handoff(handoff_no=b_no)
        self.assertEqual(self.registry.nodes[b_no]["holder"], "desk-B")

        # The original terminal revokes the sealed artifact.
        rev = new_revocation(
            self.sealer,
            artifact_digest=art["digest"],
            reason="withdrawn contact table",
            issued_at="2026-11-29T09:00:00+00:00",
        )
        self.term.revoke(rev)
        with self.assertRaises(Exception):
            QueryEndpoint(self.term_root).abbreviation("Chen An")

        # A recall tied to the sealed revocation still opens and accounts copies.
        recall_receipt = new_recall(
            self.sealer,
            artifact_digest=art["digest"],
            reason="withdrawn",
            issued_at="2026-11-29T09:05:00+00:00",
            revocation_ref=rev["mac"],
        )
        recall_no = self.registry.open_recall(recall_receipt)["recall_no"]
        report = self.registry.recall_report(recall_no)
        self.assertEqual(report["revocation_ref"], rev["mac"])
        self.assertEqual(report["counts"]["outstanding"], 2)

        # A foreign-sealer recall is rejected.
        forged = new_recall(
            TestSealer(b"other-key"),
            artifact_digest=art["digest"],
            reason="forged",
            issued_at="2026-11-29T09:06:00+00:00",
        )
        with self.assertRaises(Exception):
            self.reopen().open_recall(forged)

        self.registry.return_copy(handoff_no=a_no)
        self.registry.return_copy(handoff_no=b_no)
        self.registry.close_recall(recall_no=recall_no)

        # Reopen and query by recall number: the original contract still holds.
        reopened = self.reopen()
        report = reopened.recall_report(recall_no)
        self.assertEqual(report["status"], "closed")
        self.assertEqual(report["counts"]["returned"], 2)
        self.assertEqual(report["target_digest"], art["digest"])
        self.assertTrue(reopened.verify_chain()["valid"])

    def test_recall_ref_requires_known_revocation(self):
        art = self.issue_contacts(CONTACTS_A)
        self.export_and_loan(art, "desk-A", "a.csv")
        receipt = new_recall(
            self.sealer,
            artifact_digest=art["digest"],
            reason="x",
            issued_at="2026-11-29T09:00:00+00:00",
            revocation_ref="sha256:does-not-exist",
        )
        with self.assertRaises(RecallError):
            self.registry.open_recall(receipt)


class InTransitAfterRecallTests(RecallTestCase):
    def test_in_transit_registration_after_recall_is_traceable(self):
        art = self.issue_contacts(CONTACTS_A)
        loan = self.export_and_loan(art, "desk-A", "a.csv")
        a_no = loan["handoff_no"]

        recall_no = self.registry.open_recall(
            new_recall(
                self.sealer,
                artifact_digest=art["digest"],
                reason="withdrawn",
                issued_at="2026-11-29T09:00:00+00:00",
            )
        )["recall_no"]

        # After the recall arrives, A registers a handoff already in the mail
        # to B (request and dispatch remain two distinct facts).
        events = self.registry.register_in_transit(
            handoff_no=a_no, to="desk-B", note="mailed just before recall reached desk-A"
        )
        b_no = events[0]["handoff_no"]
        self.assertEqual(
            [e["event"] for e in events], ["handoff_requested", "handoff_shipped"]
        )
        self.assertEqual(self.registry.nodes[b_no]["state"], "in_transit")

        # The in-transit copy is exactly the unaccounted one at first.
        with self.assertRaises(RecallSuspended) as ctx:
            self.registry.close_recall(recall_no=recall_no)
        outstanding = {n["handoff_no"]: n["state"] for n in ctx.exception.report["outstanding"]}
        self.assertEqual(outstanding, {a_no: "signed", b_no: "in_transit"})

        # B can lend onward after signing, forming a multi-hop chain; each hop
        # carries its own handoff number back to the same root copy.
        self.registry.sign_handoff(handoff_no=b_no)
        self.registry.register_in_transit(handoff_no=b_no, to="desk-C")
        c_nodes = [n for n in self.registry.nodes.values() if n["receiver"] == "desk-C"]
        self.assertEqual(len(c_nodes), 1)
        c_no = c_nodes[0]["handoff_no"]
        self.assertEqual(self.registry.nodes[c_no]["root_handoff_no"], a_no)
        self.assertEqual(self.registry.nodes[c_no]["parent_handoff_no"], b_no)
        self.registry.sign_handoff(handoff_no=c_no)

        # All three copies must come home before closure is possible.
        self.registry.return_copy(handoff_no=c_no)
        self.registry.return_copy(handoff_no=b_no)
        with self.assertRaises(RecallSuspended):
            self.registry.close_recall(recall_no=recall_no)
        self.registry.return_copy(handoff_no=a_no)
        self.registry.close_recall(recall_no=recall_no)
        report = self.registry.recall_report(recall_no)
        self.assertEqual(report["counts"]["total"], 3)
        self.assertEqual(report["counts"]["returned"], 3)


class CommandIdempotencyTests(RecallTestCase):
    def test_replayed_command_ids_do_not_duplicate_facts(self):
        art = self.issue_contacts(CONTACTS_A)
        loan = self.export_and_loan(art, "desk-A", "a.csv")
        no = loan["handoff_no"]
        cid = "fixed-command-1"
        first = self.registry.request_handoff(handoff_no=no, to="desk-B", command_id=cid)
        second = self.registry.request_handoff(handoff_no=no, to="desk-B", command_id=cid)
        self.assertEqual(first["handoff_no"], second["handoff_no"])
        self.assertTrue(second.get("replayed"))
        self.assertEqual(self.registry._seq, first["seq"])

        # Same command id cannot be reused for a different operation type.
        with self.assertRaises(RecallError):
            self.registry.ship_handoff(handoff_no=first["handoff_no"], command_id=cid)


class CliRecallSmokeTest(unittest.TestCase):
    def test_cli_loan_handoff_recall_query_flow(self):
        workspace = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "state"
            tape = Path(td) / "volume.jsonl"
            recall_file = Path(td) / "recall.json"
            base = [sys.executable, "-m", "duty_tape", "--root", str(root)]

            def run(*args, expect=0):
                proc = subprocess.run(
                    base + list(args),
                    cwd=workspace,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, expect, proc.stderr + proc.stdout)
                return json.loads(proc.stdout)

            examples = workspace / "examples"
            run(
                "issue",
                "--batch", "B-CLI-RECALL",
                "--contacts", f"{examples/'new/contacts.csv'}:3",
                "--out", str(tape),
            )
            run("feed", "--tape", str(tape))
            exported = run("export", "--kind", "contacts", "--to", str(Path(td) / "desk-a"))
            digest = exported["digest"]
            export_seq = exported["event"]["seq"]

            loan = run("loan-new", "--export-event", str(export_seq), "--to", "desk-A")
            a_no = loan["handoff_no"]
            req = run("handoff-request", "--handoff-no", a_no, "--to", "desk-B")
            b_no = req["handoff_no"]
            run("handoff-ship", "--handoff-no", b_no)
            run("handoff-sign", "--handoff-no", b_no)

            run(
                "new-recall",
                "--artifact-digest", digest,
                "--reason", "withdrawn",
                "--out", str(recall_file),
            )
            opened = run("recall-open", "--file", str(recall_file))
            recall_no = opened["recall_no"]

            # Suspended while neither copy is back; CLI exit code 2.
            suspended = run("recall-close", "--recall-no", recall_no, expect=2)
            self.assertTrue(suspended["suspended"])
            self.assertEqual(suspended["report"]["counts"]["outstanding"], 2)

            run("copy-return", "--handoff-no", b_no)
            run("copy-return", "--handoff-no", a_no)
            run("recall-close", "--recall-no", recall_no)
            report = run("recall-query", "--recall-no", recall_no)
            self.assertEqual(report["counts"]["outstanding"], 0)
            self.assertEqual(report["status"], "closed")
            self.assertEqual(run("registry-verify")["valid"], True)
            self.assertEqual(run("registry-status")["online"], True)


if __name__ == "__main__":
    unittest.main()
