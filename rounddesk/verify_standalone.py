#!/usr/bin/env python3
"""独立验证器：只信核验钥与哈希链，不接触任何机构私钥。

用法（在交付包根目录或任意位置均可）：

    python3 verify_standalone.py receipt   --token-file FILE --key-id KID --key-file KEY
    python3 verify_standalone.py chain     --log FILE
    python3 verify_standalone.py closure   --token-file FILE --key-id KID --key-file KEY
    python3 verify_standalone.py announce  --token-file FILE --key-id KID --key-file KEY
    python3 verify_standalone.py grant     --token-file FILE --key-id KID --key-file KEY
    python3 verify_standalone.py anchor    --token-file FILE --key-id KID --key-file KEY --log FILE

退出码：0 全部成立；3 凭据/链条不成立。输出为 JSON，便于机器复核。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# 允许作为独立脚本直接运行（不安装 rdlib 包）。
sys.path.insert(0, str(Path(__file__).resolve().parent))
from rdlib.primitives import (  # noqa: E402
    EnvelopeError,
    decode_token,
    verify_envelope,
)
from rdlib.log import AppendLog, ChainBrokenError  # noqa: E402

EXIT_OK, EXIT_BAD = 0, 3


def _emit(ok: bool, **fields) -> int:
    print(json.dumps({"ok": ok, **fields}, ensure_ascii=False,
                     indent=2, sort_keys=True))
    return EXIT_OK if ok else EXIT_BAD

def _verify_token(args: argparse.Namespace, expected_type: str | None):
    token = Path(args.token_file).read_text(encoding="utf-8").strip()
    key = Path(args.key_file).read_bytes()
    try:
        envelope = decode_token(token)
        payload = verify_envelope(envelope, key_id=args.key_id,
                                  verify_key=key)
    except EnvelopeError as exc:
        return _emit(False, reason=exc.reason)
    if expected_type and payload.get("receipt_type") != expected_type:
        return _emit(False, reason="凭据类型不符",
                     actual=payload.get("receipt_type"),
                     expected=expected_type)
    return _emit(True, payload=payload)


def cmd_receipt(args: argparse.Namespace) -> int:
    return _verify_token(args, "rounddesk-delivery/1")


def cmd_closure(args: argparse.Namespace) -> int:
    return _verify_token(args, "rounddesk-closure/1")


def cmd_announce(args: argparse.Namespace) -> int:
    token = Path(args.token_file).read_text(encoding="utf-8").strip()
    try:
        payload = verify_envelope(
            decode_token(token), key_id=args.key_id,
            verify_key=Path(args.key_file).read_bytes())
    except EnvelopeError as exc:
        return _emit(False, reason=exc.reason)
    if payload.get("receipt_type") != "rounddesk-announcement/1":
        return _emit(False, reason="凭据类型不是公告",
                     actual=payload.get("receipt_type"))
    labels: dict[str, list[str]] = {}
    for item in payload["items"]:
        labels.setdefault(item["label"], []).append(item["ingest_id"])
    return _emit(True, round_id=payload["round_id"], labels=labels,
                 item_count=len(payload["items"]),
                 announcement_id=payload["announcement_id"])


def cmd_grant(args: argparse.Namespace) -> int:
    return _verify_token(args, "rounddesk-grant/1")


def cmd_chain(args: argparse.Namespace) -> int:
    try:
        events = AppendLog(args.log).replay()
    except ChainBrokenError as exc:
        return _emit(False, reason=str(exc))
    type_counts: dict[str, int] = {}
    for event in events:
        type_counts[event.type] = type_counts.get(event.type, 0) + 1
    return _emit(True, entries=len(events),
                 tail_hash=(events[-1].entry_hash if events else "0" * 64),
                 type_counts=type_counts)


def cmd_anchor(args: argparse.Namespace) -> int:
    """交叉验证：凭据锚定的日志条目确实存在且哈希一致。"""
    token = Path(args.token_file).read_text(encoding="utf-8").strip()
    key = Path(args.key_file).read_bytes()
    try:
        payload = verify_envelope(
            decode_token(token), key_id=args.key_id, verify_key=key)
    except EnvelopeError as exc:
        return _emit(False, reason=exc.reason)
    if payload.get("receipt_type") != "rounddesk-delivery/1":
        return _emit(False, reason="凭据类型不是投放凭据")
    anchor = payload["log_anchor"]
    try:
        events = AppendLog(args.log).replay()
    except ChainBrokenError as exc:
        return _emit(False, reason=str(exc))
    match = next((e for e in events if e.seq == anchor["seq"]), None)
    ok = match is not None and match.entry_hash == anchor["entry_hash"]
    # 单个合并 JSON：凭据验真结论 + 锚点交叉结论。
    return _emit(ok, receipt_verified=True, anchor=anchor,
                 found_seq=match.seq if match else None,
                 reason=None if ok else "锚点条目缺失或哈希不一致",
                 receipt_round=payload["round_id"],
                 manuscript_id=payload["manuscript_id"])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="轮次发布独立验证器")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add_token(p):
        p.add_argument("--token-file", required=True)
        p.add_argument("--key-id", required=True)
        p.add_argument("--key-file", required=True)

    p = sub.add_parser("receipt"); add_token(p); p.set_defaults(func=cmd_receipt)
    p = sub.add_parser("closure"); add_token(p); p.set_defaults(func=cmd_closure)
    p = sub.add_parser("announce"); add_token(p); p.set_defaults(func=cmd_announce)
    p = sub.add_parser("grant"); add_token(p); p.set_defaults(func=cmd_grant)
    p = sub.add_parser("chain")
    p.add_argument("--log", required=True)
    p.set_defaults(func=cmd_chain)
    p = sub.add_parser("anchor"); add_token(p)
    p.add_argument("--log", required=True)
    p.set_defaults(func=cmd_anchor)
    return parser


if __name__ == "__main__":
    args = build_parser().parse_args()
    raise SystemExit(args.func(args))
