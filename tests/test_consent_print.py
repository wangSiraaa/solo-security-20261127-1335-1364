"""Consent-excerpt and print-frame tests: the narrow disclosure scenario."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from collab_editor.consent import validate_excerpt
from collab_editor.privacy import scan_for_leaks
from collab_editor.workspace import Workspace

SEGMENT = "北窗可留半扇"
FULL_NOTE = "北窗可留半扇，值夜人从楼后进"
CANARY = "CONSENT-CANARY：旁注其余部分绝不能出门"
PLACEHOLDER = "待定台词。"
PREPARED = "今夜北窗可留半扇。"
TAINTED = "今夜北窗须留半扇。"


class ConsentPrintTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="consent-test-"))
        self.exchange = self.root / "exchange"
        self.exchange.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def make_museum(self):
        museum_dir = self.root / "museum"
        museum = Workspace.init(
            museum_dir,
            role="museum",
            author="museum",
            anchors=[("N1", PLACEHOLDER), ("N2", "另一句底稿。")],
        )
        return museum_dir, museum

    def prepare_public_half(self, museum, text=PREPARED, *, old=None):
        """Printing desk writes the prepared public line into its frame anchor."""
        current = next(a["text"] for a in museum.doc["anchors"] if a["id"] == "N1")
        museum.edit("N1", text, old=old or current)
        return museum

    def authorize(self, museum, consent_id, name="packet.json"):
        """Mint an excerpt, push a genuine packet that authorizes it, return both."""
        result = museum.render_excerpt(consent_id, for_delivery=True)
        museum.push(self.exchange / name, peer="coop")
        return self.exchange / name, result["excerpt"]

    # ---- core scenario ----

    def test_approve_exact_segment_prints_only_that_segment(self) -> None:
        _, museum = self.make_museum()
        note = museum.add_private_note("N1", FULL_NOTE)
        consent = museum.issue_consent(note["id"], segment=SEGMENT, frame="F1", session="S-A")
        self.prepare_public_half(museum)
        packet_path, excerpt = self.authorize(museum, consent["consent_id"])

        receipt = museum.print_excerpt(
            consent["consent_id"], excerpt,
            packet_path=packet_path, frame="F1", anchor="N1", session="S-A",
        )
        public = museum.public_text()
        self.assertIn(SEGMENT, public)            # stage reads the approved chars
        self.assertNotIn("值夜人从楼后进", public)  # neighbour of the note never printed
        self.assertEqual(receipt["printed_text"], SEGMENT)
        self.assertEqual(receipt["session"], "S-A")
        # The private source annotation is untouched and stays private.
        private = json.loads((museum.root / "private/private.json").read_text(encoding="utf-8"))
        self.assertEqual(private["annotations"][0]["text"], FULL_NOTE)

    def test_identical_segment_without_authorization_is_rejected(self) -> None:
        _, museum = self.make_museum()
        note = museum.add_private_note("N1", FULL_NOTE)
        consent = museum.issue_consent(note["id"], segment=SEGMENT, frame="F1", session="S-A")
        self.prepare_public_half(museum)
        # A packet that does not authorize this excerpt.
        unsigned = museum.push(self.exchange / "unsigned.json", peer="coop")
        unsigned["consent_authorizations"] = []
        (self.exchange / "unsigned.json").write_text(
            json.dumps(unsigned, ensure_ascii=False), encoding="utf-8"
        )
        _, excerpt = self.authorize(museum, consent["consent_id"])
        with self.assertRaises(PermissionError):
            museum.print_excerpt(
                consent["consent_id"], excerpt,
                packet_path=self.exchange / "unsigned.json",
                frame="F1", anchor="N1", session="S-A",
            )
        # Tampering the excerpt's segment breaks its digest -> invalid.
        bad = dict(excerpt)
        bad["segment"] = "北窗须留半扇"
        with self.assertRaises(ValueError):
            validate_excerpt(bad)

    def test_edited_prepared_half_with_same_consent_cannot_print(self) -> None:
        # Trap: admin swaps the prepared half to 北窗须留半扇; consent still says
        # 北窗可留半扇.  Must refuse, and the original excerpt still works once
        # the prepared half is restored.
        _, museum = self.make_museum()
        note = museum.add_private_note("N1", FULL_NOTE)
        consent = museum.issue_consent(note["id"], segment=SEGMENT, frame="F1", session="S-A")
        self.prepare_public_half(museum)
        packet_path, excerpt = self.authorize(museum, consent["consent_id"])

        # Admin-only substitution of the prepared public half.
        museum.edit("N1", TAINTED, old=PREPARED)
        with self.assertRaises(ValueError):
            museum.print_excerpt(
                consent["consent_id"], excerpt,
                packet_path=packet_path, frame="F1", anchor="N1", session="S-A",
            )
        # "仍用原摘件": restore the prepared half and print with the original excerpt.
        museum.edit("N1", PREPARED, old=TAINTED)
        receipt = museum.print_excerpt(
            consent["consent_id"], excerpt,
            packet_path=packet_path, frame="F1", anchor="N1", session="S-A",
        )
        self.assertEqual(receipt["printed_text"], SEGMENT)

    def test_wrong_session_or_other_frame_cannot_print(self) -> None:
        _, museum = self.make_museum()
        note = museum.add_private_note("N1", FULL_NOTE)
        consent = museum.issue_consent(note["id"], segment=SEGMENT, frame="F1", session="S-A")
        self.prepare_public_half(museum)
        packet_path, excerpt = self.authorize(museum, consent["consent_id"])
        with self.assertRaises(PermissionError):
            museum.print_excerpt(
                consent["consent_id"], excerpt,
                packet_path=packet_path, frame="F1", anchor="N1", session="S-B",
            )
        museum.register_print_frame("F2", anchor="N2", session="S-A")
        with self.assertRaises(PermissionError):
            museum.print_excerpt(
                consent["consent_id"], excerpt,
                packet_path=packet_path, frame="F2", anchor="N2", session="S-A",
            )

    def test_adding_unauthorized_footnote_changes_no_excerpt(self) -> None:
        _, museum = self.make_museum()
        note = museum.add_private_note("N1", FULL_NOTE)
        consent = museum.issue_consent(note["id"], segment=SEGMENT, frame="F1", session="S-A")
        first = museum.render_excerpt(consent["consent_id"], for_delivery=True)
        # An explanatory note that was never authorized.
        museum.add_private_note("N1", CANARY)
        again = museum.render_excerpt(consent["consent_id"], for_delivery=True)
        self.assertEqual(first["excerpt"], again["excerpt"])
        self.assertEqual(first["registry_entry"], again["registry_entry"])
        blob = json.dumps(again["excerpt"], ensure_ascii=False)
        for forbidden in (CANARY, "值夜人从楼后进", "full_text"):
            self.assertNotIn(forbidden, blob)

    # ---- frozen policy ----

    def test_frozen_excerpt_is_independent_of_later_note_changes(self) -> None:
        _, museum = self.make_museum()
        note = museum.add_private_note("N1", FULL_NOTE)
        consent = museum.issue_consent(
            note["id"], segment=SEGMENT, frame="F1", session="S-A",
            policy="frozen", deadline="2030-01-01T00:00:00+00:00",
        )
        frozen = consent["excerpt"]
        # The author edits / moves the note after signature.
        museum.mixed_edit(
            "N1", "夜巡照新例。", "北窗可留半扇，有人看守。",
            old=PLACEHOLDER, note_id=note["id"],
        )
        self.assertEqual(museum.render_excerpt(consent["consent_id"])["excerpt"], frozen)
        amend = museum.amend_consent(consent["consent_id"], segment="半扇")
        self.assertEqual(amend["refers_to"], frozen["excerpt_id"])

    def test_revocation_refers_to_first_excerpt_and_lists_printed(self) -> None:
        _, museum = self.make_museum()
        note = museum.add_private_note("N1", FULL_NOTE)
        consent = museum.issue_consent(note["id"], segment=SEGMENT, frame="F1", session="S-A")
        self.prepare_public_half(museum)
        packet_path, excerpt = self.authorize(museum, consent["consent_id"])
        museum.print_excerpt(
            consent["consent_id"], excerpt,
            packet_path=packet_path, frame="F1", anchor="N1", session="S-A",
        )
        # Mark the private source note withdrawn; consent references the first excerpt.
        revoke = museum.revoke_consent(consent["consent_id"])
        self.assertEqual(revoke["refers_to"], excerpt["excerpt_id"])
        self.assertTrue(revoke["already_printed"])

    # ---- reissue policy ----

    def test_reissue_policy_mints_fresh_certificate_and_keeps_old_source(self) -> None:
        _, museum = self.make_museum()
        note = museum.add_private_note("N1", FULL_NOTE)
        consent = museum.issue_consent(
            note["id"], segment=SEGMENT, frame="F1", session="S-A", policy="reissue"
        )
        first = museum.render_excerpt(consent["consent_id"], for_delivery=True)["excerpt"]
        second = museum.render_excerpt(consent["consent_id"], for_delivery=True)["excerpt"]
        self.assertNotEqual(first["excerpt_id"], second["excerpt_id"])
        self.assertEqual(first["segment"], SEGMENT)
        self.assertEqual(second["segment"], SEGMENT)
        private = json.loads((museum.root / "private/private.json").read_text(encoding="utf-8"))
        record = private["consents"][consent["consent_id"]]
        self.assertTrue(record["reissues"])
        self.assertEqual(record["source_snapshot"]["text"], FULL_NOTE)  # pinned evidence

    def test_reissue_certificate_only_prints_when_authorized(self) -> None:
        _, museum = self.make_museum()
        note = museum.add_private_note("N1", FULL_NOTE)
        consent = museum.issue_consent(
            note["id"], segment=SEGMENT, frame="F1", session="S-A", policy="reissue"
        )
        self.prepare_public_half(museum)
        packet_path, excerpt = self.authorize(museum, consent["consent_id"])
        receipt = museum.print_excerpt(
            consent["consent_id"], excerpt,
            packet_path=packet_path, frame="F1", anchor="N1", session="S-A",
        )
        self.assertEqual(receipt["excerpt_id"], excerpt["excerpt_id"])
        self.assertEqual(receipt["printed_text"], SEGMENT)

    # ---- revocation semantics ----

    def test_printed_then_revoked_does_not_rewrite_readers(self) -> None:
        _, museum = self.make_museum()
        note = museum.add_private_note("N1", FULL_NOTE)
        consent = museum.issue_consent(note["id"], segment=SEGMENT, frame="F1", session="S-A")
        self.prepare_public_half(museum)
        packet_path, excerpt = self.authorize(museum, consent["consent_id"])
        museum.print_excerpt(
            consent["consent_id"], excerpt,
            packet_path=packet_path, frame="F1", anchor="N1", session="S-A",
        )
        revoke = museum.revoke_consent(consent["consent_id"])
        self.assertTrue(revoke["already_printed"])
        # Public text is not rewritten by the revocation.
        self.assertIn(SEGMENT, museum.public_text())
        with self.assertRaises(PermissionError):
            museum.print_excerpt(
                consent["consent_id"], excerpt,
                packet_path=packet_path, frame="F1", anchor="N1", session="S-A",
            )

    def test_revoke_without_contact_is_refused(self) -> None:
        _, museum = self.make_museum()
        note = museum.add_private_note("N1", FULL_NOTE)
        consent = museum.issue_consent(note["id"], segment=SEGMENT, frame="F1", session="S-A")
        with self.assertRaises(PermissionError):
            museum.revoke_consent(consent["consent_id"])

    # ---- narrow artifact invariants ----

    def test_excerpt_contains_no_private_context(self) -> None:
        _, museum = self.make_museum()
        note = museum.add_private_note("N1", FULL_NOTE)
        consent = museum.issue_consent(note["id"], segment=SEGMENT, frame="F1", session="S-A")
        excerpt = museum.render_excerpt(consent["consent_id"], for_delivery=True)["excerpt"]
        self.assertEqual(
            set(excerpt),
            {
                "schema", "excerpt_id", "consent_id", "frame", "frame_anchor",
                "session", "segment", "attribution", "attribution_mode",
                "created_at", "deadline", "policy", "digest",
            },
        )
        self.assertEqual(excerpt["segment"], SEGMENT)
        blob = json.dumps(excerpt, ensure_ascii=False)
        for forbidden in ("值夜人", "楼后", "full_text", "NT-", "PV-", "MX-", "revision"):
            self.assertNotIn(forbidden, blob)
        packet = museum.push(self.exchange / "p.json", peer="coop")
        self.assertNotIn("值夜人", json.dumps(packet, ensure_ascii=False))

    def test_attribution_render_modes(self) -> None:
        _, museum = self.make_museum()
        note = museum.add_private_note("N1", FULL_NOTE)
        consent = museum.issue_consent(
            note["id"], segment=SEGMENT, frame="F1", session="S-A",
            attribution="值班人", attribution_mode="byline",
        )
        self.prepare_public_half(museum)
        packet_path, excerpt = self.authorize(museum, consent["consent_id"])
        receipt = museum.print_excerpt(
            consent["consent_id"], excerpt,
            packet_path=packet_path, frame="F1", anchor="N1", session="S-A",
        )
        self.assertEqual(receipt["printed_text"], f"{SEGMENT}\n——值班人")

    def test_privacy_audit_clean_across_boundary(self) -> None:
        museum_dir, museum = self.make_museum()
        note = museum.add_private_note("N1", FULL_NOTE)
        consent = museum.issue_consent(note["id"], segment=SEGMENT, frame="F1", session="S-A")
        self.prepare_public_half(museum)
        packet_path, excerpt = self.authorize(museum, consent["consent_id"])
        museum.print_excerpt(
            consent["consent_id"], excerpt,
            packet_path=packet_path, frame="F1", anchor="N1", session="S-A",
        )
        findings = scan_for_leaks(
            [museum_dir / "outbox", museum_dir / "reports", self.exchange],
            [CANARY, "值夜人从楼后进"],
        )
        self.assertEqual(findings, [], findings)


if __name__ == "__main__":
    unittest.main()
