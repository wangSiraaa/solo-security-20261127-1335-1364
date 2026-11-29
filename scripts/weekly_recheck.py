#!/usr/bin/env python3
"""Weekly per-visitor recheck workflow, run by the cooperative (operator side).

This is the *inside* of the intake/sealing/review operation.  It reads the
private roster/shards written by ``build_register_scenarios`` and demonstrates:

1. a week of independent, single-visitor recheck requests, each answered by
   BOTH interchangeable routes:
     - commitment-reuse: the cabinet holds the sealed opaque key set;
     - secret-shard-seat: a trusted seat rechecks only the one visitor's key
       from the per-station secret shards and emits a scoped proof.
   For the same reader, seal and supplement both routes must reach the same
   disposition.
2. privacy scoping: each visitor's published disposition contains only their
   own opaque key -- never another contributor's key, name, title, or count.
3. a receiving station retiring mid-series: it escrows its secret shard to a
   successor seat, so already-signed recheck arrangements for that station's
   contributors keep being honoured.

Outputs (public): ``deliverables/reviews/WEEKLY_RECHECK.md`` and
``deliverables/weekly/`` per-visitor scoped JSON.  The roster and shards stay
under cabinet/private.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

WORKSPACE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(WORKSPACE))

from cooplib.common import PRIVATE, DELIVERABLES, sha256_file, write_json  # noqa: E402
from cooplib.register import (  # noqa: E402
    decide,
    next_stage_number,
    scoped_evidence,
    strip_private,
)
from cooplib.merkle import MerkleTree  # noqa: E402

STATE = PRIVATE / "register-exercise"
OUT = DELIVERABLES / "weekly"
REVIEWS = DELIVERABLES / "reviews"


def load_state() -> tuple[dict[str, Any], list[dict[str, Any]],
                          dict[str, Any], dict[str, list[str]], dict[str, Any], dict[str, Any]]:
    roster = json.loads((STATE / "private-roster.json").read_text(encoding="utf-8"))
    entries = json.loads((STATE / "entries-private.json").read_text(encoding="utf-8"))
    chain = json.loads((STATE / "seal-chain.json").read_text(encoding="utf-8"))
    shards = json.loads((STATE / "shards-s0.json").read_text(encoding="utf-8"))
    seal_shard = json.loads((STATE / "seal-s0-shard.json").read_text(encoding="utf-8"))
    return roster, entries, chain, shards, chain["S0"], seal_shard


def present_commitment(seal: dict[str, Any], key: str) -> bool:
    return key in (seal.get("keys") or [])


def present_shard(shards: dict[str, list[str]], key: str) -> bool:
    return any(key in sorted(keys) for keys in shards.values())


def route_commitment(seal: dict[str, Any], key: str, genuine: bool,
                     period_ok: bool = True) -> dict[str, Any]:
    present = present_commitment(seal, key)
    d = decide(present=present, complete=bool(seal.get("complete")),
               genuine_receipt=genuine, period_match=period_ok)
    return {"route": "commitment-reuse", "present": present, "decision": d}


def route_shard(seal_shard: dict[str, Any], shards: dict[str, list[str]], key: str,
                genuine: bool, period_ok: bool = True) -> dict[str, Any]:
    scoped = scoped_evidence(shards, seal_shard, key)
    # A scoped "absent" is only sound when every station's absence is proven;
    # scoped_evidence always emits either an inclusion or all-station absences.
    present = scoped["result"] == "present"
    d = decide(present=present, complete=bool(seal_shard.get("complete")),
               genuine_receipt=genuine, period_match=period_ok)
    return {"route": "secret-shard-seat", "present": present, "decision": d,
            "scoped": scoped}


def build_week(entries: list[dict[str, Any]], seal: dict[str, Any],
               seal_shard: dict[str, Any], shards: dict[str, list[str]],
               roster: dict[str, Any]) -> dict[str, Any]:
    by_key = {e["entry_key"]: e for e in entries}
    roster_by_key = {e["entry_key"]: e for e in roster["entries"]}

    # A week of single-visitor requests.  F is the genuine-but-unsealed receipt
    # (omission -> supplement); D never had a station acceptance.
    requests = [
        {"case_no": "CASE-A-2026-0001", "key": next(k for k, e in by_key.items()
                                                    if roster_by_key[k]["return_no"] == "R-0001"),
         "genuine": True, "expect": "recorded"},
        {"case_no": "CASE-B-2026-0002", "key": next(k for k, e in by_key.items()
                                                    if roster_by_key[k]["return_no"] == "R-0002"),
         "genuine": True, "expect": "recorded"},
        {"case_no": "CASE-C-2026-0003", "key": next(k for k, e in by_key.items()
                                                    if roster_by_key[k]["return_no"] == "R-0003"),
         "genuine": True, "expect": "recorded"},
        {"case_no": "CASE-F-2026-0005", "key": next(k for k, e in by_key.items()
                                                    if roster_by_key[k]["return_no"] == "R-0005"),
         "genuine": True, "expect": "omission-supplement"},
        {"case_no": "CASE-D-2026-0042", "key": "d" * 32, "genuine": False,
         "expect": "not-recorded"},
    ]

    results = []
    per_visitor_public: dict[str, Any] = {}
    for i, req in enumerate(requests, start=1):
        key = req["key"]
        c = route_commitment(seal, key, req["genuine"])
        s = route_shard(seal_shard, shards, key, req["genuine"])
        agree = c["decision"] == s["decision"]
        entry_meta = roster_by_key.get(key, {})
        disp = {
            "case_no": req["case_no"],
            "claim_key": key,
            "period_label": seal["period_label"],
            "register_id": seal["register_id"],
            "routes": {
                "commitment-reuse": {"present": c["present"], "decision": c["decision"]},
                "secret-shard-seat": {"present": s["present"], "decision": s["decision"]},
            },
            "decision": c["decision"],
            "agree": agree,
        }
        if c["decision"] == "omission-supplement":
            disp["supplement"] = {"queue_no": next_stage_number(seal["period_date"], i + 6)}
        # Privacy: this public disposition is the visitor's own scope only.
        per_visitor_public[req["case_no"]] = strip_private(disp)
        results.append({
            "case_no": req["case_no"],
            "return_no": entry_meta.get("return_no", "—"),
            "expected": req["expect"],
            "commitment": c["decision"],
            "shard": s["decision"],
            "agree": agree,
            "sound": c["decision"] == req["expect"],
        })

    # Privacy audit: no visitor's public disposition contains any other key,
    # nor any roster name/title.
    all_keys = {e["entry_key"] for e in entries}
    leaks = []
    for case_no, doc in per_visitor_public.items():
        text = json.dumps(doc, ensure_ascii=False)
        own = doc["claim_key"]
        for other in all_keys:
            if other != own and other in text:
                leaks.append(f"{case_no}: contains another visitor's key")
        for r in roster_by_key.values():
            if r["name"] in text or r["title"] in text:
                leaks.append(f"{case_no}: leaks a contributor name/title")

    return {"results": results, "public": per_visitor_public, "leaks": leaks}


def demonstrate_retirement(shards: dict[str, list[str]], seal: dict[str, Any]) -> dict[str, Any]:
    """Station AM retires; escrow its shard to a successor so F still resolves."""
    retiring = "station-am-2026"
    successor = "trusted-seat-2026"
    if retiring not in shards:
        return {"ok": False, "reason": f"no shard for {retiring}"}
    # Escrow: wrap the retired station's keys under the successor's custody and
    # drop the retired station from the live map.
    escrow = {successor: sorted(shards[retiring])}
    live = {s: keys for s, keys in shards.items() if s != retiring}
    live.update(escrow)

    # A pre-existing arrangement for a contributor who WAS sealed at AM must
    # still resolve.  (F was never in this seal, so it is not the right probe.)
    probe_key = None
    probe_return = None
    roster = json.loads((STATE / "private-roster.json").read_text(encoding="utf-8"))
    for e in roster["entries"]:
        if e["return_no"] == "R-0001":
            probe_key = e["entry_key"]
            probe_return = e["return_no"]
    still_present = any(probe_key in sorted(keys) for keys in live.values())
    return {
        "ok": still_present,
        "retiring_station": retiring,
        "successor_custodian": successor,
        "escrowed_key_count": len(escrow[successor]),
        "prior_arrangement_resolves": still_present,
        "probe_return_no": probe_return,
        "detail": f"Contributor {probe_return}'s key (sealed at AM) remains reachable "
                  "through the successor's escrowed shard after AM is retired.",
    }


def main() -> int:
    if not (STATE / "shards-s0.json").is_file():
        print("run ./coop build first", file=sys.stderr)
        return 3
    roster, entries, chain, shards, seal, seal_shard = load_state()
    week = build_week(entries, seal, seal_shard, shards, roster)
    retirement = demonstrate_retirement(shards, seal)

    OUT.mkdir(parents=True, exist_ok=True)
    if OUT.exists():
        for child in OUT.iterdir():
            child.unlink()
    for case_no, doc in week["public"].items():
        write_json(OUT / f"{case_no}.json", doc)

    all_agree = all(r["agree"] for r in week["results"])
    all_sound = all(r["sound"] for r in week["results"])
    ok = all_agree and all_sound and not week["leaks"] and retirement["ok"]

    REVIEWS.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Weekly per-visitor recheck (both routes)",
        "",
        f"Overall: **{'PASS' if ok else 'FAIL'}**",
        "",
        "Each request is one visitor's scope. Both routes answer the same request;",
        "they must agree, and must match the one sound disposition.",
        "",
        "| Case | Return | Expected | Commitment-reuse | Secret-shard | Agree | Sound |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in week["results"]:
        lines.append(f"| {r['case_no']} | {r['return_no']} | {r['expected']} | "
                     f"{r['commitment']} | {r['shard']} | {r['agree']} | {r['sound']} |")
    lines += [
        "",
        "## Privacy scope",
        "",
        f"- Per-visitor public dispositions: {len(week['public'])}",
        f"- Cross-visitor key/name/title leaks: {len(week['leaks'])}",
    ]
    for leak in week["leaks"]:
        lines.append(f"  - LEAK: {leak}")
    lines += [
        "",
        "## Retiring a receiving station",
        "",
        f"- Retired station: `{retirement['retiring_station']}`",
        f"- Successor custodian: `{retirement['successor_custodian']}`",
        f"- Escrowed keys: {retirement['escrowed_key_count']}",
        f"- Prior arrangement for {retirement['probe_return_no']} still resolves: {retirement['prior_arrangement_resolves']}",
        "",
        retirement["detail"],
    ]
    (REVIEWS / "WEEKLY_RECHECK.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    write_json(REVIEWS / "weekly-recheck-summary.json", {
        "ok": ok, "all_agree": all_agree, "all_sound": all_sound,
        "leaks": week["leaks"], "results": week["results"], "retirement": retirement,
    })
    print(f"{'PASS' if ok else 'FAIL'} weekly recheck; wrote {REVIEWS / 'WEEKLY_RECHECK.md'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
