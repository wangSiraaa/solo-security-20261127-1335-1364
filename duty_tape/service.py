"""Runnable delegated-reading service (the chosen business: open delegation).

One service instance owns:

    <root>/terminal/                 sealed duty-tape recovery terminal
    <root>/rooms/<room_id>/cases.json    that room's own case numbers/pages
    <root>/rooms/<room_id>/access.jsonl  that room's hash-chained access ledger
    <root>/warrants/<warrant_id>.json    sealed delegation warrants

It accepts two applications against a single open warrant:

* a freshly registered count case (C5) -> delivered, because the open warrant
  bounds a later choice by class + single-item cap without knowing its number;
* a per-case-approval case (C9) -> left as a pending item with a retrievable
  reason, because the open warrant can never grant per-case approval.

Everything is on disk; re-running any command is a fresh process, so restarts
are exercised naturally.  Only simulated identities and seals are used.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

from .delegation import desk_verdict_for_warrant, issue_delegation
from .protocol import build_artifact, dependency_pin, seal_artifact, write_tape
from .reading_room import CaseDesk, ReadingRoom
from .receiver import RecoveryTerminal
from .sealer import TestSealer


def _print(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True))


def _sealer(args: argparse.Namespace) -> TestSealer:
    return TestSealer.from_key_file(getattr(args, "seal_key_file", None))


def _now(args: argparse.Namespace) -> str:
    return getattr(args, "now", None) or "2026-11-29T20:00:00+00:00"


def _terminal(root: Path, sealer: TestSealer, now: str) -> RecoveryTerminal:
    return RecoveryTerminal(root / "terminal", sealer=sealer, clock=lambda: now)


def _room(root: Path, room_id: str, sealer: TestSealer, now: str) -> ReadingRoom:
    room_dir = root / "rooms" / room_id
    desk = CaseDesk(room_dir / "cases.json", clock=lambda: now)
    return ReadingRoom(
        room_id=room_id,
        desk=desk,
        access_log_path=room_dir / "access.jsonl",
        sealer=sealer,
        clock=lambda: now,
    )


def _warrant_path(root: Path, warrant_id: str) -> Path:
    return root / "warrants" / f"{warrant_id}.json"


def _load_warrant(root: Path, ref: str) -> Dict[str, Any]:
    p = Path(ref)
    if not p.exists():
        p = _warrant_path(root, ref)
    return json.loads(p.read_text(encoding="utf-8"))


# --------------------------------------------------------------- commands

def cmd_issue_batch(args: argparse.Namespace) -> int:
    sealer = _sealer(args)
    now = _now(args)
    root = Path(args.root)
    root.mkdir(parents=True, exist_ok=True)
    contacts = build_artifact(batch=args.batch, kind="contacts", generation=args.contacts_gen,
                              body=Path(args.contacts).read_text(encoding="utf-8"), issued_at=now)
    lockers = build_artifact(batch=args.batch, kind="lockers", generation=args.lockers_gen,
                             body=Path(args.lockers).read_text(encoding="utf-8"), issued_at=now)
    duty = build_artifact(batch=args.batch, kind="duty", generation=args.duty_gen,
                          body=Path(args.duty).read_text(encoding="utf-8"), issued_at=now,
                          dependencies=[dependency_pin(lockers)])
    for art in (contacts, lockers, duty):
        seal_artifact(art, sealer)
    tape = root / "volumes" / f"{args.batch}.jsonl"
    write_tape(tape, [contacts, lockers, duty])
    result = _terminal(root, sealer, now).feed_file(tape)
    _print({"tape": str(tape), "verified": len(result["verified"]), "rejected": result["rejected"],
            "duty_digest": duty["digest"], "duty_artifact_id": duty["artifact_id"]})
    return 2 if result["rejected"] else 0


def cmd_issue_warrant(args: argparse.Namespace) -> int:
    sealer = _sealer(args)
    now = _now(args)
    root = Path(args.root)
    term = _terminal(root, sealer, now)
    duty = term.get_artifact(args.duty_digest)
    if duty is None:
        raise SystemExit(f"no verified duty artifact {args.duty_digest!r} at this root")
    try:
        result = issue_delegation(
            term, sealer, duty,
            post=args.post, shift=args.shift,
            original_person_id=args.original, delegate_person_id=args.delegate,
            mode="open", item_classes=args.item_class,
            allow_custodian_approval=args.allow_custodian_approval,
            max_items=args.max_items,
            valid_from=args.valid_from, valid_until=args.valid_until,
            issued_at=now, warrant_id=args.warrant_id,
        )
    except Exception as e:  # delegation basis failed
        _print({"error": str(e)})
        return 1
    w = result["warrant"]
    wid = w["payload"]["warrant_id"]
    path = _warrant_path(root, wid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(w, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _print({"warrant_file": str(path), "warrant_digest": w["payload"]["warrant_digest"],
            "mode": "open", "verdict": result["verdict"]})
    return 0


def cmd_register_case(args: argparse.Namespace) -> int:
    sealer, now = _sealer(args), _now(args)
    room = _room(Path(args.root), args.room, sealer, now)
    if args.page_text is not None:
        text = args.page_text
    elif args.page_file is not None:
        text = Path(args.page_file).read_text(encoding="utf-8")
    else:
        text = f"{args.case} page (registered)\n"
    room.desk.register_case(args.case, post=args.post, item_class=args.item_class,
                            registered_by=args.by, note=args.note)
    page = room.desk.add_page(args.case, text=text, added_by=args.by)
    _print({"case_id": args.case, "post": args.post, "item_class": args.item_class,
            "version": page["version"], "digest": page["digest"]})
    return 0


def cmd_add_page(args: argparse.Namespace) -> int:
    sealer, now = _sealer(args), _now(args)
    room = _room(Path(args.root), args.room, sealer, now)
    text = args.page_text if args.page_text is not None else Path(args.page_file).read_text(encoding="utf-8")
    page = room.desk.add_page(args.case, text=text, added_by=args.by)
    _print({"case_id": args.case, "version": page["version"], "digest": page["digest"],
            "post_at_creation": page["post_at_creation"]})
    return 0


def cmd_reassign(args: argparse.Namespace) -> int:
    sealer, now = _sealer(args), _now(args)
    room = _room(Path(args.root), args.room, sealer, now)
    case = room.reassign_case(args.case, to_post=args.to_post, by=args.by, note=args.note)
    _print({"case_id": args.case, "new_post": case["post"],
            "reassignments": case["reassignments"]})
    return 0


def cmd_entry(args: argparse.Namespace) -> int:
    sealer, now = _sealer(args), _now(args)
    room = _room(Path(args.root), args.room, sealer, now)
    ev = room.log_entry(person_id=args.person_id, at=args.at or now, note=args.note)
    _print({"room": args.room, "person_id": args.person_id, "entered_at": ev["entered_at"]})
    return 0


def cmd_intake(args: argparse.Namespace) -> int:
    sealer, now = _sealer(args), _now(args)
    root = Path(args.root)
    room = _room(root, args.room, sealer, now)
    warrant = _load_warrant(root, args.warrant)
    term = _terminal(root, sealer, now)
    verdict = desk_verdict_for_warrant(term, warrant)
    if args.approved_case:
        verdict["approved_case"] = args.approved_case
    result = room.intake(
        warrant=warrant, desk_verdict=verdict, person_id=args.person_id,
        case_id=args.case, version=args.version, want_current=args.current,
        recorded_at=args.recorded_at or now, note=args.note,
    )
    _print(result)
    return 0 if result["decision"] == "accepted" else 3


def cmd_pending(args: argparse.Namespace) -> int:
    sealer, now = _sealer(args), _now(args)
    room = _room(Path(args.root), args.room, sealer, now)
    _print({"room": args.room, "pending": room.pending_items(),
            "ledger": room.ledger.verify()})
    return 0


def cmd_check_warrant(args: argparse.Namespace) -> int:
    sealer, now = _sealer(args), _now(args)
    root = Path(args.root)
    warrant = _load_warrant(root, args.warrant)
    term = _terminal(root, sealer, now)
    verdict = desk_verdict_for_warrant(term, warrant)
    _print({"warrant_id": warrant["payload"]["warrant_id"],
            "warrant_digest": warrant["payload"]["warrant_digest"],
            "mode": warrant["payload"]["mode"], "post": warrant["payload"]["post"],
            "shift": warrant["payload"]["shift"], "desk_verdict": verdict})
    return 0 if verdict["verified"] else 3


def cmd_history(args: argparse.Namespace) -> int:
    sealer, now = _sealer(args), _now(args)
    room = _room(Path(args.root), args.room, sealer, now)
    if args.verify:
        _print(room.ledger.verify())
    else:
        _print(room.ledger.events(args.event))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="delegation-desk", description=__doc__)
    p.add_argument("--root", default="./delegation-state")
    p.add_argument("--seal-key-file", default=None)
    p.add_argument("--now", default=None)
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("issue-batch", help="build+seal a duty volume and feed it")
    sp.add_argument("--batch", required=True)
    sp.add_argument("--contacts", required=True)
    sp.add_argument("--lockers", required=True)
    sp.add_argument("--duty", required=True)
    sp.add_argument("--contacts-gen", type=int, default=1)
    sp.add_argument("--lockers-gen", type=int, default=1)
    sp.add_argument("--duty-gen", type=int, default=1)
    sp.set_defaults(func=cmd_issue_batch)

    sp = sub.add_parser("issue-warrant", help="issue an open delegation warrant")
    sp.add_argument("--duty-digest", required=True)
    sp.add_argument("--post", required=True)
    sp.add_argument("--shift", required=True)
    sp.add_argument("--original", required=True)
    sp.add_argument("--delegate", required=True)
    sp.add_argument("--item-class", action="append", required=True)
    sp.add_argument("--allow-custodian-approval", action="store_true")
    sp.add_argument("--max-items", type=int, default=1)
    sp.add_argument("--valid-from")
    sp.add_argument("--valid-until")
    sp.add_argument("--warrant-id")
    sp.set_defaults(func=cmd_issue_warrant)

    sp = sub.add_parser("register-case")
    sp.add_argument("--room", required=True)
    sp.add_argument("--case", required=True)
    sp.add_argument("--post", required=True)
    sp.add_argument("--item-class", required=True)
    sp.add_argument("--page-text")
    sp.add_argument("--page-file")
    sp.add_argument("--by", default="reading-room-clerk")
    sp.add_argument("--note", default="")
    sp.set_defaults(func=cmd_register_case)

    sp = sub.add_parser("add-page")
    sp.add_argument("--room", required=True)
    sp.add_argument("--case", required=True)
    sp.add_argument("--page-text")
    sp.add_argument("--page-file")
    sp.add_argument("--by", default="reading-room-clerk")
    sp.set_defaults(func=cmd_add_page)

    sp = sub.add_parser("reassign")
    sp.add_argument("--room", required=True)
    sp.add_argument("--case", required=True)
    sp.add_argument("--to-post", required=True)
    sp.add_argument("--by", default="supervisor")
    sp.add_argument("--note", default="")
    sp.set_defaults(func=cmd_reassign)

    sp = sub.add_parser("entry")
    sp.add_argument("--room", required=True)
    sp.add_argument("--person-id", required=True)
    sp.add_argument("--at")
    sp.add_argument("--note", default="")
    sp.set_defaults(func=cmd_entry)

    sp = sub.add_parser("intake")
    sp.add_argument("--room", required=True)
    sp.add_argument("--warrant", required=True)
    sp.add_argument("--person-id", required=True)
    sp.add_argument("--case", required=True)
    sp.add_argument("--version", type=int)
    sp.add_argument("--current", action="store_true")
    sp.add_argument("--recorded-at")
    sp.add_argument("--approved-case")
    sp.add_argument("--note", default="")
    sp.set_defaults(func=cmd_intake)

    sp = sub.add_parser("pending")
    sp.add_argument("--room", required=True)
    sp.set_defaults(func=cmd_pending)

    sp = sub.add_parser("check-warrant")
    sp.add_argument("--warrant", required=True)
    sp.set_defaults(func=cmd_check_warrant)

    sp = sub.add_parser("history")
    sp.add_argument("--room", required=True)
    sp.add_argument("--event", action="append")
    sp.add_argument("--verify", action="store_true")
    sp.set_defaults(func=cmd_history)

    return p


def main(argv: List[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as e:  # service boundary: report, don't traceback
        _print({"error": str(e)})
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
