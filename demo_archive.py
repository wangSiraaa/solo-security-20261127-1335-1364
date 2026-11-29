#!/usr/bin/env python3
"""Runnable narrative demo for archive-room retention and disposition.

Demonstrates the two selectable provenance services against one batch
containing 甲 (jia, lawfully due) and 乙 (yi, long-term mandate) plus a
longitudinal excerpt derived from both.

Run with:  python3 demo_archive.py
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from duty_tape.archive import ArchiveVault, DispositionAuthority, ProvenanceService
from duty_tape.archive.issuer import ExcerptRef, Mandate, PageRef, page_digest
from duty_tape.archive.vault import AccessDenied, ItemUnavailable
from duty_tape.sealer import TestSealer

SEALER = TestSealer()
TODAY = "2026-11-29"
ISSUED = "2026-11-29T08:00:00+00:00"
BOOK = "duty-book-2026-11"

JIA_REF = PageRef(book=BOOK, page=7, shift="day", owner="jia", generation=2)
YI_REF = PageRef(book=BOOK, page=8, shift="night", owner="yi", generation=2)
JIA_CONTENT = "date,shift,person_id,locker_id\n2026-11-20,day,p1,L1\n"
YI_CONTENT = "date,shift,person_id,locker_id\n2026-11-20,night,p2,L2\n"
JIA_DIGEST = page_digest(JIA_REF, JIA_CONTENT)
YI_DIGEST = page_digest(YI_REF, YI_CONTENT)


def header(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def build_statement(authority: DispositionAuthority) -> dict:
    excerpt = ExcerptRef(
        excerpt_id="EX-longitudinal",
        digest="sha256:excerpt-longitudinal",
        sources=[JIA_REF, YI_REF],
        source_digests=[JIA_DIGEST, YI_DIGEST],
        purpose="longitudinal comparison",
    )
    mandate = Mandate(
        mandate_id="M-YI-LONG",
        digest=YI_DIGEST,
        custodian="yi-successor-team",
        issued_at=ISSUED,
        expires_at="2030-01-01",
    )
    return authority.build_statement(
        statement_id="S-1",
        issued_at=ISSUED,
        retain_after=TODAY,
        pages=[
            {"ref": JIA_REF, "content": JIA_CONTENT, "ordinary_expires_at": "2026-11-28"},
            {"ref": YI_REF, "content": YI_CONTENT, "ordinary_expires_at": "2027-12-31"},
        ],
        excerpts=[excerpt],
        mandates=[mandate],
    )


def intake(vault: ArchiveVault) -> None:
    vault.accession(
        "ACC-1",
        [
            {"local_id": "item-jia", "digest": JIA_DIGEST, "ref": JIA_REF.to_obj(),
             "content": JIA_CONTENT, "kind": "page"},
            {"local_id": "item-yi", "digest": YI_DIGEST, "ref": YI_REF.to_obj(),
             "content": YI_CONTENT, "kind": "page"},
            {"local_id": "item-excerpt", "digest": "sha256:excerpt-longitudinal",
             "ref": {"book": BOOK, "page": 0, "shift": "audit", "owner": "auditor", "generation": 1},
             "content": "longitudinal comparison\n", "kind": "excerpt",
             "excerpt_of": [JIA_DIGEST, YI_DIGEST]},
        ],
        statement_id="S-1",
    )


def main() -> None:
    demo_root = Path(tempfile.mkdtemp(prefix="duty-archive-demo-"))
    print(f"demo state: {demo_root}")
    authority = DispositionAuthority(SEALER)
    statement = build_statement(authority)

    # ------------------------------------------------------ service 1
    header("Service 1: independent certificate before destruction")
    v1 = ArchiveVault(demo_root / "independent", service=ProvenanceService.INDEPENDENT_CERTIFICATE,
                      sealer=SEALER, clock=lambda: ISSUED)
    v1.consume_statement(statement)
    v1.register_mandate(Mandate("M-YI-LONG", YI_DIGEST, "yi-successor-team", ISSUED, "2030-01-01"),
                        source_statement="S-1")
    intake(v1)

    cert = v1.issue_independent_certificate(
        "CERT-1",
        excerpt_item=v1.get_item("item-excerpt"),
        statement_id="S-1",
        allowed_owner="yi",
        page_refs=[JIA_REF, YI_REF],
    )
    print("certificate visible owners:",
          [p["ref"]["owner"] for p in cert["body"]["visible_pages"]])
    print("redacted (jia) digest kept, no body:",
          cert["body"]["redacted_pages"][0]["digest"][:24], "...")

    result = v1.dispose(statement_id="S-1", accession_id="ACC-1",
                        order_digests=[JIA_DIGEST, YI_DIGEST], today=TODAY)
    print("destroyed:", [p["digest"][:24] for p in result["body"]["destroyed"]])
    print("retained :", [p["digest"][:24] for p in result["body"]["retained"]])
    try:
        v1.read_item("item-jia")
    except ItemUnavailable as e:
        print("jia normal read blocked:", e)
    print("yi successor read digest:", v1.read_item("item-yi", role="successor", owner="yi")["digest"][:24])
    print("history chain valid:", v1.verify_history()["valid"])

    # ------------------------------------------------------ service 2
    header("Service 2: restricted whole-volume library")
    v2 = ArchiveVault(demo_root / "restricted", service=ProvenanceService.RESTRICTED_VAULT,
                      sealer=SEALER, clock=lambda: ISSUED)
    v2.consume_statement(statement)
    v2.register_mandate(Mandate("M-YI-LONG", YI_DIGEST, "yi-successor-team", ISSUED, "2030-01-01"),
                        source_statement="S-1")
    intake(v2)
    v2.seal_restricted_volume("SEAL-1",
                              local_ids=["item-jia", "item-yi", "item-excerpt"], statement_id="S-1")
    witness = v2.notary_inspect(
        "SEAL-1", witness="notary-morning",
        authorized_at="2026-11-29T08:00:00+00:00",
        authorization_expires_at="2026-11-29T12:00:00+00:00",
        now="2026-11-29T09:00:00+00:00",
    )
    print("notary pairing order:", witness["pairing_order"])
    try:
        v2.notary_inspect("SEAL-1", witness="late",
                          authorized_at="2026-11-29T08:00:00+00:00",
                          authorization_expires_at="2026-11-29T12:00:00+00:00",
                          now="2026-11-29T14:00:00+00:00")
    except AccessDenied as e:
        print("afternoon notary blocked:", e)

    v2.dispose(statement_id="S-1", accession_id="ACC-1", order_digests=[JIA_DIGEST], today=TODAY)
    print("seal broken after lawful destruction:", v2.restricted_seal("SEAL-1")["broken"])
    print("yi still independently readable:",
          v2.read_item("item-yi", role="successor", owner="yi")["digest"][:24])

    print("\nDemo finished. Run `python3 -m unittest discover -s tests -v`.")


if __name__ == "__main__":
    main()
