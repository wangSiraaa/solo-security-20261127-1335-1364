"""Issuer-side retention/disposition statements.

A statement is produced during a *normal* tape run, not at disposal time.  It
fixes three facts the archive cannot invent by itself:

1. every original page that may be retained as an original, with the exact
   whole-page digest the archive already uses for content identity;
2. every excerpt ("摘件") derived from those pages, including which pages,
   page order and versions the derivation actually touches;
3. who commissioned long-term custody for which part, and when ordinary
   retention expires.

The statement is sealed by the same trusted sealer that seals tapes, so the
archive can verify it without trusting the transport.  It never claims that a
page *was* deposited here; deposit is an archive-side fact (see ``vault.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Sequence

from ..canonical import canonical_body, canonical_bytes, digest_json, sha256_text
from ..sealer import ReceiptError, TestSealer

STATEMENT_SCHEMA = "duty-tape.disposition-statement/v1"


class StatementError(ValueError):
    pass


@dataclass(frozen=True)
class PageRef:
    """A locator for a single original page inside a duty book."""

    book: str
    page: int
    shift: str
    owner: str
    generation: int

    def to_obj(self) -> Dict[str, Any]:
        return {
            "book": self.book,
            "page": int(self.page),
            "shift": self.shift,
            "owner": self.owner,
            "generation": int(self.generation),
        }

    @classmethod
    def from_obj(cls, obj: Dict[str, Any]) -> "PageRef":
        return cls(
            book=obj["book"],
            page=int(obj["page"]),
            shift=obj["shift"],
            owner=obj["owner"],
            generation=int(obj["generation"]),
        )


def page_digest(ref: PageRef, content: str) -> str:
    """Content-bound digest including the locator, so same page/shift material
    belonging to a different owner/generation cannot be confused."""
    payload = {"ref": ref.to_obj(), "body": canonical_body(content)}
    return digest_json(payload)


@dataclass(frozen=True)
class Mandate:
    """A long-term custody commitment for one content digest.

    ``mandate_id`` is stable across re-issues so the archive can match a
    replacement statement to the same commitment.
    """

    mandate_id: str
    digest: str
    custodian: str
    issued_at: str
    expires_at: str | None = None
    note: str = ""

    def to_obj(self) -> Dict[str, Any]:
        return {
            "mandate_id": self.mandate_id,
            "digest": self.digest,
            "custodian": self.custodian,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "note": self.note,
        }

    @classmethod
    def from_obj(cls, obj: Dict[str, Any]) -> "Mandate":
        return cls(
            mandate_id=obj["mandate_id"],
            digest=obj["digest"],
            custodian=obj["custodian"],
            issued_at=obj["issued_at"],
            expires_at=obj.get("expires_at"),
            note=obj.get("note", ""),
        )

    def active_on(self, today: str) -> bool:
        return self.expires_at is None or self.expires_at >= today


@dataclass(frozen=True)
class ExcerptRef:
    """A derived audit piece and the ordered pages it came from."""

    excerpt_id: str
    digest: str
    sources: Sequence[PageRef]
    source_digests: Sequence[str]
    purpose: str = ""

    def to_obj(self) -> Dict[str, Any]:
        return {
            "excerpt_id": self.excerpt_id,
            "digest": self.digest,
            "purpose": self.purpose,
            # Order is significant: it records the pairing/sequence used.
            "sources": [r.to_obj() for r in self.sources],
            "source_digests": list(self.source_digests),
        }

    @classmethod
    def from_obj(cls, obj: Dict[str, Any]) -> "ExcerptRef":
        return cls(
            excerpt_id=obj["excerpt_id"],
            digest=obj["digest"],
            sources=[PageRef.from_obj(r) for r in obj["sources"]],
            source_digests=list(obj["source_digests"]),
            purpose=obj.get("purpose", ""),
        )


class DispositionAuthority:
    """Builds and verifies sealed statements on the issuing desk."""

    def __init__(self, sealer: TestSealer | None = None) -> None:
        self.sealer = sealer or TestSealer()

    def build_statement(
        self,
        *,
        statement_id: str,
        issued_at: str,
        retain_after: str,
        pages: Sequence[Dict[str, Any]],
        excerpts: Sequence[ExcerptRef] = (),
        mandates: Sequence[Mandate] = (),
    ) -> Dict[str, Any]:
        """Create a sealed statement.

        Each page dict supplies ``ref`` (a :class:`PageRef`), ``content`` and
        ``ordinary_expires_at``.  A page is *retainable as an original* past
        ``retain_after`` only while it has an active mandate; ordinary expiry
        is what makes it a normal disposal candidate.
        """
        page_entries: List[Dict[str, Any]] = []
        known_digests: set[str] = set()
        for page in pages:
            ref: PageRef = page["ref"]
            content: str = page["content"]
            digest = page_digest(ref, content)
            known_digests.add(digest)
            entry = {
                "ref": ref.to_obj(),
                "digest": digest,
                "body_sha256": sha256_text(canonical_body(content)),
                "ordinary_expires_at": page["ordinary_expires_at"],
                "line_count": len(canonical_body(content).splitlines()),
            }
            page_entries.append(entry)

        excerpt_objs: List[Dict[str, Any]] = []
        for ex in excerpts:
            for src_digest in ex.source_digests:
                if src_digest not in known_digests:
                    raise StatementError(
                        f"excerpt {ex.excerpt_id!r} derives from unknown page digest {src_digest}"
                    )
            if len(ex.sources) != len(ex.source_digests):
                raise StatementError(
                    f"excerpt {ex.excerpt_id!r}: sources and source_digests length differ"
                )
            excerpt_objs.append(ex.to_obj())

        mandate_objs = [m.to_obj() for m in mandates]
        for m in mandates:
            if m.digest not in known_digests:
                raise StatementError(
                    f"mandate {m.mandate_id!r} targets digest {m.digest} not present as a page"
                )

        body = {
            "schema": STATEMENT_SCHEMA,
            "statement_id": statement_id,
            "issued_at": issued_at,
            "retain_after": retain_after,
            "pages": sorted(page_entries, key=lambda e: (e["ref"]["book"], e["ref"]["page"])),
            "excerpts": sorted(excerpt_objs, key=lambda e: e["excerpt_id"]),
            "mandates": sorted(mandate_objs, key=lambda e: e["mandate_id"]),
        }
        body["statement_digest"] = digest_json(
            {k: v for k, v in body.items() if k != "statement_digest"}
        )
        statement = {"body": body, "receipt": self.sealer.seal(body)}
        return statement

    def verify_statement(self, statement: Dict[str, Any]) -> Dict[str, Any]:
        body = statement.get("body")
        receipt = statement.get("receipt")
        if not isinstance(body, dict) or not isinstance(receipt, dict):
            raise StatementError("statement must contain body and receipt")
        if body.get("schema") != STATEMENT_SCHEMA:
            raise StatementError("bad statement schema")
        claimed = body.get("statement_digest")
        actual = digest_json({k: v for k, v in body.items() if k != "statement_digest"})
        if claimed != actual:
            raise StatementError("statement digest mismatch")
        try:
            payload = self.sealer.verify(receipt)
        except ReceiptError as e:
            raise StatementError(str(e)) from e
        if payload.get("statement_digest") != actual:
            raise StatementError("receipt seals a different statement")
        return body

    @staticmethod
    def mandate_index(body: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
        index: Dict[str, List[Dict[str, Any]]] = {}
        for m in body.get("mandates", []):
            index.setdefault(m["digest"], []).append(m)
        return index

    @staticmethod
    def page_index(body: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
        return {p["digest"]: p for p in body.get("pages", [])}

    @staticmethod
    def is_retainable(page_entry: Dict[str, Any], active_mandates: Iterable[Dict[str, Any]]) -> bool:
        """An original page survives ordinary disposal iff an active mandate
        covers its exact digest."""
        return any(m.get("digest") == page_entry["digest"] for m in active_mandates)
