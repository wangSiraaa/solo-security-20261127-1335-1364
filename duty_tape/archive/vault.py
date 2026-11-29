"""Archive-side custody, access control, and item-level disposal.

The vault owns the physical truth.  Everything in :mod:`duty_tape.archive.issuer`
is an external claim until an accession records that a concrete local item
actually entered the building.

State on disk (a reopenable local directory, one vault = one custody unit):

    root/
      items/<local_id>.json        # per physical item: digest, copies, state
      accessions/<acc_id>.json     # which items entered in which intake
      mandates.json                # archive-side view of which mandates hold
      ledger.jsonl                 # append-only hash chain of every action
      quarantine/                  # pending-dismantling, custodian-only
      restricted/                  # sealed whole-volume restricted library
      certificates/                # independent provenance certificates
"""

from __future__ import annotations

import json
import os
import shutil
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Sequence

from ..canonical import canonical_bytes, digest_json, sha256_bytes, sha256_text
from ..sealer import TestSealer
from .issuer import Mandate, PageRef, StatementError


class ArchiveError(RuntimeError):
    pass


class UnknownItem(ArchiveError):
    pass


class ItemUnavailable(ArchiveError):
    pass


class AccessDenied(ArchiveError):
    pass


class ProvenanceService(str, Enum):
    # Before destruction, an independent certificate is carved out: it lets
    # the surviving party re-check provenance without ever restoring the
    # destroyed page.
    INDEPENDENT_CERTIFICATE = "independent_certificate"
    # The whole volume is kept sealed in a restricted library; provenance is
    # checked per request by an authorized person, ordinary lending is off.
    RESTRICTED_VAULT = "restricted_vault"


class ItemState(str, Enum):
    HELD = "held"                  # on the normal shelf, ordinary reads work
    QUARANTINED = "quarantined"    # pending dismantling, custodian-only
    DESTROYED = "destroyed"        # physically removed, digest-only tombstone
    VAULTED = "vaulted"            # sealed inside the restricted library


# Roles and what each may read.
NOTARY = "notary"            # whole-volume witness, time-boxed authorization
CUSTODIAN = "custodian"      # the archivist / records custodian
SUCCESSOR = "successor"      # next-shift keeper for a specific owner
PUBLIC = "public"            # ordinary book-lending entry point


def utc_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _atomic_write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


class ArchiveVault:
    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        service: ProvenanceService | str = ProvenanceService.INDEPENDENT_CERTIFICATE,
        sealer: TestSealer | None = None,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self.root = Path(root)
        self.service = ProvenanceService(service)
        self.clock = clock
        self.sealer = sealer or TestSealer()
        self.items_dir = self.root / "items"
        self.acc_dir = self.root / "accessions"
        self.quarantine = self.root / "quarantine"
        self.restricted = self.root / "restricted"
        self.cert_dir = self.root / "certificates"
        self.ledger_path = self.root / "ledger.jsonl"
        self.statements_dir = self.root / "statements"
        self.mandates_path = self.root / "mandates.json"
        for d in (
            self.root,
            self.items_dir,
            self.acc_dir,
            self.quarantine,
            self.restricted,
            self.cert_dir,
            self.statements_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)
        if not self.ledger_path.exists():
            self.ledger_path.touch()
        if not self.mandates_path.exists():
            _atomic_write_json(self.mandates_path, {"service": self.service.value, "mandates": {}})

    # ============================================================ ledger

    def _event(self, event_type: str, **fields: Any) -> Dict[str, Any]:
        seq = 1
        prev_hash = "sha256:GENESIS"
        lines = [ln for ln in self.ledger_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if lines:
            seq = len(lines) + 1
            prev_hash = json.loads(lines[-1]).get("event_hash", prev_hash)
        event = {"seq": seq, "time": self.clock(), "event": event_type, "prev_hash": prev_hash}
        event.update(fields)
        event["event_hash"] = sha256_bytes(canonical_bytes(event))
        with self.ledger_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return event

    def verify_history(self) -> Dict[str, Any]:
        prev_hash = "sha256:GENESIS"
        count = 0
        for lineno, line in enumerate(self.ledger_path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            event = json.loads(line)
            if event.get("prev_hash") != prev_hash:
                raise ArchiveError(f"ledger prev_hash mismatch at line {lineno}")
            claimed = event.pop("event_hash", None)
            actual = sha256_bytes(canonical_bytes(event))
            event["event_hash"] = claimed
            if claimed != actual:
                raise ArchiveError(f"ledger event hash mismatch at line {lineno}")
            prev_hash = claimed
            count += 1
        return {"events": count, "tip": prev_hash, "valid": True}

    def history(self, event_types: Sequence[str] | None = None) -> List[Dict[str, Any]]:
        wanted = set(event_types) if event_types is not None else None
        out = []
        for line in self.ledger_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            if wanted is None or event.get("event") in wanted:
                out.append(event)
        return out

    # ============================================================ statements

    def consume_statement(self, statement: Dict[str, Any]) -> Dict[str, Any]:
        """Verify and file an external statement; never assume its contents
        were physically deposited."""
        from .issuer import DispositionAuthority

        body = DispositionAuthority(self.sealer).verify_statement(statement)
        path = self.statements_dir / f"{body['statement_id']}.json"
        _atomic_write_json(path, statement)
        self._event(
            "statement_consumed",
            statement_id=body["statement_id"],
            statement_digest=body["statement_digest"],
            pages=len(body["pages"]),
            excerpts=len(body["excerpts"]),
            mandates=[m["mandate_id"] for m in body["mandates"]],
        )
        return {"statement_id": body["statement_id"], "path": str(path), "body": body}

    def statement(self, statement_id: str) -> Dict[str, Any]:
        path = self.statements_dir / f"{statement_id}.json"
        data = _load_json(path, None)
        if data is None:
            raise UnknownItem(f"no statement {statement_id!r}")
        return data["body"]

    # ============================================================ mandates

    def register_mandate(self, mandate: Mandate, *, source_statement: str | None = None) -> Dict[str, Any]:
        """Archive-side truth about which long-term commitments still hold."""
        reg = _load_json(self.mandates_path, {})
        reg["mandates"][mandate.mandate_id] = {
            **mandate.to_obj(),
            "source_statement": source_statement,
            "registered_at": self.clock(),
            "revoked": False,
        }
        _atomic_write_json(self.mandates_path, reg)
        self._event(
            "mandate_registered",
            mandate_id=mandate.mandate_id,
            digest=mandate.digest,
            custodian=mandate.custodian,
        )
        return reg["mandates"][mandate.mandate_id]

    def revoke_mandate(self, mandate_id: str) -> None:
        reg = _load_json(self.mandates_path, {})
        if mandate_id not in reg["mandates"]:
            raise UnknownItem(f"no mandate {mandate_id!r}")
        reg["mandates"][mandate_id]["revoked"] = True
        _atomic_write_json(self.mandates_path, reg)
        self._event("mandate_revoked", mandate_id=mandate_id)

    def active_mandates_for(self, digest: str, *, today: str | None = None) -> List[Dict[str, Any]]:
        today = today or self.clock()[:10]
        reg = _load_json(self.mandates_path, {"mandates": {}})
        out = []
        for m in reg["mandates"].values():
            if m.get("digest") != digest or m.get("revoked"):
                continue
            if m.get("expires_at") is None or m["expires_at"] >= today:
                out.append(m)
        return out

    # ============================================================ accessions/items

    def _item_path(self, local_id: str) -> Path:
        return self.items_dir / f"{local_id}.json"

    def get_item(self, local_id: str) -> Dict[str, Any]:
        item = _load_json(self._item_path(local_id), None)
        if item is None:
            raise UnknownItem(f"local item {local_id!r} was never accessioned")
        return item

    def all_items(self) -> List[Dict[str, Any]]:
        return [_load_json(p) for p in sorted(self.items_dir.glob("*.json"))]

    def accession(
        self,
        accession_id: str,
        items: Sequence[Dict[str, Any]],
        *,
        statement_id: str | None = None,
    ) -> Dict[str, Any]:
        """Record a physical intake.

        Each item dict needs ``local_id``, ``digest``, ``ref`` (PageRef-like),
        optional ``content`` and optional ``excerpt_of`` (excerpt digest list).
        The archive distinguishes copies: two items may share a digest but
        each gets its own local id and its own deposit/state record.
        """
        recorded = []
        for raw in items:
            local_id = raw["local_id"]
            digest = raw["digest"]
            content = raw.get("content")
            body_sha = sha256_text(content) if content is not None else raw.get("body_sha256")
            if content is not None and raw.get("body_sha256") and body_sha != raw["body_sha256"]:
                raise ArchiveError(f"accession content for {local_id} fails its body hash")
            item = {
                "local_id": local_id,
                "digest": digest,
                "body_sha256": body_sha,
                "ref": raw["ref"],
                "kind": raw.get("kind", "page"),
                "excerpt_of": list(raw.get("excerpt_of", ())),
                "state": ItemState.HELD.value,
                "accession": accession_id,
                "statement_id": statement_id,
                "deposited": True,
                "history": [{"state": ItemState.HELD.value, "at": self.clock()}],
            }
            _atomic_write_json(self._item_path(local_id), item)
            recorded.append({"local_id": local_id, "digest": digest})
            self._event("item_accessioned", accession=accession_id, local_id=local_id, digest=digest)

        manifest = {
            "accession_id": accession_id,
            "at": self.clock(),
            "statement_id": statement_id,
            "items": recorded,
        }
        _atomic_write_json(self.acc_dir / f"{accession_id}.json", manifest)
        self._event("accession_closed", accession=accession_id, items=len(recorded))
        return manifest

    def register_unknown(self, accession_id: str, digest: str, *, reason: str) -> Dict[str, Any]:
        """Something the statement/order refers to was never physically handed
        over.  It may only be recorded as unknown -- never fabricated."""
        event = self._event(
            "external_item_unknown",
            accession=accession_id,
            digest=digest,
            reason=reason,
        )
        return {"digest": digest, "status": "unknown", "event": event}

    def items_for_accession(self, accession_id: str) -> List[Dict[str, Any]]:
        """Reverse-lookup: from one intake to the actual local items in it."""
        manifest = _load_json(self.acc_dir / f"{accession_id}.json", None)
        if manifest is None:
            raise UnknownItem(f"no accession {accession_id!r}")
        return [self.get_item(e["local_id"]) for e in manifest["items"]]

    def copies_of(self, digest: str) -> List[Dict[str, Any]]:
        """Every separately deposited copy of one content digest."""
        return [i for i in self.all_items() if i["digest"] == digest]

    def retained_copies(self, digest: str) -> List[Dict[str, Any]]:
        return [
            i
            for i in self.copies_of(digest)
            if i["state"] in (ItemState.HELD.value, ItemState.QUARANTINED.value, ItemState.VAULTED.value)
        ]

    # ============================================================ reads / ACL

    def read_item(self, local_id: str, *, role: str = PUBLIC, owner: str | None = None) -> Dict[str, Any]:
        item = self.get_item(local_id)
        state = item["state"]
        ref = item.get("ref", {})

        if state == ItemState.DESTROYED.value:
            raise ItemUnavailable(
                f"{local_id} was destroyed; only its digest tombstone remains"
            )
        if state == ItemState.QUARANTINED.value and role != CUSTODIAN:
            raise AccessDenied(f"{local_id} is in the custodian-only pending-dismantling area")
        if state == ItemState.VAULTED.value and role == PUBLIC:
            raise ItemUnavailable(f"{local_id} is sealed in the restricted library; ordinary lending is closed")

        # A successor may read their own owner's page, and an excerpt that
        # evidences one of their owner's pages -- never another owner's page.
        if role == SUCCESSOR:
            if owner is None:
                raise AccessDenied(f"successor read requires an owner scope for {local_id}")
            owner_digests = {
                i["digest"] for i in self.all_items() if i.get("ref", {}).get("owner") == owner
            }
            owns_page = ref.get("owner") == owner
            evidences_owner = (
                item.get("kind") == "excerpt" and bool(owner_digests.intersection(item.get("excerpt_of", [])))
            )
            if not owns_page and not evidences_owner:
                raise AccessDenied(
                    f"successor for {owner!r} may not read {ref.get('owner')!r} item {local_id}"
                )
        return item

    # ============================================================ provenance services

    def _certificate_path(self, cert_id: str) -> Path:
        return self.cert_dir / f"{cert_id}.json"

    def issue_independent_certificate(
        self,
        cert_id: str,
        *,
        excerpt_item: Dict[str, Any],
        statement_id: str,
        allowed_owner: str,
        page_refs: Sequence[PageRef],
    ) -> Dict[str, Any]:
        """Carve the *minimum* provenance that the surviving party (the
        allowed owner) can re-check alone, with nothing that restores the
        page destined for destruction."""
        if self.service is not ProvenanceService.INDEPENDENT_CERTIFICATE:
            raise ArchiveError("this vault did not choose the independent-certificate service")
        body = self.statement(statement_id)
        page_index = {p["digest"]: p for p in body["pages"]}

        visible = []
        excluded = []
        for ref in page_refs:
            match = next(
                (p for p in body["pages"] if PageRef.from_obj(p["ref"]) == ref),
                None,
            )
            if match is None:
                raise StatementError(f"statement has no page for {ref}")
            entry = {
                "ref": match["ref"],
                "digest": match["digest"],
                "body_sha256": match["body_sha256"],
            }
            if match["ref"]["owner"] == allowed_owner:
                visible.append(entry)
            else:
                # Keep only a non-reversible locator/digest: no body, no line
                # content.  This proves pairing existed without enabling
                # recovery of the other owner's page.
                excluded.append(
                    {
                        "ref": {k: match["ref"][k] for k in ("book", "page", "shift", "generation")},
                        "digest": match["digest"],
                        "redacted_owner": True,
                    }
                )

        cert_body = {
            "schema": "duty-tape.provenance-certificate/v1",
            "certificate_id": cert_id,
            "service": self.service.value,
            "statement_id": statement_id,
            "excerpt": {
                "local_id": excerpt_item["local_id"],
                "digest": excerpt_item["digest"],
                "excerpt_of": excerpt_item.get("excerpt_of", []),
            },
            "allowed_owner": allowed_owner,
            "visible_pages": visible,
            "redacted_pages": excluded,
            "pairing_order": [r.to_obj() for r in page_refs],
            "issued_at": self.clock(),
        }
        cert_body["certificate_digest"] = digest_json(
            {k: v for k, v in cert_body.items() if k != "certificate_digest"}
        )
        certificate = {"body": cert_body, "receipt": self.sealer.seal(cert_body)}
        _atomic_write_json(self._certificate_path(cert_id), certificate)
        self._event(
            "certificate_issued",
            certificate_id=cert_id,
            allowed_owner=allowed_owner,
            visible=[p["digest"] for p in visible],
            redacted=[p["digest"] for p in excluded],
        )
        return certificate

    def verify_certificate(self, cert_id: str) -> Dict[str, Any]:
        data = _load_json(self._certificate_path(cert_id), None)
        if data is None:
            raise UnknownItem(f"no certificate {cert_id!r}")
        payload = self.sealer.verify(data["receipt"])
        if payload.get("certificate_digest") != data["body"]["certificate_digest"]:
            raise StatementError("certificate receipt seals different content")
        return data["body"]

    # ---- restricted library whole-volume service ----

    def seal_restricted_volume(self, seal_id: str, *, local_ids: Sequence[str], statement_id: str) -> Dict[str, Any]:
        if self.service is not ProvenanceService.RESTRICTED_VAULT:
            raise ArchiveError("this vault did not choose the restricted-vault service")
        bundle = []
        for local_id in local_ids:
            item = self.get_item(local_id)
            bundle.append({"local_id": local_id, "digest": item["digest"], "ref": item["ref"]})
        record = {
            "seal_id": seal_id,
            "statement_id": statement_id,
            "sealed_at": self.clock(),
            "items": bundle,
            "whole_digest": digest_json({"items": bundle}),
            "broken": False,
        }
        _atomic_write_json(self.restricted / f"{seal_id}.json", record)
        for local_id in local_ids:
            self._set_state(local_id, ItemState.VAULTED, note=f"sealed in {seal_id}")
        self._event("restricted_volume_sealed", seal_id=seal_id, items=local_ids, whole_digest=record["whole_digest"])
        return record

    def restricted_seal(self, seal_id: str) -> Dict[str, Any]:
        record = _load_json(self.restricted / f"{seal_id}.json", None)
        if record is None:
            raise UnknownItem(f"no restricted seal {seal_id!r}")
        return record

    def notary_inspect(
        self,
        seal_id: str,
        *,
        witness: str,
        authorized_at: str,
        authorization_expires_at: str,
        now: str | None = None,
    ) -> Dict[str, Any]:
        """A notary may witness the whole volume only while authorized.  In the
        restricted service a destruction order breaks the seal's standing as
        complete provenance."""
        record = self.restricted_seal(seal_id)
        now = now or self.clock()
        if not (authorized_at <= now <= authorization_expires_at):
            raise AccessDenied("notary authorization is not in effect at this time")
        if record["broken"]:
            raise ItemUnavailable(
                f"seal {seal_id} received a lawful destruction order; it can no longer "
                "testify as an intact whole-volume provenance"
            )
        result = {
            "seal_id": seal_id,
            "witness": witness,
            "whole_digest": record["whole_digest"],
            "pairing_order": [i["local_id"] for i in record["items"]],
            "verified_at": now,
        }
        self._event("notary_witness", seal_id=seal_id, witness=witness)
        return result

    # ============================================================ disposition

    def _set_state(self, local_id: str, state: ItemState, *, note: str = "") -> Dict[str, Any]:
        item = self.get_item(local_id)
        item["state"] = state.value
        item["history"].append({"state": state.value, "at": self.clock(), "note": note})
        _atomic_write_json(self._item_path(local_id), item)
        return item

    def _move_quarantine(self, item: Dict[str, Any]) -> None:
        # Physically relocate into the custodian-only pending-dismantling area.
        src = self._item_path(item["local_id"])
        dest_dir = self.quarantine / item["accession"]
        dest_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest_dir / src.name)

    def dispose(
        self,
        *,
        statement_id: str,
        accession_id: str,
        order_digests: Sequence[str],
        today: str | None = None,
    ) -> Dict[str, Any]:
        """Carry out a disposal order against one accession.

        Returns a checked disposition certificate.  A page is *actually removed*
        only when (a) it is physically here, (b) the statement lists it as an
        ordinary-expiry page with no active mandate, and (c) no archive-side
        mandate protects it.  Everything else is blocked, quarantined, or
        recorded unknown -- never falsely reported as removed.
        """
        today = today or self.clock()[:10]
        body = self.statement(statement_id)
        from .issuer import DispositionAuthority

        authority = DispositionAuthority(self.sealer)
        page_index = authority.page_index(body)
        accession_items = self.items_for_accession(accession_id)
        by_digest: Dict[str, List[Dict[str, Any]]] = {}
        for item in accession_items:
            by_digest.setdefault(item["digest"], []).append(item)

        processed: List[Dict[str, Any]] = []
        unknown: List[Dict[str, Any]] = []
        affected_excerpts = self._excerpts_touching(accession_items, order_digests)

        for digest in order_digests:
            local_copies = by_digest.get(digest, [])
            if not local_copies:
                self.register_unknown(
                    accession_id, digest, reason="referenced by order but never deposited"
                )
                unknown.append({"digest": digest, "status": "unknown"})
                processed.append({"digest": digest, "outcome": "unknown", "local_ids": []})
                continue

            page_entry = page_index.get(digest)
            if page_entry is None:
                # Present physically but not in the consumed statement.
                for item in local_copies:
                    self._set_state(item["local_id"], ItemState.QUARANTINED, note="not covered by statement")
                    self._move_quarantine(item)
                processed.append({
                    "digest": digest,
                    "outcome": "quarantined",
                    "reason": "not covered by consumed statement",
                    "local_ids": [i["local_id"] for i in local_copies],
                })
                continue

            active = self.active_mandates_for(digest, today=today)
            ordinary_expired = page_entry["ordinary_expires_at"] <= today
            if active or not ordinary_expired:
                # A lawful basis to retain means the page is *not* disposable.
                # It stays on the normal shelf; nothing is removed or locked
                # away, and the certificate records why disposal was refused.
                reasons = []
                if active:
                    reasons.append("active long-term mandate: " + ",".join(m["mandate_id"] for m in active))
                if not ordinary_expired:
                    reasons.append("ordinary retention has not expired")
                self._event(
                    "disposal_refused",
                    digest=digest,
                    local_ids=[i["local_id"] for i in local_copies],
                    reason="; ".join(reasons),
                )
                processed.append({
                    "digest": digest,
                    "outcome": "retained",
                    "reason": "; ".join(reasons),
                    "local_ids": [i["local_id"] for i in local_copies],
                })
                continue

            # Lawful ordinary disposal.  Behavior follows the chosen service.
            for item in local_copies:
                if self.service is ProvenanceService.RESTRICTED_VAULT and item["state"] == ItemState.VAULTED.value:
                    # The restricted whole-volume loses its complete standing,
                    # but the physical page is still removed under the order.
                    self._break_seals_containing(item["local_id"])
                self._destroy_item(item)
            other_copies = [
                i for i in self.retained_copies(digest) if i["accession"] != accession_id
            ]
            processed.append({
                "digest": digest,
                "outcome": "destroyed",
                "local_ids": [i["local_id"] for i in local_copies],
                "retained_elsewhere": [
                    {"local_id": i["local_id"], "accession": i["accession"], "state": i["state"]}
                    for i in other_copies
                ],
            })

        certificate = self._build_certificate(
            statement_id=statement_id,
            accession_id=accession_id,
            today=today,
            processed=processed,
            unknown=unknown,
            affected_excerpts=affected_excerpts,
        )
        self._event(
            "disposition_certified",
            accession=accession_id,
            certificate_digest=certificate["body"]["certificate_digest"],
            destroyed=[p for p in processed if p["outcome"] == "destroyed"],
            retained=[p for p in processed if p["outcome"] == "retained"],
            quarantined=[p for p in processed if p["outcome"] == "quarantined"],
            unknown=[p for p in processed if p["outcome"] == "unknown"],
        )
        return certificate

    def _destroy_item(self, item: Dict[str, Any]) -> None:
        local_id = item["local_id"]
        path = self._item_path(local_id)
        # Remove the readable content carrier; retain a digest-only tombstone
        # so the fact of disposal and the content identity remain auditable.
        item = self.get_item(local_id)
        item.pop("content", None)
        item["state"] = ItemState.DESTROYED.value
        item["deposited"] = False
        item["body_sha256"] = item.get("body_sha256")
        item["history"].append({"state": ItemState.DESTROYED.value, "at": self.clock(), "note": "physical removal"})
        _atomic_write_json(path, item)
        self._event("item_destroyed", local_id=local_id, digest=item["digest"])

    def _break_seals_containing(self, local_id: str) -> None:
        for seal_path in self.restricted.glob("*.json"):
            record = _load_json(seal_path)
            if any(i["local_id"] == local_id for i in record["items"]) and not record["broken"]:
                record["broken"] = True
                record["broken_at"] = self.clock()
                record["break_reason"] = "lawful destruction order for a sealed page"
                _atomic_write_json(seal_path, record)
                self._event("restricted_seal_broken", seal_id=record["seal_id"], local_id=local_id)

    def _excerpts_touching(
        self, accession_items: Sequence[Dict[str, Any]], order_digests: Sequence[str]
    ) -> List[Dict[str, Any]]:
        ordered = set(order_digests)
        out = []
        for item in accession_items:
            if item.get("kind") == "excerpt" and set(item.get("excerpt_of", [])) & ordered:
                out.append(
                    {
                        "local_id": item["local_id"],
                        "digest": item["digest"],
                        "excerpt_of": item.get("excerpt_of", []),
                        "state": item["state"],
                    }
                )
        return out

    def _build_certificate(
        self,
        *,
        statement_id: str,
        accession_id: str,
        today: str,
        processed: List[Dict[str, Any]],
        unknown: List[Dict[str, Any]],
        affected_excerpts: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        # Enumerate same-content copies that still have a lawful basis to stay.
        retained = []
        for p in processed:
            for copy in p.get("retained_elsewhere", []):
                retained.append({"digest": p["digest"], **copy})
        body = {
            "schema": "duty-tape.disposition-certificate/v1",
            "service": self.service.value,
            "statement_id": statement_id,
            "accession_id": accession_id,
            "issued_at": self.clock(),
            "effective_date": today,
            "destroyed": [p for p in processed if p["outcome"] == "destroyed"],
            "retained": [p for p in processed if p["outcome"] == "retained"],
            "quarantined": [p for p in processed if p["outcome"] == "quarantined"],
            "unknown": unknown,
            "retained_copies": retained,
            "affected_excerpts": affected_excerpts,
        }
        body["certificate_digest"] = digest_json(
            {k: v for k, v in body.items() if k != "certificate_digest"}
        )
        certificate = {"body": body, "receipt": self.sealer.seal(body)}
        cert_path = self.cert_dir / f"disposition-{accession_id}-{body['certificate_digest'][:18]}.json"
        _atomic_write_json(cert_path, certificate)
        return certificate

    def verify_disposition_certificate(self, path: str | os.PathLike[str]) -> Dict[str, Any]:
        data = _load_json(Path(path), None)
        if data is None:
            raise UnknownItem(f"no certificate at {path}")
        payload = self.sealer.verify(data["receipt"])
        if payload.get("certificate_digest") != data["body"]["certificate_digest"]:
            raise StatementError("disposition certificate seal mismatch")
        return data["body"]
