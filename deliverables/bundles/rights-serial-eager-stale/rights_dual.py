#!/usr/bin/env python3
"""Run both delivery routes over one shared scenario set.

The eager route (issue-time chains + local closure) and the lazy route
(recompute from the upstream ledger at every open) must give the same verdicts
for the same inputs: early loans, later un-loaned copies, fresh citations, and
same-title edition binding.  This module is the common comparator used by the
builder, the public consumer verifier and the external reviewer.
"""
from __future__ import annotations

from typing import Any

import rights_eager
import rights_engine


def run_all(engine: dict[str, Any], scenarios: list[dict[str, Any]]) -> dict[str, Any]:
    results = []
    for sc in scenarios:
        lazy = rights_engine.run_scenario(engine, sc)
        eager = rights_eager.evaluate(engine, sc)
        agree = _same(lazy["got"], eager["got"])
        both_ok = lazy["ok"] and eager["ok"] and agree
        results.append({
            "scenario_id": sc["scenario_id"], "note": sc.get("note", ""),
            "ok": both_ok, "lazy_ok": lazy["ok"], "eager_ok": eager["ok"],
            "expected": lazy["expected"], "lazy": lazy, "eager": eager,
            "routes_agree": agree,
        })
    return {"passed": sum(1 for r in results if r["ok"]), "total": len(results),
            "ok": all(r["ok"] for r in results), "results": results}


def _same(lazy_got: dict[str, list[str]], eager_got: dict[str, list[str]]) -> bool:
    keys = ("readable", "closed", "pending", "denied")
    return all(sorted(lazy_got.get(k, [])) == sorted(eager_got.get(k, [])) for k in keys)


def render_text(report: dict[str, Any]) -> str:
    lines = [f"Rights/usage dual-route check: {report['passed']}/{report['total']} "
             f"scenarios agree with expected outcomes"]
    for r in report["results"]:
        flag = "PASS" if r["ok"] else "FAIL"
        agree = "agree" if r["routes_agree"] else "DIVERGE"
        lines.append(f"[{flag}] {r['scenario_id']} (routes {agree})")
        if not r["ok"]:
            lines.append(f"       expected={r['expected']}")
            lines.append(f"       lazy={r['lazy']['got']}")
            lines.append(f"       eager={r['eager']['got']}")
    return "\n".join(lines)
