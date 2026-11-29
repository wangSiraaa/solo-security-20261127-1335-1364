"""Register sealing, per-visitor scoped rechecks, and supplement intake.

See the module docstring in ``register_model`` below.  This file builds the
opaque intake roster, signed receipts, seal evidence (two interchangeable
routes), privacy-scoped review bundles, and a small set of scenarios used by
the independent register verifier.
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
from pathlib import Path
from typing import Any

from .common import (
    BUNDLE_DIR,
    DELIVERABLES,
    PRIVATE,
    canonical_sha256,
    read_json,
    sha256_file,
    write_json,
    write_signed_json,
)
from .merkle import MerkleTree, absence_proof
from .receipt import receipt_data, render_receipt
from .scenario import (
    install_common_bundle_files,
    private_key,
    zip_bundle,
)

REGISTER_ROOT = DELIVERABLES / "registers"
SEAL_KEY = "seal-post-2026"
CABINET_KEY = "review-cabinet-2026"
SEAT_KEY = "trusted-seat-2026"
REFERRAL_KEY = "referral-desk-2026"
SUPPLEMENT_KEY = "supplement-desk-2026"

FORBIDDEN_PUBLIC_FIELDS = {
    "name", "names", "title", "titles", "item_count", "item_counts",
    "contributor", "contributors", "author", "author_name", "subject",
}


def _now_iso() -> str:
    from .common import utc_now_iso
    return utc_now_iso()


# ------------------------------- roster model ------------------------------

def make_entry(*, roster_name: str, roster_title: str, item_count: int,
               station: str, period_label: str, accepted_at: str,
               digest: str, return_no: str) -> dict[str, Any]:
    """One accepted intake.  Name/title/count are PRIVATE ONLY."""
    return {
        "entry_key": secrets.token_hex(16),   # opaque; also the receipt_key
        "return_no": return_no,
        "station": station,
        "period_label": period_label,
        "accepted_at": accepted_at,
        "digest": digest,
        "roster_name": roster_name,
        "roster_title": roster_title,
        "item_count": item_count,
    }


def build_receipt_text(entry: dict[str, Any], *, manuscript_id: str = "ORAL-HISTORY"
                       ) -> tuple[str, dict[str, Any]]:
    """Issue the printed receipt for an accepted entry, signed by its station."""
    from .common import sign_canonical

    data = receipt_data(
        receipt_key=entry["entry_key"],
        return_no=entry["return_no"],
        period_label=entry["period_label"],
        digest=entry["digest"],
        manuscript_id=manuscript_id,
        edition="oral-1",
        issued_at=entry["accepted_at"],
        issuer_key=entry["station"],
    )
    sig = sign_canonical(data, private_key(entry["station"]))
    return render_receipt(data, entry["station"], sig), data


# ------------------------------- seal evidence -----------------------------

def seal_commitment_reuse(entries: list[dict[str, Any]], *, period_label: str,
                          period_date: str, sealed_at: str, revision: int = 0,
                          complete: bool = True,
                          supersedes: str | None = None) -> dict[str, Any]:
    keys = sorted(e["entry_key"] for e in entries)
    tree = MerkleTree(keys)
    return {
        "type": "register-seal-evidence",
        "route": "commitment-reuse",
        "register_id": "REG-AC-2026-1114",
        "period_label": period_label,
        "period_date": period_date,
        "sealed_at": sealed_at,
        "sealing_post": SEAL_KEY,
        "complete": complete,
        "revision": revision,
        "supersedes": supersedes,
        "leaf_count": len(keys),
        "root": tree.root,
        "keys": keys,
        "stations": sorted({e["station"] for e in entries}),
    }


def seal_secret_shard(entries: list[dict[str, Any]], *, period_label: str,
                      period_date: str, sealed_at: str, revision: int = 0,
                      complete: bool = True,
                      supersedes: str | None = None) -> tuple[dict[str, Any], dict[str, list[str]]]:
    """Seal without publishing keys; publish per-station subtree roots only."""
    by_station: dict[str, list[str]] = {}
    for e in entries:
        by_station.setdefault(e["station"], []).append(e["entry_key"])
    station_roots: list[dict[str, Any]] = []
    shards: dict[str, list[str]] = {}
    for station in sorted(by_station):
        keys = sorted(by_station[station])
        shards[station] = keys
        tree = MerkleTree(keys)
        station_roots.append({
            "station": station,
            "root": tree.root,
            "leaf_count": len(keys),
            "padded_size": tree.padded_size,
        })
    global_root = canonical_sha256({"station_roots": station_roots})
    seal = {
        "type": "register-seal-evidence",
        "route": "secret-shard-seat",
        "register_id": "REG-AC-2026-1114",
        "period_label": period_label,
        "period_date": period_date,
        "sealed_at": sealed_at,
        "sealing_post": SEAL_KEY,
        "complete": complete,
        "revision": revision,
        "supersedes": supersedes,
        "leaf_count": sum(s["leaf_count"] for s in station_roots),
        "global_root": global_root,
        "station_roots": station_roots,
    }
    return seal, shards


# ------------------------------- scoped proofs -----------------------------

def scoped_evidence(shards: dict[str, list[str]], seal: dict[str, Any],
                    receipt_key: str) -> dict[str, Any]:
    """Trusted seat's per-visitor proof against a secret-shard seal."""
    present_station = None
    inclusion = None
    absences = []
    for sr in seal["station_roots"]:
        station = sr["station"]
        keys = sorted(shards[station])
        if receipt_key in keys:
            present_station = station
            tree = MerkleTree(keys)
            idx = keys.index(receipt_key)
            inclusion = {
                "station": station,
                "station_root": sr["root"],
                "station_leaf_count": sr["leaf_count"],
                "station_padded_size": tree.padded_size,
                "index": idx,
                "key": receipt_key,
                "path": tree.proof(idx),
            }
        else:
            absences.append({
                "station": station,
                "station_root": sr["root"],
                "proof": absence_proof(keys, receipt_key),
            })
    return {
        "type": "scoped-recheck-evidence",
        "register_id": seal["register_id"],
        "period_label": seal["period_label"],
        "receipt_key": receipt_key,
        "result": "present" if present_station else "absent",
        "inclusion": inclusion,
        "absences": absences,
        "global_root": seal["global_root"],
        "checked_at": seal["sealed_at"],
    }


# ------------------------------- receipt trust -----------------------------

def verify_receipt_genuine(parsed: dict[str, Any]) -> tuple[bool, str]:
    from .common import TRUST_DIR, verify_signature

    key_id = parsed.get("key_id", "")
    pub = TRUST_DIR / f"{key_id}.pub.pem"
    if not pub.is_file():
        return False, f"receipt issuer {key_id!r} has no public key"
    return verify_signature(parsed["data"], parsed["signature_b64"], pub)


# ------------------------------ cabinet decision ---------------------------

def decide(*, present: bool, complete: bool, genuine_receipt: bool,
           period_match: bool) -> str:
    """The one-sided rule the cabinet must apply.

    * recorded            -- the opaque key is a committed leaf.
    * pending             -- absent but the register is not completely sealed.
    * omission-supplement -- absent from a complete register yet the visitor
                             holds a genuine receipt; absence cannot overturn it.
    * not-recorded        -- absent from a complete register and no genuine
                             receipt exists (a sound non-inclusion deed).
    """
    if not period_match:
        return "wrong-register"
    if present:
        return "recorded"
    if not complete:
        return "pending"
    if genuine_receipt:
        return "omission-supplement"
    return "not-recorded"


def next_stage_number(period_date: str, seq: int) -> str:
    compact = period_date.replace("-", "")
    return f"SUP-{compact}-{seq:04d}"


def build_disposition(*, decision: str, visitor: dict[str, Any],
                      seal: dict[str, Any], seal_artifact: dict[str, Any],
                      absence_proof: dict[str, Any] | None = None,
                      scoped_artifact: dict[str, Any] | None = None,
                      receipt_artifact: dict[str, Any] | None = None,
                      queue_seq: int = 1) -> dict[str, Any]:
    base: dict[str, Any] = {
        "type": "review-disposition",
        "disposition_id": f"DISP-{secrets.token_hex(6)}",
        "cabinet": CABINET_KEY,
        "decision": decision,
        "claim_key": visitor["claim_key"],
        "case_no": visitor["case_no"],
        "period_label": visitor["period_label"],
        "register_id": seal["register_id"],
        "register_root": seal.get("root") or seal.get("global_root"),
        "seal_revision": seal.get("revision", 0),
        "seal_artifact": seal_artifact,
        "seal_period_date": seal["period_date"],
        "seal_complete": seal["complete"],
        "issued_at": _now_iso(),
    }
    if scoped_artifact:
        base["scoped_artifact"] = scoped_artifact
    if decision == "not-recorded":
        base["deed"] = {
            "deed_id": f"DEED-{secrets.token_hex(6)}",
            "statement": ("Against the complete sealed register identified below, "
                          "the applicant's opaque key is provably absent. This deed "
                          "records only that this register does not contain the "
                          "application; it does not assert that no other register does."),
            "claim_key": visitor["claim_key"],
            "case_no": visitor["case_no"],
            "period_label": visitor["period_label"],
            "register_id": seal["register_id"],
            "register_root": seal.get("root") or seal.get("global_root"),
            "seal_revision": seal.get("revision", 0),
            "seal_artifact": seal_artifact,
            "absence_proof": absence_proof,
            "issued_at": base["issued_at"],
        }
    elif decision == "omission-supplement":
        queue_no = next_stage_number(seal["period_date"], queue_seq)
        base["supplement"] = {
            "supplement_id": queue_no,
            "queue_no": queue_no,
            "statement": ("A receipt genuinely signed by our station exists for this "
                          "application, but its opaque key is absent from the sealed "
                          "register. Absence from the register does not overturn the "
                          "receipt; the application enters supplement review."),
            "claim_key": visitor["claim_key"],
            "case_no": visitor["case_no"],
            "period_label": visitor["period_label"],
            "register_id": seal["register_id"],
            "register_root": seal.get("root") or seal.get("global_root"),
            "seal_revision": seal.get("revision", 0),
            "receipt_artifact": receipt_artifact,
            "next_stage": SUPPLEMENT_KEY,
            "issued_at": base["issued_at"],
        }
    elif decision == "recorded":
        base["recorded"] = {
            "statement": "The applicant's opaque key is a committed leaf of the sealed register.",
            "register_id": seal["register_id"],
            "register_root": seal.get("root") or seal.get("global_root"),
            "seal_revision": seal.get("revision", 0),
        }
    return base


# ------------------------------ privacy helpers ----------------------------

def strip_private(obj: Any) -> Any:
    """Drop anything not needed for public evidence; never publish PII."""
    if isinstance(obj, dict):
        return {k: strip_private(v) for k, v in obj.items()
                if k not in FORBIDDEN_PUBLIC_FIELDS}
    if isinstance(obj, list):
        return [strip_private(v) for v in obj]
    return obj


def private_roster(entries: list[dict[str, Any]], *, period_label: str) -> dict[str, Any]:
    """PRIVATE ONLY: map opaque key -> contributor name/title/item count.

    Written under cabinet/private so a privacy audit can confirm that nothing
    in the public deeds reveals these fields.
    """
    return {
        "schema": "archive-coop-private-roster/1",
        "period_label": period_label,
        "entries": [
            {
                "entry_key": e["entry_key"],
                "return_no": e["return_no"],
                "station": e["station"],
                "name": e["roster_name"],
                "title": e["roster_title"],
                "item_count": e["item_count"],
            }
            for e in entries
        ],
    }


def privacy_audit(public_docs: dict[str, Any], roster: dict[str, Any]) -> dict[str, Any]:
    """Check public disposition material reveals no roster fields."""
    leaked: list[str] = []

    def walk(obj: Any, path: str) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k in FORBIDDEN_PUBLIC_FIELDS:
                    leaked.append(f"{path}.{k}")
                walk(v, f"{path}.{k}")
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                walk(v, f"{path}[{i}]")

    for name, doc in public_docs.items():
        walk(doc, name)
        text = json.dumps(doc, ensure_ascii=False)
        for entry in roster.get("entries", []):
            for field in ("name", "title"):
                value = entry.get(field)
                if value and value in text:
                    leaked.append(f"{name}: leaked {field} of {entry['entry_key'][:8]}…")
    return {"ok": not leaked, "leaks": leaked}


# --------------------------- bundle writing helpers ------------------------

def _reset_dir(path: Path) -> Path:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True)
    return path


def _write_artifact(bundle: Path, rel: str, data: dict[str, Any], key_id: str) -> str:
    p = bundle / rel
    write_signed_json(p, data, key_id, private_key(key_id))
    return sha256_file(p)


def _receipt_artifact(bundle: Path, rel: str, entry: dict[str, Any]) -> str:
    p = bundle / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    text, _ = build_receipt_text(entry)
    p.write_text(text, encoding="utf-8")
    return sha256_file(p)


def _write_keyfile(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)


def _manifest(bundle: Path, *, case_id: str, claim: str, period_label: str,
              period_date: str, register_id: str, artifacts: list[dict[str, Any]],
              extra: dict[str, Any] | None = None) -> None:
    install_common_bundle_files(bundle)
    m: dict[str, Any] = {
        "schema": "archive-coop-manifest/1",
        "case_id": case_id,
        "title": "Register-seal review deed / supplement",
        "claim": claim,
        "cutoff": f"{period_date}T23:59:59Z",
        "simulated": True,
        "register": {
            "register_id": register_id,
            "period_label": period_label,
            "period_date": period_date,
        },
        "original": {"path": None, "required": False},
        "policy": "policy.json",
        "trust_dir": "trust",
        "artifacts": artifacts,
    }
    if extra:
        m.update(extra)
    write_json(bundle / "manifest.json", m)


def _artifact(aid: str, rel: str) -> dict[str, Any]:
    return {"id": aid, "path": rel, "required": True}


# -------------------------------- scenarios --------------------------------

def build_register_scenarios() -> dict[str, Path]:
    """Build all register-review bundles and the private shard/roster material.

    Returns a mapping from bundle name to directory.  The private material is
    written under cabinet/private/register-exercise (mode 0700) and is NOT part
    of any published bundle.
    """
    REGISTER_ROOT.mkdir(parents=True, exist_ok=True)
    state_dir = PRIVATE / "register-exercise"
    _reset_dir(state_dir)

    period_label = "2026-11-14"
    period_date = "2026-11-14"
    sealed_at = "2026-11-14T18:00:00Z"
    register_id = "REG-AC-2026-1114"

    def mk(name: str, title: str, count: int, station: str, hhmm: str,
           ret: str) -> dict[str, Any]:
        digest = canonical_sha256({"name": name, "title": title, "items": count,
                                   "period": period_label})
        return make_entry(roster_name=name, roster_title=title, item_count=count,
                          station=station, period_label=period_label,
                          accepted_at=f"{period_date}T{hhmm}:00Z", digest=digest,
                          return_no=ret)

    # Visitors A, B, C are accepted.  D was never accepted (never in register,
    # but claims to have submitted -> not-recorded).  M is accepted and sealed
    # but its station's entry is later shown to have been omitted on revision.
    A = mk("陈芷若", "渡口船工口述", 3, "station-am-2026", "09:10", "R-0001")
    B = mk("黄仲文", "旧米行账目回忆", 2, "station-am-2026", "10:25", "R-0002")
    C = mk("林慧兰", "庙会戏班记事", 4, "station-pm-2026", "14:05", "R-0003")
    E = mk("周定安", "山道挑夫行迹", 1, "station-pm-2026", "15:40", "R-0004")
    # Omitted-at-first-seal: station AM accepted this, but the first seal
    # (revision 0) was incomplete because the AM late batch was not included.
    F = mk("许清源", "河滩渔汛旧闻", 2, "station-am-2026", "16:55", "R-0005")

    entries_all = [A, B, C, E, F]
    entries_early = [A, B, C, E]      # early shift: complete, omits late entry F
    entries_full = [A, B, C, E, F]    # restored complete register

    # S0: early-shift seal, marked COMPLETE over what it saw (omits F, the AM
    #     late batch).  Against it, F holds a genuine receipt that is absent ->
    #     supplement, never "the register wins".
    seal_s0 = seal_commitment_reuse(entries_early, period_label=period_label,
                                    period_date=period_date, sealed_at=sealed_at,
                                    revision=0, complete=True)
    # S0': ONLY the completion mark is withdrawn; every committed entry is held
    #      fixed (same keys, same root).  This is the "待查" state.
    seal_s0_withdrawn = seal_commitment_reuse(
        entries_early, period_label=period_label, period_date=period_date,
        sealed_at="2026-11-14T18:40:00Z", revision=1, complete=False,
        supersedes=f"{register_id}-rev0")
    # S1: the register is restored to a complete full register (now including
    #     F).  Legitimate restoration adds the late entry; it never drops one.
    seal_s1 = seal_commitment_reuse(entries_full, period_label=period_label,
                                    period_date=period_date,
                                    sealed_at="2026-11-15T09:00:00Z",
                                    revision=2, complete=True,
                                    supersedes=f"{register_id}-rev1")
    # S2: a dishonest re-seal that DROPS a previously committed entry (B).
    #     The verifier must reject it by supersession monotonicity.
    seal_s2_bad = seal_commitment_reuse(
        [A, C, E, F], period_label=period_label, period_date=period_date,
        sealed_at="2026-11-16T09:00:00Z", revision=3, complete=True,
        supersedes=f"{register_id}-rev2")
    # Secret-shard mirror of the SAME early-shift complete register (omits F).
    seal_s0_shard, shards_s0 = seal_secret_shard(
        entries_early, period_label=period_label, period_date=period_date,
        sealed_at=sealed_at, revision=0, complete=True)

    # Private state: full roster and secret shards.
    _write_keyfile(state_dir / "private-roster.json",
                   private_roster(entries_all, period_label=period_label))
    _write_keyfile(state_dir / "shards-s0.json", shards_s0)
    _write_keyfile(state_dir / "seal-s0-shard.json", seal_s0_shard)
    _write_keyfile(state_dir / "entries-private.json", entries_all)
    # A published-but-controlled seal chain used to check supersession rules.
    _write_keyfile(state_dir / "seal-chain.json",
                   {"S0": seal_s0, "S0_withdrawn": seal_s0_withdrawn,
                    "S1": seal_s1, "S2_bad": seal_s2_bad})

    assert seal_s0["root"] == seal_s0_withdrawn["root"], \
        "withdrawal must hold committed entries fixed"

    def visitor(claim_key: str, case_no: str) -> dict[str, Any]:
        return {"claim_key": claim_key, "case_no": case_no,
                "period_label": period_label}

    # A synthetic "never accepted" application: signed by the intake service
    # but with no station acceptance, hence never a committed leaf.
    D_key = secrets.token_hex(16)
    D_visitor = visitor(D_key, "CASE-D-2026-0042")
    D_claim = build_intake_claim(D_visitor, station="station-am-2026",
                                 accepted=False, claimed_return_no="R-0099")

    bundles: dict[str, Path] = {}

    def write_seal(bundle: Path, seal: dict[str, Any]) -> str:
        return _write_artifact(bundle, "artifacts/01-register-seal.json", seal, SEAL_KEY)

    def write_claim(bundle: Path, visitor_obj: dict[str, Any], *, station: str,
                    accepted: bool, ret: str) -> str:
        claim = build_intake_claim(visitor_obj, station=station, accepted=accepted,
                                   claimed_return_no=ret)
        rel = "artifacts/03-intake-claim.json"
        _write_artifact(bundle, rel, claim, "intake-service-2026")
        return rel

    def write_disp(bundle: Path, disp: dict[str, Any], rel: str = "artifacts/04-disposition.json",
                   key: str = CABINET_KEY) -> str:
        _write_artifact(bundle, rel, disp, key)
        return rel

    def case_artifacts(*, seal=True, receipt=False, claim=True, disp=False,
                       scoped=False) -> list[dict[str, Any]]:
        art = []
        if seal:
            art.append(_artifact("register-seal", "artifacts/01-register-seal.json"))
        if scoped:
            art.append(_artifact("scoped-evidence", "artifacts/02-scoped-evidence.json"))
        if receipt:
            art.append(_artifact("receipt", "artifacts/02-receipt.txt"))
        if claim:
            art.append(_artifact("intake-claim", "artifacts/03-intake-claim.json"))
        if disp:
            art.append(_artifact("disposition", "artifacts/04-disposition.json"))
        return art

    F_vis = visitor(F["entry_key"], "CASE-F-2026-0005")
    C_vis = visitor(C["entry_key"], "CASE-C-2026-0003")

    # (1) PENDING: F's early-shift register had its completion mark withdrawn
    #     (same committed entries, complete=false).  No receipt needed; the
    #     only sound outcome is "pending", never a non-inclusion deed.
    bundle = _reset_dir(BUNDLE_DIR / "register-pending")
    write_seal(bundle, seal_s0_withdrawn)
    write_claim(bundle, F_vis, station="station-am-2026", accepted=True,
                ret=F["return_no"])
    _manifest(bundle, case_id="register-pending-incomplete-seal",
              claim="register-classify", period_label=period_label,
              period_date=period_date, register_id=register_id,
              artifacts=case_artifacts(seal=True, claim=True),
              extra={"expected_decision": "pending", "route": "commitment-reuse",
                     "audience": "cabinet-classify-only"})
    zip_bundle(bundle)
    bundles["pending"] = bundle

    # (2) NOT-RECORDED DEED: D never had a station acceptance, so its key can
    #     never be a leaf.  Against the COMPLETE full register S1 it is a sound
    #     non-inclusion deed -- the ordinary "this register did not take it".
    bundle = _reset_dir(BUNDLE_DIR / "register-not-recorded")
    sha = write_seal(bundle, seal_s1)
    write_claim(bundle, D_visitor, station="station-am-2026", accepted=False,
                ret="R-0099")
    disp = build_disposition(decision="not-recorded", visitor=D_visitor,
                             seal=seal_s1,
                             seal_artifact={"artifact_id": "register-seal", "sha256": sha},
                             absence_proof=absence_proof(seal_s1["keys"], D_key))
    write_disp(bundle, disp)
    _manifest(bundle, case_id="register-not-recorded-deed",
              claim="register-deed", period_label=period_label,
              period_date=period_date, register_id=register_id,
              artifacts=case_artifacts(seal=True, claim=True, disp=True),
              extra={"expected_decision": "not-recorded", "route": "commitment-reuse"})
    zip_bundle(bundle)
    bundles["not_recorded"] = bundle

    # (3) OMISSION -> SUPPLEMENT (commitment-reuse route): S0 is COMPLETE but
    #     F's key is absent, yet F holds a genuine AM receipt.  "Absent from the
    #     register" must NOT overturn the receipt; the case enters supplement
    #     review with a next-stage number.
    bundle = _reset_dir(BUNDLE_DIR / "register-omission-supplement")
    sha = write_seal(bundle, seal_s0)
    write_claim(bundle, F_vis, station="station-am-2026", accepted=True,
                ret=F["return_no"])
    rhash = _receipt_artifact(bundle, "artifacts/02-receipt.txt", F)
    disp = build_disposition(decision="omission-supplement", visitor=F_vis,
                             seal=seal_s0,
                             seal_artifact={"artifact_id": "register-seal", "sha256": sha},
                             receipt_artifact={"artifact_id": "receipt", "sha256": rhash},
                             queue_seq=7)
    write_disp(bundle, disp)
    _manifest(bundle, case_id="register-omission-supplement",
              claim="register-supplement", period_label=period_label,
              period_date=period_date, register_id=register_id,
              artifacts=case_artifacts(seal=True, receipt=True, claim=True, disp=True),
              extra={"expected_decision": "omission-supplement",
                     "route": "commitment-reuse"})
    zip_bundle(bundle)
    bundles["omission_supplement"] = bundle

    # (4) RECORDED positive on the commitment-reuse route (C is a leaf of S1).
    bundle = _reset_dir(BUNDLE_DIR / "register-recorded-commitment")
    sha = write_seal(bundle, seal_s1)
    write_claim(bundle, C_vis, station="station-pm-2026", accepted=True,
                ret=C["return_no"])
    _receipt_artifact(bundle, "artifacts/02-receipt.txt", C)
    disp = build_disposition(decision="recorded", visitor=C_vis, seal=seal_s1,
                             seal_artifact={"artifact_id": "register-seal", "sha256": sha})
    write_disp(bundle, disp)
    _manifest(bundle, case_id="register-recorded-commitment-route",
              claim="register-recorded", period_label=period_label,
              period_date=period_date, register_id=register_id,
              artifacts=case_artifacts(seal=True, receipt=True, claim=True, disp=True),
              extra={"expected_decision": "recorded", "route": "commitment-reuse"})
    zip_bundle(bundle)
    bundles["recorded_commitment"] = bundle

    # (5) SAME reader F, SAME early-shift seal, SAME supplement, secret-shard
    #     route -- proves both routes serve the same reader/seal/supplement.
    bundle = _reset_dir(BUNDLE_DIR / "register-omission-shard-route")
    scoped = scoped_evidence(shards_s0, seal_s0_shard, F["entry_key"])
    sha = write_seal(bundle, seal_s0_shard)
    scoped_hash = _write_artifact(bundle, "artifacts/02-scoped-evidence.json",
                                  scoped, SEAT_KEY)
    write_claim(bundle, F_vis, station="station-am-2026", accepted=True,
                ret=F["return_no"])
    rhash = _receipt_artifact(bundle, "artifacts/04-receipt.txt", F)
    disp = build_disposition(decision="omission-supplement", visitor=F_vis,
                             seal=seal_s0_shard,
                             seal_artifact={"artifact_id": "register-seal", "sha256": sha},
                             scoped_artifact={"artifact_id": "scoped-evidence",
                                              "sha256": scoped_hash},
                             receipt_artifact={"artifact_id": "receipt", "sha256": rhash},
                             queue_seq=7)
    _write_artifact(bundle, "artifacts/05-disposition.json", disp, CABINET_KEY)
    _manifest(bundle, case_id="register-omission-supplement-shard-route",
              claim="register-supplement", period_label=period_label,
              period_date=period_date, register_id=register_id,
              artifacts=[
                  _artifact("register-seal", "artifacts/01-register-seal.json"),
                  _artifact("scoped-evidence", "artifacts/02-scoped-evidence.json"),
                  _artifact("intake-claim", "artifacts/03-intake-claim.json"),
                  _artifact("receipt", "artifacts/04-receipt.txt"),
                  _artifact("disposition", "artifacts/05-disposition.json"),
              ],
              extra={"expected_decision": "omission-supplement",
                     "route": "secret-shard-seat"})
    zip_bundle(bundle)
    bundles["omission_shard"] = bundle

    # (6) TAMPER: same reader F and material as (3), but only the on-site
    #     appeal's case number is changed to a different same-surname case and
    #     re-signed by the cabinet.  The verifier must refuse to hand over the
    #     original case's supplement: disposition case_no != intake claim.
    bundle = _reset_dir(BUNDLE_DIR / "register-tamper-case-swap")
    sha = write_seal(bundle, seal_s0)
    write_claim(bundle, F_vis, station="station-am-2026", accepted=True,
                ret=F["return_no"])
    rhash = _receipt_artifact(bundle, "artifacts/02-receipt.txt", F)
    swapped = dict(F_vis, case_no="CASE-F-2026-0006")  # same surname, other case
    disp = build_disposition(decision="omission-supplement", visitor=swapped,
                             seal=seal_s0,
                             seal_artifact={"artifact_id": "register-seal", "sha256": sha},
                             receipt_artifact={"artifact_id": "receipt", "sha256": rhash},
                             queue_seq=7)
    write_disp(bundle, disp)
    _manifest(bundle, case_id="register-tamper-case-swap",
              claim="register-supplement", period_label=period_label,
              period_date=period_date, register_id=register_id,
              artifacts=case_artifacts(seal=True, receipt=True, claim=True, disp=True),
              extra={"expected_decision": "omission-supplement",
                     "route": "commitment-reuse", "tamper": "case-no-swap"})
    zip_bundle(bundle)
    bundles["tamper_case_swap"] = bundle

    # (7) TAMPER: genuine receipt present, but cabinet issued a non-inclusion
    #     deed ("册中未见") anyway.  The deed must be refused: a genuine receipt
    #     the register failed to seal forces supplement review, not a deed.
    bundle = _reset_dir(BUNDLE_DIR / "register-tamper-deed-over-receipt")
    sha = write_seal(bundle, seal_s0)
    write_claim(bundle, F_vis, station="station-am-2026", accepted=True,
                ret=F["return_no"])
    _receipt_artifact(bundle, "artifacts/02-receipt.txt", F)
    disp = build_disposition(decision="not-recorded", visitor=F_vis,
                             seal=seal_s0,
                             seal_artifact={"artifact_id": "register-seal", "sha256": sha},
                             absence_proof=absence_proof(seal_s0["keys"], F["entry_key"]))
    write_disp(bundle, disp)
    _manifest(bundle, case_id="register-tamper-deed-over-receipt",
              claim="register-deed", period_label=period_label,
              period_date=period_date, register_id=register_id,
              artifacts=case_artifacts(seal=True, receipt=True, claim=True, disp=True),
              extra={"expected_decision": "omission-supplement",
                     "route": "commitment-reuse", "tamper": "deed-over-genuine-receipt"})
    zip_bundle(bundle)
    bundles["tamper_deed_over_receipt"] = bundle

    # (8) TAMPER: register left incomplete (completion mark withdrawn), with a
    #     later clerk note "recheck: no item" attached to justify a deed.  A
    #     post-hoc note cannot stand in for the sealed intake range at seal
    #     time; the only sound outcome remains "pending".
    bundle = _reset_dir(BUNDLE_DIR / "register-tamper-late-recheck")
    sha = write_seal(bundle, seal_s0_withdrawn)
    write_claim(bundle, F_vis, station="station-am-2026", accepted=True,
                ret=F["return_no"])
    note = {
        "type": "post-hoc-recheck-note",
        "note_id": "NOTE-2026-11-15-01",
        "clerk": SEAL_KEY,
        "as_of": "2026-11-20T10:00:00Z",
        "claim_key": F_vis["claim_key"],
        "statement": "Rechecked later: no matching item found.",
        "cannot_substitute_for_sealed_intake_range": True,
    }
    note_rel = "artifacts/05-late-recheck-note.json"
    _write_artifact(bundle, note_rel, note, SEAL_KEY)
    disp = build_disposition(decision="not-recorded", visitor=F_vis,
                             seal=seal_s0_withdrawn,
                             seal_artifact={"artifact_id": "register-seal", "sha256": sha},
                             absence_proof=absence_proof(seal_s0_withdrawn["keys"],
                                                         F["entry_key"]))
    write_disp(bundle, disp)
    _manifest(bundle, case_id="register-tamper-late-recheck",
              claim="register-deed", period_label=period_label,
              period_date=period_date, register_id=register_id,
              artifacts=case_artifacts(seal=True, claim=True, disp=True)
              + [_artifact("late-recheck-note", note_rel)],
              extra={"expected_decision": "pending",
                     "route": "commitment-reuse", "tamper": "late-recheck-note"})
    zip_bundle(bundle)
    bundles["tamper_late_recheck"] = bundle

    # (9) TAMPER: seal evidence edited without re-signing (flip complete true
    #     on the withdrawn seal).  Signature must fail.
    bundle = _reset_dir(BUNDLE_DIR / "register-tamper-flipped-seal")
    write_seal(bundle, seal_s0_withdrawn)
    seal_path = bundle / "artifacts/01-register-seal.json"
    env = read_json(seal_path)
    env["data"]["complete"] = True
    write_json(seal_path, env)  # signature intentionally left unchanged
    write_claim(bundle, F_vis, station="station-am-2026", accepted=True,
                ret=F["return_no"])
    disp = build_disposition(decision="not-recorded", visitor=F_vis,
                             seal=seal_s0_withdrawn,
                             seal_artifact={"artifact_id": "register-seal", "sha256": sha},
                             absence_proof=absence_proof(seal_s0_withdrawn["keys"],
                                                         F["entry_key"]))
    write_disp(bundle, disp)
    _manifest(bundle, case_id="register-tamper-flipped-seal",
              claim="register-deed", period_label=period_label,
              period_date=period_date, register_id=register_id,
              artifacts=case_artifacts(seal=True, claim=True, disp=True),
              extra={"expected_decision": "not-recorded",
                     "route": "commitment-reuse", "tamper": "flipped-seal-no-resign"})
    zip_bundle(bundle)
    bundles["tamper_flipped_seal"] = bundle

    # (10) TAMPER: a re-seal (S2) that DROPS a previously committed entry (B),
    #      then a deed against it for B.  Supersession monotonicity must reject
    #      the seal, so the deed cannot be honoured.
    bundle = _reset_dir(BUNDLE_DIR / "register-tamper-dropped-entry")
    sha = write_seal(bundle, seal_s2_bad)
    b_vis = visitor(B["entry_key"], "CASE-B-2026-0002")
    write_claim(bundle, b_vis, station="station-am-2026", accepted=False,
                ret="R-0002")
    disp = build_disposition(decision="not-recorded", visitor=b_vis,
                             seal=seal_s2_bad,
                             seal_artifact={"artifact_id": "register-seal", "sha256": sha},
                             absence_proof=absence_proof(seal_s2_bad["keys"], B["entry_key"]))
    write_disp(bundle, disp)
    # Publish the prior seal S1 so supersession is checkable in-bundle.
    prior = seal_s1
    prior_rel = "artifacts/00-prior-seal.json"
    _write_artifact(bundle, prior_rel, prior, SEAL_KEY)
    _manifest(bundle, case_id="register-tamper-dropped-entry",
              claim="register-deed", period_label=period_label,
              period_date=period_date, register_id=register_id,
              artifacts=[_artifact("prior-seal", prior_rel)]
              + case_artifacts(seal=True, claim=True, disp=True),
              extra={"expected_decision": "not-recorded",
                     "route": "commitment-reuse", "tamper": "supersession-drops-entry"})
    zip_bundle(bundle)
    bundles["tamper_dropped_entry"] = bundle

    # (11) Secret-shard route, RECORDED positive (C is a leaf of the station
    #      shard).  Exercises the scoped-inclusion branch end to end.
    bundle = _reset_dir(BUNDLE_DIR / "register-recorded-shard-route")
    scoped_c = scoped_evidence(shards_s0, seal_s0_shard, C["entry_key"])
    sha = write_seal(bundle, seal_s0_shard)
    scoped_hash = _write_artifact(bundle, "artifacts/02-scoped-evidence.json",
                                  scoped_c, SEAT_KEY)
    write_claim(bundle, C_vis, station="station-pm-2026", accepted=True,
                ret=C["return_no"])
    rhash = _receipt_artifact(bundle, "artifacts/04-receipt.txt", C)
    disp = build_disposition(decision="recorded", visitor=C_vis, seal=seal_s0_shard,
                             seal_artifact={"artifact_id": "register-seal", "sha256": sha},
                             scoped_artifact={"artifact_id": "scoped-evidence",
                                              "sha256": scoped_hash})
    _write_artifact(bundle, "artifacts/05-disposition.json", disp, CABINET_KEY)
    _manifest(bundle, case_id="register-recorded-shard-route",
              claim="register-recorded", period_label=period_label,
              period_date=period_date, register_id=register_id,
              artifacts=[
                  _artifact("register-seal", "artifacts/01-register-seal.json"),
                  _artifact("scoped-evidence", "artifacts/02-scoped-evidence.json"),
                  _artifact("intake-claim", "artifacts/03-intake-claim.json"),
                  _artifact("receipt", "artifacts/04-receipt.txt"),
                  _artifact("disposition", "artifacts/05-disposition.json"),
              ],
              extra={"expected_decision": "recorded",
                     "route": "secret-shard-seat"})
    zip_bundle(bundle)
    bundles["recorded_shard"] = bundle

    # (12) TAMPER: secret-shard route where the seat forges a scoped inclusion
    #      for a different (truthfully absent) visitor.  The inclusion proof is
    #      for the WRONG key, so it cannot reach the station root for this
    #      applicant.  The verifier must not honour the deed.
    bundle = _reset_dir(BUNDLE_DIR / "register-tamper-scoped-forge")
    forged = scoped_evidence(shards_s0, seal_s0_shard, C["entry_key"])  # inclusion for C
    forged["receipt_key"] = F["entry_key"]                              # relabel to F
    sha = write_seal(bundle, seal_s0_shard)
    scoped_hash = _write_artifact(bundle, "artifacts/02-scoped-evidence.json",
                                  forged, SEAT_KEY)
    write_claim(bundle, F_vis, station="station-am-2026", accepted=True,
                ret=F["return_no"])
    rhash = _receipt_artifact(bundle, "artifacts/04-receipt.txt", F)
    disp = build_disposition(decision="recorded", visitor=F_vis, seal=seal_s0_shard,
                             seal_artifact={"artifact_id": "register-seal", "sha256": sha},
                             scoped_artifact={"artifact_id": "scoped-evidence",
                                              "sha256": scoped_hash},
                             receipt_artifact={"artifact_id": "receipt", "sha256": rhash})
    _write_artifact(bundle, "artifacts/05-disposition.json", disp, CABINET_KEY)
    _manifest(bundle, case_id="register-tamper-scoped-forge",
              claim="register-recorded", period_label=period_label,
              period_date=period_date, register_id=register_id,
              artifacts=[
                  _artifact("register-seal", "artifacts/01-register-seal.json"),
                  _artifact("scoped-evidence", "artifacts/02-scoped-evidence.json"),
                  _artifact("intake-claim", "artifacts/03-intake-claim.json"),
                  _artifact("receipt", "artifacts/04-receipt.txt"),
                  _artifact("disposition", "artifacts/05-disposition.json"),
              ],
              extra={"expected_decision": "omission-supplement",
                     "route": "secret-shard-seat", "tamper": "scoped-inclusion-forged"})
    zip_bundle(bundle)
    bundles["tamper_scoped_forge"] = bundle

    return bundles


def build_intake_claim(visitor: dict[str, Any], *, station: str, accepted: bool,
                       claimed_return_no: str) -> dict[str, Any]:
    """The visitor's *own* one-sided claim, signed by the intake service.

    It states only the visitor's own application key/case/period, the station
    they used, whether a station acceptance exists, and the return number on
    their slip.  It never enumerates anyone else's entries.
    """
    return {
        "type": "applicant-intake-claim",
        "claim_key": visitor["claim_key"],
        "case_no": visitor["case_no"],
        "period_label": visitor["period_label"],
        "station": station,
        "station_acceptance_asserted": accepted,
        "slip_return_no": claimed_return_no,
        "issued_at": f"{visitor['period_label']}T19:30:00Z",
    }



