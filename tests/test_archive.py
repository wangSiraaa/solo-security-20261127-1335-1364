from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from duty_tape.archive import (
    AccessDenied,
    ArchiveVault,
    DispositionAuthority,
    ItemUnavailable,
    ProvenanceService,
    StatementError,
    UnknownItem,
)
from duty_tape.archive.issuer import ExcerptRef, Mandate, PageRef, page_digest
from duty_tape.sealer import TestSealer

# Fixed timeline: ordinary retention for the expired page ends 2026-11-30.
TODAY = "2026-11-29"
ISSUED = "2026-11-29T08:00:00+00:00"
MORNING = "2026-11-29T09:00:00+00:00"
AFTERNOON = "2026-11-29T14:00:00+00:00"

BOOK = "duty-book-2026-11"

# 甲 (Jia): lawfully due for ordinary disposal. 乙 (Yi): long-term mandate.
JIA_CONTENT = "date,shift,person_id,locker_id\n2026-11-20,day,p1,L1\n"
YI_CONTENT = "date,shift,person_id,locker_id\n2026-11-20,night,p2,L2\n"

JIA_REF = PageRef(book=BOOK, page=7, shift="day", owner="jia", generation=2)
YI_REF = PageRef(book=BOOK, page=8, shift="night", owner="yi", generation=2)

JIA_DIGEST = page_digest(JIA_REF, JIA_CONTENT)
YI_DIGEST = page_digest(YI_REF, YI_CONTENT)

# A same page/shift, different owner/generation material: distinct identity.
JIA_OLD_REF = PageRef(book=BOOK, page=7, shift="day", owner="jia", generation=1)
JIA_OLD_DIGEST = page_digest(JIA_OLD_REF, "date,shift,person_id,locker_id\n2025-11-20,day,p0,L9\n")

EXCERPT_BODY = "longitudinal comparison of page 7 (jia) and page 8 (yi)\n"


class ArchiveTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.sealer = TestSealer()
        self.authority = DispositionAuthority(self.sealer)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ------------------------------------------------------------------ helpers

    def vault(self, service: ProvenanceService = ProvenanceService.INDEPENDENT_CERTIFICATE) -> ArchiveVault:
        root = self.base / f"vault-{service.value}"
        return ArchiveVault(root, service=service, sealer=self.sealer, clock=lambda: ISSUED)

    def statement(
        self,
        *,
        statement_id: str = "S-1",
        with_mandate: bool = True,
        jia_expiry: str = "2026-11-28",
        yi_expiry: str = "2027-12-31",
        retain_after: str = "2026-11-29",
        extra_pages: list | None = None,
        include_excerpt: bool = True,
    ):
        pages = [
            {"ref": JIA_REF, "content": JIA_CONTENT, "ordinary_expires_at": jia_expiry},
            {"ref": YI_REF, "content": YI_CONTENT, "ordinary_expires_at": yi_expiry},
        ]
        if extra_pages:
            pages.extend(extra_pages)

        excerpts = []
        if include_excerpt:
            excerpts.append(
                ExcerptRef(
                    excerpt_id="EX-longitudinal",
                    digest="sha256:excerpt-longitudinal",
                    sources=[JIA_REF, YI_REF],
                    source_digests=[JIA_DIGEST, YI_DIGEST],
                    purpose="longitudinal comparison",
                )
            )

        mandates = []
        if with_mandate:
            mandates.append(
                Mandate(
                    mandate_id="M-YI-LONG",
                    digest=YI_DIGEST,
                    custodian="yi-successor-team",
                    issued_at=ISSUED,
                    expires_at="2030-01-01",
                    note="long-term retention commissioned by yi",
                )
            )
        st = self.authority.build_statement(
            statement_id=statement_id,
            issued_at=ISSUED,
            retain_after=retain_after,
            pages=pages,
            excerpts=excerpts,
            mandates=mandates,
        )
        return st

    def accession_batch(self, vault: ArchiveVault, statement_id: str = "S-1", *, accession_id: str = "ACC-1"):
        items = [
            {
                "local_id": "item-jia",
                "digest": JIA_DIGEST,
                "ref": JIA_REF.to_obj(),
                "content": JIA_CONTENT,
                "kind": "page",
            },
            {
                "local_id": "item-yi",
                "digest": YI_DIGEST,
                "ref": YI_REF.to_obj(),
                "content": YI_CONTENT,
                "kind": "page",
            },
            {
                "local_id": "item-excerpt",
                "digest": "sha256:excerpt-longitudinal",
                "ref": {"book": BOOK, "page": 0, "shift": "audit", "owner": "auditor", "generation": 1},
                "content": EXCERPT_BODY,
                "kind": "excerpt",
                "excerpt_of": [JIA_DIGEST, YI_DIGEST],
            },
        ]
        return vault.accession(accession_id, items, statement_id=statement_id)


class StatementTests(ArchiveTestCase):
    def test_statement_is_sealed_and_tamper_detected(self):
        st = self.statement()
        body = self.authority.verify_statement(st)
        self.assertEqual(body["statement_id"], "S-1")
        self.assertEqual(len(body["pages"]), 2)

        tampered = json.loads(json.dumps(st))
        tampered["body"]["retain_after"] = "2099-01-01"
        with self.assertRaises(StatementError):
            self.authority.verify_statement(tampered)

    def test_excerpt_cannot_reference_unknown_page(self):
        bad = ExcerptRef(
            excerpt_id="EX-bad",
            digest="sha256:x",
            sources=[JIA_OLD_REF],
            source_digests=[JIA_OLD_DIGEST],
        )
        with self.assertRaises(StatementError):
            self.authority.build_statement(
                statement_id="S-bad",
                issued_at=ISSUED,
                retain_after=TODAY,
                pages=[
                    {"ref": JIA_REF, "content": JIA_CONTENT, "ordinary_expires_at": "2026-11-28"},
                ],
                excerpts=[bad],
            )

    def test_same_locator_other_generation_is_distinct_digest(self):
        self.assertNotEqual(JIA_DIGEST, JIA_OLD_DIGEST)


class IndependentCertificateServiceTests(ArchiveTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.vault = self.vault(ProvenanceService.INDEPENDENT_CERTIFICATE)
        self.st = self.statement()
        self.vault.consume_statement(self.st)
        # Archive independently learns yi's mandate is in force.
        self.vault.register_mandate(
            Mandate("M-YI-LONG", YI_DIGEST, "yi-successor-team", ISSUED, "2030-01-01"),
            source_statement="S-1",
        )
        self.accession_batch(self.vault)

    def test_accession_reverse_lookup_and_digest_lookup(self):
        items = self.vault.items_for_accession("ACC-1")
        self.assertEqual({i["local_id"] for i in items}, {"item-jia", "item-yi", "item-excerpt"})
        # Whole-table digest is recorded at intake and remains queryable even
        # after later destruction (the tombstone keeps the digest).
        self.assertTrue(self.vault.get_item("item-jia")["body_sha256"].startswith("sha256:"))

    def test_disposal_removes_jia_keeps_yi_and_certifies_truthfully(self):
        cert = self.vault.dispose(
            statement_id="S-1",
            accession_id="ACC-1",
            order_digests=[JIA_DIGEST, YI_DIGEST],
            today=TODAY,
        )
        body = cert["body"]
        destroyed = [p["digest"] for p in body["destroyed"]]
        retained = [p["digest"] for p in body["retained"]]
        self.assertIn(JIA_DIGEST, destroyed)
        self.assertIn(YI_DIGEST, retained)

        # Jia is physically gone: normal reads fail and no content survives.
        with self.assertRaises(ItemUnavailable):
            self.vault.read_item("item-jia")
        tombstone = self.vault.get_item("item-jia")
        self.assertEqual(tombstone["state"], "destroyed")
        self.assertNotIn("content", tombstone)

        # Yi keeps a verifiable source and stays readable by its successor.
        yi = self.vault.read_item("item-yi", role="successor", owner="yi")
        self.assertEqual(yi["state"], "held")
        self.assertTrue(self.vault.active_mandates_for(YI_DIGEST, today=TODAY))

        # The certificate explicitly names the local item actually handled and
        # the excerpt affected.
        self.assertEqual(body["destroyed"][0]["local_ids"], ["item-jia"])
        affected = {e["local_id"] for e in body["affected_excerpts"]}
        self.assertIn("item-excerpt", affected)
        self.vault.verify_history()

    def test_successor_cannot_read_jia(self):
        self.vault.dispose(statement_id="S-1", accession_id="ACC-1", order_digests=[JIA_DIGEST], today=TODAY)
        # Even before destruction a yi successor is denied jia's page.
        with self.assertRaises(AccessDenied):
            self.vault.read_item("item-yi", role="successor", owner="jia")

    def test_independent_certificate_cannot_restore_jia(self):
        excerpt_item = self.vault.get_item("item-excerpt")
        cert = self.vault.issue_independent_certificate(
            "CERT-1",
            excerpt_item=excerpt_item,
            statement_id="S-1",
            allowed_owner="yi",
            page_refs=[JIA_REF, YI_REF],
        )
        cbody = self.vault.verify_certificate("CERT-1")
        visible_owners = {p["ref"]["owner"] for p in cbody["visible_pages"]}
        self.assertEqual(visible_owners, {"yi"})
        redacted = cbody["redacted_pages"]
        self.assertEqual(len(redacted), 1)
        self.assertEqual(redacted[0]["digest"], JIA_DIGEST)
        # Redacted entry has no body and no owner-identifying content beyond locator.
        self.assertNotIn("body_sha256", redacted[0])
        self.assertTrue(redacted[0]["redacted_owner"])
        self.assertEqual(cbody["pairing_order"][0]["page"], JIA_REF.page)

        # After jia is destroyed, yi's successor can still verify yi provenance
        # via the certificate, but nothing in it reconstructs jia.
        self.vault.dispose(statement_id="S-1", accession_id="ACC-1", order_digests=[JIA_DIGEST], today=TODAY)
        again = self.vault.verify_certificate("CERT-1")
        yi_visible = again["visible_pages"][0]
        self.assertEqual(yi_visible["digest"], YI_DIGEST)
        with self.assertRaises(ItemUnavailable):
            self.vault.read_item("item-jia")


class RestrictedVaultServiceTests(ArchiveTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.vault = self.vault(ProvenanceService.RESTRICTED_VAULT)
        self.st = self.statement()
        self.vault.consume_statement(self.st)
        self.vault.register_mandate(
            Mandate("M-YI-LONG", YI_DIGEST, "yi-successor-team", ISSUED, "2030-01-01"),
            source_statement="S-1",
        )
        self.accession_batch(self.vault)

    def test_notary_whole_volume_then_destruction_breaks_seal(self):
        seal = self.vault.seal_restricted_volume(
            "SEAL-1",
            local_ids=["item-jia", "item-yi", "item-excerpt"],
            statement_id="S-1",
        )
        # Ordinary lending entry is closed for vaulted material.
        with self.assertRaises(ItemUnavailable):
            self.vault.read_item("item-jia", role="public")

        # Morning: an authorized notary can witness the whole pairing order.
        witness = self.vault.notary_inspect(
            "SEAL-1",
            witness="notary-morning",
            authorized_at="2026-11-29T08:00:00+00:00",
            authorization_expires_at="2026-11-29T12:00:00+00:00",
            now=MORNING,
        )
        self.assertEqual(witness["pairing_order"], ["item-jia", "item-yi", "item-excerpt"])
        self.assertEqual(witness["whole_digest"], seal["whole_digest"])

        # Outside the authorization window the same notary is refused.
        with self.assertRaises(AccessDenied):
            self.vault.notary_inspect(
                "SEAL-1",
                witness="notary-late",
                authorized_at="2026-11-29T08:00:00+00:00",
                authorization_expires_at="2026-11-29T12:00:00+00:00",
                now=AFTERNOON,
            )

        # Afternoon: the lawful order removes jia; the seal loses standing.
        self.vault.dispose(statement_id="S-1", accession_id="ACC-1", order_digests=[JIA_DIGEST], today=TODAY)
        self.assertTrue(self.vault.restricted_seal("SEAL-1")["broken"])
        with self.assertRaises(ItemUnavailable):
            self.vault.notary_inspect(
                "SEAL-1",
                witness="notary-after",
                authorized_at="2026-11-29T12:30:00+00:00",
                authorization_expires_at="2026-11-29T18:00:00+00:00",
                now=AFTERNOON,
            )
        # Yi still has its own source and a successor may read it.
        yi = self.vault.read_item("item-yi", role="successor", owner="yi")
        self.assertEqual(yi["digest"], YI_DIGEST)

    def test_restricted_vault_rejects_independent_certificate_service(self):
        with self.assertRaises(Exception):
            self.vault.issue_independent_certificate(
                "CERT-X",
                excerpt_item=self.vault.get_item("item-excerpt"),
                statement_id="S-1",
                allowed_owner="yi",
                page_refs=[JIA_REF, YI_REF],
            )


class CopiesAndUnknownTests(ArchiveTestCase):
    def test_same_digest_copies_treated_by_actual_deposit(self):
        vault = self.vault()
        vault.consume_statement(self.statement())
        vault.register_mandate(Mandate("M-YI-LONG", YI_DIGEST, "yi-team", ISSUED, "2030-01-01"))
        # Two separately deposited copies of jia in two accessions.
        vault.accession(
            "ACC-A",
            [
                {"local_id": "jia-a", "digest": JIA_DIGEST, "ref": JIA_REF.to_obj(),
                 "content": JIA_CONTENT, "kind": "page"},
            ],
            statement_id="S-1",
        )
        vault.accession(
            "ACC-B",
            [
                {"local_id": "jia-b", "digest": JIA_DIGEST, "ref": JIA_REF.to_obj(),
                 "content": JIA_CONTENT, "kind": "page"},
            ],
            statement_id="S-1",
        )
        self.assertEqual(len(vault.copies_of(JIA_DIGEST)), 2)
        # Dispose only the first accession; the second copy retains a basis.
        cert = vault.dispose(statement_id="S-1", accession_id="ACC-A", order_digests=[JIA_DIGEST], today=TODAY)
        self.assertEqual(cert["body"]["destroyed"][0]["local_ids"], ["jia-a"])
        retained = cert["body"]["retained_copies"]
        self.assertEqual([c["local_id"] for c in retained], ["jia-b"])
        self.assertEqual(vault.get_item("jia-b")["state"], "held")

    def test_never_deposited_item_is_only_unknown(self):
        vault = self.vault()
        vault.consume_statement(self.statement())
        vault.register_mandate(Mandate("M-YI-LONG", YI_DIGEST, "yi-team", ISSUED, "2030-01-01"))
        vault.accession(
            "ACC-1",
            [{"local_id": "item-yi", "digest": YI_DIGEST, "ref": YI_REF.to_obj(),
              "content": YI_CONTENT, "kind": "page"}],
            statement_id="S-1",
        )
        cert = vault.dispose(statement_id="S-1", accession_id="ACC-1", order_digests=[JIA_DIGEST], today=TODAY)
        self.assertEqual(cert["body"]["unknown"][0]["digest"], JIA_DIGEST)
        # The certificate must not claim a removal that never happened.
        self.assertEqual(cert["body"]["destroyed"], [])
        with self.assertRaises(UnknownItem):
            vault.get_item("item-jia")

    def test_physical_item_not_in_statement_is_quarantined_custodian_only(self):
        vault = self.vault()
        # Statement only knows yi, but the accession physically contains jia too.
        st = self.authority.build_statement(
            statement_id="S-partial",
            issued_at=ISSUED,
            retain_after=TODAY,
            pages=[{"ref": YI_REF, "content": YI_CONTENT, "ordinary_expires_at": "2027-12-31"}],
        )
        vault.consume_statement(st)
        vault.accession(
            "ACC-1",
            [
                {"local_id": "item-jia", "digest": JIA_DIGEST, "ref": JIA_REF.to_obj(),
                 "content": JIA_CONTENT, "kind": "page"},
                {"local_id": "item-yi", "digest": YI_DIGEST, "ref": YI_REF.to_obj(),
                 "content": YI_CONTENT, "kind": "page"},
            ],
            statement_id="S-partial",
        )
        cert = vault.dispose(statement_id="S-partial", accession_id="ACC-1",
                             order_digests=[JIA_DIGEST, YI_DIGEST], today=TODAY)
        self.assertEqual(cert["body"]["quarantined"][0]["digest"], JIA_DIGEST)
        self.assertEqual(vault.get_item("item-jia")["state"], "quarantined")
        # Pending-dismantling area is custodian-only; normal and successor reads fail.
        with self.assertRaises(AccessDenied):
            vault.read_item("item-jia")
        with self.assertRaises(AccessDenied):
            vault.read_item("item-jia", role="successor", owner="jia")
        # The custodian can still retrieve it.
        self.assertEqual(vault.read_item("item-jia", role="custodian")["state"], "quarantined")
        self.assertTrue((vault.quarantine / "ACC-1" / "item-jia.json").exists())
        # Yi, known and not due, is retained normally.
        self.assertEqual(cert["body"]["retained"][0]["digest"], YI_DIGEST)

    def test_ordinary_detachable_page_disposed_by_either_route_stays_absent(self):        # A plain page with no mandate is destroyed via the independent route;
        # the content must remain non-readable afterwards.
        vault = self.vault()
        st = self.statement(with_mandate=False, include_excerpt=False)
        vault.consume_statement(st)
        vault.accession(
            "ACC-1",
            [{"local_id": "p", "digest": JIA_DIGEST, "ref": JIA_REF.to_obj(),
              "content": JIA_CONTENT, "kind": "page"}],
            statement_id="S-1",
        )
        vault.dispose(statement_id="S-1", accession_id="ACC-1", order_digests=[JIA_DIGEST], today=TODAY)
        with self.assertRaises(ItemUnavailable):
            vault.read_item("p")

        # Same ordinary page through the restricted route ends up absent too.
        rv = self.vault(ProvenanceService.RESTRICTED_VAULT)
        rv.consume_statement(st)
        rv.accession(
            "ACC-1",
            [{"local_id": "p", "digest": JIA_DIGEST, "ref": JIA_REF.to_obj(),
              "content": JIA_CONTENT, "kind": "page"}],
            statement_id="S-1",
        )
        rv.seal_restricted_volume("SEAL", local_ids=["p"], statement_id="S-1")
        rv.dispose(statement_id="S-1", accession_id="ACC-1", order_digests=[JIA_DIGEST], today=TODAY)
        with self.assertRaises(ItemUnavailable):
            rv.read_item("p")


class ReissueAndRereadTests(ArchiveTestCase):
    def test_new_long_term_mandate_blocks_ordinary_disposal(self):
        vault = self.vault()
        vault.consume_statement(self.statement())
        # No archive mandate registered for jia yet; it is an ordinary expiry item.
        vault.accession(
            "ACC-1",
            [{"local_id": "item-jia", "digest": JIA_DIGEST, "ref": JIA_REF.to_obj(),
              "content": JIA_CONTENT, "kind": "page"}],
            statement_id="S-1",
        )
        # Re-issue: jia now holds a fresh long-term mandate.
        new_st = self.statement(statement_id="S-2")
        # Build a statement whose mandate covers jia instead.
        new_st = self.authority.build_statement(
            statement_id="S-2",
            issued_at=ISSUED,
            retain_after=TODAY,
            pages=[
                {"ref": JIA_REF, "content": JIA_CONTENT, "ordinary_expires_at": "2026-11-28"},
            ],
            mandates=[Mandate("M-JIA-NEW", JIA_DIGEST, "jia-team", ISSUED, "2031-01-01")],
        )
        vault.consume_statement(new_st)
        vault.register_mandate(Mandate("M-JIA-NEW", JIA_DIGEST, "jia-team", ISSUED, "2031-01-01"),
                               source_statement="S-2")
        cert = vault.dispose(statement_id="S-2", accession_id="ACC-1", order_digests=[JIA_DIGEST], today=TODAY)
        # Not an ordinary disposal: the new mandate keeps it, never destroyed.
        self.assertEqual(cert["body"]["destroyed"], [])
        self.assertEqual(cert["body"]["retained"][0]["digest"], JIA_DIGEST)
        self.assertEqual(vault.get_item("item-jia")["state"], "held")

    def test_marked_not_due_cannot_be_certified_as_removed(self):
        vault = self.vault()
        # Same statement content but the target is declared not yet due.
        st = self.statement(jia_expiry="2026-12-31")
        vault.consume_statement(st)
        vault.register_mandate(Mandate("M-YI-LONG", YI_DIGEST, "yi-team", ISSUED, "2030-01-01"))
        vault.accession(
            "ACC-1",
            [{"local_id": "item-jia", "digest": JIA_DIGEST, "ref": JIA_REF.to_obj(),
              "content": JIA_CONTENT, "kind": "page"}],
            statement_id="S-1",
        )
        cert = vault.dispose(statement_id="S-1", accession_id="ACC-1", order_digests=[JIA_DIGEST], today=TODAY)
        self.assertEqual(cert["body"]["destroyed"], [])
        self.assertTrue(cert["body"]["retained"])
        # Not yet due, so the page remains a normal readable held item.
        self.assertEqual(vault.read_item("item-jia")["state"], "held")

    def test_reread_yi_via_normal_entry_with_independent_legal_excerpt(self):
        vault = self.vault()
        vault.consume_statement(self.statement())
        vault.register_mandate(Mandate("M-YI-LONG", YI_DIGEST, "yi-team", ISSUED, "2030-01-01"))
        self.accession_batch(vault)
        vault.dispose(statement_id="S-1", accession_id="ACC-1", order_digests=[JIA_DIGEST], today=TODAY)

        # Yi's independent page is still readable from the normal entry by its
        # successor; jia is gone from the same entry.
        yi = vault.read_item("item-yi", role="successor", owner="yi")
        self.assertEqual(yi["digest"], YI_DIGEST)
        with self.assertRaises(ItemUnavailable):
            vault.read_item("item-jia")

        # A separate legal excerpt that only references yi re-checks scope.
        legal = ExcerptRef(
            excerpt_id="EX-YI-ONLY",
            digest="sha256:excerpt-yi-only",
            sources=[YI_REF],
            source_digests=[YI_DIGEST],
            purpose="yi-only audit",
        )
        st2 = self.authority.build_statement(
            statement_id="S-3",
            issued_at=ISSUED,
            retain_after=TODAY,
            pages=[{"ref": YI_REF, "content": YI_CONTENT, "ordinary_expires_at": "2027-12-31"}],
            excerpts=[legal],
            mandates=[Mandate("M-YI-LONG", YI_DIGEST, "yi-team", ISSUED, "2030-01-01")],
        )
        vault.consume_statement(st2)
        vault.accession(
            "ACC-2",
            [{
                "local_id": "item-yi-excerpt",
                "digest": "sha256:excerpt-yi-only",
                "ref": {"book": BOOK, "page": 8, "shift": "audit", "owner": "auditor", "generation": 1},
                "content": "yi-only derived note\n",
                "kind": "excerpt",
                "excerpt_of": [YI_DIGEST],
            }],
            statement_id="S-3",
        )
        scoped = vault.read_item("item-yi-excerpt", role="successor", owner="yi")
        self.assertEqual(scoped["excerpt_of"], [YI_DIGEST])
        self.assertNotIn(JIA_DIGEST, scoped["excerpt_of"])


class ArchiveCliSmokeTest(unittest.TestCase):
    def test_statement_consume_accession_dispose_cli(self):
        workspace = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            vault = td_path / "vault"
            jia_csv = td_path / "jia.csv"
            yi_csv = td_path / "yi.csv"
            jia_csv.write_text(JIA_CONTENT, encoding="utf-8")
            yi_csv.write_text(YI_CONTENT, encoding="utf-8")
            base = [
                sys.executable,
                "-m",
                "duty_tape",
                "archive",
                "--root",
                str(vault),
                "--now",
                ISSUED,
            ]

            def run(*args):
                proc = subprocess.run(
                    base + list(args),
                    cwd=workspace,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
                return json.loads(proc.stdout)

            run(
                "build-statement",
                "--statement-id", "S-1",
                "--retain-after", TODAY,
                "--page", f"{BOOK}:7:day:jia:2:{jia_csv}:2026-11-28",
                "--page", f"{BOOK}:8:night:yi:2:{yi_csv}:2027-12-31",
                "--out", str(td_path / "statement.json"),
            )
            run("consume", "--statement", str(td_path / "statement.json"))

            mandate_path = td_path / "mandate.json"
            mandate_path.write_text(
                json.dumps({
                    "mandate_id": "M-YI-LONG",
                    "digest": YI_DIGEST,
                    "custodian": "yi-team",
                    "issued_at": ISSUED,
                    "expires_at": "2030-01-01",
                    "note": "",
                }),
                encoding="utf-8",
            )
            run("register-mandate", "--mandate", str(mandate_path), "--statement-id", "S-1")

            items = [
                {"local_id": "item-jia", "digest": JIA_DIGEST, "ref": JIA_REF.to_obj(),
                 "content": JIA_CONTENT, "kind": "page"},
                {"local_id": "item-yi", "digest": YI_DIGEST, "ref": YI_REF.to_obj(),
                 "content": YI_CONTENT, "kind": "page"},
            ]
            items_path = td_path / "items.json"
            items_path.write_text(json.dumps(items), encoding="utf-8")
            run("accession", "--accession-id", "ACC-1", "--items", str(items_path),
                "--statement-id", "S-1")

            cert = run(
                "dispose",
                "--statement-id", "S-1",
                "--accession-id", "ACC-1",
                "--digest", JIA_DIGEST,
                "--digest", YI_DIGEST,
                "--today", TODAY,
            )
            self.assertEqual([p["digest"] for p in cert["destroyed"]], [JIA_DIGEST])
            self.assertEqual([p["digest"] for p in cert["retained"]], [YI_DIGEST])

            chain = run("history", "--verify")
            self.assertTrue(chain["valid"])


if __name__ == "__main__":
    unittest.main()
