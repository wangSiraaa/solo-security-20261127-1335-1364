from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from .archive import Archive
from .codebook import Codebook, normalize_bits
from .errors import CollationError, ConflictDetected
from .manual import Manual
from .product import evaluate_tape, find_shortest_conflict

_DECISION_TEXT = {
    "issue": "可照办",
    "conflict": "冲突，暂缓",
    "unspellable": "退件：无法拼出",
    "no_accepted_reading": "退件：没有走到收尾的读法",
    "return": "退件",
}


def _load_json(path: str) -> dict:
    with Path(path).expanduser().open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _print(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def _reading_lines(reading: dict, index: int) -> list[str]:
    boundaries = "|".join(reading["segments"])
    symbols = " ".join(reading["symbols"]) if reading["symbols"] else "（空带）"
    states = " -> ".join(reading["states"])
    action = reading["action"] or "不盖章"
    return [
        f"  读法 {index}: {symbols}",
        f"    分格: {boundaries}",
        f"    状态: {states} -> 收尾 {reading['end_state']}，动作：{action}",
    ]


def _evaluation_text(result: dict) -> str:
    lines = [
        f"实带: {result['tape'] or '（空带）'}",
        f"能否拼出: {'是' if result['spellable'] else '否'}",
        f"决定: {_DECISION_TEXT.get(result['decision'], result['decision'])}",
    ]
    if result["actions"]:
        lines.append("可签动作: " + "、".join(result["actions"]))
    if result["accepted"]:
        lines.append("可盖章读法:")
        lines.extend(line for i, reading in enumerate(result["accepted"], 1) for line in _reading_lines(reading, i))
    if result["rejected"]:
        lines.append("走不到收尾的分字:")
        lines.extend(line for i, reading in enumerate(result["rejected"], 1) for line in _reading_lines(reading, i))
    return "\n".join(lines)


def _witness_text(witness: dict) -> str:
    lines = [f"最短冲突带: {witness['tape']}"]
    for index, reading in enumerate(witness["readings"], 1):
        lines.extend(_reading_lines(reading, index))
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="collation-room", description="无字缝校勘带的离线版单、手册与验柜工具")
    parser.add_argument("--store", default=".collation_room", help="离线柜档目录，默认 ./.collation_room")
    parser.add_argument("--format", choices=["text", "json"], default="json", help="输出格式，默认 json")
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add-codebook", help="从 JSON 注册一份版单并保存内容哈希")
    add.add_argument("path")

    add_manual = sub.add_parser("add-manual", help="从 JSON 注册一本手册并保存内容哈希")
    add_manual.add_argument("path")

    sub.add_parser("list-codebooks")
    sub.add_parser("list-manuals")

    check = sub.add_parser("check", help="只判定版单＋手册是否存在不同动作冲突")
    check.add_argument("--codebook", required=True, help="版单 JSON 文件或柜档 sha256 哈希")
    check.add_argument("--manual", required=True, help="手册 JSON 文件或柜档 sha256 哈希")

    activate = sub.add_parser("activate", help="开柜；默认发现冲突即暂缓")
    activate.add_argument("cabinet_id")
    activate.add_argument("--codebook", required=True)
    activate.add_argument("--manual", required=True)
    activate.add_argument("--allow-conflict", action="store_true", help="保存冲突柜为 held，供离线复核；不视为启用")

    verify = sub.add_parser("verify", help="在已开柜上复核一条陌生实带")
    verify.add_argument("cabinet_id")
    verify.add_argument("tape", help="0/1 实带；传 @路径 可从文件读取，空白会被忽略")
    verify.add_argument("--issue", action="store_true", help="可照办或退件时写回条；冲突不写")

    sub.add_parser("list-cabinets")
    sub.add_parser("list-receipts")

    show = sub.add_parser("receipt", help="显示一张回条")
    show.add_argument("receipt_id")

    recheck = sub.add_parser("recheck", help="按回条中的原始版单/手册哈希重新验带")
    recheck.add_argument("receipt_id")

    spell = sub.add_parser("spell", help="按版单把符号序列印成实带，便于操作人自测")
    spell.add_argument("--codebook", required=True)
    spell.add_argument("symbols", nargs="+")

    for command in (add, add_manual, check, activate, verify, show, recheck, spell):
        command.add_argument("--format", choices=["text", "json"], help="输出格式，默认继承全局 json")
    return parser


def _codebook_from(archive: Archive, value: str) -> Codebook:
    if value.startswith("sha256:"):
        return archive.load_codebook(value)
    return Codebook.from_dict(_load_json(value))


def _manual_from(archive: Archive, value: str) -> Manual:
    if value.startswith("sha256:"):
        return archive.load_manual(value)
    return Manual.from_dict(_load_json(value))


def _tape_arg(value: str) -> str:
    if value.startswith("@"):
        value = Path(value[1:]).expanduser().read_text(encoding="utf-8")
    return normalize_bits(value)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    archive = Archive(args.store)
    as_json = getattr(args, "format", "json") == "json"
    try:
        if args.command == "add-codebook":
            codebook = Codebook.from_dict(_load_json(args.path))
            record = archive.put_codebook(codebook)
            output = {
                **record,
                "name": codebook.name,
                "duplicate_codewords": codebook.duplicate_codewords,
            }
            _print(output)

        elif args.command == "add-manual":
            manual = Manual.from_dict(_load_json(args.path))
            record = archive.put_manual(manual)
            _print({**record, "name": manual.name})

        elif args.command in {"list-codebooks", "list-manuals"}:
            records = archive.list_codebooks() if args.command == "list-codebooks" else archive.list_manuals()
            _print(records)

        elif args.command == "check":
            codebook = _codebook_from(archive, args.codebook)
            manual = _manual_from(archive, args.manual)
            witness = find_shortest_conflict(codebook, manual)
            if witness is None:
                output = {"conflict": False, "message": "没有有限实带能签出不同动作，可启用"}
                print(json.dumps(output, ensure_ascii=False, indent=2) if as_json else output["message"])
            else:
                output = {"conflict": True, **witness.to_dict()}
                if as_json:
                    _print(output)
                else:
                    print(_witness_text(output))
                return 2

        elif args.command == "activate":
            codebook = _codebook_from(archive, args.codebook)
            manual = _manual_from(archive, args.manual)
            record = archive.activate_cabinet(
                args.cabinet_id,
                codebook,
                manual,
                allow_conflict=args.allow_conflict,
            )
            _print(record.to_dict())

        elif args.command == "verify":
            cabinet = archive.get_cabinet(args.cabinet_id)
            if cabinet.status != "active":
                raise CollationError(f"柜 {args.cabinet_id!r} 状态为 {cabinet.status}，不能对外办件")
            codebook = archive.load_codebook(cabinet.codebook_hash)
            manual = archive.load_manual(cabinet.manual_hash)
            result = evaluate_tape(_tape_arg(args.tape), codebook, manual)
            output = result.to_dict()
            if args.issue and result.decision in {"issue", "unspellable", "no_accepted_reading"}:
                output["receipt"] = archive.issue_receipt(args.cabinet_id, result).to_dict()
            print(json.dumps(output, ensure_ascii=False, indent=2) if as_json else _evaluation_text(output))
            if args.issue and result.decision in {"unspellable", "no_accepted_reading"}:
                return 1
            if result.conflict:
                return 2

        elif args.command == "list-cabinets":
            _print([item.to_dict() for item in archive.list_cabinets()])
        elif args.command == "list-receipts":
            _print([item.to_dict() for item in archive.list_receipts()])
        elif args.command == "receipt":
            _print(archive.get_receipt(args.receipt_id).to_dict())
        elif args.command == "recheck":
            _print(archive.recheck_receipt(args.receipt_id))
        elif args.command == "spell":
            codebook = _codebook_from(archive, args.codebook)
            _print({"tape": codebook.spell(args.symbols)})
        return 0
    except ConflictDetected as exc:
        output = {"conflict": True, "cabinet_held": True, **exc.witness}
        if as_json:
            _print(output)
        else:
            print(_witness_text(output))
        return 2
    except (CollationError, ValueError, FileNotFoundError, json.JSONDecodeError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
