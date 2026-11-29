"""Command line interface for issuing, recovering, and querying duty tapes."""

from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List

from .protocol import (
    ENV_EXERCISE,
    ENV_PRODUCTION,
    ProtocolError,
    build_artifact,
    dependency_pin,
    seal_artifact,
    write_tape,
)
from .query import QueryEndpoint, QueryError
from .receiver import RecoveryError, RecoveryTerminal
from .sealer import ReceiptError, TestSealer, new_revocation


def _registry(args: argparse.Namespace):
    from .environment import TrainingRegistry

    path = args.registry or str(Path(args.root) / "training-registry.json")
    return TrainingRegistry(path, sealer=_sealer(args))


def _exercise_terminal(args: argparse.Namespace):
    from .environment import ExerciseTerminal

    return ExerciseTerminal(args.root, sealer=_sealer(args), registry=_registry(args))


def _front_desk(args: argparse.Namespace):
    from .environment import ProductionFrontDesk

    return ProductionFrontDesk(
        args.root,
        sealer=_sealer(args),
        training_registry=_registry(args),
        slipbook_path=args.slipbook,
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
    environment = getattr(args, "environment", ENV_PRODUCTION) or ENV_PRODUCTION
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
            environment=environment,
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
            environment=environment,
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
            environment=environment,
            dependencies=[dependency_pin(lockers)],
        )
        seal_artifact(duty, sealer)
        # Desired tape order: independently useful contacts first, then the
        # duty dependency and duty itself.
        artifacts.append(duty)

    if args.order:
        rank = {kind: i for i, kind in enumerate(args.order.split(","))}
        artifacts.sort(key=lambda a: rank.get(a["header"]["kind"], 99))

    mark = getattr(args, "mark", None)
    write_tape(args.out, artifacts, mark=mark)
    _print_json(
        {
            "tape": args.out,
            "batch": args.batch,
            "environment": environment,
            "artifacts": [
                {
                    "kind": a["header"]["kind"],
                    "generation": a["header"]["generation"],
                    "artifact_id": a["artifact_id"],
                    "digest": a["digest"],
                    "environment": a["header"]["environment"],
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


def cmd_training_register_device(args: argparse.Namespace) -> int:
    reg = _registry(args)
    dev = reg.register_device(
        args.device_id,
        role=args.role,
        mark_output=args.mark_output,
        addressed_storage=args.addressed_storage,
        tail_characterization=args.tail_characterization,
        available=args.available,
        practice_cap=args.practice_cap,
        practice_lockers=args.practice_locker,
    )
    _print_json(dev)
    return 0


def cmd_training_register_port(args: argparse.Namespace) -> int:
    reg = _registry(args)
    reg.register_output_port(args.port_id, bound_tail=args.bound_tail)
    _print_json(reg.status())
    return 0


def cmd_training_register_lockers(args: argparse.Namespace) -> int:
    reg = _registry(args)
    lockers = reg.register_practice_lockers(args.locker)
    _print_json({"practice_lockers": lockers})
    return 0


def cmd_training_disable_locker(args: argparse.Namespace) -> int:
    reg = _registry(args)
    reg.disable_exercise_locker(args.locker_id)
    _print_json({"disabled_exercise_lockers": reg.disabled_exercise_lockers()})
    return 0


def cmd_training_bind(args: argparse.Namespace) -> int:
    reg = _registry(args)
    env_source = args.environment_source
    if args.mode == "output_port":
        dev = reg.bind_output_port(
            args.device_id,
            args.port_id,
            delivery_capability=args.seats,
            capability_source=args.capability_source,
            training_commission=args.training_commission,
            environment_source=env_source,
            expected_batch_prefix=args.expected_batch_prefix,
            expected_mark=args.expected_mark,
            allowed_lockers=args.practice_locker,
        )
    else:
        dev = reg.bind_whole_machine(
            args.device_id,
            delivery_capability=args.seats,
            capability_source=args.capability_source,
            training_commission=args.training_commission,
            environment_source=env_source,
            expected_batch_prefix=args.expected_batch_prefix,
            expected_mark=args.expected_mark,
            allowed_lockers=args.practice_locker,
            output_port=args.port_id,
        )
    _print_json(dev)
    return 0


def cmd_training_release(args: argparse.Namespace) -> int:
    reg = _registry(args)
    reg.release_device(args.device_id, availability=args.availability)
    _print_json({"released": args.device_id, "devices": reg.status()["devices"]})
    return 0


def cmd_training_replace_port(args: argparse.Namespace) -> int:
    reg = _registry(args)
    reg.replace_output_port(args.old_port, new_port_id=args.new_port)
    _print_json(reg.status()["output_ports"])
    return 0


def cmd_training_status(args: argparse.Namespace) -> int:
    _print_json(_registry(args).status())
    return 0


def cmd_training_lookup(args: argparse.Namespace) -> int:
    _print_json(_registry(args).lookup(args.number))
    return 0


def cmd_training_incidents(args: argparse.Namespace) -> int:
    _print_json({"incidents": _registry(args).incidents()})
    return 0


def cmd_exercise_feed(args: argparse.Namespace) -> int:
    terminal = _exercise_terminal(args)
    options: Dict[str, Any] = {}
    if args.output_port:
        options["output_port"] = args.output_port
    if args.mark:
        options["require_mark"] = args.mark
    if args.batch_prefix:
        options["require_batch_prefix"] = args.batch_prefix
    result = terminal.feed_bytes(
        Path(args.tape).read_bytes(),
        source=args.tape,
        device_id=args.device_id,
        options=options or None,
        rely_on=args.rely_on,
    )
    _print_json(result)
    return 0 if result["accepted"] else 2


def cmd_exercise_redeem(args: argparse.Namespace) -> int:
    terminal = _exercise_terminal(args)
    result = terminal.redeem(
        args.number,
        device_id=args.device_id,
        output_port=args.output_port,
        rely_on=args.rely_on,
        person_id=args.person,
        date=args.date,
    )
    _print_json(result)
    return 0 if result["redeemed"] else 1


def cmd_exercise_view(args: argparse.Namespace) -> int:
    _print_json(_exercise_terminal(args).view())
    return 0


def cmd_front_issue_slip(args: argparse.Namespace) -> int:
    desk = _front_desk(args)
    _print_json(
        desk.issue_slip(
            args.number,
            locker_id=args.locker_id,
            person_id=args.person,
            batch=args.batch,
            date=args.date,
        )
    )
    return 0


def cmd_front_present(args: argparse.Namespace) -> int:
    desk = _front_desk(args)
    if args.ticket:
        result = desk.present_ticket(args.number)
    else:
        result = desk.present_slip(
            args.number, origin_batch=args.origin_batch, origin_port=args.origin_port
        )
    _print_json(result)
    return 0 if result.get("opened") else 1


def cmd_front_open(args: argparse.Namespace) -> int:
    desk = _front_desk(args)
    _print_json(desk.open_locker(args.locker_id, date=args.date, person_id=args.person))
    return 0


def cmd_front_trace(args: argparse.Namespace) -> int:
    _print_json(_front_desk(args).trace(args.number))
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
    p.add_argument(
        "--registry",
        default=None,
        help="training registry path (default: ROOT/training-registry.json)",
    )
    p.add_argument("--slipbook", default=None, help="production slipbook path")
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
    sp.add_argument(
        "--environment",
        choices=[ENV_PRODUCTION, ENV_EXERCISE],
        default=ENV_PRODUCTION,
        help="production (default) or exercise; bound into every header/receipt",
    )
    sp.add_argument("--mark", help="optional physical output mark stamped on records")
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

    # ---------------------------------------------------------------- training
    tr = sub.add_parser("training", help="training supervisor's local window")
    trsub = tr.add_subparsers(dest="training_cmd", required=True)

    t = trsub.add_parser("register-device", help="record a local readable tape drive")
    t.add_argument("device_id")
    t.add_argument("--role", default="read_drive")
    t.add_argument("--mark-output", action="store_true")
    t.add_argument("--addressed-storage", action="store_true")
    t.add_argument("--tail-characterization")
    t.add_argument("--unavailable", dest="available", action="store_false")
    t.add_argument("--practice-cap", type=int)
    t.add_argument("--practice-locker", action="append", default=[])
    t.set_defaults(func=cmd_training_register_device)

    t = trsub.add_parser("register-port", help="record an outward output port")
    t.add_argument("port_id")
    t.add_argument("--bound-tail")
    t.set_defaults(func=cmd_training_register_port)

    t = trsub.add_parser("register-lockers", help="register exercise counters")
    t.add_argument("--locker", action="append", required=True)
    t.set_defaults(func=cmd_training_register_lockers)

    t = trsub.add_parser("disable-locker", help="switch an exercise locker off")
    t.add_argument("locker_id")
    t.set_defaults(func=cmd_training_disable_locker)

    t = trsub.add_parser("bind", help="isolate a machine or output port for training")
    t.add_argument("device_id")
    t.add_argument("--mode", choices=["whole_machine", "output_port"], default="whole_machine")
    t.add_argument("--port-id")
    t.add_argument("--seats", type=int, default=2)
    t.add_argument("--capability-source", default="issuance_desk")
    t.add_argument("--training-commission")
    t.add_argument("--environment-source")
    t.add_argument("--expected-batch-prefix")
    t.add_argument("--expected-mark")
    t.add_argument("--practice-locker", action="append", default=[])
    t.set_defaults(func=cmd_training_bind)

    t = trsub.add_parser("release-device", help="detach a machine (keeps identity)")
    t.add_argument("device_id")
    t.add_argument("--availability", default="borrowed_elsewhere")
    t.set_defaults(func=cmd_training_release)

    t = trsub.add_parser("replace-port", help="swap the dedicated output port")
    t.add_argument("old_port")
    t.add_argument("new_port")
    t.set_defaults(func=cmd_training_replace_port)

    t = trsub.add_parser("status")
    t.set_defaults(func=cmd_training_status)

    t = trsub.add_parser("lookup", help="coach lookup by short number")
    t.add_argument("number")
    t.set_defaults(func=cmd_training_lookup)

    t = trsub.add_parser("incidents", help="cross-environment presentation trace")
    t.set_defaults(func=cmd_training_incidents)

    # ---------------------------------------------------------------- exercise
    ex = sub.add_parser("exercise", help="exercise-side terminal (never production)")
    exsub = ex.add_subparsers(dest="exercise_cmd", required=True)

    e = exsub.add_parser("feed", help="recover a sealed exercise volume")
    e.add_argument("--tape", required=True)
    e.add_argument("--device-id")
    e.add_argument("--output-port")
    e.add_argument("--mark")
    e.add_argument("--batch-prefix")
    e.add_argument("--rely-on", choices=["dedicated_exit", "message_source"], default="dedicated_exit")
    e.set_defaults(func=cmd_exercise_feed)

    e = exsub.add_parser("redeem", help="sign a training receipt for a practice ticket")
    e.add_argument("number")
    e.add_argument("--device-id")
    e.add_argument("--output-port")
    e.add_argument("--rely-on", choices=["dedicated_exit", "message_source"], default="dedicated_exit")
    e.add_argument("--person")
    e.add_argument("--date")
    e.set_defaults(func=cmd_exercise_redeem)

    e = exsub.add_parser("view")
    e.set_defaults(func=cmd_exercise_view)

    # -------------------------------------------------------------- front desk
    fd = sub.add_parser("front-desk", help="real business counter")
    fdsub = fd.add_subparsers(dest="front_cmd", required=True)

    f = fdsub.add_parser("issue-slip", help="record a real paper slip on a production roll")
    f.add_argument("number")
    f.add_argument("--locker-id", required=True)
    f.add_argument("--person", required=True)
    f.add_argument("--batch", required=True)
    f.add_argument("--date")
    f.set_defaults(func=cmd_front_issue_slip)

    f = fdsub.add_parser("present", help="present a short number at the business counter")
    f.add_argument("number")
    f.add_argument("--origin-batch")
    f.add_argument("--origin-port")
    f.add_argument("--ticket", action="store_true", help="present an exercise ticket")
    f.set_defaults(func=cmd_front_present)

    f = fdsub.add_parser("open", help="open a real locker from the real roster")
    f.add_argument("locker_id")
    f.add_argument("--date")
    f.add_argument("--person")
    f.set_defaults(func=cmd_front_open)

    f = fdsub.add_parser("trace", help="look up a short number's known origins/incidents")
    f.add_argument("number")
    f.set_defaults(func=cmd_front_trace)

    sp = sub.add_parser("serve")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8765)
    sp.set_defaults(func=cmd_serve)

    return p


def main(argv: List[str] | None = None) -> int:
    from .environment import ExerciseError

    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (RecoveryError, QueryError, ReceiptError, ProtocolError, ExerciseError, OSError) as e:
        _print_json({"error": str(e)})
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
