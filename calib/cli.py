"""命令行入口：导入机构材料与工位回报，输出可归档报告与待补读数。

典型用法（在仓库根目录）::

    # 班前：机构把所购两位值班员的逐分钟资格密封托管
    python -m calib issue-escrow \\
        --licences issuer/licences.json --keyring issuer/keyring.json \\
        --orders lab/service_orders.json --out issuer/escrow.json

    # 班后：校准室按工单核验并出报告（JSON 到 stdout，中文摘要到 stderr）
    python -m calib run \\
        --licences issuer/licences.json --keyring issuer/keyring.json \\
        --departures issuer/early_departure.json \\
        --measurements plant/measurements.json --reference lab/reference.json \\
        --orders lab/service_orders.json --escrow issuer/escrow.json
"""

from __future__ import annotations

import argparse
import json
import sys

from .models import (
    load_early_departures,
    load_licences,
    load_measurements,
    load_orders,
)
from .models import ReferenceTape
from .pipeline import ShiftInputs, run_shift
from .receipts import Keyring


def _load_inputs(args) -> ShiftInputs:
    return ShiftInputs(
        book=load_licences(args.licences),
        keyring=Keyring.load(args.keyring),
        departures=load_early_departures(args.departures),
        measurements=load_measurements(args.measurements),
        tape=ReferenceTape.from_dict(json.load(open(args.reference, "r", encoding="utf-8"))),
    )


def _summary(results) -> str:
    lines = []
    for r in results:
        lines.append(f"== 路别 {r.service}（窗口 {r.window or '无'}）==")
        for rep in r.reports:
            who = "、".join(
                f"{m['person']}({m['issuer']}/{m['licence_id']}) {m['point']}点 "
                f"读数{m['reading_id']} 误差{m['error']}≤{m['tolerance']}"
                for m in rep.members
            )
            lines.append(f"  可归档报告 {rep.report_id}：{who}")
        if not r.reports:
            lines.append("  无可归档报告")
        for p in r.pending:
            lines.append(f"  待补 {p.reading_id}: {p.status} —— {p.detail}")
    return "\n".join(lines)


def cmd_run(args) -> int:
    orders = load_orders(args.orders)
    inputs = _load_inputs(args)
    bundles = None
    if args.escrow:
        raw = json.load(open(args.escrow, "r", encoding="utf-8"))
        bundles = {
            (tuple(item["window"]), tuple(tuple(h) for h in item["holders"])): item["bundle"]
            for item in raw
        }
    results = run_shift(orders, inputs, bundles)
    payload = {"results": [r.to_dict() for r in results]}
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    print(_summary(results), file=sys.stderr)
    return 0


def cmd_issue_escrow(args) -> int:
    orders = [o for o in load_orders(args.orders) if o.service == "shift_offline"]
    inputs = _load_inputs(args)
    out = []
    for order in orders:
        bundle = inputs.authority.issue_escrow(holders=list(order.holders), window=order.window)
        out.append(
            {
                "window": order.window.as_pair(),
                "holders": [list(h) for h in order.holders],
                "bundle": bundle,
            }
        )
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=2)
    print(f"已写出托管信封 {args.out}，共 {len(out)} 份", file=sys.stderr)
    return 0


def cmd_make_keyring(args) -> int:
    import secrets

    keys = {issuer: secrets.token_hex(32) for issuer in args.issuers}
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(keys, fh, ensure_ascii=False, indent=2)
    print(f"已为机构 {args.issuers} 生成合成密钥环 {args.out}", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="calib", description="夜班授权到班核验与校准件签收")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add_common(p):
        p.add_argument("--licences", required=True, help="机构持证名册 JSON")
        p.add_argument("--keyring", required=True, help="合成机构密钥环 JSON")
        p.add_argument("--departures", help="提前离岗消息 JSON（可选）")
        p.add_argument("--measurements", required=True, help="工位回报读数 JSON")
        p.add_argument("--reference", required=True, help="校准室独立参考带 JSON")
        p.add_argument("--orders", required=True, help="客户工单 JSON")

    p_run = sub.add_parser("run", help="按工单核验并输出报告 / 待补读数")
    add_common(p_run)
    p_run.add_argument("--escrow", help="班前预托管信封 JSON（托管路别使用）")
    p_run.set_defaults(func=cmd_run)

    p_esc = sub.add_parser("issue-escrow", help="班前签发托管凭据信封")
    add_common(p_esc)
    p_esc.add_argument("--out", required=True)
    p_esc.set_defaults(func=cmd_issue_escrow)

    p_key = sub.add_parser("make-keyring", help="生成合成机构密钥环")
    p_key.add_argument("--issuers", nargs="+", required=True)
    p_key.add_argument("--out", required=True)
    p_key.set_defaults(func=cmd_make_keyring)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)
