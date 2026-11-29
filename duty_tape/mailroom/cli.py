"""纸质班签投送命令行：制单席 / 封装席 / 邮站 / 收件岗各自独立进程调用。

每次调用都从磁盘重新打开状态目录，不在进程间共享内存——正式交件能否被
两席读回，完全由落盘的密封件快照与哈希链账本决定。
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .cardmaker import CardRequest
from .envelopes import PREPRINTED, WINDOW
from .grid import FoldedWindow, render_exterior
from . import Mailroom


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True)


def _room(args: argparse.Namespace) -> Mailroom:
    return Mailroom(args.mail_root, args.tape_root)


def cmd_activate(args: argparse.Namespace) -> int:
    room = _room(args)
    print(_json(room.activate_post(args.post, args.reason)))
    return 0


def cmd_catalog(args: argparse.Namespace) -> int:
    room = _room(args)
    record = room.catalog.current()
    print(_json({"current": record, "history_verify": room.catalog.verify_history()}))
    return 0


def cmd_make_card(args: argparse.Namespace) -> int:
    room = _room(args)
    req = CardRequest(
        person=args.person,
        date=args.date,
        secret=args.secret,
        duplicate_address=args.duplicate_address,
        tight=args.tight,
    )
    doc = room.make_and_save_card(req)
    print(_json({"card_id": doc["card_id"], "card": doc, "preview": room.preview_card(doc["card_id"])}))
    return 0


def cmd_preview(args: argparse.Namespace) -> int:
    room = _room(args)
    doc = room.store.load_card(args.card_id)
    grid = [(r["kind"], r["text"]) for r in doc["grid"]]
    first_address = next(i for i, (k, _) in enumerate(grid) if k == "address")
    folded = FoldedWindow(fold_row=first_address)
    out = {d: render_exterior(grid, folded, d) for d in folded.machine_offsets}
    print(_json({"card_id": args.card_id, "exterior_by_offset": out}))
    return 0


def cmd_intake(args: argparse.Namespace) -> int:
    room = _room(args)
    if args.kind == WINDOW:
        envs = room.intake_window(args.count)
    else:
        if not args.bind_post:
            raise SystemExit("预印封必须用 --bind-post 指定冻结岗号")
        envs = room.intake_preprinted(args.bind_post, args.count)
    print(_json({"intaken": envs}))
    return 0


def cmd_stock(args: argparse.Namespace) -> int:
    room = _room(args)
    print(_json(room.stock()))
    return 0


def cmd_seal(args: argparse.Namespace) -> int:
    room = _room(args)
    piece = room.seal(args.card_id, route=args.route, envelope_id=args.envelope_id)
    print(_json(piece))
    return 0 if piece["status"] == "sealed" else 2


def cmd_register(args: argparse.Namespace) -> int:
    room = _room(args)
    piece = room.register(args.piece_id)
    print(_json(piece))
    return 0 if piece["status"] == "registered" else 3


def cmd_receive(args: argparse.Namespace) -> int:
    room = _room(args)
    piece = room.receive(args.piece_id)
    print(_json(piece))
    return 0 if piece["status"] == "delivered" else 4


def cmd_lock(args: argparse.Namespace) -> int:
    room = _room(args)
    print(_json(room.lock_post(args.post, args.reason)))
    return 0


def cmd_piece(args: argparse.Namespace) -> int:
    room = _room(args)
    print(_json(room.store.load_piece(args.piece_id)))
    return 0


def cmd_pieces(args: argparse.Namespace) -> int:
    room = _room(args)
    print(_json(room.store.list_pieces()))
    return 0


def cmd_journal(args: argparse.Namespace) -> int:
    room = _room(args)
    print(_json({"verify": room.store.verify_journal(), "events": room.store.history()}))
    return 0


def cmd_expose(args: argparse.Namespace) -> int:
    room = _room(args)
    print(_json(room.expose_and_reseal(args.piece_id, args.exposed, args.note)))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="duty-mail", description="纸质班签投送三席终端")
    p.add_argument("--mail-root", required=True, help="邮务状态目录")
    p.add_argument("--tape-root", required=True, help="值班磁带查询端状态目录")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("activate-post", help="启用/换代当班投递岗目录")
    sp.add_argument("--post", required=True)
    sp.add_argument("--reason", default="scheduled change")
    sp.set_defaults(func=cmd_activate)

    sp = sub.add_parser("catalog", help="查看当班目录与换代链校验")
    sp.set_defaults(func=cmd_catalog)

    sp = sub.add_parser("make-card", help="制单席：从真实挂载目录制卡")
    sp.add_argument("--person", required=True)
    sp.add_argument("--date", required=True)
    sp.add_argument("--secret", required=True, help="新申请指定的私有工作代码/密文号")
    sp.add_argument("--duplicate-address", action="store_true", help="窗口双行相同地址保护")
    sp.add_argument("--tight", action="store_true", help="私码紧挨地址的危险排版")
    sp.set_defaults(func=cmd_make_card)

    sp = sub.add_parser("preview", help="显示预览（各折线偏移下的站外外观）")
    sp.add_argument("--card-id", required=True)
    sp.set_defaults(func=cmd_preview)

    sp = sub.add_parser("intake", help="信封入库")
    sp.add_argument("--kind", choices=[WINDOW, PREPRINTED], default=WINDOW)
    sp.add_argument("--count", type=int, default=1)
    sp.add_argument("--bind-post", help="预印封冻结绑定的岗号")
    sp.set_defaults(func=cmd_intake)

    sp = sub.add_parser("stock", help="清点信封库存（含留住的未用封）")
    sp.set_defaults(func=cmd_stock)

    sp = sub.add_parser("seal", help="封装席签封或拒封")
    sp.add_argument("--card-id", required=True)
    sp.add_argument("--route", choices=[WINDOW, PREPRINTED], default=WINDOW)
    sp.add_argument("--envelope-id")
    sp.set_defaults(func=cmd_seal)

    sp = sub.add_parser("register", help="邮站读外观登记投送号")
    sp.add_argument("--piece-id", required=True)
    sp.set_defaults(func=cmd_register)

    sp = sub.add_parser("receive", help="收件岗拆封核对并签收")
    sp.add_argument("--piece-id", required=True)
    sp.set_defaults(func=cmd_receive)

    sp = sub.add_parser("lock-post", help="邮站锁定拒收某投递代号")
    sp.add_argument("--post", required=True)
    sp.add_argument("--reason", default="post locked")
    sp.set_defaults(func=cmd_lock)

    sp = sub.add_parser("piece", help="跨进程读回单个密封件快照")
    sp.add_argument("--piece-id", required=True)
    sp.set_defaults(func=cmd_piece)

    sp = sub.add_parser("pieces", help="列出全部密封件（含拒封/拒收/签收件）")
    sp.set_defaults(func=cmd_pieces)

    sp = sub.add_parser("journal", help="只追加哈希链账本与校验")
    sp.set_defaults(func=cmd_journal)

    sp = sub.add_parser("expose-reseal", help="登记私码暴露事故后重封（暴露事实不抹除）")
    sp.add_argument("--piece-id", required=True)
    sp.add_argument("--exposed", nargs="+", required=True)
    sp.add_argument("--note", default="")
    sp.set_defaults(func=cmd_expose)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
