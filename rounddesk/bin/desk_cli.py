#!/usr/bin/env python3
"""独立公告席命令行（持有公告席私钥的机构侧入口）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rdlib.desk import AnnouncementDesk, DeskRejected  # noqa: E402


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True))


def cmd_init(a: argparse.Namespace) -> int:
    trust = dict(kv.split("=", 1) for kv in a.trust)
    AnnouncementDesk.initialize(
        a.root, location=a.location, key_id=a.key_id,
        window_start=a.window_start, window_length=a.window_length,
        trusted_offices=trust, now=a.now)
    _print({"ok": True, "root": a.root})
    return 0


def cmd_clock(a: argparse.Namespace) -> int:
    desk = AnnouncementDesk(a.root)
    if a.set is not None:
        desk.set_clock(a.set)
    if a.advance:
        desk.advance(a.advance)
    _print({"now": desk.now(), "round": desk.current_round(),
            "cutoff": desk.schedule.cutoff(desk.now())})
    return 0


def cmd_ingest(a: argparse.Namespace) -> int:
    desk = AnnouncementDesk(a.root)
    token = Path(a.token).read_text(encoding="utf-8").strip()
    body = Path(a.body).read_text(encoding="utf-8")
    try:
        record = desk.ingest(token, body)
    except DeskRejected as exc:
        _print({"ok": False, "label": exc.label, "reason": exc.reason})
        return 3
    public = {k: v for k, v in record.items() if k != "payload"}
    public["manuscript_id"] = record["payload"]["manuscript_id"]
    public["delivery_round_id"] = record["payload"]["round_id"]
    _print({"ok": True, **public})
    return 0


def cmd_announce(a: argparse.Namespace) -> int:
    desk = AnnouncementDesk(a.root)
    body, token = desk.publish_announcement(a.announcement_id)
    Path(a.out).write_text(token, encoding="utf-8")
    _print({"ok": True, "announcement_id": a.announcement_id,
            "round_id": body["round_id"],
            "items": [{"ingest_id": i["ingest_id"], "label": i["label"]}
                      for i in body["items"]],
            "token_file": a.out})
    return 0


def cmd_grant(a: argparse.Namespace) -> int:
    desk = AnnouncementDesk(a.root)
    token = desk.issue_grant(a.location, a.observer)
    Path(a.out).write_text(token, encoding="utf-8")
    _print({"ok": True, "location": a.location,
            "observer": a.observer, "token_file": a.out})
    return 0


def cmd_revoke(a: argparse.Namespace) -> int:
    desk = AnnouncementDesk(a.root)
    desk.revoke_location(a.location)
    _print({"ok": True, "revoked_location": a.location})
    return 0


def cmd_snapshot(a: argparse.Namespace) -> int:
    desk = AnnouncementDesk(a.root)
    desk.verify_chain()
    _print(desk.snapshot())
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="独立公告席")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init")
    p.add_argument("root")
    p.add_argument("--location", required=True)
    p.add_argument("--key-id", default="desk-key-1")
    p.add_argument("--window-start", type=int, default=7200)
    p.add_argument("--window-length", type=int, default=36000)
    p.add_argument("--trust", nargs="+", required=True,
                   help="key_id=核验钥路径，可多个")
    p.add_argument("--now", type=int, default=0)
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("clock")
    p.add_argument("root")
    p.add_argument("--set", type=int, default=None)
    p.add_argument("--advance", type=int, default=0)
    p.set_defaults(func=cmd_clock)

    p = sub.add_parser("ingest")
    p.add_argument("root")
    p.add_argument("--token", required=True)
    p.add_argument("--body", required=True)
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("announce")
    p.add_argument("root")
    p.add_argument("--announcement-id", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_announce)

    p = sub.add_parser("grant")
    p.add_argument("root")
    p.add_argument("--location", required=True)
    p.add_argument("--observer", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_grant)

    p = sub.add_parser("revoke")
    p.add_argument("root")
    p.add_argument("--location", required=True)
    p.set_defaults(func=cmd_revoke)

    p = sub.add_parser("snapshot")
    p.add_argument("root")
    p.set_defaults(func=cmd_snapshot)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:  # noqa: BLE001
        _print({"ok": False, "error": type(exc).__name__, "reason": str(exc)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
