"""Command line interface for issuing, recovering, and querying duty tapes."""

from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List

from .protocol import ProtocolError, build_artifact, dependency_pin, seal_artifact, write_tape
from .query import QueryEndpoint, QueryError
from .receiver import RecoveryError, RecoveryTerminal, utc_now
from .sealer import ReceiptError, TestSealer, new_revocation

from .attestation import AttestationAuthority, AttestationError
from .custody import CustodyError, CustodyPost, build_evidence_body
from .returns import ReturnDesk, ReturnDeskError, return_id_for
from .witness import (
    POLICY_NORMAL,
    delegations_from_csv,
    posts_from_csv,
    signatures_from_csv,
)


def _print_json(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True))


def _sealer(args: argparse.Namespace) -> TestSealer:
    key_file = getattr(args, "seal_key_file", None)
    return TestSealer.from_key_file(key_file)


def _parse_table_spec(spec: str | None) -> tuple[str, int] | None:
    if spec is None:
        return None
    path, _, gen_s = spec.rpartition(":")
    if not path or not gen_s.isdigit():
        raise SystemExit(f"bad table spec {spec!r}; expected PATH:GENERATION")
    return path, int(gen_s)


def cmd_init(args: argparse.Namespace) -> int:
    terminal = RecoveryTerminal(args.root, sealer=_sealer(args))
    _print_json({"initialized": str(terminal.root), "current": str(terminal.current)})
    return 0


def cmd_issue(args: argparse.Namespace) -> int:
    sealer = _sealer(args)
    now = args.now or "2026-01-01T00:00:00+00:00"
    artifacts: List[Dict[str, Any]] = []

    contacts_spec = _parse_table_spec(args.contacts)
    lockers_spec = _parse_table_spec(args.lockers)
    duty_spec = _parse_table_spec(args.duty)

    contacts = None
    lockers = None
    duty = None

    if contacts_spec:
        path, gen = contacts_spec
        contacts = build_artifact(
            batch=args.batch,
            kind="contacts",
            generation=gen,
            body=Path(path).read_text(encoding="utf-8"),
            issued_at=now,
        )
        seal_artifact(contacts, sealer)
        artifacts.append(contacts)

    if lockers_spec:
        path, gen = lockers_spec
        lockers = build_artifact(
            batch=args.batch,
            kind="lockers",
            generation=gen,
            body=Path(path).read_text(encoding="utf-8"),
            issued_at=now,
        )
        seal_artifact(lockers, sealer)
        artifacts.append(lockers)

    if duty_spec:
        if lockers is None:
            raise SystemExit("issuing duty requires --lockers in the same issuance")
        path, gen = duty_spec
        duty = build_artifact(
            batch=args.batch,
            kind="duty",
            generation=gen,
            body=Path(path).read_text(encoding="utf-8"),
            issued_at=now,
            dependencies=[dependency_pin(lockers)],
        )
        seal_artifact(duty, sealer)
        # Desired tape order: independently useful contacts first, then the
        # duty dependency and duty itself.
        artifacts.append(duty)

    if args.order:
        rank = {kind: i for i, kind in enumerate(args.order.split(","))}
        artifacts.sort(key=lambda a: rank.get(a["header"]["kind"], 99))

    write_tape(args.out, artifacts)
    _print_json(
        {
            "tape": args.out,
            "batch": args.batch,
            "artifacts": [
                {
                    "kind": a["header"]["kind"],
                    "generation": a["header"]["generation"],
                    "artifact_id": a["artifact_id"],
                    "digest": a["digest"],
                }
                for a in artifacts
            ],
        }
    )
    return 0


def cmd_feed(args: argparse.Namespace) -> int:
    terminal = RecoveryTerminal(args.root, sealer=_sealer(args))
    result = terminal.feed_file(
        args.tape,
        expected_batch=args.expected_batch,
        strict=False,
    )
    _print_json(result)
    return 2 if result["rejected"] and not args.allow_rejected else 0


def cmd_status(args: argparse.Namespace) -> int:
    terminal = RecoveryTerminal(args.root, sealer=_sealer(args))
    _print_json(terminal.status())
    return 0


def cmd_activate(args: argparse.Namespace) -> int:
    terminal = RecoveryTerminal(args.root, sealer=_sealer(args))
    _print_json(terminal.activate(reason=args.reason))
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    endpoint = QueryEndpoint(
        args.root,
        terminal=RecoveryTerminal(args.root, sealer=_sealer(args)),
    )
    if args.query_kind == "abbreviation":
        result: Any = endpoint.abbreviation(args.identifier)
    elif args.query_kind == "locker":
        result = endpoint.locker_number(args.identifier)
    elif args.query_kind == "duty":
        result = endpoint.duty_roster(args.date)
    elif args.query_kind == "person":
        result = endpoint.person(args.identifier, args.date)
    else:  # pragma: no cover - argparse enforces this
        raise SystemExit("unknown query")
    _print_json(result)
    return 0


def cmd_pin(args: argparse.Namespace) -> int:
    terminal = RecoveryTerminal(args.root, sealer=_sealer(args))
    pins = terminal.pin_kind(args.kind, args.digest)
    _print_json(pins)
    return 0


def cmd_unpin(args: argparse.Namespace) -> int:
    terminal = RecoveryTerminal(args.root, sealer=_sealer(args))
    terminal.unpin_kind(args.kind)
    _print_json(terminal.pins())
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    terminal = RecoveryTerminal(args.root, sealer=_sealer(args))
    _print_json(terminal.export_active(args.kind, args.to, copied_by=args.copied_by))
    return 0


def cmd_notice_copy(args: argparse.Namespace) -> int:
    terminal = RecoveryTerminal(args.root, sealer=_sealer(args))
    event = terminal.notice_external_copy(
        args.kind,
        args.location,
        digest=args.digest,
        copied_by=args.copied_by,
    )
    _print_json(event)
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    terminal = RecoveryTerminal(args.root, sealer=_sealer(args))
    if args.verify:
        _print_json(terminal.verify_history())
    else:
        _print_json(terminal.history(args.event))
    return 0


def cmd_tail_failed(args: argparse.Namespace) -> int:
    terminal = RecoveryTerminal(args.root, sealer=_sealer(args))
    _print_json(terminal.tail_failed(args.note))
    return 0


def cmd_clear_tmp(args: argparse.Namespace) -> int:
    terminal = RecoveryTerminal(args.root, sealer=_sealer(args))
    _print_json(terminal.clear_temporary_area())
    return 0


def cmd_revocation_new(args: argparse.Namespace) -> int:
    sealer = _sealer(args)
    rev = new_revocation(
        sealer,
        artifact_digest=args.artifact_digest,
        batch=args.batch,
        reason=args.reason,
        issued_at=args.now or "2026-01-01T00:00:00+00:00",
    )
    Path(args.out).write_text(json.dumps(rev, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _print_json({"wrote": args.out, "receipt": rev})
    return 0


def cmd_revoke(args: argparse.Namespace) -> int:
    terminal = RecoveryTerminal(args.root, sealer=_sealer(args))
    rev = json.loads(Path(args.file).read_text(encoding="utf-8"))
    _print_json(terminal.revoke(rev))
    return 0


def _load_posts(path: str | None):
    if not path:
        return []
    from pathlib import Path as _P

    return posts_from_csv(_P(path).read_text(encoding="utf-8"))


def _load_signatures(path: str | None):
    if not path:
        return []
    from pathlib import Path as _P

    return signatures_from_csv(_P(path).read_text(encoding="utf-8"))


def _load_delegations(path: str | None):
    if not path:
        return []
    from pathlib import Path as _P

    return delegations_from_csv(_P(path).read_text(encoding="utf-8"))


def cmd_return_explain(args: argparse.Namespace) -> int:
    desk = ReturnDesk(_sealer(args), clock=utc_now)
    result = desk.explain(
        slip=args.slip,
        box_seal=args.box_seal,
        shift=args.shift,
        batch=args.batch,
        policy=args.policy,
        posts=_load_posts(args.posts),
        delegations=_load_delegations(args.delegations),
        signatures=_load_signatures(args.signatures),
    )
    _print_json(result)
    return 0


def cmd_return_issue(args: argparse.Namespace) -> int:
    from pathlib import Path as _P

    desk = ReturnDesk(_sealer(args), root=args.desk_state, clock=lambda: args.now or "2026-01-01T00:00:00+00:00")
    result = desk.issue(
        slip=args.slip,
        box_seal=args.box_seal,
        field_seal=args.field_seal or "",
        shift=args.shift,
        batch=args.batch,
        policy=args.policy,
        posts=_load_posts(args.posts),
        delegations=_load_delegations(args.delegations),
        signatures=_load_signatures(args.signatures),
        locker_id=args.locker or "",
        now=args.now,
    )
    write_tape(args.out, [result.artifact])
    out = result.summary()
    out["tape"] = args.out
    _print_json(out)
    # A withheld (ungranted) authorization is still sealed and readable, but
    # the caller sees a non-zero exit so scripts notice it was not granted.
    return 0 if result.granted else 3


def cmd_return_records(args: argparse.Namespace) -> int:
    desk = ReturnDesk(_sealer(args), root=args.desk_state, clock=utc_now)
    _print_json({"person_id": args.person, "records": desk.records_for(args.person)})
    return 0


def cmd_return_replenish(args: argparse.Namespace) -> int:
    """Produce a new sealed field-evidence record for a redo after a stop."""
    from pathlib import Path as _P

    body = build_evidence_body(
        return_id=args.return_id,
        slip=args.slip,
        box_seal=args.box_seal,
        field_seal=args.field_seal,
        acceptance_no=args.acceptance_no,
        item=args.item,
        locker_id=args.locker or "",
        batch=args.batch,
        shift=args.shift,
        received_at=args.now or "2026-01-01T00:00:00+00:00",
        custodian=args.custodian,
        notes=args.notes or "",
    )
    art = build_artifact(
        batch=args.batch,
        kind="physical_seal",
        generation=args.generation,
        body=body,
        issued_at=args.now or "2026-01-01T00:00:00+00:00",
    )
    seal_artifact(art, _sealer(args))
    write_tape(args.out, [art])
    _print_json({"tape": args.out, "artifact_id": art["artifact_id"], "digest": art["digest"]})
    return 0


def cmd_attest_issue(args: argparse.Namespace) -> int:
    """A location custodian issues one co-verification receipt for this ticket."""
    from pathlib import Path as _P

    authority = AttestationAuthority(_sealer(args))
    rec = authority.issue_receipt(
        location=args.location,
        custodian=args.custodian,
        slot=args.slot,
        role=args.role,
        person_id=args.person,
        slip=args.slip,
        box_seal=args.box_seal,
        shift=args.shift,
        batch=args.batch,
        delegation_id=args.delegation_id or "",
        challenge=args.challenge,
        return_id=args.return_id or return_id_for(args.slip, args.box_seal, args.shift, args.batch, args.policy),
        issued_at=args.now or "2026-01-01T00:00:00+00:00",
        valid_until=args.valid_until,
    )
    _P(args.out).write_text(json.dumps(rec.to_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _print_json({"wrote": args.out, "location": rec.location, "person_commitment": rec.person_commitment})
    return 0


def cmd_attest_conclude(args: argparse.Namespace) -> int:
    """Co-verify two location receipts into one checkable conclusion."""
    from pathlib import Path as _P

    authority = AttestationAuthority(_sealer(args))
    receipts = [json.loads(_P(p).read_text(encoding="utf-8")) for p in args.receipts]
    try:
        conclusion = authority.co_verify(
            receipts,
            now=args.now or "2026-01-01T00:00:00+00:00",
            slip=args.slip,
            box_seal=args.box_seal,
            shift=args.shift,
            batch=args.batch,
            delegation_id=args.delegation_id or "",
            expected_return_id=args.return_id or "",
        )
    except AttestationError as e:
        _print_json({"ok": False, "error": str(e)})
        return 4
    _P(args.out).write_text(json.dumps(conclusion, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _print_json({"wrote": args.out, "ok": True, "person_count": conclusion["person_count"], "locations": conclusion["locations"]})
    return 0


def _custody_post(args: argparse.Namespace) -> CustodyPost:
    terminal = RecoveryTerminal(args.root, sealer=_sealer(args), clock=lambda: args.now or "2026-01-01T00:00:00+00:00")
    return CustodyPost(terminal, attester=AttestationAuthority(_sealer(args)), clock=lambda: args.now or "2026-01-01T00:00:00+00:00")


def cmd_custody_evaluate(args: argparse.Namespace) -> int:
    from pathlib import Path as _P

    post = _custody_post(args)
    attestation = None
    if args.attestation:
        attestation = json.loads(_P(args.attestation).read_text(encoding="utf-8"))
    receipts = None
    if args.receipts:
        receipts = [json.loads(_P(p).read_text(encoding="utf-8")) for p in args.receipts]
    decision = post.evaluate(
        args.return_id,
        now=args.now,
        attestation=attestation,
        attestation_receipts=receipts,
        expected_acceptance_no=args.acceptance_no,
    )
    _print_json(decision.to_dict())
    return 0 if decision.window == "normal" else 5


def cmd_custody_handover(args: argparse.Namespace) -> int:
    from pathlib import Path as _P

    post = _custody_post(args)
    attestation = None
    if args.attestation:
        attestation = json.loads(_P(args.attestation).read_text(encoding="utf-8"))
    receipts = None
    if args.receipts:
        receipts = [json.loads(_P(p).read_text(encoding="utf-8")) for p in args.receipts]
    try:
        record = post.hand_over(
            args.return_id,
            now=args.now,
            attestation=attestation,
            attestation_receipts=receipts,
            expected_acceptance_no=args.acceptance_no,
            claimant=args.claimant or "",
        )
    except CustodyError as e:
        _print_json({"ok": False, "error": str(e)})
        return 5
    _print_json({"ok": True, "record": record})
    return 0


def cmd_custody_retain(args: argparse.Namespace) -> int:
    post = _custody_post(args)
    record = post.refuse_and_retain(
        args.return_id,
        reason=args.reason,
        now=args.now,
        acceptance_no=args.acceptance_no or "",
        item=args.item or "",
    )
    _print_json({"ok": True, "record": record})
    return 0


def cmd_custody_lookup(args: argparse.Namespace) -> int:
    post = _custody_post(args)
    found = post.lookup_acceptance(args.acceptance_no)
    if found is None:
        _print_json({"acceptance_no": args.acceptance_no, "found": False})
        return 6
    _print_json({"acceptance_no": args.acceptance_no, "found": True, "record": found})
    return 0


def cmd_custody_inventory(args: argparse.Namespace) -> int:
    post = _custody_post(args)
    _print_json(post.inventory())
    return 0


def cmd_custody_tickets(args: argparse.Namespace) -> int:
    post = _custody_post(args)
    _print_json({"tickets": post.tickets()})
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    endpoint = QueryEndpoint(
        args.root,
        terminal=RecoveryTerminal(args.root, sealer=_sealer(args)),
    )

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 - stdlib name
            from urllib.parse import parse_qs, urlparse

            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            try:
                if parsed.path == "/health":
                    self._send(200, {"ok": True})
                elif parsed.path == "/v1/abbreviation":
                    self._send(200, endpoint.abbreviation(qs["name"][0]))
                elif parsed.path == "/v1/locker":
                    self._send(200, endpoint.locker_number(qs["id"][0]))
                elif parsed.path == "/v1/duty":
                    self._send(200, endpoint.duty_roster(qs.get("date", [None])[0]))
                elif parsed.path == "/v1/person":
                    self._send(
                        200,
                        endpoint.person(qs["name"][0], qs.get("date", [None])[0]),
                    )
                else:
                    self._send(404, {"error": "not found"})
            except (KeyError, QueryError) as e:
                self._send(400, {"error": str(e)})
            except Exception as e:  # pragma: no cover - server boundary
                self._send(500, {"error": str(e)})

        def log_message(self, fmt: str, *fmt_args: Any) -> None:
            # The JSON CLI already prints the listening URL; keep tests quiet.
            return

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    _print_json({"serving": f"http://{args.host}:{args.port}", "root": args.root})
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="duty-tape", description=__doc__)
    p.add_argument("--root", default="./duty-terminal-state", help="terminal state directory")
    p.add_argument("--seal-key-file", default=None, help="HMAC key; defaults to public test key")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("init")
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("issue", help="build and seal a tape from CSV tables")
    sp.add_argument("--batch", required=True)
    sp.add_argument("--contacts")
    sp.add_argument("--lockers")
    sp.add_argument("--duty")
    sp.add_argument("--out", required=True)
    sp.add_argument("--now")
    sp.add_argument("--order", default="contacts,lockers,duty")
    sp.set_defaults(func=cmd_issue)

    sp = sub.add_parser("feed", help="feed one tape segment or whole tape")
    sp.add_argument("--tape", required=True)
    sp.add_argument("--expected-batch")
    sp.add_argument("--allow-rejected", action="store_true")
    sp.set_defaults(func=cmd_feed)

    sp = sub.add_parser("status")
    sp.set_defaults(func=cmd_status)

    sp = sub.add_parser("activate", help="reconcile/mount the safest complete group")
    sp.add_argument("--reason", default="operator_activate")
    sp.set_defaults(func=cmd_activate)

    q = sub.add_parser("query")
    qsub = q.add_subparsers(dest="query_kind", required=True)
    qa = qsub.add_parser("abbreviation")
    qa.add_argument("identifier")
    ql = qsub.add_parser("locker")
    ql.add_argument("identifier")
    qd = qsub.add_parser("duty")
    qd.add_argument("date", nargs="?")
    qp = qsub.add_parser("person")
    qp.add_argument("identifier")
    qp.add_argument("--date")
    q.set_defaults(func=cmd_query)

    sp = sub.add_parser("pin")
    sp.add_argument("--kind", default="lockers")
    sp.add_argument("--digest", required=True)
    sp.set_defaults(func=cmd_pin)

    sp = sub.add_parser("unpin")
    sp.add_argument("--kind", default="lockers")
    sp.set_defaults(func=cmd_unpin)

    sp = sub.add_parser("export")
    sp.add_argument("--kind", required=True)
    sp.add_argument("--to", required=True)
    sp.add_argument("--copied-by", default="other-duty-desk")
    sp.set_defaults(func=cmd_export)

    sp = sub.add_parser("notice-copy")
    sp.add_argument("--kind", required=True)
    sp.add_argument("--location", required=True)
    sp.add_argument("--digest")
    sp.add_argument("--copied-by", default="other-duty-desk")
    sp.set_defaults(func=cmd_notice_copy)

    sp = sub.add_parser("history")
    sp.add_argument("--event", action="append")
    sp.add_argument("--verify", action="store_true", help="verify hash-chain integrity")
    sp.set_defaults(func=cmd_history)

    sp = sub.add_parser("tail-failed")
    sp.add_argument("--note", default="tail of recovery tape was unreadable")
    sp.set_defaults(func=cmd_tail_failed)

    sp = sub.add_parser("clear-tmp")
    sp.set_defaults(func=cmd_clear_tmp)

    sp = sub.add_parser("new-revocation")
    sp.add_argument("--out", required=True)
    g = sp.add_mutually_exclusive_group(required=True)
    g.add_argument("--artifact-digest")
    g.add_argument("--batch")
    sp.add_argument("--reason", required=True)
    sp.add_argument("--now")
    sp.set_defaults(func=cmd_revocation_new)

    sp = sub.add_parser("revoke")
    sp.add_argument("--file", required=True)
    sp.set_defaults(func=cmd_revoke)

    sp = sub.add_parser("serve")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8765)
    sp.set_defaults(func=cmd_serve)

    # ---- sealed evidence returns: issuing desk ---------------------------
    sp = sub.add_parser("return-explain", help="explain which witnesses jointly cover a return")
    sp.add_argument("--slip", required=True)
    sp.add_argument("--box-seal", required=True)
    sp.add_argument("--shift", required=True)
    sp.add_argument("--batch", required=True)
    sp.add_argument("--policy", default=POLICY_NORMAL)
    sp.add_argument("--posts", help="CSV with post,person_id,location,name")
    sp.add_argument("--delegations", help="CSV of delegations")
    sp.add_argument("--signatures", help="CSV of witness signatures")
    sp.set_defaults(func=cmd_return_explain)

    sp = sub.add_parser("return-issue", help="seal a return authorization onto a tape")
    sp.add_argument("--slip", required=True)
    sp.add_argument("--box-seal", required=True)
    sp.add_argument("--field-seal")
    sp.add_argument("--shift", required=True)
    sp.add_argument("--batch", required=True)
    sp.add_argument("--policy", default=POLICY_NORMAL)
    sp.add_argument("--posts", required=True)
    sp.add_argument("--delegations")
    sp.add_argument("--signatures", required=True)
    sp.add_argument("--locker")
    sp.add_argument("--out", required=True)
    sp.add_argument("--desk-state", help="directory for issuing-desk records")
    sp.add_argument("--now")
    sp.set_defaults(func=cmd_return_issue)

    sp = sub.add_parser("return-records", help="query the issuing desk's own records for a person")
    sp.add_argument("--person", required=True)
    sp.add_argument("--desk-state", required=True)
    sp.set_defaults(func=cmd_return_records)

    sp = sub.add_parser("evidence-issue", help="seal a physical-evidence record onto a tape")
    sp.add_argument("--return-id", required=True)
    sp.add_argument("--slip", required=True)
    sp.add_argument("--box-seal", required=True)
    sp.add_argument("--field-seal", required=True)
    sp.add_argument("--acceptance-no", required=True)
    sp.add_argument("--item", required=True)
    sp.add_argument("--batch", required=True)
    sp.add_argument("--shift", required=True)
    sp.add_argument("--locker")
    sp.add_argument("--custodian", default="custody-1")
    sp.add_argument("--notes")
    sp.add_argument("--generation", type=int, default=1)
    sp.add_argument("--out", required=True)
    sp.add_argument("--now")
    sp.set_defaults(func=cmd_return_replenish)

    # ---- cross-location attestation -------------------------------------
    sp = sub.add_parser("attest-issue", help="one location's co-verification receipt")
    sp.add_argument("--location", required=True)
    sp.add_argument("--custodian", required=True)
    sp.add_argument("--slot", required=True)
    sp.add_argument("--role", default="self")
    sp.add_argument("--person", required=True)
    sp.add_argument("--slip", required=True)
    sp.add_argument("--box-seal", required=True)
    sp.add_argument("--shift", required=True)
    sp.add_argument("--batch", required=True)
    sp.add_argument("--delegation-id")
    sp.add_argument("--challenge", required=True)
    sp.add_argument("--return-id")
    sp.add_argument("--policy", default="anti_loss")
    sp.add_argument("--valid-until", required=True)
    sp.add_argument("--out", required=True)
    sp.add_argument("--now")
    sp.set_defaults(func=cmd_attest_issue)

    sp = sub.add_parser("attest-conclude", help="co-verify two receipts into a conclusion")
    sp.add_argument("--receipts", nargs="+", required=True)
    sp.add_argument("--slip", required=True)
    sp.add_argument("--box-seal", required=True)
    sp.add_argument("--shift", required=True)
    sp.add_argument("--batch", required=True)
    sp.add_argument("--delegation-id")
    sp.add_argument("--return-id")
    sp.add_argument("--out", required=True)
    sp.add_argument("--now")
    sp.set_defaults(func=cmd_attest_conclude)

    # ---- custody post ----------------------------------------------------
    sp = sub.add_parser("custody-evaluate", help="decide normal / dual-only / retain")
    sp.add_argument("--return-id", required=True)
    sp.add_argument("--attestation")
    sp.add_argument("--receipts", nargs="+")
    sp.add_argument("--acceptance-no")
    sp.add_argument("--now")
    sp.set_defaults(func=cmd_custody_evaluate)

    sp = sub.add_parser("custody-handover", help="perform a real local handover")
    sp.add_argument("--return-id", required=True)
    sp.add_argument("--attestation")
    sp.add_argument("--receipts", nargs="+")
    sp.add_argument("--acceptance-no")
    sp.add_argument("--claimant")
    sp.add_argument("--now")
    sp.set_defaults(func=cmd_custody_handover)

    sp = sub.add_parser("custody-retain", help="record that evidence is retained")
    sp.add_argument("--return-id", required=True)
    sp.add_argument("--reason", required=True)
    sp.add_argument("--acceptance-no")
    sp.add_argument("--item")
    sp.add_argument("--now")
    sp.set_defaults(func=cmd_custody_retain)

    sp = sub.add_parser("custody-lookup", help="claimant checks an acceptance number")
    sp.add_argument("--acceptance-no", required=True)
    sp.add_argument("--now")
    sp.set_defaults(func=cmd_custody_lookup)

    sp = sub.add_parser("custody-inventory", help="reconcile evidence, authorizations, handovers")
    sp.add_argument("--now")
    sp.set_defaults(func=cmd_custody_inventory)

    sp = sub.add_parser("custody-tickets", help="all current custody ticket states")
    sp.add_argument("--now")
    sp.set_defaults(func=cmd_custody_tickets)

    return p


def main(argv: List[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (
        RecoveryError,
        QueryError,
        ReceiptError,
        ProtocolError,
        OSError,
        ReturnDeskError,
        CustodyError,
        AttestationError,
    ) as e:
        _print_json({"error": str(e)})
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
