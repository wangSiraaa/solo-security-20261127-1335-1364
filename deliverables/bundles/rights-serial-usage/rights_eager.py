#!/usr/bin/env python3
"""Eager route: prove the complete usage chain at bound-issue time.

At issue time the cooperative journals, for each editorial use location, a
signed ``usage-chain`` recording the grant, the registry issuance that
authorized it, the exact source edition bytes (digest + line span), and when the
chain was completed.  On revocation the library writes a signed local
``local-revocation-update`` along its held collection item.

The eager evaluator deliberately does *not* rescan the global ledger at open
time: it consults its issued journal plus the local revocation updates.  That is
the route's mechanism -- and its weakness is that a use or revocation the
library has not synced has no local proof.  Every held copy in this exercise
receives its closure update, so the route reaches the same verdicts as the lazy
route, but by a different path.
"""
from __future__ import annotations

from typing import Any

from rights_crypto import parse_iso, sha256_file
from rights_engine import (
    READABLE, CLOSED, PENDING, DENIED, STATUSES,
    resolve_fragment, scope_check, contract_active, is_recalled, summarize,
)


def collect(engine: dict[str, Any]) -> tuple[dict[str, dict], list[dict]]:
    journal: dict[str, dict[str, Any]] = {}
    closure: list[dict[str, Any]] = []
    for env in engine["artifacts"].values():
        data = env.get("data") if isinstance(env, dict) else None
        if not isinstance(data, dict):
            continue
        if data.get("type") == "usage-chain":
            journal[data["block_id"]] = data
        elif data.get("type") == "local-revocation-update":
            closure.append(data)
    return journal, closure


def _closed_at(closure: list[dict[str, Any]], volume_id: str, group: str,
               at: str) -> dict[str, Any] | None:
    t = parse_iso(at)
    for c in closure:
        if c.get("volume_id") != volume_id or c.get("grant_group") != group:
            continue
        ct = parse_iso(c.get("closed_at"))
        if ct is not None and t is not None and ct <= t:
            return c
    return None


def evaluate(engine: dict[str, Any], scenario: dict[str, Any]) -> dict[str, Any]:
    cat = engine["catalogue"]
    bundle = engine["bundle"]
    journal, closure = collect(engine)
    volume = cat["volumes"].get(scenario["volume_id"])
    contract = cat["contracts"].get(scenario["contract_id"])
    at = scenario["at"]
    result = {
        "route": "eager", "scenario_id": scenario["scenario_id"],
        "volume_id": scenario["volume_id"], "contract_id": scenario["contract_id"],
        "library_id": scenario["library_id"], "copy_id": scenario["copy_id"], "at": at,
        "readable": [], "closed": [], "pending": [], "denied": [],
        "blocks": [], "usage_chains": {},
    }
    if volume is None or contract is None:
        result["error"] = "unknown volume or contract"
        return result

    holding = ((cat.get("holdings") or {}).get(scenario["library_id"]) or {}).get(
        scenario["volume_id"]) or {}
    copy_state = _copy_state(holding, scenario["copy_id"], at)
    recalled = is_recalled(engine, scenario["volume_id"], at)
    contract_ok = contract_active(contract, at)
    subs = scenario.get("substitutions") or {}

    for block in volume.get("blocks", []):
        out = {"block_id": block["block_id"], "piece_id": block["piece_id"],
               "use_kind": block["use_kind"], "source_piece": block["source_piece"],
               "location": block.get("location"), "chain": [], "supporting_grant": None,
               "at": at, "contract_id": scenario["contract_id"]}
        if copy_state == "absent":
            _st(out, DENIED, "library does not hold this volume copy")
        elif copy_state == "not-yet-delivered":
            _st(out, PENDING, "copy not yet physically delivered to this library")
        elif recalled:
            _st(out, CLOSED, "whole volume recalled")
        elif not contract_ok:
            _st(out, DENIED, "reader contract not in force")
        elif not scope_check(contract, block)[0]:
            _st(out, DENIED, scope_check(contract, block)[1])
        else:
            closed = _closed_at(closure, scenario["volume_id"], block["grant_group"], at)
            chain = journal.get(block["block_id"])
            if closed is not None:
                out["chain"] = [{"kind": "local-revocation-update",
                                 "update_id": closed.get("update_id"),
                                 "closed_at": closed.get("closed_at"),
                                 "grant_group": block["grant_group"]}]
                _st(out, CLOSED, "local revocation closure dominates this usage chain")
            elif chain is None:
                _st(out, CLOSED, "no issue-time usage chain for this editorial use location")
            else:
                _eval_chain_at(out, cat, bundle, block, chain, subs)

        result[out["status"]].append(block["block_id"])
        result["blocks"].append(out)
        if out.get("supporting_grant"):
            result["usage_chains"][block["block_id"]] = out["chain"]
    result["ok"] = bool(result["readable"])
    got = summarize(result)
    expect = {s: sorted(scenario.get("expect", {}).get(s, [])) for s in STATUSES}
    result["expected"] = expect
    result["got"] = got
    result["diff"] = {s: {"expected": expect[s], "got": got[s]}
                      for s in STATUSES if expect[s] != got[s]}
    result["ok"] = not result["diff"]
    return result


def _copy_state(holding: dict[str, Any], copy_id: str, at: str) -> str:
    for c in (holding.get("copies") or []):
        if c["copy_id"] != copy_id:
            continue
        recv = parse_iso(c.get("received_at"))
        t = parse_iso(at)
        if recv is not None and t is not None and recv > t:
            return "not-yet-delivered"
        return "held"
    return "absent"


def _eval_chain_at(out, cat, bundle, block, chain, subs):
    at = out.get("at")
    issued = parse_iso(chain.get("issue_time"))
    t = parse_iso(at)
    if issued is not None and t is not None and issued > t:
        _st(out, PENDING, "issue-time usage chain was not yet completed at this open time")
        return
    if not chain.get("complete"):
        _st(out, PENDING, "issue-time usage chain is incomplete")
        return
    source_piece = chain["source_piece"]
    presented = subs.get(source_piece, source_piece)
    pmeta = cat["pieces"].get(presented)
    if pmeta is None:
        _st(out, PENDING, f"presented edition {presented} unknown")
        return
    if presented != source_piece:
        out["chain"] = list(out.get("chain") or []) + [
            {"kind": "edition-mismatch", "wanted": source_piece, "presented": presented}]
        _st(out, PENDING, f"issued chain binds edition {source_piece}, supplied {presented}; "
                          "refusing to infer the edition from same-title text")
        return
    body_rel = pmeta.get("body_rel")
    body_path = bundle / body_rel if body_rel else None
    if body_path is None or not body_path.is_file():
        _st(out, PENDING, "source text not yet supplied")
        return
    actual_sha = sha256_file(body_path)
    if actual_sha != pmeta.get("body_sha256") or actual_sha != chain.get("source_sha256"):
        _st(out, PENDING, "supplied bytes fail the issued chain's edition digest")
        return
    span = resolve_fragment(body_path.read_text(encoding="utf-8"), chain.get("fragment"))
    if span is None:
        _st(out, PENDING, "cited fragment not found in exact edition text")
        return
    out["target"] = {"piece": source_piece, "edition": chain.get("source_edition"),
                     "sha256": actual_sha, "line_start": span["line_start"],
                     "line_end": span["line_end"], "text": span["text"]}
    out["supporting_grant"] = chain["grant_id"]
    out["chain"] = [
        {"kind": "contract", "ref": out.get("contract_id")},
        {"kind": "issue-time-usage-chain", "block_id": block["block_id"],
         "chain_key": chain.get("chain_key"),
         "ledger_index": chain.get("ledger_event_index"),
         "commitment": chain.get("ledger_commitment")},
        {"kind": "edition", "piece": source_piece, "sha256": actual_sha,
         "lines": [span["line_start"], span["line_end"]]},
    ]
    _st(out, READABLE, "issue-time usage chain is complete and not locally closed")


def _st(out, status, reason):
    out["status"] = status
    out["reason"] = reason
