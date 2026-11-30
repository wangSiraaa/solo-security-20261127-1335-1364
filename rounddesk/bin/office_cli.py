#!/usr/bin/env python3
"""书目发布处命令行（持有私钥的机构侧入口）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rdlib.office import PublishingOffice, OfficeRejected  # noqa: E402
from rdlib.primitives import encode_token  # noqa: E402


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True))


def _open(root: str) -> PublishingOffice:
    return PublishingOffice(root)


def cmd_init(a: argparse.Namespace) -> int:
    PublishingOffice.initialize(
        a.root, location=a.location, strategy=a.strategy,
        window_start=a.window_start, window_length=a.window_length,
        key_id=a.key_id, now=a.now)
    _print({"ok": True, "root": a.root, "strategy": a.strategy})
    return 0


def cmd_clock(a: argparse.Namespace) -> int:
    office = _open(a.root)
    if a.set is not None:
        office.set_clock(a.set)
    if a.advance:
        office.advance(a.advance)
    _print({"now": office.now(), "round": office.current_round(),
            "cutoff": office.schedule.cutoff(office.now())})
    return 0


def cmd_seal(a: argparse.Namespace) -> int:
    office = _open(a.root)
    body = Path(a.body).read_text(encoding="utf-8")
    _print(office.seal_manuscript(a.id, a.title, a.version, body))
    return 0


def cmd_order(a: argparse.Namespace) -> int:
    office = _open(a.root)
    _print(office.prepare_order(a.order_id, a.manuscript_id,
                                a.location, a.mode))
    return 0


def cmd_approve(a: argparse.Namespace) -> int:
    office = _open(a.root)
    _print(office.grant_approval(a.manuscript_id))
    return 0


def cmd_preview(a: argparse.Namespace) -> int:
    office = _open(a.root)
    formal_before = office.formal.tail_hash
    office.enter_preview(a.manuscript_id)
    _print({"ok": True,
            "formal_tail_unchanged": office.formal.tail_hash == formal_before,
            "preview_events": office.preview.size})
    return 0


def cmd_deliver(a: argparse.Namespace) -> int:
    office = _open(a.root)
    try:
        token = office.deliver(a.order_id)
    except OfficeRejected as exc:
        _print({"ok": False, "reason": exc.reason,
                "classified_round": exc.classified_round})
        return 3
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(token, encoding="utf-8")
    _print({"ok": True, "token_file": a.out,
            "round": office.current_round()[0],
            "token_head": token[:24]})
    return 0


def cmd_freeze(a: argparse.Namespace) -> int:
    office = _open(a.root)
    _print(office.freeze_group(a.group_id, a.order_ids))
    return 0


def cmd_switch(a: argparse.Namespace) -> int:
    office = _open(a.root)
    try:
        tokens = office.switch_group(a.group_id)
    except OfficeRejected as exc:
        _print({"ok": False, "reason": exc.reason,
                "classified_round": exc.classified_round})
        return 3
    outdir = Path(a.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    written = []
    for i, token in enumerate(tokens):
        p = outdir / f"{a.group_id}-{i}.token"
        p.write_text(token, encoding="utf-8")
        written.append(str(p))
    _print({"ok": True, "tokens": written})
    return 0


def cmd_open(a: argparse.Namespace) -> int:
    office = _open(a.root)
    try:
        body = office.open_for_reader(a.manuscript_id, a.reader)
    except OfficeRejected as exc:
        _print({"ok": False, "reason": exc.reason})
        return 3
    _print({"ok": True, "manuscript_id": a.manuscript_id,
            "body_sha256_len": len(body)})
    return 0


def cmd_close(a: argparse.Namespace) -> int:
    office = _open(a.root)
    round_id, _ = office.current_round()
    manifest, token = office.close_round(round_id)
    Path(a.token_out).write_text(token, encoding="utf-8")
    _print({"ok": True, "round_id": round_id,
            "entry_count": manifest["entry_count"],
            "basis": manifest["basis"],
            "token_file": a.token_out})
    return 0


def cmd_snapshot(a: argparse.Namespace) -> int:
    office = _open(a.root)
    office.verify_chain()
    _print(office.snapshot())
    return 0


def cmd_verify(a: argparse.Namespace) -> int:
    office = _open(a.root)
    token = Path(a.token).read_text(encoding="utf-8").strip()
    _print({"ok": True, "payload": office.verify_receipt_token(token)})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="书目发布处")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init")
    p.add_argument("root")
    p.add_argument("--location", required=True)
    p.add_argument("--strategy", choices=("item", "group"), required=True)
    p.add_argument("--window-start", type=int, default=3600)
    p.add_argument("--window-length", type=int, default=36000)
    p.add_argument("--key-id", default="office-key-1")
    p.add_argument("--now", type=int, default=0)
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("clock")
    p.add_argument("root")
    p.add_argument("--set", type=int, default=None)
    p.add_argument("--advance", type=int, default=0)
    p.set_defaults(func=cmd_clock)

    p = sub.add_parser("seal")
    p.add_argument("root")
    p.add_argument("--id", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--version", default="v1")
    p.add_argument("--body", required=True)
    p.set_defaults(func=cmd_seal)

    p = sub.add_parser("order")
    p.add_argument("root")
    p.add_argument("--order-id", required=True)
    p.add_argument("--manuscript-id", required=True)
    p.add_argument("--location", required=True)
    p.add_argument("--mode", default="hold", choices=("hold", "ready"))
    p.set_defaults(func=cmd_order)

    p = sub.add_parser("approve")
    p.add_argument("root")
    p.add_argument("--manuscript-id", required=True)
    p.set_defaults(func=cmd_approve)

    p = sub.add_parser("preview")
    p.add_argument("root")
    p.add_argument("--manuscript-id", required=True)
    p.set_defaults(func=cmd_preview)

    p = sub.add_parser("deliver")
    p.add_argument("root")
    p.add_argument("--order-id", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_deliver)

    p = sub.add_parser("freeze")
    p.add_argument("root")
    p.add_argument("--group-id", required=True)
    p.add_argument("--order-ids", nargs="+", required=True)
    p.set_defaults(func=cmd_freeze)

    p = sub.add_parser("switch")
    p.add_argument("root")
    p.add_argument("--group-id", required=True)
    p.add_argument("--outdir", required=True)
    p.set_defaults(func=cmd_switch)

    p = sub.add_parser("open")
    p.add_argument("root")
    p.add_argument("--manuscript-id", required=True)
    p.add_argument("--reader", required=True)
    p.set_defaults(func=cmd_open)

    p = sub.add_parser("close")
    p.add_argument("root")
    p.add_argument("--token-out", required=True)
    p.set_defaults(func=cmd_close)

    p = sub.add_parser("snapshot")
    p.add_argument("root")
    p.set_defaults(func=cmd_snapshot)

    p = sub.add_parser("verify")
    p.add_argument("root")
    p.add_argument("--token", required=True)
    p.set_defaults(func=cmd_verify)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:  # noqa: BLE001 - 机构侧统一结构化报错
        _print({"ok": False, "error": type(exc).__name__, "reason": str(exc)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
