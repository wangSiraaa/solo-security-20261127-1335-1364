"""Command-line interface for the local collaborative editor."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .privacy import assert_clean, safe_json_dumps, scan_for_leaks
from .workspace import Workspace


def _print_json(value: Any) -> None:
    print(safe_json_dumps(value), end="")


def _anchors_from_args(values: Optional[Sequence[str]]) -> List[Tuple[str, str]]:
    anchors: List[Tuple[str, str]] = []
    for value in values or []:
        if "=" not in value:
            raise argparse.ArgumentTypeError("anchor must be ID=TEXT")
        anchor_id, text = value.split("=", 1)
        anchors.append((anchor_id, text))
    if not anchors:
        raise argparse.ArgumentTypeError("at least one --anchor is required")
    return anchors


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="collab-editor")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="initialize a workspace")
    p.add_argument("--root", required=True)
    p.add_argument("--role", choices=["museum", "coop"], default="museum")
    p.add_argument("--author", required=True)
    p.add_argument("--anchor", action="append", help="public anchor, e.g. A1=正文")
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("deliver", help="deliver an autonomous public history to coop")
    p.add_argument("--from", dest="source", required=True)
    p.add_argument("--to", required=True)
    p.add_argument("--packet")

    p = sub.add_parser("text", help="print current public text")
    p.add_argument("--root", required=True)

    p = sub.add_parser("edit", help="make a public edit or a museum mixed edit")
    p.add_argument("--root", required=True)
    p.add_argument("--anchor", required=True)
    p.add_argument("--text", required=True, help="replacement text")
    p.add_argument("--old")
    p.add_argument("--start", type=int)
    p.add_argument("--end", type=int)
    p.add_argument("--occurrence", type=int, default=0)
    p.add_argument("--mixed-note", help="museum-only note to update in one mixed transaction")
    p.add_argument("--note-id", help="existing private annotation to revise in the mixed transaction")
    p.add_argument("--note-placement", choices=["before", "after"], default="before")

    p = sub.add_parser("note", help="add a pure museum-private annotation")
    p.add_argument("--root", required=True)
    p.add_argument("--anchor", required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--placement", choices=["before", "after"], default="before")

    p = sub.add_parser("undo", help="undo own latest/specified operation")
    p.add_argument("--root", required=True)
    p.add_argument("--op")
    p.add_argument("--mixed", help="museum internal mixed op id; applies delivery policy")

    p = sub.add_parser("redo", help="redo own undone operation")
    p.add_argument("--root", required=True)

    p = sub.add_parser(
        "withdraw-delivered",
        help="coop branch appends a public withdrawal of a delivered change",
    )
    p.add_argument("--root", required=True)
    p.add_argument("--op", required=True)

    p = sub.add_parser("push", help="write a sanitized public packet")
    p.add_argument("--root", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--peer")

    p = sub.add_parser("merge", help="three-way merge a public packet")
    p.add_argument("--root", required=True)
    p.add_argument("--packet", required=True)
    p.add_argument("--answer-out")

    p = sub.add_parser("ack", help="acknowledge a merge answer and confirm common base")
    p.add_argument("--root", required=True)
    p.add_argument("--answer", required=True)

    p = sub.add_parser("resolve", help="resolve a public conflict sheet")
    p.add_argument("--root", required=True)
    p.add_argument("--conflict", required=True)
    p.add_argument("--choice", choices=["ours", "theirs", "text"], required=True)
    p.add_argument("--text")

    p = sub.add_parser("audit", help="scan counterpart-readable files for private markers")
    p.add_argument("--external", action="append", required=True)
    p.add_argument("--canary", action="append", default=[])

    p = sub.add_parser("demo", help="run the built-in end-to-end scenario")
    p.add_argument("--root", default="demo-run")

    p = sub.add_parser("workflow", help="run the clearance + broadcast-window scenario")
    p.add_argument("--root", default="workflow-run")

    p = sub.add_parser(
        "approve", help="freeze a narrow approval to a stable segment anchor"
    )
    p.add_argument("--root", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--anchor", required=True)
    p.add_argument("--group", help="comma-separated extra anchors in the approved group")
    p.add_argument(
        "--condition",
        action="append",
        default=[],
        help="anchor=token the reviewers relied on (repeatable)",
    )
    p.add_argument("--audience", required=True)
    p.add_argument("--scope", default="public")
    p.add_argument("--reviewer", action="append", default=[], help="role=name")
    p.add_argument("--out", required=True)

    p = sub.add_parser("recheck", help="recheck approvals against the current script")
    p.add_argument("--root", required=True)
    p.add_argument("--approval", action="append", required=True)
    p.add_argument("--out")

    p = sub.add_parser("rebind", help="re-bind a surviving approval to the current copy")
    p.add_argument("--root", required=True)
    p.add_argument("--approval", required=True)
    p.add_argument("--out", required=True)

    p = sub.add_parser("broadcast", help="simulate the broadcast window for one day")
    p.add_argument("--root", required=True)
    p.add_argument("--approval", action="append", required=True)
    p.add_argument("--day", required=True, help="JSON with audience/programs/air_order")
    p.add_argument("--substitutions", help="optional JSON {anchor: {audiences,text,...}}")
    p.add_argument("--out", required=True)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "init":
        ws = Workspace.init(
            args.root,
            role=args.role,
            author=args.author,
            anchors=_anchors_from_args(args.anchor),
            force=args.force,
        )
        _print_json({"status": "initialized", "root": str(ws.root), "role": ws.role})
        return 0

    if args.command == "demo":
        from .demo import run_demo

        report = run_demo(Path(args.root))
        _print_json(report)
        return 0 if report.get("ok") else 1

    if args.command == "workflow":
        from .workflow import run_workflow

        report = run_workflow(Path(args.root))
        _print_json(report)
        return 0 if report.get("ok") else 1

    if args.command == "audit":
        findings = scan_for_leaks(args.external, args.canary)
        _print_json({"clean": not findings, "findings": findings})
        return 0 if not findings else 4

    if args.command == "deliver":
        source = Workspace(args.source)
        result = source.deliver_to(args.to, exchange_packet=args.packet)
        _print_json(
            {
                "status": "delivered",
                "to": args.to,
                "packet": result["packet"]["packet_id"] if result["packet"] else None,
                "policy": result["policy"],
            }
        )
        return 0

    ws = Workspace(args.root)

    if args.command == "text":
        sys.stdout.write(ws.public_text())
        return 0

    if args.command == "edit":
        kwargs = dict(
            start=args.start,
            end=args.end,
            old=args.old,
            occurrence=args.occurrence,
        )
        if args.mixed_note:
            result = ws.mixed_edit(
                args.anchor,
                args.text,
                args.mixed_note,
                placement=args.note_placement,
                note_id=args.note_id,
                **kwargs,
            )
            _print_json(result)
        else:
            op = ws.edit(args.anchor, args.text, **kwargs)
            _print_json(op)
        return 0

    if args.command == "note":
        note = ws.add_private_note(args.anchor, args.text, args.placement)
        _print_json(note)
        return 0

    if args.command == "undo":
        if args.mixed:
            result = ws.undo_mixed(args.mixed)
            _print_json(result)
            return 0
        op = ws.undo(args.op)
        _print_json(op)
        return 0

    if args.command == "redo":
        _print_json(ws.redo())
        return 0

    if args.command == "withdraw-delivered":
        _print_json(ws.withdraw_delivered(args.op))
        return 0

    if args.command == "push":
        packet = ws.push(args.out, peer=args.peer)
        _print_json(
            {"status": "pushed", "packet_id": packet["packet_id"], "out": args.out}
        )
        return 0

    if args.command == "merge":
        report = ws.merge_packet(args.packet, answer_out=args.answer_out)
        _print_json(report)
        return 3 if report.get("status") == "conflict" else 0

    if args.command == "ack":
        _print_json(ws.acknowledge_answer(args.answer))
        return 0

    if args.command == "resolve":
        op = ws.resolve_conflict(args.conflict, args.choice, text=args.text)
        _print_json(op)
        return 0

    if args.command == "approve":
        from .clearance import make_approval
        from .workspace import write_json

        group: List[str] = []
        if args.group:
            group = [g.strip() for g in args.group.split(",") if g.strip()]
        conditions = []
        for value in args.condition:
            if "=" not in value:
                raise SystemExit("--condition must be anchor=token")
            anchor_id, token = value.split("=", 1)
            conditions.append({"anchor": anchor_id, "token": token})
        reviewers: Dict[str, str] = {}
        for value in args.reviewer:
            if "=" in value:
                role, name = value.split("=", 1)
                reviewers[role] = name
        approval = make_approval(
            args.id,
            anchor=args.anchor,
            doc=ws.doc,
            group=group,
            conditions=conditions,
            audience=args.audience,
            scope=args.scope,
            reviewers=reviewers,
            issued_head=ws.doc["head"],
        )
        write_json(Path(args.out), approval)
        _print_json({"status": "approved", "id": approval["id"], "out": args.out})
        return 0

    if args.command == "recheck":
        from .clearance import recheck_clearance
        from .workspace import read_json, write_json

        approvals = [read_json(Path(path)) for path in args.approval]
        report = recheck_clearance(approvals, ws.doc)
        if args.out:
            write_json(Path(args.out), report)
        _print_json(report)
        return 0 if report["rereview_count"] == 0 else 5

    if args.command == "rebind":
        from .clearance import rebind_approval
        from .workspace import read_json, write_json

        approval = read_json(Path(args.approval))
        rebound = rebind_approval(approval, ws.doc)
        write_json(Path(args.out), rebound)
        _print_json({"status": "rebound", "id": rebound["id"], "out": args.out})
        return 0

    if args.command == "broadcast":
        from .broadcast import build_run
        from .clearance import to_clearance_set
        from .workspace import read_json, write_json

        approvals = [read_json(Path(path)) for path in args.approval]
        day = read_json(Path(args.day))
        substitutions = read_json(Path(args.substitutions)) if args.substitutions else {}
        air_order = day.get("air_order") or [
            segment for program in day.get("programs", []) for segment in program.get("segments", [])
        ]
        run = build_run(
            day=day,
            air_order=air_order,
            doc=ws.doc,
            approvals=approvals,
            substitutions=substitutions,
            run_id=day.get("id", "run"),
        )
        cleared = to_clearance_set(approvals)
        output = {"run": run, "clearance": cleared}
        write_json(Path(args.out), output)
        _print_json(run)
        return 0

    parser.error(f"unhandled command {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
