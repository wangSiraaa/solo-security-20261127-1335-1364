"""Command line interface for the archive-room retention/disposition workflow."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, List

from ..sealer import TestSealer
from .issuer import DispositionAuthority, ExcerptRef, Mandate, PageRef
from .vault import ArchiveVault, ProvenanceService


def _print_json(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True, default=str))


def _sealer(args: argparse.Namespace) -> TestSealer:
    return TestSealer.from_key_file(getattr(args, "seal_key_file", None))


def _load(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _page_spec(spec: str) -> dict:
    # book:page:shift:owner:generation:content_path:ordinary_expires_at
    parts = spec.split(":")
    if len(parts) != 7:
        raise SystemExit("page spec must be book:page:shift:owner:generation:content_path:expires")
    book, page, shift, owner, generation, content_path, expires = parts
    ref = PageRef(book, int(page), shift, owner, int(generation))
    return {
        "ref": ref,
        "content": Path(content_path).read_text(encoding="utf-8"),
        "ordinary_expires_at": expires,
    }


def cmd_build_statement(args: argparse.Namespace) -> int:
    authority = DispositionAuthority(_sealer(args))
    pages = [_page_spec(s) for s in args.page]
    excerpts: List[ExcerptRef] = []
    for spec in args.excerpt or []:
        data = _load(spec)
        excerpts.append(
            ExcerptRef(
                excerpt_id=data["excerpt_id"],
                digest=data["digest"],
                sources=[PageRef(**r) for r in data["sources"]],
                source_digests=data["source_digests"],
                purpose=data.get("purpose", ""),
            )
        )
    mandates: List[Mandate] = []
    for spec in args.mandate or []:
        data = _load(spec)
        mandates.append(Mandate(**data))
    statement = authority.build_statement(
        statement_id=args.statement_id,
        issued_at=args.now,
        retain_after=args.retain_after,
        pages=pages,
        excerpts=excerpts,
        mandates=mandates,
    )
    Path(args.out).write_text(json.dumps(statement, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _print_json({"wrote": args.out, "statement_digest": statement["body"]["statement_digest"]})
    return 0


def _vault(args: argparse.Namespace) -> ArchiveVault:
    return ArchiveVault(
        args.root,
        service=args.service,
        sealer=_sealer(args),
        clock=lambda: args.now,
    )


def cmd_consume(args: argparse.Namespace) -> int:
    vault = _vault(args)
    _print_json(vault.consume_statement(_load(args.statement)))
    return 0


def cmd_register_mandate(args: argparse.Namespace) -> int:
    vault = _vault(args)
    data = _load(args.mandate)
    mandate = Mandate(**data)
    _print_json(vault.register_mandate(mandate, source_statement=args.statement_id))
    return 0


def cmd_accession(args: argparse.Namespace) -> int:
    vault = _vault(args)
    items = _load(args.items)
    _print_json(vault.accession(args.accession_id, items, statement_id=args.statement_id))
    return 0


def cmd_dispose(args: argparse.Namespace) -> int:
    vault = _vault(args)
    cert = vault.dispose(
        statement_id=args.statement_id,
        accession_id=args.accession_id,
        order_digests=args.digest,
        today=args.today,
    )
    _print_json(cert["body"])
    return 0


def cmd_read(args: argparse.Namespace) -> int:
    vault = _vault(args)
    _print_json(vault.read_item(args.local_id, role=args.role, owner=args.owner))
    return 0


def cmd_certificate(args: argparse.Namespace) -> int:
    vault = _vault(args)
    excerpt_item = vault.get_item(args.excerpt_item)
    refs = [PageRef(**r) for r in _load(args.refs)]
    cert = vault.issue_independent_certificate(
        args.certificate_id,
        excerpt_item=excerpt_item,
        statement_id=args.statement_id,
        allowed_owner=args.allowed_owner,
        page_refs=refs,
    )
    _print_json(cert["body"])
    return 0


def cmd_seal(args: argparse.Namespace) -> int:
    vault = _vault(args)
    _print_json(
        vault.seal_restricted_volume(
            args.seal_id, local_ids=args.local_id, statement_id=args.statement_id
        )
    )
    return 0


def cmd_witness(args: argparse.Namespace) -> int:
    vault = _vault(args)
    _print_json(
        vault.notary_inspect(
            args.seal_id,
            witness=args.witness,
            authorized_at=args.authorized_at,
            authorization_expires_at=args.authorization_expires_at,
            now=args.now,
        )
    )
    return 0


def cmd_archive_history(args: argparse.Namespace) -> int:
    vault = _vault(args)
    if args.verify:
        _print_json(vault.verify_history())
    else:
        _print_json(vault.history(args.event))
    return 0


def build_archive_parser(sub: argparse._SubParsersAction) -> None:
    archive = sub.add_parser("archive", help="archive-room retention and disposition")
    archive.add_argument("--root", required=True)
    archive.add_argument("--service", default=ProvenanceService.INDEPENDENT_CERTIFICATE.value,
                         choices=[s.value for s in ProvenanceService])
    archive.add_argument("--seal-key-file", default=None)
    archive.add_argument("--now", default="2026-11-29T08:00:00+00:00")
    asub = archive.add_subparsers(dest="archive_command", required=True)

    sp = asub.add_parser("build-statement")
    sp.add_argument("--statement-id", required=True)
    sp.add_argument("--retain-after", required=True)
    sp.add_argument("--page", action="append", required=True)
    sp.add_argument("--excerpt", action="append")
    sp.add_argument("--mandate", action="append")
    sp.add_argument("--out", required=True)
    sp.set_defaults(func=cmd_build_statement)

    sp = asub.add_parser("consume")
    sp.add_argument("--statement", required=True)
    sp.set_defaults(func=cmd_consume)

    sp = asub.add_parser("register-mandate")
    sp.add_argument("--mandate", required=True)
    sp.add_argument("--statement-id")
    sp.set_defaults(func=cmd_register_mandate)

    sp = asub.add_parser("accession")
    sp.add_argument("--accession-id", required=True)
    sp.add_argument("--items", required=True)
    sp.add_argument("--statement-id")
    sp.set_defaults(func=cmd_accession)

    sp = asub.add_parser("dispose")
    sp.add_argument("--statement-id", required=True)
    sp.add_argument("--accession-id", required=True)
    sp.add_argument("--digest", action="append", required=True)
    sp.add_argument("--today", default="2026-11-29")
    sp.set_defaults(func=cmd_dispose)

    sp = asub.add_parser("read")
    sp.add_argument("local_id")
    sp.add_argument("--role", default="public")
    sp.add_argument("--owner")
    sp.set_defaults(func=cmd_read)

    sp = asub.add_parser("certificate")
    sp.add_argument("--certificate-id", required=True)
    sp.add_argument("--excerpt-item", required=True)
    sp.add_argument("--statement-id", required=True)
    sp.add_argument("--allowed-owner", required=True)
    sp.add_argument("--refs", required=True)
    sp.set_defaults(func=cmd_certificate)

    sp = asub.add_parser("seal")
    sp.add_argument("--seal-id", required=True)
    sp.add_argument("--local-id", action="append", required=True)
    sp.add_argument("--statement-id", required=True)
    sp.set_defaults(func=cmd_seal)

    sp = asub.add_parser("witness")
    sp.add_argument("--seal-id", required=True)
    sp.add_argument("--witness", required=True)
    sp.add_argument("--authorized-at", required=True)
    sp.add_argument("--authorization-expires-at", required=True)
    sp.set_defaults(func=cmd_witness)

    sp = asub.add_parser("history")
    sp.add_argument("--event", action="append")
    sp.add_argument("--verify", action="store_true")
    sp.set_defaults(func=cmd_archive_history)
