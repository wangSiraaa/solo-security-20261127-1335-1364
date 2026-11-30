"""外部观察员的独立查看进程（命令行）。

这是“另一个进程、只拿核验钥”的入口：它不读取发布处私钥目录，
不写任何机构状态，只做四件事：

* ``verify-delivery``  核验投放凭据，打印其轮次/地点/摘要锚点；
* ``verify-announce``  核验公告席新公告，列出三类标注；
* ``verify-grant``     核验取阅授权；
* ``open``             凭授权向公告席实际打开稿件（会触发机构留痕）。

成功退出码 0；凭据为假/无权取阅一律退出码 3，并打印结构化原因，
便于演示“实际错误不能发生”的反面用例。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    # 允许作为独立脚本（python3 rdlib/viewer.py）运行。
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from rdlib.desk import AnnouncementDesk
    from rdlib.primitives import (
        EnvelopeError,
        decode_token,
        load_secret,
        verify_envelope,
    )
else:
    from .desk import AnnouncementDesk
    from .primitives import (
        EnvelopeError,
        decode_token,
        load_secret,
        verify_envelope,
    )

EXIT_OK = 0
EXIT_BAD = 3


def _print(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True))


def _load_token_arg(value: str) -> str:
    """令牌可直接传入，也可用 @文件 传入（交接短稿场景）。"""
    if value.startswith("@"):
        return Path(value[1:]).read_text(encoding="utf-8").strip()
    return value.strip()


def cmd_verify_delivery(args: argparse.Namespace) -> int:
    token = _load_token_arg(args.token)
    try:
        envelope = decode_token(token)
        payload = verify_envelope(
            envelope, key_id=args.key_id,
            verify_key=Path(args.key_file).read_bytes())
    except EnvelopeError as exc:
        _print({"ok": False, "stage": "delivery", "reason": exc.reason})
        return EXIT_BAD
    if payload.get("receipt_type") != "rounddesk-delivery/1":
        _print({"ok": False, "stage": "delivery",
                "reason": "凭据类型不是投放凭据"})
        return EXIT_BAD
    _print({"ok": True, "stage": "delivery", "payload": payload})
    return EXIT_OK


def cmd_verify_announce(args: argparse.Namespace) -> int:
    token = _load_token_arg(args.token)
    try:
        envelope = decode_token(token)
        payload = verify_envelope(
            envelope, key_id=args.key_id,
            verify_key=Path(args.key_file).read_bytes())
    except EnvelopeError as exc:
        _print({"ok": False, "stage": "announcement", "reason": exc.reason})
        return EXIT_BAD
    if payload.get("receipt_type") != "rounddesk-announcement/1":
        _print({"ok": False, "stage": "announcement",
                "reason": "凭据类型不是公告"})
        return EXIT_BAD
    labels = {}
    for item in payload["items"]:
        labels.setdefault(item["label"], []).append(item["ingest_id"])
    _print({"ok": True, "stage": "announcement",
            "round_id": payload["round_id"],
            "labels": labels,
            "item_count": len(payload["items"]),
            "payload": payload})
    return EXIT_OK


def cmd_verify_grant(args: argparse.Namespace) -> int:
    token = _load_token_arg(args.token)
    try:
        envelope = decode_token(token)
        payload = verify_envelope(
            envelope, key_id=args.key_id,
            verify_key=Path(args.key_file).read_bytes())
    except EnvelopeError as exc:
        _print({"ok": False, "stage": "grant", "reason": exc.reason})
        return EXIT_BAD
    if payload.get("receipt_type") != "rounddesk-grant/1":
        _print({"ok": False, "stage": "grant",
                "reason": "凭据类型不是取阅授权"})
        return EXIT_BAD
    _print({"ok": True, "stage": "grant", "payload": payload})
    return EXIT_OK


def cmd_open(args: argparse.Namespace) -> int:
    """独立进程实际向公告席取件；成功与否都由公告席留痕。"""
    token = _load_token_arg(args.grant_token)
    desk = AnnouncementDesk(args.desk_root)
    try:
        body = desk.open_for_observer(token)
    except Exception as exc:  # noqa: BLE001 - 观察员只看结论
        _print({"ok": False, "stage": "open", "reason": str(exc)})
        return EXIT_BAD
    print(json.dumps({"ok": True, "stage": "open",
                      "body_sha256_len": len(body)},
                     ensure_ascii=False, indent=2))
    sys.stdout.write("----- body begin -----\n")
    sys.stdout.write(body)
    sys.stdout.write("\n----- body end -----\n")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="外部观察员独立查看进程（只持核验钥）")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("verify-delivery", help="核验投放凭据")
    p.add_argument("token")
    p.add_argument("--key-id", required=True)
    p.add_argument("--key-file", required=True)
    p.set_defaults(func=cmd_verify_delivery)

    p = sub.add_parser("verify-announce", help="核验公告席新公告")
    p.add_argument("token")
    p.add_argument("--key-id", required=True)
    p.add_argument("--key-file", required=True)
    p.set_defaults(func=cmd_verify_announce)

    p = sub.add_parser("verify-grant", help="核验取阅授权")
    p.add_argument("token")
    p.add_argument("--key-id", required=True)
    p.add_argument("--key-file", required=True)
    p.set_defaults(func=cmd_verify_grant)

    p = sub.add_parser("open", help="凭授权实际打开稿件")
    p.add_argument("grant_token")
    p.add_argument("--desk-root", required=True)
    p.set_defaults(func=cmd_open)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
