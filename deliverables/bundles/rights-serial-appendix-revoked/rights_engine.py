#!/usr/bin/env python3
"""Deterministic access/evaluation engine for bound-volume fragments.

Given a signed catalogue (pieces, editions, volumes, blocks, grants, contracts,
holdings) plus a registry ledger, ``decide`` answers, for one reader contract at
one library holding one physical copy at one moment:

    which independently readable fragments does the reader get, which are
    closed by a revocation, which are merely pending because a material/edition
    is not yet in hand, and which are denied by contract?

Each readable fragment is reported together with the complete usage chain that
supports it (contract -> ledger issuance -> grant -> source edition bytes), so a
consumer can name *which authorization* supports *which* fragment and which
other parts depend on the same source copy.

This module is the *lazy* route evaluator: it recomputes from the upstream,
content-addressed ledger at every open, honouring the open time.  It is
standard-library only and is copied verbatim into bundles.

Two further self-contained modules build on it:

* ``rights_eager``   -- issue-time usage chains + local revocation closure.
* ``rights_dual``    -- runs both routes over the shared scenario set.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from rights_crypto import load_json, parse_iso, registry_path, sha256_file

READABLE = "readable"
CLOSED = "closed"
PENDING = "pending"
DENIED = "denied"
STATUSES = (READABLE, CLOSED, PENDING, DENIED)

WHOLE_ITEM_USES = {"appendix-fulltext"}


# --------------------------------- catalogue --------------------------------

def load_engine(bundle_dir: str | Path) -> dict[str, Any]:
    bundle = Path(bundle_dir)
    manifest = load_json(bundle / "manifest.json")
    catalogue_env = load_json(bundle / manifest["catalogue"])
    catalogue = catalogue_env["data"]
    artifacts: dict[str, dict[str, Any]] = {}
    for aid, rel in (manifest.get("rights_artifacts") or {}).items():
        artifacts[aid] = load_json(bundle / rel)
    return {"bundle": bundle, "manifest": manifest, "catalogue": catalogue,
            "catalogue_envelope": catalogue_env, "artifacts": artifacts}


def _data(artifacts: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for aid, env in artifacts.items():
        if isinstance(env, dict) and isinstance(env.get("data"), dict):
            out[aid] = env["data"]
    return out


def _index(engine: dict[str, Any]) -> dict[str, Any]:
    datas = _data(engine["artifacts"])
    grants: dict[str, dict[str, Any]] = {}
    ledgers: list[dict[str, Any]] = []
    recalls: list[dict[str, Any]] = []
    for aid, data in datas.items():
        t = data.get("type")
        if t == "permission-layer":
            g = dict(data)
            g["_artifact_id"] = aid
            grants[g["grant_id"]] = g
        elif t == "registry-ledger":
            ledgers.append(data)
        elif t == "volume-recall":
            recalls.append(data)
    return {"datas": datas, "grants": grants,
            "ledger": ledgers[0]["entries"] if ledgers else [], "recalls": recalls}


# ------------------------------- fragment text ------------------------------

def _norm(s: str) -> str:
    return "".join(s.split())


def resolve_fragment(body: str, fragment: str | None) -> dict[str, Any] | None:
    """Locate ``fragment`` in ``body`` after whitespace normalisation.

    Returns the 1-based inclusive line span, the exact original-character
    substring that the fragment matched, and the raw match columns, or ``None``.
    Deliberately literal: it never guesses an edition from title or trailing
    prose, and it isolates the cited characters rather than a whole line, so two
    quotations that happen to share a line remain independently readable.
    """
    if not fragment:
        lines = body.splitlines()
        return {"line_start": 1, "line_end": len(lines) or 1,
                "text": body, "fragment": None}
    nfrag = _norm(fragment)
    if not nfrag:
        return None
    norm_chars: list[str] = []
    positions: list[tuple[int, int]] = []   # (line_no, col)
    body_lines = body.splitlines()
    for ln, line in enumerate(body_lines, start=1):
        for col, ch in enumerate(line):
            if not ch.isspace():
                norm_chars.append(ch)
                positions.append((ln, col))
    hay = "".join(norm_chars)
    idx = hay.find(nfrag)
    if idx < 0:
        return None
    end = idx + len(nfrag) - 1
    start_line, start_col = positions[idx]
    end_line, end_col = positions[end]
    if start_line == end_line:
        text = body_lines[start_line - 1][start_col:end_col + 1]
    else:
        parts = [body_lines[start_line - 1][start_col:]]
        parts.extend(body_lines[start_line:end_line - 1])
        parts.append(body_lines[end_line - 1][:end_col + 1])
        text = "\n".join(parts)
    return {"line_start": start_line, "line_end": end_line,
            "col_start": start_col, "col_end": end_col,
            "text": text, "fragment": fragment}


# --------------------------------- ledger ops -------------------------------

def registry_state(ledger: list[dict[str, Any]]) -> dict[str, Any]:
    path = registry_path(ledger)
    head = path[-1]["commitment"] if path else "GENESIS"
    return {"event_count": len(path), "commitment_head": head, "path": path}


def _events_for(ledger: list[dict[str, Any]], grant_ids: set[str]) -> list[dict[str, Any]]:
    return [ev for ev in ledger if ev.get("ref") in grant_ids]


def resolve_group(index: dict[str, Any], group: str, at: str | None = None) -> dict[str, Any]:
    """Resolve the authorization state of a grant group *as of* ``at``.

    Only upstream ledger events are consulted.  Events recorded after ``at`` are
    ignored, so the same ledger snapshot can answer "what was allowed before the
    revocation?" and "what is allowed now?".

    * valid      -> latest in-time event for the group is an issuance
    * revoked    -> latest in-time event is a revocation
    * superseded -> latest in-time event is a supersession with no successor
    * absent     -> no in-time issuance recorded yet
    """
    grants = [g for g in index["grants"].values() if g.get("grant_group") == group]
    if not grants:
        return {"state": "absent", "grant": None, "chain": [], "reason": "no grant in catalogue"}
    ids = {g["grant_id"] for g in grants}
    t = parse_iso(at)
    events: list[dict[str, Any]] = []
    for ev in _events_for(index["ledger"], ids):
        ea = parse_iso(ev.get("at"))
        if t is not None and ea is not None and ea > t:
            continue
        events.append(ev)
    events.sort(key=lambda e: e["index"])
    if not events:
        return {"state": "absent", "grant": None, "chain": [],
                "reason": "authorization not yet issued as of the open time"}
    grant_by_id = {g["grant_id"]: g for g in grants}
    last_for: dict[str, dict[str, Any]] = {}
    for ev in events:
        last_for[ev["ref"]] = ev
    live = [ev for ev in last_for.values() if ev["kind"] == "grant-issued"]
    if live:
        ev = max(live, key=lambda e: e["index"])
        return {"state": "valid", "grant": grant_by_id[ev["ref"]], "chain": events,
                "authorization_event": ev}
    ev = max(events, key=lambda e: e["index"])
    state = "revoked" if ev["kind"] == "grant-revoked" else "superseded"
    return {"state": state, "grant": grant_by_id[ev["ref"]], "chain": events,
            "authorization_event": ev}


# ------------------------------- scope checks -------------------------------

def scope_check(contract: dict[str, Any], block: dict[str, Any]) -> tuple[bool, str]:
    allowed_pieces = contract.get("allowed_piece_ids") or []
    allowed_uses = contract.get("use_kinds") or []
    if allowed_pieces and block["piece_id"] not in allowed_pieces:
        return False, f"citation piece {block['piece_id']} outside contract piece scope"
    if allowed_uses and block["use_kind"] not in allowed_uses:
        return False, f"use kind {block['use_kind']} outside contract use scope"
    if block["use_kind"] in WHOLE_ITEM_USES and not contract.get("whole_items", False):
        return False, f"{block['use_kind']} needs a whole-item right the contract lacks"
    return True, "within contract scope"


def contract_active(contract: dict[str, Any], at: str) -> bool:
    t = parse_iso(at)
    start = parse_iso(contract.get("effective_from"))
    end = parse_iso(contract.get("effective_to"))
    if t is None:
        return True
    if start and t < start:
        return False
    if end and t > end:
        return False
    return True


def is_recalled(engine: dict[str, Any], volume_id: str, at: str) -> bool:
    t = parse_iso(at)
    for rc in _index(engine)["recalls"]:
        if rc.get("volume_id") != volume_id:
            continue
        rt = parse_iso(rc.get("issued_at"))
        if rt is not None and t is not None and rt <= t:
            return True
    return False


# -------------------------------- lazy decide -------------------------------

def decide(engine: dict[str, Any], *, volume_id: str, contract_id: str,
           library_id: str, copy_id: str, at: str,
           substitutions: dict[str, str] | None = None) -> dict[str, Any]:
    cat = engine["catalogue"]
    index = _index(engine)
    bundle = engine["bundle"]
    substitutions = substitutions or {}

    volume = (cat.get("volumes") or {}).get(volume_id)
    contract = (cat.get("contracts") or {}).get(contract_id)
    result: dict[str, Any] = {
        "volume_id": volume_id, "contract_id": contract_id,
        "library_id": library_id, "copy_id": copy_id, "at": at,
        "registry": registry_state(index["ledger"]),
        "blocks": [], "readable": [], "closed": [], "pending": [], "denied": [],
        "dependents": {}, "usage_chains": {},
    }
    if volume is None or contract is None:
        result["error"] = "unknown volume or contract"
        return result

    holding = ((cat.get("holdings") or {}).get(library_id) or {}).get(volume_id) or {}
    copies = {c["copy_id"]: c for c in (holding.get("copies") or [])}
    copy_meta = copies.get(copy_id, {})
    if copy_id not in copies:
        copy_state = "absent"           # library never held this copy
    else:
        recv = parse_iso(copy_meta.get("received_at"))
        t = parse_iso(at)
        copy_state = "held" if not (recv is not None and t is not None and recv > t) \
            else "not-yet-delivered"
    result["copy_batch"] = copy_meta.get("batch")
    result["copy_received_at"] = copy_meta.get("received_at")

    contract_ok = contract_active(contract, at)
    recalled = is_recalled(engine, volume_id, at)
    if recalled:
        result["volume_recalled"] = True

    dependents: dict[str, list[str]] = {}
    for block in volume.get("blocks", []):
        b = _decide_block(engine, index, cat, bundle, block, contract,
                          at, copy_state, contract_ok, recalled, substitutions)
        result["blocks"].append(b)
        result[b["status"]].append(b["block_id"])
        dependents.setdefault(block["source_piece"], []).append(block["block_id"])
        if b.get("supporting_grant"):
            result["usage_chains"][b["block_id"]] = b["chain"]
    result["dependents"] = dependents
    result["ok"] = bool(result["readable"])
    return result


def _decide_block(engine, index, cat, bundle, block, contract,
                  at, copy_state, contract_ok, recalled, substitutions) -> dict[str, Any]:
    out: dict[str, Any] = {
        "block_id": block["block_id"], "piece_id": block["piece_id"],
        "use_kind": block["use_kind"], "source_piece": block["source_piece"],
        "location": block.get("location"), "chain": [], "supporting_grant": None,
    }
    if copy_state == "absent":
        return _set(out, DENIED, "library does not hold this volume copy")
    if copy_state == "not-yet-delivered":
        return _set(out, PENDING, "copy not yet physically delivered to this library")
    if recalled:
        return _set(out, CLOSED, "whole volume recalled before this open")
    if not contract_ok:
        return _set(out, DENIED, "reader contract not in force at this time")
    scoped, reason = scope_check(contract, block)
    if not scoped:
        return _set(out, DENIED, reason)

    group_state = resolve_group(index, block["grant_group"], at)
    chain = [{"kind": "contract", "ref": contract.get("contract_id"),
              "status": "in-force"}]
    for ev in group_state["chain"]:
        chain.append({"kind": "ledger", "index": ev["index"], "event": ev["kind"],
                      "ref": ev["ref"], "commitment": ev["commitment"]})
    if group_state["state"] == "absent":
        return _set(out, PENDING, group_state.get("reason", "issuing session unknown"),
                    chain=chain)
    if group_state["state"] in ("revoked", "superseded"):
        grant = group_state["grant"]
        chain.append({"kind": "close", "grant_id": grant["grant_id"],
                      "state": group_state["state"]})
        return _set(out, CLOSED,
                    f"supporting authorization {grant['grant_id']} is {group_state['state']}",
                    chain=chain, grant=grant)

    grant = group_state["grant"]
    chain.append({"kind": "grant", "grant_id": grant["grant_id"],
                  "artifact": grant.get("_artifact_id")})
    return _resolve_edition(out, cat, bundle, grant, block, substitutions, chain)


def _resolve_edition(out, cat, bundle, grant, block, substitutions, chain):
    source_piece = block["source_piece"]
    src = cat["pieces"].get(source_piece)
    if src is None:
        return _set(out, PENDING, f"source edition {source_piece} unknown",
                    chain=chain, grant=grant)
    presented = substitutions.get(source_piece, source_piece)
    pmeta = cat["pieces"].get(presented)
    if pmeta is None:
        return _set(out, PENDING, f"presented edition {presented} unknown",
                    chain=chain, grant=grant)
    body_rel = pmeta.get("body_rel")
    body_path = bundle / body_rel if body_rel else None
    if body_path is None or not body_path.is_file():
        return _set(out, PENDING, f"source text {presented} not yet supplied",
                    chain=chain, grant=grant)
    body_text = body_path.read_text(encoding="utf-8")
    actual_sha = sha256_file(body_path)
    if actual_sha != pmeta.get("body_sha256"):
        return _set(out, PENDING, f"supplied {presented} bytes fail its edition digest",
                    chain=chain, grant=grant)
    if presented != source_piece:
        chain.append({"kind": "edition-mismatch", "wanted": source_piece,
                      "presented": presented})
        return _set(out, PENDING,
                    f"grant binds edition {source_piece}, supplied {presented}; "
                    "refusing to infer the edition from same-title text",
                    chain=chain, grant=grant)

    use = block["use_kind"]
    fragment = grant.get("fragment") if use not in ("body", "appendix-fulltext") else None
    span = resolve_fragment(body_text, fragment)
    if span is None:
        return _set(out, PENDING, f"cited fragment not found in {source_piece} exact text",
                    chain=chain, grant=grant)
    chain.append({"kind": "edition", "piece": source_piece, "sha256": actual_sha,
                  "lines": [span["line_start"], span["line_end"]]})
    out["target"] = {"piece": source_piece, "edition": pmeta.get("edition"),
                     "sha256": actual_sha, "line_start": span["line_start"],
                     "line_end": span["line_end"], "text": span["text"]}
    out["supporting_grant"] = grant["grant_id"]
    return _set(out, READABLE, "supported by an unrevoked authorization", chain=chain,
                grant=grant)


def _set(out, status, reason, *, chain=None, grant=None):
    out["status"] = status
    out["reason"] = reason
    if chain is not None:
        out["chain"] = chain
    if grant is not None:
        out["supporting_grant"] = grant["grant_id"]
        out["grant_source_piece"] = grant.get("source_piece")
        out["grant_use_kind"] = grant.get("use_kind")
    return out


# ----------------------------- scenario checking ----------------------------

def summarize(decision: dict[str, Any]) -> dict[str, list[str]]:
    return {s: sorted(decision.get(s, [])) for s in STATUSES}


def run_scenario(engine: dict[str, Any], scenario: dict[str, Any]) -> dict[str, Any]:
    dec = decide(engine, volume_id=scenario["volume_id"],
                 contract_id=scenario["contract_id"],
                 library_id=scenario["library_id"], copy_id=scenario["copy_id"],
                 at=scenario["at"], substitutions=scenario.get("substitutions"))
    got = summarize(dec)
    expect = {s: sorted(scenario.get("expect", {}).get(s, [])) for s in STATUSES}
    diffs = {s: {"expected": expect[s], "got": got[s]}
             for s in STATUSES if expect[s] != got[s]}
    return {"scenario_id": scenario["scenario_id"], "ok": not diffs,
            "expected": expect, "got": got, "diff": diffs, "decision": dec}
