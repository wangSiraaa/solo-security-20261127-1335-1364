from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from duty_tape.museum import (
    ABBREVIATION,
    FULL_NAME,
    PERMANENT_INTERNAL,
    PUBLIC_AFTER_SHIFT,
    SCHEME_EARLY,
    SCHEME_LAST_MINUTE,
    BindingError,
    ConsentError,
    Museum,
    SlotUnavailable,
    SlotUnclear,
    TimedBox,
)
from duty_tape.protocol import build_artifact, seal_artifact
from duty_tape.sealer import TestSealer

NOW = "2026-11-27T08:00:00+00:00"
NIGHT_END = "2026-11-28T06:00:00+00:00"

CONTACTS = """person_id,name,abbr
p-jia,Jia Author,AA
p-yi,Yi Author,AA
p-bing,Bing Author,BB
"""

# Two people deliberately share the abbreviation "AA": Jia and Yi.
LOCKERS = """locker_id,locker_number
L1,A-101
"""

DUTY = """date,shift,person_id,locker_id
2026-11-27,night,p-jia,L1
2026-11-27,night,p-yi,L1
2026-11-27,night,p-bing,L1
2026-11-28,night,p-jia,L1
2026-11-28,night,p-yi,L1
2026-11-29,night,p-jia,L1
2026-11-29,night,p-yi,L1
2026-11-29,night,p-bing,L1
"""

JIA_BODY = "first paragraph stays forever inside the museum.\nsecond paragraph may go public after the shift.\n"
YI_BODY = "yi private paragraph.\nyi public paragraph.\n"
BING_BODY = "bing private.\nbing public.\n"


class MuseumFixture(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.base = Path(self._td.name)
        self.state = self.base / "museum"
        self.box_root = self.base / "box"
        self.public = self.base / "public"

        self.sealer = TestSealer()
        # Distinct keys per person prove that an abbreviation collision can
        # never transfer one contributor's approval to another.
        self.jia_signer = TestSealer(b"jia-key")
        self.yi_signer = TestSealer(b"yi-key")
        self.bing_signer = TestSealer(b"bing-key")
        self.signers = {
            "p-jia": self.jia_signer,
            "p-yi": self.yi_signer,
            "p-bing": self.bing_signer,
        }

        self.contacts = self._artifact("contacts", 1, CONTACTS)
        self.lockers = self._artifact("lockers", 1, LOCKERS)
        self.duty = self._artifact("duty", 7, DUTY)

        self.museum = self.open_museum()

    def tearDown(self) -> None:
        self._td.cleanup()

    def _artifact(self, kind, generation, body):
        art = build_artifact(
            batch="B-MUSEUM",
            kind=kind,
            generation=generation,
            body=body,
            issued_at=NOW,
        )
        seal_artifact(art, self.sealer)
        return art

    def manuscript(self, person_id, manuscript_id, version, body, generation=1):
        art = build_artifact(
            batch="B-MUSEUM",
            kind="manuscript",
            generation=generation,
            body=body,
            issued_at=NOW,
            extra_header={
                "manuscript": {
                    "author_person_id": person_id,
                    "manuscript_id": manuscript_id,
                    "version": version,
                }
            },
        )
        seal_artifact(art, self.sealer)
        return art

    def open_museum(self) -> Museum:
        box = TimedBox(
            self.box_root,
            public_dir=self.public,
            sealer=self.sealer,
            capacity=1,
            clock=lambda: NOW,
        )
        museum = Museum(
            self.state,
            box=box,
            sealer=self.sealer,
            signers=self.signers,
            clock=lambda: NOW,
        )
        museum.install_schedule(self.contacts, self.duty)
        museum.register_gallery(
            "gallery-standard",
            signature_policy=[ABBREVIATION, FULL_NAME],
        )
        museum.register_gallery(
            "gallery-fullname-only",
            signature_policy=[FULL_NAME],
        )
        return museum

    def shift(self, date="2026-11-27", shift="night", occurrence=None, end=NIGHT_END):
        return {
            "date": date,
            "shift": shift,
            "occurrence": occurrence or f"{date}/{shift}#1",
            "duty_digest": self.duty["digest"],
            "shift_end": end,
        }

    def consent(self, art, shift, *, consent_id, paragraphs, allowed, valid_until=None):
        meta = art["header"]["manuscript"]
        signer = self.signers[meta["author_person_id"]]
        return self.museum.make_consent(
            consent_id=consent_id,
            author_person_id=meta["author_person_id"],
            manuscript_digest=art["digest"],
            shift=shift,
            paragraphs=paragraphs,
            allowed_signatures=allowed,
            issued_at=NOW,
            valid_until=valid_until,
            signer=signer,
        )

    def order(self, order_id, scheme, art, consent, shift, gallery, paragraphs):
        return self.museum.place_order(
            order_id=order_id,
            scheme=scheme,
            manuscript_digest=art["digest"],
            consent_id=consent["consent_id"],
            shift=shift,
            gallery_id=gallery,
            paragraphs=paragraphs,
        )


class BaselineTests(MuseumFixture):
    def _standard_order(self, order_id="ord-jia", gallery="gallery-standard"):
        art = self.manuscript("p-jia", "m-jia", "V", JIA_BODY)
        self.museum.receive_release(art)
        shift = self.shift()
        consent = self.consent(
            art,
            shift,
            consent_id="c-jia",
            paragraphs=[
                {"index": 0, "scope": PERMANENT_INTERNAL},
                {"index": 1, "scope": PUBLIC_AFTER_SHIFT},
            ],
            allowed=[ABBREVIATION],
        )
        self.museum.register_consent(consent)
        self.order(order_id, SCHEME_EARLY, art, consent, shift, gallery, [1])
        return art, consent, shift

    def test_baseline_visitor_reads_only_designated_second_paragraph(self):
        art, _, shift = self._standard_order()
        self.museum.submit_order("ord-jia")
        pages = self.museum.open_due(NIGHT_END)
        self.assertEqual(len(pages), 1)

        # Visitor catalog shows only paragraph index 1, never the internal one.
        visitor = self.museum.visitor_page(shift["occurrence"])
        self.assertEqual(len(visitor), 1)
        paragraphs = visitor[0]["paragraphs"]
        self.assertEqual([p["index"] for p in paragraphs], [1])
        self.assertEqual(paragraphs[0]["text"], "second paragraph may go public after the shift.")
        self.assertNotIn("first paragraph stays forever inside", json.dumps(visitor))

        # Signature follows the abbreviation-only consent on a mixed gallery.
        self.assertEqual(visitor[0]["signature"], "AA")
        self.assertEqual(visitor[0]["signature_form"], ABBREVIATION)

    def test_permanent_internal_paragraph_is_never_orderable(self):
        art = self.manuscript("p-jia", "m-jia", "V", JIA_BODY)
        self.museum.receive_release(art)
        shift = self.shift()
        consent = self.consent(
            art,
            shift,
            consent_id="c-jia",
            paragraphs=[
                {"index": 0, "scope": PERMANENT_INTERNAL},
                {"index": 1, "scope": PUBLIC_AFTER_SHIFT},
            ],
            allowed=[ABBREVIATION],
        )
        self.museum.register_consent(consent)
        with self.assertRaises(BindingError):
            self.order("ord-bad", SCHEME_EARLY, art, consent, shift, "gallery-standard", [0])

    def test_gallery_that_refuses_abbreviation_cannot_show_abbreviation_only_author(self):
        art = self.manuscript("p-jia", "m-jia", "V", JIA_BODY)
        self.museum.receive_release(art)
        shift = self.shift()
        consent = self.consent(
            art,
            shift,
            consent_id="c-jia",
            paragraphs=[{"index": 1, "scope": PUBLIC_AFTER_SHIFT}],
            allowed=[ABBREVIATION],  # author permits only the abbreviation
        )
        self.museum.register_consent(consent)
        # Manuscript and consent are both correct, but the gallery only accepts
        # full names, so the order cannot bind there.
        with self.assertRaises(BindingError):
            self.order(
                "ord-jia-full",
                SCHEME_EARLY,
                art,
                consent,
                shift,
                "gallery-fullname-only",
                [1],
            )


class VersionAndShiftBindingTests(MuseumFixture):
    def _jia_consent(self, art, shift, consent_id="c-jia"):
        consent = self.consent(
            art,
            shift,
            consent_id=consent_id,
            paragraphs=[{"index": 1, "scope": PUBLIC_AFTER_SHIFT}],
            allowed=[ABBREVIATION],
        )
        self.museum.register_consent(consent)
        return consent

    def test_identical_prose_new_version_does_not_inherit_consent(self):
        v1 = self.manuscript("p-jia", "m-jia", "V", JIA_BODY)
        self.museum.receive_release(v1)
        shift = self.shift()
        self._jia_consent(v1, shift)

        # Same manuscript_id and byte-identical body, but a different version.
        v2 = self.manuscript("p-jia", "m-jia", "V2", JIA_BODY, generation=2)
        self.museum.receive_release(v2)
        self.assertNotEqual(v1["digest"], v2["digest"])
        with self.assertRaises(BindingError):
            self.museum.place_order(
                order_id="ord-v2",
                scheme=SCHEME_EARLY,
                manuscript_digest=v2["digest"],
                consent_id="c-jia",
                shift=shift,
                gallery_id="gallery-standard",
                paragraphs=[1],
            )

    def test_new_occurrence_of_same_named_shift_does_not_inherit_consent(self):
        art = self.manuscript("p-jia", "m-jia", "V", JIA_BODY)
        self.museum.receive_release(art)
        shift1 = self.shift(occurrence="2026-11-27/night#1")
        self._jia_consent(art, shift1)

        shift2 = self.shift(occurrence="2026-11-27/night#2")  # same date + name
        with self.assertRaises(BindingError):
            self.museum.place_order(
                order_id="ord-occ2",
                scheme=SCHEME_EARLY,
                manuscript_digest=art["digest"],
                consent_id="c-jia",
                shift=shift2,
                gallery_id="gallery-standard",
                paragraphs=[1],
            )


class IdentityCollisionTests(MuseumFixture):
    def test_swapping_in_same_abbreviation_author_consent_cannot_show_jia(self):
        jia = self.manuscript("p-jia", "m-jia", "V", JIA_BODY)
        self.museum.receive_release(jia)
        shift = self.shift()
        jia_consent = self.consent(
            jia,
            shift,
            consent_id="c-jia",
            paragraphs=[{"index": 1, "scope": PUBLIC_AFTER_SHIFT}],
            allowed=[ABBREVIATION],
        )
        self.museum.register_consent(jia_consent)

        # Yi shares the abbreviation "AA" and has their own valid consent.
        yi = self.manuscript("p-yi", "m-yi", "V", YI_BODY)
        self.museum.receive_release(yi)
        yi_consent = self.consent(
            yi,
            shift,
            consent_id="c-yi",
            paragraphs=[{"index": 1, "scope": PUBLIC_AFTER_SHIFT}],
            allowed=[ABBREVIATION],
        )
        self.museum.register_consent(yi_consent)

        # Trying to use Yi's approval to exhibit Jia's manuscript is refused
        # even though both signatures would read "AA".
        with self.assertRaises(BindingError):
            self.museum.place_order(
                order_id="ord-swap",
                scheme=SCHEME_EARLY,
                manuscript_digest=jia["digest"],
                consent_id="c-yi",
                shift=shift,
                gallery_id="gallery-standard",
                paragraphs=[1],
            )

    def test_forged_consent_claiming_jia_but_signed_by_yi_is_rejected(self):
        jia = self.manuscript("p-jia", "m-jia", "V", JIA_BODY)
        self.museum.receive_release(jia)
        shift = self.shift()
        # Build a consent that *claims* Jia's identity but is sealed with Yi's
        # key.  The verifier must use Jia's key and reject it.
        forged_payload = {
            "schema": "duty-tape.museum-consent/v1",
            "consent_id": "c-forged",
            "author": {"person_id": "p-jia", "name": "Jia Author", "abbr": "AA"},
            "manuscript_id": "m-jia",
            "version": "V",
            "manuscript_digest": jia["digest"],
            "shift": shift,
            "paragraphs": [{"index": 1, "scope": PUBLIC_AFTER_SHIFT}],
            "allowed_signatures": [ABBREVIATION],
            "issued_at": NOW,
            "valid_until": None,
        }
        forged = self.yi_signer.seal(forged_payload)
        with self.assertRaises(ConsentError):
            self.museum.register_consent(forged)


class ContactLossAndStopOrderTests(MuseumFixture):
    def _make(self, person, mid, body, price_paragraphs):
        art = self.manuscript(person, mid, "V", body)
        self.museum.receive_release(art)
        consent = self.consent(
            art,
            price_paragraphs,
            consent_id=f"c-{mid}",
            paragraphs=[{"index": 1, "scope": PUBLIC_AFTER_SHIFT}],
            allowed=[ABBREVIATION],
            valid_until=NIGHT_END,
        )
        self.museum.register_consent(consent)
        return art, consent

    def test_early_custody_opens_but_last_minute_stop_order_prevents_page(self):
        shift = self.shift(date="2026-11-28", occurrence="2026-11-28/night#1")

        # Order E: sealed/entrusted early (offline agreement already signed).
        early_art, early_consent = self._make("p-jia", "m-early", JIA_BODY, shift)
        self.order("ord-early", SCHEME_EARLY, early_art, early_consent, shift, "gallery-standard", [1])
        self.museum.submit_order("ord-early")  # handed over before contact loss

        # Order L: last-minute, still holding the stop right; not yet handed over.
        late_art, late_consent = self._make("p-yi", "m-late", YI_BODY, shift)
        self.order("ord-late", SCHEME_LAST_MINUTE, late_art, late_consent, shift, "gallery-standard", [1])

        # Contact is then lost and a stop order reaches the museum.
        stop_early = self.museum.record_stop_order(
            order_id="ord-early", reason="authority halt", issued_at=NOW
        )
        stop_late = self.museum.record_stop_order(
            order_id="ord-late", reason="authority halt", issued_at=NOW
        )
        self.assertFalse(stop_early["effective"])  # already inside the box
        self.assertTrue(stop_early["box_already_holds"])
        self.assertTrue(stop_late["effective"])  # never handed over

        # The stopped last-minute order cannot be submitted afterwards.
        with self.assertRaises(SlotUnavailable):
            self.museum.submit_order("ord-late")

        pages = self.museum.open_due(NIGHT_END)
        self.assertEqual([p["order_id"] for p in pages], ["ord-early"])
        # Only the already-entrusted early order produced a visitor page.
        self.assertEqual(
            [p["order_id"] for p in self.museum.visitor_page(shift["occurrence"])],
            ["ord-early"],
        )

    def test_after_recontact_author_is_told_which_galleries_published(self):
        shift = self.shift(date="2026-11-28", occurrence="2026-11-28/night#1")
        early_art, early_consent = self._make("p-jia", "m-early", JIA_BODY, shift)
        self.order("ord-early", SCHEME_EARLY, early_art, early_consent, shift, "gallery-standard", [1])
        self.museum.submit_order("ord-early")

        late_art, late_consent = self._make("p-yi", "m-late", YI_BODY, shift)
        self.order("ord-late", SCHEME_LAST_MINUTE, late_art, late_consent, shift, "gallery-standard", [1])
        self.museum.record_stop_order(order_id="ord-late", reason="halt", issued_at=NOW)

        self.museum.open_due(NIGHT_END)

        jia_report = self.museum.explain_to_author("p-jia")
        yi_report = self.museum.explain_to_author("p-yi")
        self.assertEqual(jia_report["count"], 1)
        self.assertEqual(jia_report["slots"][0]["gallery_id"], "gallery-standard")
        self.assertEqual(jia_report["slots"][0]["paragraphs"], [1])
        self.assertEqual(yi_report["count"], 0)


class RebootAndSlotTests(MuseumFixture):
    def _approved(self, person, mid, body, shift):
        art = self.manuscript(person, mid, "V", body)
        self.museum.receive_release(art)
        consent = self.consent(
            art,
            shift,
            consent_id=f"c-{mid}",
            paragraphs=[{"index": 1, "scope": PUBLIC_AFTER_SHIFT}],
            allowed=[ABBREVIATION],
        )
        self.museum.register_consent(consent)
        return art, consent

    def test_unresolved_handover_blocks_second_order_and_is_not_retractable(self):
        shift = self.shift(date="2026-11-29", occurrence="2026-11-29/night#1")
        a_art, a_consent = self._approved("p-jia", "m-a", JIA_BODY, shift)
        b_art, b_consent = self._approved("p-yi", "m-b", YI_BODY, shift)
        self.order("ord-a", SCHEME_EARLY, a_art, a_consent, shift, "gallery-standard", [1])
        self.order("ord-b", SCHEME_EARLY, b_art, b_consent, shift, "gallery-standard", [1])

        # A is handed over; the box received it but the museum is rebooted
        # before it records the acknowledgement.  Local marker stays "sent".
        sub_a = self.museum.submit_order("ord-a", ack_lost=True)
        self.assertEqual(sub_a["status"], "sent")
        self.assertIsNotNone(self.museum.box.ack_for(sub_a["submission_id"]))

        # Real reboot: rebuild both components from disk.
        self.museum = self.open_museum()
        self.assertEqual(self.museum.get_submission(sub_a["submission_id"])["status"], "sent")

        # The same single slot may not be granted to B while A is unverified.
        with self.assertRaises(SlotUnclear):
            self.museum.submit_order("ord-b")

        # A copy the box may hold is not treated as retractable.
        self.assertFalse(self.museum.is_retractable(sub_a["submission_id"]))

    def test_box_received_variation_author_a_published_author_b_blocked(self):
        shift = self.shift(date="2026-11-29", occurrence="2026-11-29/night#1")
        a_art, a_consent = self._approved("p-jia", "m-a", JIA_BODY, shift)
        b_art, b_consent = self._approved("p-yi", "m-b", YI_BODY, shift)
        self.order("ord-a", SCHEME_EARLY, a_art, a_consent, shift, "gallery-standard", [1])
        self.order("ord-b", SCHEME_EARLY, b_art, b_consent, shift, "gallery-standard", [1])

        sub_a = self.museum.submit_order("ord-a", ack_lost=True)
        self.museum = self.open_museum()  # reboot

        # Reconcile against the box's own acknowledgement log: box received.
        resolved = self.museum.reconcile(sub_a["submission_id"])
        self.assertEqual(resolved["status"], "received")
        self.assertFalse(self.museum.is_retractable(sub_a["submission_id"]))
        self.assertIn(sub_a["submission_id"], self.museum.slot_status()["occupied"])

        # The slot is now provably occupied, so B still cannot be granted.
        with self.assertRaises(SlotUnavailable):
            self.museum.submit_order("ord-b")

        pages = self.museum.open_due(NIGHT_END)
        self.assertEqual([p["order_id"] for p in pages], ["ord-a"])

        self.assertEqual(self.museum.explain_to_author("p-jia")["count"], 1)
        self.assertEqual(self.museum.explain_to_author("p-yi")["count"], 0)
        self.assertEqual(
            [p["order_id"] for p in self.museum.visitor_page(shift["occurrence"])],
            ["ord-a"],
        )

    def test_box_not_received_variation_frees_slot_for_author_b(self):
        shift = self.shift(date="2026-11-29", occurrence="2026-11-29/night#1")
        a_art, a_consent = self._approved("p-jia", "m-a", JIA_BODY, shift)
        b_art, b_consent = self._approved("p-yi", "m-b", YI_BODY, shift)
        self.order("ord-a", SCHEME_EARLY, a_art, a_consent, shift, "gallery-standard", [1])
        self.order("ord-b", SCHEME_EARLY, b_art, b_consent, shift, "gallery-standard", [1])

        # A's hand-over never actually reached the box; the local marker still
        # says "sent" and must be treated as unclear until reconciled.
        sub_a = self.museum.submit_order("ord-a", deliver=False)
        self.assertEqual(sub_a["status"], "sent")
        self.assertIsNone(self.museum.box.ack_for(sub_a["submission_id"]))
        self.museum = self.open_museum()  # reboot

        with self.assertRaises(SlotUnclear):
            self.museum.submit_order("ord-b")

        # Reconcile against the box log: no acknowledgement => not received.
        resolved = self.museum.reconcile(sub_a["submission_id"])
        self.assertEqual(resolved["status"], "not_received")
        self.assertTrue(self.museum.is_retractable(sub_a["submission_id"]))

        # The slot is now provably free, so B can be handed over and opens.
        sub_b = self.museum.submit_order("ord-b")
        self.assertEqual(sub_b["status"], "received")

        pages = self.museum.open_due(NIGHT_END)
        self.assertEqual([p["order_id"] for p in pages], ["ord-b"])

        self.assertEqual(self.museum.explain_to_author("p-jia")["count"], 0)
        self.assertEqual(self.museum.explain_to_author("p-yi")["count"], 1)
        self.assertEqual(
            [p["order_id"] for p in self.museum.visitor_page(shift["occurrence"])],
            ["ord-b"],
        )


class PublicCatalogDurabilityTests(MuseumFixture):
    def test_restart_keeps_exhibited_page_and_redaction_cannot_erase_it(self):
        art = self.manuscript("p-jia", "m-jia", "V", JIA_BODY)
        self.museum.receive_release(art)
        shift = self.shift()
        consent = self.consent(
            art,
            shift,
            consent_id="c-jia",
            paragraphs=[{"index": 1, "scope": PUBLIC_AFTER_SHIFT}],
            allowed=[ABBREVIATION],
        )
        self.museum.register_consent(consent)
        self.order("ord-jia", SCHEME_EARLY, art, consent, shift, "gallery-standard", [1])
        self.museum.submit_order("ord-jia")
        self.museum.open_due(NIGHT_END)
        page_id = self.museum.visitor_page(shift["occurrence"])[0]["page_id"]

        # Reopen the whole museum; the visitor catalog still serves the page.
        self.museum = self.open_museum()
        self.assertEqual(
            [p["page_id"] for p in self.museum.visitor_page(shift["occurrence"])],
            [page_id],
        )
        self.assertTrue(self.museum.ledger.verify()["valid"])

        # A later redaction notice cannot rewrite history into "never shown".
        result = self.museum.request_redaction(page_id, reason="contributor request")
        self.assertTrue(result["page_still_public"])
        self.assertEqual(len(self.museum.visitor_page(shift["occurrence"])), 1)
        self.museum = self.open_museum()
        self.assertEqual(len(self.museum.visitor_page(shift["occurrence"])), 1)


class EdgeCaseTests(MuseumFixture):
    def test_last_minute_consent_expired_before_submission_is_blocked(self):
        art = self.manuscript("p-jia", "m-jia", "V", JIA_BODY)
        self.museum.receive_release(art)
        shift = self.shift()
        consent = self.consent(
            art,
            shift,
            consent_id="c-jia",
            paragraphs=[{"index": 1, "scope": PUBLIC_AFTER_SHIFT}],
            allowed=[ABBREVIATION],
            valid_until=NOW,  # already expiring at NOW
        )
        self.museum.register_consent(consent)
        self.order(
            "ord-late", SCHEME_LAST_MINUTE, art, consent, shift, "gallery-standard", [1]
        )
        # Signing/placing is allowed, but hand-over after expiry must fail and
        # must not claim the slot.
        with self.assertRaises(BindingError):
            self.museum.submit_order("ord-late", at="2026-11-27T09:00:00+00:00")
        self.assertEqual(self.museum.slot_status()["remaining_verified"], 1)

    def test_display_machine_cannot_order_a_release_it_did_not_receive(self):
        art = self.manuscript("p-jia", "m-jia", "V", JIA_BODY)
        # Deliberately NOT received by this display machine.
        shift = self.shift()
        # The display machine cannot even mint a consent bound to a release it
        # never actually received.
        with self.assertRaises(ConsentError):
            self.museum.make_consent(
                consent_id="c2",
                author_person_id="p-jia",
                manuscript_digest=art["digest"],
                shift=shift,
                paragraphs=[{"index": 1, "scope": PUBLIC_AFTER_SHIFT}],
                allowed_signatures=[ABBREVIATION],
                issued_at=NOW,
                signer=self.jia_signer,
            )
        self.assertEqual(self.museum.get_release(art["digest"]), None)

    def test_public_catalog_is_a_shared_file_readable_after_museum_loss(self):
        art = self.manuscript("p-jia", "m-jia", "V", JIA_BODY)
        self.museum.receive_release(art)
        shift = self.shift()
        consent = self.consent(
            art,
            shift,
            consent_id="c-jia",
            paragraphs=[{"index": 1, "scope": PUBLIC_AFTER_SHIFT}],
            allowed=[ABBREVIATION],
        )
        self.museum.register_consent(consent)
        self.order("ord-jia", SCHEME_EARLY, art, consent, shift, "gallery-standard", [1])
        self.museum.submit_order("ord-jia")
        self.museum.open_due(NIGHT_END)

        # Read the page straight from the public directory, without the museum
        # object at all, simulating an unrelated visitor terminal.
        files = list((self.public / "pages").glob("*.json"))
        self.assertEqual(len(files), 1)
        page = json.loads(files[0].read_text())
        self.assertEqual(page["occurrence"], shift["occurrence"])
        self.assertEqual([p["index"] for p in page["paragraphs"]], [1])
        self.assertEqual(page["manuscript_digest"], art["digest"])

    def test_stop_order_cannot_recall_entrusted_page(self):
        art = self.manuscript("p-jia", "m-jia", "V", JIA_BODY)
        self.museum.receive_release(art)
        shift = self.shift()
        consent = self.consent(
            art,
            shift,
            consent_id="c-jia",
            paragraphs=[{"index": 1, "scope": PUBLIC_AFTER_SHIFT}],
            allowed=[ABBREVIATION],
        )
        self.museum.register_consent(consent)
        self.order("ord-jia", SCHEME_EARLY, art, consent, shift, "gallery-standard", [1])
        sub = self.museum.submit_order("ord-jia")

        stop = self.museum.record_stop_order(
            order_id="ord-jia", reason="authority halt", issued_at=NOW
        )
        self.assertFalse(stop["effective"])
        self.assertFalse(self.museum.is_retractable(sub["submission_id"]))

        pages = self.museum.open_due(NIGHT_END)
        self.assertEqual([p["order_id"] for p in pages], ["ord-jia"])

    def test_tampered_release_is_rejected(self):
        art = self.manuscript("p-jia", "m-jia", "V", JIA_BODY)
        art["body"] = art["body"].replace("second", "SECOND")
        with self.assertRaises(Exception):
            self.museum.receive_release(art)

    def test_release_can_arrive_as_a_sealed_tape(self):
        from duty_tape.protocol import write_tape

        art = self.manuscript("p-jia", "m-jia", "V", JIA_BODY)
        tape = self.base / "release.jsonl"
        write_tape(tape, [art])
        got = self.museum.receive_tape(tape)
        self.assertEqual([g["digest"] for g in got], [art["digest"]])
        self.assertEqual(self.museum.get_release(art["digest"])["body"], art["body"])

    def test_ledger_hash_chain_verifies_after_operations(self):
        art = self.manuscript("p-jia", "m-jia", "V", JIA_BODY)
        self.museum.receive_release(art)
        shift = self.shift()
        consent = self.consent(
            art, shift, consent_id="c-jia",
            paragraphs=[{"index": 1, "scope": PUBLIC_AFTER_SHIFT}],
            allowed=[ABBREVIATION],
        )
        self.museum.register_consent(consent)
        self.order("ord-jia", SCHEME_EARLY, art, consent, shift, "gallery-standard", [1])
        self.museum.submit_order("ord-jia")
        self.museum.open_due(NIGHT_END)
        self.assertTrue(self.museum.ledger.verify()["valid"])
        self.assertGreater(self.museum.ledger.verify()["events"], 3)


class MuseumCliSmokeTest(MuseumFixture):
    def _run(self, root, *args):
        base = [sys.executable, "-m", "duty_tape", "--root", str(root)]
        proc = subprocess.run(
            base + list(args),
            cwd=str(Path(__file__).resolve().parents[1]),
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        return json.loads(proc.stdout)

    def test_cli_baseline_flow(self):
        art = self.manuscript("p-jia", "m-jia", "V", JIA_BODY)
        self.museum.receive_release(art)  # only to mint the signed consent
        contacts = self.contacts
        duty = self.duty
        shift = self.shift()
        # The CLI museum has no per-person signer map, so use the trusted
        # default sealer for this consent.
        consent = self.museum.make_consent(
            consent_id="c-jia",
            author_person_id="p-jia",
            manuscript_digest=art["digest"],
            shift=shift,
            paragraphs=[
                {"index": 0, "scope": PERMANENT_INTERNAL},
                {"index": 1, "scope": PUBLIC_AFTER_SHIFT},
            ],
            allowed_signatures=[ABBREVIATION],
            issued_at=NOW,
            signer=self.sealer,
        )
        paths = {}
        for name, obj in (
            ("contacts", contacts),
            ("duty", duty),
            ("release", art),
            ("consent", consent),
            ("shift", shift),
        ):
            p = self.base / f"{name}.json"
            p.write_text(json.dumps(obj), encoding="utf-8")
            paths[name] = p

        root = self.base / "cli-state"
        self._run(root, "museum", "install-schedule",
                  "--contacts", str(paths["contacts"]), "--duty", str(paths["duty"]))
        self._run(root, "museum", "register-gallery", "--gallery-id", "g",
                  "--signature-policy", "abbreviation")
        self._run(root, "museum", "receive-release", "--release", str(paths["release"]))
        self._run(root, "museum", "register-consent", "--consent", str(paths["consent"]))
        self._run(root, "museum", "place-order", "--order-id", "o1",
                  "--scheme", SCHEME_EARLY, "--manuscript-digest", art["digest"],
                  "--consent-id", "c-jia", "--shift", str(paths["shift"]),
                  "--gallery-id", "g", "--paragraph", "1")
        self._run(root, "museum", "submit", "--order-id", "o1")
        self._run(root, "museum", "open", "--now", NIGHT_END)
        visitor = self._run(root, "museum", "visitor", "--occurrence", shift["occurrence"])
        self.assertEqual([p["index"] for p in visitor[0]["paragraphs"]], [1])
        author = self._run(root, "museum", "author", "--person-id", "p-jia")
        self.assertEqual(author["count"], 1)


if __name__ == "__main__":
    unittest.main()
