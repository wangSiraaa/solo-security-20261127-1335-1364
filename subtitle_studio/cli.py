from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from .errors import StaleAdmissionError, StudioError
from .studio import FontStudio


def _studio(args: argparse.Namespace) -> FontStudio:
    store = getattr(args, "store", None) or ".subtitle_studio"
    return FontStudio(store_dir=store)


def _print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def cmd_import(args: argparse.Namespace) -> int:
    studio = _studio(args)
    receipt = studio.import_path(args.package)
    if args.format == "json":
        _print_json(receipt)
    else:
        print(f"imported {receipt['package_id']} ({receipt['name']} {receipt['version']})")
        print(f"  hash: {receipt['content_hash']}")
        print(f"  admission: {receipt['admission_id']}")
        print(f"  classic whole-glyph set ({receipt['classic_glyph_count']}): {''.join(receipt['classic_glyphs'])}")
        if receipt["rejected"]:
            print(f"  not classically admitted: {', '.join(receipt['rejected'])}")
        print(f"  store: {Path(args.store or '.subtitle_studio').resolve()}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    studio = _studio(args)
    rows = studio.list_packages()
    if args.format == "json":
        _print_json(rows)
    else:
        for row in rows:
            print(f"{row['package_id']}\t{row['content_hash'][:12]}\t{row['admission_id']}")
        if not rows:
            print("(no imported packages)")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    studio = _studio(args)
    try:
        result = studio.verify_admission(args.admission_id)
    except StaleAdmissionError as exc:
        payload = {"valid": False, "error": "stale", "message": str(exc)}
        if args.format == "json":
            _print_json(payload)
        else:
            print(f"STALE: {exc}")
        return 3
    if args.format == "json":
        _print_json(result)
    else:
        print(f"valid admission {result['admission_id']} for {result['package_id']}@{result['content_hash'][:12]}")
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    studio = _studio(args)
    report = studio.analyze(args.package_id)
    if args.format == "json":
        _print_json(report)
    else:
        print(f"package {report['package_id']}@{report['content_hash'][:12]}")
        print(f"admission {report['admission_id']}")
        print(f"classic glyphs: {''.join(report['classic_glyphs'])}")
        if report["cyclic_primitives"]:
            print(f"cyclic/tainted primitives: {', '.join(report['cyclic_primitives'])}")
        for char, glyph in report["glyphs"].items():
            bound = glyph["bound"]
            if bound["finite"]:
                print(f"  {char}: work<={bound['work']}, cells<={bound['cell_writes']}, reasons={glyph['reasons']}")
            else:
                print(f"  {char}: infinite/cyclic, reasons={glyph['reasons']}")
    return 0


def cmd_promises(args: argparse.Namespace) -> int:
    studio = _studio(args)
    result = studio.promised_chars(
        args.package_id,
        font_size=args.font_size,
        line_width=args.line_width,
        mode=args.mode,
    )
    if args.format == "json":
        _print_json(result)
    else:
        print(f"{args.mode} promises for {args.package_id} at font_size={args.font_size}, line_width={args.line_width}")
        print("".join(result["promised_chars"]))
        print(result["source"])
    return 0


def cmd_lock(args: argparse.Namespace) -> int:
    studio = _studio(args)
    lock = studio.lock_layout(
        args.text,
        package_id=args.package_id,
        font_size=args.font_size,
        line_width=args.line_width,
        mode=args.mode,
        canvas_width=args.canvas_width,
        canvas_height=args.canvas_height,
        work_budget=args.work_budget,
        cell_budget=args.cell_budget,
    )
    if args.format == "json":
        _print_json(lock)
    else:
        print(f"locked: {lock['lock_id']}")
        print(f"promise: {lock['promise']}")
        print(lock["canvas"]["unicode"])
        for glyph in lock["glyph_results"]:
            if glyph["outcome"] != "committed":
                print(
                    f"  {glyph['requested_char']} -> {glyph['rendered_char']} "
                    f"({glyph['outcome']})"
                )
        print(f"read back with: python -m subtitle_studio canvas {lock['lock_id']}")
    return 0


def cmd_canvas(args: argparse.Namespace) -> int:
    studio = _studio(args)
    readback = studio.read_canvas(args.lock_id)
    if args.format == "json":
        _print_json(readback.to_dict())
    else:
        print(f"lock {readback.lock_id}  canvas {readback.width}x{readback.height}  filled={readback.filled_cells}")
        print(readback.unicode_art)
        if args.matrix:
            _print_json(readback.matrix)
    return 0


def cmd_cut_classic(args: argparse.Namespace) -> int:
    studio = _studio(args)
    chars = list(args.chars) if args.chars else None
    cut = studio.classic_cut(args.package_id, chars=chars, out_path=args.output)
    if args.format == "json":
        _print_json(cut if not args.output else {"output": str(Path(args.output).resolve()), "id": cut["id"], "glyphs": list(cut["glyphs"])})
    else:
        print(f"wrote classic cut to {Path(args.output).resolve()}")
        print(f"  id: {cut['id']}")
        print(f"  guaranteed glyphs: {''.join(cut['glyphs'])}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .server import run_server

    run_server(host=args.host, port=args.port, store_dir=args.store or ".subtitle_studio")
    return 0


# ------------------------------------------------------------ sponsorship desk

def _desk(args: argparse.Namespace):
    from .sponsorship import SponsorshipService
    from .ratecard import WORK_POINT_CARD, INK_CELL_CARD

    studio = _studio(args)
    card = INK_CELL_CARD if getattr(args, "ink_card", False) else WORK_POINT_CARD
    store = Path(args.store or ".subtitle_studio")
    return SponsorshipService(studio, rate_card=card, store_path=store / "sponsorship.json")


def cmd_account_open(args: argparse.Namespace) -> int:
    desk = _desk(args)
    scopes = []
    if args.anonymous:
        scopes.append("anonymous_sponsor")
    if args.disclosure:
        scopes.append("per_job_disclosure")
    result = desk.open_account(
        args.account_id, args.title, scopes=scopes, opening_balance=args.balance
    )
    _print_json(result)
    return 0


def cmd_deposit(args: argparse.Namespace) -> int:
    desk = _desk(args)
    result = desk.deposit(args.account_id, args.amount, request_id=args.request_id)
    _print_json(result)
    return 0


def cmd_order_open(args: argparse.Namespace) -> int:
    desk = _desk(args)
    result = desk.open_public_order(
        args.order_id,
        package_id=args.package_id,
        line_width=args.line_width,
        font_size=args.font_size,
        public_price=args.public_price,
        work_budget=args.work_budget,
        cell_budget=args.cell_budget,
    )
    _print_json(result)
    return 0


def cmd_pack_buy(args: argparse.Namespace) -> int:
    desk = _desk(args)
    result = desk.buy_bearer_pack(
        buyer_id=args.buyer, face_units=args.face, request_id=args.request_id
    )
    _print_json(result)
    return 0


def cmd_voucher_view(args: argparse.Namespace) -> int:
    desk = _desk(args)
    result = desk.sponsor_voucher_view(args.voucher_id, viewer_id=args.viewer)
    _print_json(result)
    return 0


def cmd_voucher_transfer(args: argparse.Namespace) -> int:
    desk = _desk(args)
    result = desk.transfer_voucher(
        voucher_id=args.voucher_id, from_id=args.from_account, to_id=args.to_account
    )
    _print_json(result)
    return 0


def cmd_voucher_redeem(args: argparse.Namespace) -> int:
    desk = _desk(args)
    result = desk.redeem_voucher(
        voucher_id=args.voucher_id,
        order_id=args.order_id,
        manuscript_text=args.text,
        bearer_id=args.bearer,
        request_id=args.request_id,
    )
    _print_json(result)
    return 0


def cmd_voucher_refund(args: argparse.Namespace) -> int:
    desk = _desk(args)
    result = desk.refund_voucher_remainder(
        voucher_id=args.voucher_id, bearer_id=args.bearer, request_id=args.request_id
    )
    _print_json(result)
    return 0


def cmd_metered_submit(args: argparse.Namespace) -> int:
    desk = _desk(args)
    result = desk.submit_metered(
        payer_id=args.payer,
        order_id=args.order_id,
        manuscript_text=args.text,
        request_id=args.request_id,
        estimated_units=args.estimate,
    )
    _print_json(result)
    return 0


def cmd_bill_view(args: argparse.Namespace) -> int:
    desk = _desk(args)
    result = desk.get_bill(args.bill_id, viewer_id=args.viewer)
    _print_json(result)
    return 0


def cmd_bill_reconcile(args: argparse.Namespace) -> int:
    desk = _desk(args)
    result = desk.reconcile_bill(args.bill_id, viewer_id=args.viewer)
    _print_json(result)
    return 0


def cmd_seat(args: argparse.Namespace) -> int:
    desk = _desk(args)
    result = desk.set_render_seat(args.state == "open")
    _print_json(result)
    return 0


def cmd_sponsor_records(args: argparse.Namespace) -> int:
    desk = _desk(args)
    result = desk.sponsor_visible_records(args.account_id)
    _print_json(result)
    return 0


def cmd_selftest(args: argparse.Namespace) -> int:
    from .acceptance import run_acceptance

    result = run_acceptance(verbose=not args.quiet)
    payload = {"compositor": result}
    try:
        from .sponsor_acceptance import run_sponsorship_acceptance

        payload["sponsorship"] = run_sponsorship_acceptance(verbose=not args.quiet)
    except ImportError:  # pragma: no cover - sponsorship module is always present
        pass
    if args.format == "json":
        _print_json(payload)
    return 0 if result["ok"] and payload.get("sponsorship", {"ok": True})["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m subtitle_studio",
        description="Restricted declarative font importer and local grid subtitle machine.",
    )
    parser.add_argument("--store", default=".subtitle_studio", help="JSON lock/store directory")
    common = argparse.ArgumentParser(add_help=False)
    # SUPPRESS keeps a global --store before the subcommand from being reset.
    common.add_argument("--store", default=argparse.SUPPRESS, help="JSON lock/store directory")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_parser(name: str, **kwargs: Any) -> argparse.ArgumentParser:
        return sub.add_parser(name, parents=[common], **kwargs)

    p_import = add_parser("import", help="import and analyze a declarative package")
    p_import.add_argument("package")
    p_import.add_argument("--format", choices=["text", "json"], default="text")
    p_import.set_defaults(func=cmd_import)

    p_list = add_parser("list", help="list current package revisions")
    p_list.add_argument("--format", choices=["text", "json"], default="text")
    p_list.set_defaults(func=cmd_list)

    p_verify = add_parser("verify-admission", help="verify an admission against current revision")
    p_verify.add_argument("admission_id")
    p_verify.add_argument("--format", choices=["text", "json"], default="text")
    p_verify.set_defaults(func=cmd_verify)

    p_analyze = add_parser("analyze", help="show dependencies and static expansion bounds")
    p_analyze.add_argument("package_id")
    p_analyze.add_argument("--format", choices=["text", "json"], default="text")
    p_analyze.set_defaults(func=cmd_analyze)

    p_promises = add_parser("promises", help="list chars promised for one locked profile")
    p_promises.add_argument("package_id")
    p_promises.add_argument("--font-size", type=int, default=5)
    p_promises.add_argument("--line-width", type=int, default=16)
    p_promises.add_argument("--mode", choices=["live", "classic"], default="live")
    p_promises.add_argument("--format", choices=["text", "json"], default="text")
    p_promises.set_defaults(func=cmd_promises)

    p_lock = add_parser("lock", help="lock one layout and render its virtual canvas")
    p_lock.add_argument("text")
    p_lock.add_argument("--package", dest="package_id", default="fangyuan")
    p_lock.add_argument("--font-size", type=int, default=5)
    p_lock.add_argument("--line-width", type=int, default=16)
    p_lock.add_argument("--mode", choices=["live", "classic"], default="live")
    p_lock.add_argument("--canvas-width", type=int, default=None)
    p_lock.add_argument("--canvas-height", type=int, default=None)
    p_lock.add_argument("--work-budget", type=int, default=None)
    p_lock.add_argument("--cell-budget", type=int, default=None)
    p_lock.add_argument("--format", choices=["text", "json"], default="text")
    p_lock.set_defaults(func=cmd_lock)

    p_canvas = add_parser("canvas", help="read back a locked virtual canvas")
    p_canvas.add_argument("lock_id")
    p_canvas.add_argument("--matrix", action="store_true")
    p_canvas.add_argument("--format", choices=["text", "json"], default="text")
    p_canvas.set_defaults(func=cmd_canvas)

    p_cut = add_parser("cut-classic", help="cut statically guaranteed old-machine font pack")
    p_cut.add_argument("package_id")
    p_cut.add_argument("output")
    p_cut.add_argument("--chars", nargs="*", help="optional explicit admitted chars")
    p_cut.add_argument("--format", choices=["text", "json"], default="text")
    p_cut.set_defaults(func=cmd_cut_classic)

    p_serve = add_parser("serve", help="run local JSON HTTP API")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.set_defaults(func=cmd_serve)

    # -------------------------------- sponsorship / voucher desk ----------
    p_acct = add_parser("account-open", help="open a sponsor/settlement account")
    p_acct.add_argument("account_id")
    p_acct.add_argument("title")
    p_acct.add_argument("--balance", type=int, default=0)
    p_acct.add_argument("--anonymous", action="store_true", help="grant anonymous_sponsor scope")
    p_acct.add_argument("--disclosure", action="store_true", help="grant per_job_disclosure scope")
    p_acct.set_defaults(func=cmd_account_open)

    p_dep = add_parser("deposit", help="top up an account balance (idempotent per request id)")
    p_dep.add_argument("account_id")
    p_dep.add_argument("amount", type=int)
    p_dep.add_argument("--request-id", required=True)
    p_dep.set_defaults(func=cmd_deposit)

    p_order = add_parser("order-open", help="open a public order with a fixed public price")
    p_order.add_argument("order_id")
    p_order.add_argument("--package", dest="package_id", default="trial-ink")
    p_order.add_argument("--line-width", type=int, default=16)
    p_order.add_argument("--font-size", type=int, default=5)
    p_order.add_argument("--public-price", type=int, required=True)
    p_order.add_argument("--work-budget", type=int, default=None)
    p_order.add_argument("--cell-budget", type=int, default=None)
    p_order.set_defaults(func=cmd_order_open)

    p_buy = add_parser("pack-buy", help="buy a transferable fixed-face bearer pack")
    p_buy.add_argument("--buyer", required=True)
    p_buy.add_argument("--face", type=int, required=True)
    p_buy.add_argument("--request-id", required=True)
    p_buy.set_defaults(func=cmd_pack_buy)

    p_vview = add_parser("voucher-view", help="read a sponsor-visible voucher record")
    p_vview.add_argument("voucher_id")
    p_vview.add_argument("--viewer", required=True)
    p_vview.set_defaults(func=cmd_voucher_view)

    p_xfer = add_parser("voucher-transfer", help="hand a bearer voucher to another account")
    p_xfer.add_argument("voucher_id")
    p_xfer.add_argument("--from", dest="from_account", required=True)
    p_xfer.add_argument("--to", dest="to_account", required=True)
    p_xfer.set_defaults(func=cmd_voucher_transfer)

    p_redeem = add_parser("voucher-redeem", help="settle one order against a bearer voucher")
    p_redeem.add_argument("voucher_id")
    p_redeem.add_argument("--order", dest="order_id", required=True)
    p_redeem.add_argument("--text", required=True, help="private manuscript text (never on ticket)")
    p_redeem.add_argument("--bearer", required=True)
    p_redeem.add_argument("--request-id", required=True)
    p_redeem.set_defaults(func=cmd_voucher_redeem)

    p_refund = add_parser("voucher-refund", help="refund only the anonymous remaining balance")
    p_refund.add_argument("voucher_id")
    p_refund.add_argument("--bearer", required=True)
    p_refund.add_argument("--request-id", required=True)
    p_refund.set_defaults(func=cmd_voucher_refund)

    p_meter = add_parser("metered-submit", help="submit one exact metered settlement")
    p_meter.add_argument("--payer", required=True)
    p_meter.add_argument("--order", dest="order_id", required=True)
    p_meter.add_argument("--text", required=True)
    p_meter.add_argument("--request-id", required=True)
    p_meter.add_argument("--estimate", type=int, default=None)
    p_meter.add_argument("--ink-card", action="store_true", help="price under the ink-cell card")
    p_meter.set_defaults(func=cmd_metered_submit)

    p_bill = add_parser("bill-view", help="read a named payer's metered bill")
    p_bill.add_argument("bill_id")
    p_bill.add_argument("--viewer", required=True)
    p_bill.set_defaults(func=cmd_bill_view)

    p_recon = add_parser("bill-reconcile", help="recompute a bill from stored meters and branches")
    p_recon.add_argument("bill_id")
    p_recon.add_argument("--viewer", required=True)
    p_recon.set_defaults(func=cmd_bill_reconcile)

    p_seat = add_parser("render-seat", help="open or close the internal render seat")
    p_seat.add_argument("state", choices=["open", "closed"])
    p_seat.set_defaults(func=cmd_seat)

    p_recs = add_parser("sponsor-records", help="everything one sponsor is allowed to read")
    p_recs.add_argument("account_id")
    p_recs.set_defaults(func=cmd_sponsor_records)

    p_test = add_parser("selftest", aliases=["acceptance"], help="run the built-in acceptance narrative")
    p_test.add_argument("--quiet", action="store_true")
    p_test.add_argument("--format", choices=["text", "json"], default="text")
    p_test.set_defaults(func=cmd_selftest)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except StudioError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except ValueError as exc:
        print(f"invalid argument or profile: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"error: file not found: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
