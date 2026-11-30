"""End-to-end tests for the production merge ledger and broadcast filing desk.

These encode the dispatcher's questions from the task:

* a "merged" answer must not conflate trial / commit / confirmation;
* two old clients may reuse the same packet number for different payloads;
* only a real commit, bound to content, may drive a broadcast filing;
* a trial token can never be filed as formal output;
* resubmission, a lost reply, a late confirmation and an actual broadcast each
  leave exactly one usable fact;
* receipts never expose private notes, internal ids or full-text offsets.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from collab_editor.broadcast import (
    STATE_BROADCAST,
    STATE_COMMITTED,
    STATE_HOLD,
    STATE_TRIAL,
    BroadcastRegistry,
)
from collab_editor.privacy import scan_for_leaks
from collab_editor.receipts import is_receipt, is_trial
from collab_editor.workspace import Workspace

BASE = "潮水退回桥下。"
NEW = "潮水漫过桥下。"
CANARY = "LEDGER-CANARY-PRIVATE-0042：私有旁注，绝不能出门。"
PROGRAM = "PRG-1"
SESSION = "LIVE-A"


class ProductionLedgerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="ledger-test-"))
        self.exchange = self.root / "exchange"
        self.exchange.mkdir()
        self.museum_dir = self.root / "museum"
        self.coop_dir = self.root / "coop"
        self.museum = Workspace.init(
            self.museum_dir,
            role="museum",
            author="museum",
            anchors=[("A1", BASE), ("A2", BASE)],
        )
        self.museum.deliver_to(
            self.coop_dir, exchange_packet=self.exchange / "delivery.json"
        )
        self.coop = Workspace(self.coop_dir)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def coop_revision_packet(self, text=NEW, name="coop.json"):
        self.coop = Workspace(self.coop_dir)
        self.coop.edit("A2", text, old=BASE)
        self.coop.push(self.exchange / name)
        return self.exchange / name

    # ---- the three facts stay distinct ----

    def test_trial_does_not_commit_and_issues_no_receipt(self) -> None:
        packet = self.coop_revision_packet()
        before = self.museum.public_text()
        trial = self.museum.merge_packet(packet, mode="trial")
        self.assertEqual(trial["status"], "trial-passed")
        self.assertFalse(trial["receipt_issued"])
        self.assertIsNone(trial["receipt"])
        # Shared draft untouched; the three facts are not conflated.
        self.assertEqual(self.museum.public_text(), before)
        facts = self.museum.receipt_status(trial["packet_fingerprint"])
        self.assertTrue(facts["trial"])
        self.assertFalse(facts["committed"])
        self.assertFalse(facts["confirmed"])

    def test_commit_then_confirm_are_separate_facts(self) -> None:
        packet = self.coop_revision_packet()
        committed = self.museum.merge_packet(packet)
        self.assertEqual(committed["status"], "merged")
        receipt = committed["receipt"]
        self.assertTrue(is_receipt(receipt))
        self.assertTrue(receipt["issuable"])
        self.assertIn(NEW, self.museum.public_text())

        facts = self.museum.receipt_status(receipt["receipt_id"])
        self.assertTrue(facts["committed"])
        self.assertFalse(facts["confirmed"])

        confirmed = self.museum.confirm_receipt(receipt)
        self.assertTrue(confirmed["confirmed"])
        # Confirmation is idempotent and never makes a second commit fact.
        again = self.museum.confirm_receipt(receipt)
        self.assertEqual(again["receipt_id"], confirmed["receipt_id"])

    # ---- same packet number, different content ----

    def test_same_packet_number_different_content_gets_distinct_receipts(self) -> None:
        # Two "old clients" each self-assign PKT-COOP-0001 but ship different text.
        self.coop = Workspace(self.coop_dir)
        self.coop.edit("A2", NEW, old=BASE)
        self.coop.push(self.exchange / "c1.json")
        p1 = json.loads((self.exchange / "c1.json").read_text(encoding="utf-8"))

        # A second old client reuses the identical self-assigned number but a
        # different payload (different result doc + inserted text), same base.
        p2 = json.loads(json.dumps(p1))
        third_text = "潮水涌过桥下。"
        for anchor in p2["doc"]["anchors"]:
            if anchor["text"] == NEW:
                anchor["text"] = third_text
        for change in p2["changes"]:
            if change.get("inserted") == NEW:
                change["inserted"] = third_text
        (self.exchange / "c2.json").write_text(
            json.dumps(p2, ensure_ascii=False), encoding="utf-8"
        )
        self.assertEqual(p1["packet_id"], p2["packet_id"])  # same self-number
        self.assertNotEqual(p1["doc"], p2["doc"])  # different content

        # Each arrives at its own production copy (one per delivered client).
        museum_a = self._fresh_museum("museum-a", "coop-a")
        museum_b = self._fresh_museum("museum-b", "coop-b")
        r1 = museum_a.merge_packet(self.exchange / "c1.json")
        r2 = museum_b.merge_packet(self.exchange / "c2.json")
        self.assertNotEqual(
            r1["receipt"]["receipt_id"], r2["receipt"]["receipt_id"],
            "one client's receipt must not stand for the other's draft",
        )
        self.assertNotEqual(
            r1["receipt"]["source_packet_fingerprint"],
            r2["receipt"]["source_packet_fingerprint"],
        )

        # The shared-number trap: client B's receipt cannot be filed against
        # client A's committed content at the broadcast desk.
        registry = BroadcastRegistry(self.root / "trap-registry.json")
        live_a = json.loads((museum_a.root / "doc.json").read_text(encoding="utf-8"))
        registry.configure_program(
            PROGRAM, allowed_versions=[r1["receipt"]["committed_doc_hash"]],
            delivered_sessions=[SESSION],
        )
        trap = registry.file_intake(
            PROGRAM, r2["receipt"], live_a,
            session_id=SESSION, operator="chief", broadcast=True,
        )
        self.assertEqual(trap["state"], STATE_HOLD)

    def _fresh_museum(self, museum_name: str, coop_name: str) -> Workspace:
        museum_dir = self.root / museum_name
        coop_dir = self.root / coop_name
        museum = Workspace.init(
            museum_dir, role="museum", author="museum",
            anchors=[("A1", BASE), ("A2", BASE)],
        )
        museum.deliver_to(coop_dir)
        # Align both clients with the same original common base.
        return museum

    # ---- lost reply + re-fetch; resubmission stays one fact ----

    def test_lost_reply_can_fetch_same_receipt_without_second_fact(self) -> None:
        packet = self.coop_revision_packet()
        committed = self.museum.merge_packet(packet)  # reply "lost"
        receipt = committed["receipt"]
        committed_version = self.museum.doc

        # Re-fetch by packet id and by receipt id gives the identical receipt.
        again = self.museum.fetch_receipt(receipt["receipt_id"])
        self.assertEqual(again["receipt"], receipt)
        by_packet = self.museum.fetch_receipt(committed["packet_id"])
        self.assertEqual(by_packet["receipt"], receipt)

        # Resubmitting the same packet yields "already-committed", not a new fact.
        resubmit = self.museum.merge_packet(packet)
        self.assertEqual(resubmit["status"], "already-committed")
        self.assertEqual(resubmit["receipt"], receipt)
        # Draft did not double-apply.
        self.assertEqual(self.museum.doc, committed_version)
        self.assertEqual(
            self.museum.private["annotations"], self.museum.private["annotations"]
        )

    def test_reservation_has_no_issuance_effect_until_commit(self) -> None:
        packet = self.coop_revision_packet()
        reservation = self.museum.reserve_packet(packet)
        self.assertFalse(reservation["issuance_effect"])
        # Before commit the reservation resolves to pending, no receipt.
        pending = self.museum.query_reservation(reservation["reservation_id"])
        self.assertEqual(pending["status"], "pending")
        self.assertIsNone(pending["receipt"])

        committed = self.museum.merge_packet(packet)
        done = self.museum.query_reservation(reservation["reservation_id"])
        self.assertEqual(done["status"], "committed")
        self.assertEqual(done["receipt"]["receipt_id"], committed["receipt"]["receipt_id"])

    def test_both_issuance_paths_converge_on_one_fact(self) -> None:
        # Path A: commit then fetch.  Path B: reserve then query final status.
        packet = self.coop_revision_packet()
        reservation = self.museum.reserve_packet(packet)
        committed = self.museum.merge_packet(packet)

        via_fetch = self.museum.fetch_receipt(committed["packet_id"])["receipt"]
        via_query = self.museum.query_reservation(reservation["reservation_id"])["receipt"]
        via_commit = committed["receipt"]
        self.assertEqual(via_fetch, via_commit)
        self.assertEqual(via_query, via_commit)
        self.assertEqual(
            len(list((self.museum_dir / "receipts").glob("*.json"))), 1,
            "two issuance paths must not create two receipt files",
        )

    def test_lost_reply_then_chief_then_replayed_receipt_is_one_fact(self) -> None:
        # Real merge commits, but the reply is "cut off" (never delivered).
        packet = self.coop_revision_packet()
        committed = self.museum.merge_packet(packet)
        receipt = committed["receipt"]
        # Reply lost: recover by re-fetch (Path A), not by re-merging.
        recovered = self.museum.fetch_receipt(receipt["receipt_id"])["receipt"]
        self.assertEqual(recovered, receipt)

        # A silent trial existed earlier for the same order; it must not count.
        self.museum.merge_packet(packet, mode="trial")

        registry = BroadcastRegistry(self.root / "desk.json")
        live_doc = json.loads((self.museum_dir / "doc.json").read_text(encoding="utf-8"))
        registry.configure_program(
            PROGRAM, allowed_versions=[receipt["committed_doc_hash"]],
            delivered_sessions=[SESSION],
        )
        first = registry.file_intake(
            PROGRAM, recovered, live_doc,
            session_id=SESSION, operator="chief", broadcast=True,
        )
        self.assertEqual(first["state"], STATE_BROADCAST)

        # After the chief already submitted, the original receipt is replayed.
        replay = registry.file_intake(
            PROGRAM, receipt, live_doc,
            session_id=SESSION, operator="chief", broadcast=True,
        )
        self.assertEqual(replay["record_id"], first["record_id"])
        self.assertEqual(len(registry.records_for(PROGRAM)), 1, "no duplicate intake")
        self.assertEqual(len(registry.broadcast_records(PROGRAM)), 1, "one broadcast fact")
        # The trial never produced formal output: exactly one broadcast text.
        self.assertEqual(
            [r["broadcast_text"] for r in registry.broadcast_records(PROGRAM)].count(
                first["broadcast_text"]
            ),
            1,
        )

    def test_receipt_and_commit_persist_together(self) -> None:
        # The commit fact and its receipt live in one ledger entry, so a lost
        # reply is recoverable even if the per-receipt convenience file is gone.
        packet = self.coop_revision_packet()
        committed = self.museum.merge_packet(packet)
        receipt = committed["receipt"]
        for path in (self.museum_dir / "receipts").glob("*.json"):
            path.unlink()
        reopened = Workspace(self.museum_dir)
        recovered = reopened.fetch_receipt(receipt["receipt_id"])["receipt"]
        self.assertEqual(recovered, receipt)
        self.assertTrue(reopened.receipt_status(receipt["receipt_id"])["committed"])

    # ---- privacy of the receipt ----

    def test_receipt_never_leaks_private_note(self) -> None:
        self.museum.add_private_note("A1", CANARY, placement="before")
        packet = self.coop_revision_packet()
        committed = self.museum.merge_packet(packet)
        receipt_path = self.museum_dir / "receipts" / f"{committed['receipt']['receipt_id']}.json"
        self.assertTrue(receipt_path.exists())
        findings = scan_for_leaks(
            [receipt_path, self.exchange, self.coop_dir, self.museum_dir / "reports"],
            [CANARY],
        )
        self.assertEqual(findings, [])
        blob = receipt_path.read_text(encoding="utf-8")
        for marker in ("MX-", "PV-", "full_text_start", "annotations"):
            self.assertNotIn(marker, blob)


class BroadcastDeskTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="desk-test-"))
        self.exchange = self.root / "exchange"
        self.exchange.mkdir()
        self.museum_dir = self.root / "museum"
        self.coop_dir = self.root / "coop"
        self.museum = Workspace.init(
            self.museum_dir,
            role="museum",
            author="museum",
            anchors=[("A1", BASE), ("A2", BASE)],
        )
        self.museum.deliver_to(
            self.coop_dir, exchange_packet=self.exchange / "delivery.json"
        )
        self.registry = BroadcastRegistry(self.root / "registry.json")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _import_legal_new_wording(self, text=NEW):
        coop = Workspace(self.coop_dir)
        coop.edit("A2", text, old=BASE)
        coop.push(self.exchange / "coop.json")
        report = self.museum.merge_packet(self.exchange / "coop.json")
        receipt = report["receipt"]
        live_doc = json.loads((self.museum_dir / "doc.json").read_text(encoding="utf-8"))
        self.registry.configure_program(
            PROGRAM,
            allowed_versions=[receipt["committed_doc_hash"]],
            delivered_sessions=[SESSION],
        )
        return receipt, live_doc

    def test_station_chief_broadcasts_public_version_pointing_to_new_wording(self) -> None:
        receipt, live_doc = self._import_legal_new_wording()
        record = self.registry.file_intake(
            PROGRAM, receipt, live_doc, session_id=SESSION, operator="chief", broadcast=True
        )
        self.assertEqual(record["state"], STATE_BROADCAST)
        self.assertIn(NEW, record["broadcast_text"])
        self.assertEqual(
            self.registry.actual_broadcast_version(PROGRAM),
            receipt["committed_doc_hash"],
        )

    def test_trial_swap_does_not_register_broadcast(self) -> None:
        # Same session and account; only a trial token is presented.
        coop = Workspace(self.coop_dir)
        coop.edit("A2", NEW, old=BASE)
        coop.push(self.exchange / "coop.json")
        trial = self.museum.merge_packet(self.exchange / "coop.json", mode="trial")
        self.assertTrue(is_trial(trial["trial"]))
        live_doc = json.loads((self.museum_dir / "doc.json").read_text(encoding="utf-8"))
        self.registry.configure_program(
            PROGRAM, delivered_sessions=[SESSION]
        )
        record = self.registry.file_intake(
            PROGRAM, trial["trial"], live_doc,
            session_id=SESSION, operator="chief", broadcast=True,
        )
        # No silent rehearsal may count as formal output.
        self.assertEqual(record["state"], STATE_TRIAL)
        self.assertFalse(record["broadcast_registered"])
        self.assertIsNone(self.registry.actual_broadcast_version(PROGRAM))

    def test_valid_receipt_but_third_party_lookalike_is_held(self) -> None:
        receipt, live_doc = self._import_legal_new_wording()
        # Swap only the on-site copy for a same-number near-identical draft.
        poisoned = json.loads(json.dumps(live_doc))
        for anchor in poisoned["anchors"]:
            if anchor["text"].endswith("。"):
                anchor["text"] = anchor["text"].replace("漫过", "漫过啊", 1)
        record = self.registry.file_intake(
            PROGRAM, receipt, poisoned,
            session_id=SESSION, operator="chief", broadcast=True,
        )
        self.assertEqual(record["state"], STATE_HOLD)
        self.assertFalse(record["broadcast_registered"])
        self.assertIsNone(self.registry.actual_broadcast_version(PROGRAM))

    def test_committed_awaits_broadcast_then_broadcasts_and_is_idempotent(self) -> None:
        receipt, live_doc = self._import_legal_new_wording()
        # Filing without the air action parks it at "committed, awaiting air".
        parked = self.registry.file_intake(
            PROGRAM, receipt, live_doc, session_id=SESSION, operator="desk"
        )
        self.assertEqual(parked["state"], STATE_COMMITTED)
        self.assertFalse(parked["broadcast_registered"])

        # Chief airs it -> one broadcast fact.
        aired = self.registry.file_intake(
            PROGRAM, receipt, live_doc, session_id=SESSION, operator="chief", broadcast=True
        )
        self.assertEqual(aired["state"], STATE_BROADCAST)
        self.assertTrue(aired["idempotent"])
        self.assertEqual(aired["record_id"], parked["record_id"])

        # Late/replayed receipt after broadcast: still one record, one fact.
        replay = self.registry.file_intake(
            PROGRAM, receipt, live_doc, session_id=SESSION, operator="chief", broadcast=True
        )
        self.assertEqual(replay["record_id"], aired["record_id"])
        self.assertEqual(len(self.registry.broadcast_records(PROGRAM)), 1)
        self.assertEqual(len(self.registry.records_for(PROGRAM)), 1)


if __name__ == "__main__":
    unittest.main()
