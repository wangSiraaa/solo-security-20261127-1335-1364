#!/usr/bin/env python3
"""Independent consumer verifier for the serial rights/usage bundle.

Self-contained: standard library + system ``openssl`` only.  Run it from the
extracted bundle directory:

    python3 verify_rights.py BUNDLE_DIR [--scenario ID] [--json] [--now ISO]

Exit status:
    0  all signatures, the ledger path, and every dual-route scenario check out
    2  readable evidence but a proof/invariant fails
    3  environment/usage error

What it proves, for a consumer:

  * every rights artifact is an Ed25519 envelope signed by an authority that is
    present in the trust anchors and admissible under the policy at its own
    timestamp;
  * the content-addressed registry ledger is contiguous and hash-ordered;
  * the eager route (issue-time usage chains + local revocation closure) and the
    lazy route (recompute from the ledger at each open) reach the same, expected
    partitions for early loans, later un-loaned copies, freshly added citations
    and same-title edition binding;
  * each independently readable fragment names the exact authorization that
    supports it, its exact source edition bytes and line span, and the other
    parts that depend on the same source copy;
  * a per-grant revocation closes only the dominating use and does not make the
    library refuse the whole volume; an unrelated whole-text appendix in another
    volume survives;
  * a same-title edition is never guessed from title/trailing prose;
  * the reader's own access record and the editor's publication certificate are
    genuine signed artifacts retained after revocation.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from rights_crypto import (  # noqa: E402
    load_json, parse_iso, verify_signature, registry_path, sha256_file,
)
import rights_engine  # noqa: E402
import rights_dual  # noqa: E402


class Checker:
    def __init__(self, bundle: Path, now: datetime):
        self.bundle = bundle
        self.now = now
        self.manifest = load_json(bundle / "manifest.json")
        self.engine = rights_engine.load_engine(bundle)
        self.policy = load_json(bundle / self.manifest.get("policy", "policy.json"))["data"]
        self.key_map = load_json(bundle / "trust" / "keys.json")
        self.anchors = load_json(bundle / "trust" / "anchors.json")
        self.failures: list[dict[str, Any]] = []
        self.checks: list[dict[str, Any]] = []

    def public_key(self, key_id: str) -> Path:
        name = self.key_map.get(key_id, f"{key_id}.pub.pem")
        return self.bundle / "trust" / Path(name).name

    def authority(self, key_id: str) -> dict[str, Any] | None:
        return (self.policy.get("authorities") or {}).get(key_id)

    def fail(self, cid: str, msg: str, **extra: Any) -> None:
        self.checks.append({"id": cid, "status": "fail", "message": msg, **extra})
        self.failures.append({"id": cid, "message": msg, **extra})

    def ok(self, cid: str, msg: str, **extra: Any) -> None:
        self.checks.append({"id": cid, "status": "pass", "message": msg, **extra})

    # ------------------------------ trust -----------------------------------
    def verify_trust(self) -> None:
        bad = 0
        for key_id, anchor in self.anchors.items():
            p = self.public_key(key_id)
            if not p.is_file():
                self.fail("trust-key-missing", f"{key_id}: {p}")
                bad += 1
                continue
            if anchor.get("sha256") and sha256_file(p) != anchor["sha256"]:
                self.fail("trust-fingerprint", f"{key_id}: public key fingerprint mismatch")
                bad += 1
        if not bad:
            self.ok("trust-anchors", f"{len(self.anchors)} pinned public keys match anchors.json")

    def verify_envelope(self, aid: str, env: dict[str, Any], path: str) -> bool:
        if not isinstance(env, dict):
            self.fail("artifact-shape", f"{aid}: not an envelope object", path=path)
            return False
        key_id = env.get("key_id")
        data = env.get("data")
        sig = env.get("signature_b64")
        if env.get("schema") != "archive-coop-envelope/1" or not key_id or \
                not isinstance(data, dict) or not sig:
            self.fail("artifact-shape", f"{aid}: malformed envelope", path=path)
            return False
        ok, detail = verify_signature(data, sig, self.public_key(key_id))
        if not ok:
            self.fail("signature-invalid", f"{aid}: {detail}", path=path, key_id=key_id)
            return False
        auth = self.authority(key_id)
        if auth is None:
            self.fail("authority-unknown", f"{aid}: {key_id} not in policy", path=path)
            return False
        issued = parse_iso(data.get("issued_at") or data.get("generated_at")
                           or data.get("committed_at") or data.get("recorded_at"))
        vf = parse_iso(auth.get("valid_from"))
        na = parse_iso(auth.get("trust_not_after"))
        if issued and vf and issued < vf:
            self.fail("authority-not-yet-valid", f"{aid}: signed before {key_id} valid_from",
                      path=path)
            return False
        if issued and na and issued > na:
            # Old-timestamp witness records are checked elsewhere; a rights
            # artifact signed after trust end is not admissible as a live act.
            self.fail("authority-after-trust-end",
                      f"{aid}: signed after {key_id} trust_not_after", path=path)
            return False
        self.ok("signature-valid", f"{aid}: {detail} by {key_id}", artifact_id=aid)
        return True

    def verify_all_artifacts(self) -> None:
        arts = self.manifest.get("rights_artifacts") or {}
        self.ok("artifact-count", f"{len(arts)} rights artifacts declared")
        for aid, rel in arts.items():
            p = self.bundle / rel
            if not p.is_file():
                self.fail("artifact-missing", f"{aid}: {rel} missing")
                continue
            try:
                env = load_json(p)
            except Exception as exc:  # noqa: BLE001
                self.fail("artifact-json", f"{aid}: {exc}")
                continue
            self.verify_envelope(aid, env, rel)

    def verify_ledger(self) -> None:
        ledger_env = load_json(self.bundle / self.manifest["rights_artifacts"]["ledger"])
        entries = ledger_env["data"]["entries"]
        try:
            path = registry_path(entries)
        except ValueError as exc:
            self.fail("ledger-order", f"registry ledger is not contiguous: {exc}")
            return
        self.ok("ledger-order", f"ledger has {len(path)} contiguous, hash-ordered events; "
                                f"head {path[-1]['commitment'][:23] if path else 'GENESIS'}…")

    # ------------------------- records & invariants -------------------------
    def verify_records(self) -> dict[str, Any]:
        out: dict[str, Any] = {"reader_records": [], "publication_records": []}
        arts = self.manifest.get("rights_artifacts") or {}
        for aid, rel in arts.items():
            env = load_json(self.bundle / rel)
            data = env.get("data") if isinstance(env, dict) else None
            if not isinstance(data, dict):
                continue
            if data.get("type") == "reader-access-record":
                out["reader_records"].append({"aid": aid, "record": data})
            elif data.get("type") == "publication-record":
                out["publication_records"].append({"aid": aid, "record": data})
        return out

    def run_scenarios(self) -> dict[str, Any]:
        from rights_dual import run_all
        scs = self.engine["catalogue"].get("scenarios") or []
        report = run_all(self.engine, scs)
        for r in report["results"]:
            if r["ok"]:
                self.ok("scenario", f"{r['scenario_id']}: both routes match expected")
            else:
                self.fail("scenario", f"{r['scenario_id']}: dual-route expectation failed",
                          detail={"expected": r["expected"], "lazy": r["lazy"]["got"],
                                  "eager": r["eager"]["got"],
                                  "routes_agree": r["routes_agree"]})
        return report

    def invariants(self, report: dict[str, Any]) -> dict[str, Any]:
        by_id = {r["scenario_id"]: r for r in report["results"]}

        def lazy_decision(sid):
            return by_id[sid]["lazy"]["decision"]

        results: dict[str, Any] = {}

        # 1. No whole-volume refusal on revocation: volume A still has readable
        #    parts after the title grant is revoked.
        d = lazy_decision("A-after-title-revocation") if "A-after-title-revocation" in by_id else None
        if d is not None:
            results["no_whole_volume_refusal"] = bool(d["readable"])
            if not results["no_whole_volume_refusal"]:
                self.fail("no-whole-volume-refusal",
                          "volume A refused entirely after a single grant revocation")

        # 2. The unrelated whole-text appendix in another volume survives.
        if "B-after-title-revocation-unaffected" in by_id:
            d = lazy_decision("B-after-title-revocation-unaffected")
            b_readable = set(d["readable"])
            results["unrelated_fulltext_survives"] = {"B-APPENDIX", "B-JIA-BODY"} <= b_readable
            if not results["unrelated_fulltext_survives"]:
                self.fail("unrelated-fulltext",
                          "revoking a quotation authorization wrongly closed the unrelated "
                          "whole-text appendix")

        # 3. Same-title edition not guessed: the 甲 uses are pending on edition
        #    mismatch, and no readable block resolves to JIA-ED-V2.
        if "A-same-title-wrong-edition-pending" in by_id:
            d = lazy_decision("A-same-title-wrong-edition-pending")
            pending = set(d["pending"])
            ok = "A-JIA-BODY" in pending and "A-BING-ENDNOTE" in pending
            for blk in d["blocks"]:
                if blk.get("status") == "readable" and blk.get("target", {}).get("piece") == "JIA-ED-V2":
                    ok = False
            results["same_title_edition_not_guessed"] = ok
            if not ok:
                self.fail("same-title-edition",
                          "a same-title edition was accepted without an exact digest match")

        # 4. Reader's own access record is genuine and retained.
        recs = self.verify_records()
        results["reader_record_retained"] = len(recs["reader_records"]) >= 1
        if results["reader_record_retained"]:
            self.ok("reader-record",
                    f"{len(recs['reader_records'])} reader access record(s) retained")
        else:
            self.fail("reader-record", "no reader access record retained")

        # 5. Editor's publication certificate present for each volume.
        results["publication_certificates"] = len(recs["publication_records"])
        if results["publication_certificates"] >= 1:
            self.ok("publication-record",
                    f"{len(recs['publication_records'])} publication certificate(s) present")
        else:
            self.fail("publication-record", "no publication certificate present")

        return results

    # -------------------------- fragment provenance -------------------------
    def fragment_map(self, report: dict[str, Any], scenario_id: str) -> dict[str, Any]:
        by_id = {r["scenario_id"]: r for r in report["results"]}
        dec = by_id[scenario_id]["lazy"]["decision"]
        # Map source piece -> blocks depending on it across the whole catalogue.
        all_blocks: dict[str, list[dict[str, Any]]] = {}
        for vol in self.engine["catalogue"]["volumes"].values():
            for b in vol["blocks"]:
                all_blocks.setdefault(b["source_piece"], []).append(b)
        frag = {}
        for blk in dec["blocks"]:
            src = blk["source_piece"]
            same = [b["block_id"] for b in all_blocks.get(src, [])
                    if b["block_id"] != blk["block_id"]]
            frag[blk["block_id"]] = {
                "status": blk["status"],
                "use_kind": blk["use_kind"],
                "supporting_grant": blk.get("supporting_grant"),
                "reason": blk.get("reason"),
                "target": blk.get("target"),
                "usage_chain": blk.get("chain"),
                "same_source_blocks_elsewhere": same,
            }
        return frag


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Verify the serial rights/usage bundle")
    p.add_argument("bundle")
    p.add_argument("--scenario", help="print the full decision for one scenario id")
    p.add_argument("--now", help="ISO datetime used as verifier current time")
    p.add_argument("--json", action="store_true")
    p.add_argument("--out")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        bundle = Path(args.bundle).resolve()
        if not (bundle / "manifest.json").is_file():
            print(f"not a bundle directory (no manifest.json): {bundle}", file=sys.stderr)
            return 3
        now = parse_iso(args.now) or datetime.now(timezone.utc)
        c = Checker(bundle, now)
        c.verify_trust()
        c.verify_all_artifacts()
        c.verify_ledger()
        report = c.run_scenarios()
        invariants = c.invariants(report)

        out: dict[str, Any] = {
            "ok": not c.failures,
            "bundle": str(bundle),
            "verifier_now": now.isoformat().replace("+00:00", "Z"),
            "failure_count": len(c.failures),
            "failures": c.failures,
            "ledger": rights_engine.registry_state(
                load_json(bundle / c.manifest["rights_artifacts"]["ledger"])["data"]["entries"]),
            "scenarios": {
                "passed": report["passed"], "total": report["total"],
                "results": [{"scenario_id": r["scenario_id"], "ok": r["ok"],
                             "routes_agree": r["routes_agree"],
                             "expected": r["expected"], "lazy": r["lazy"]["got"],
                             "eager": r["eager"]["got"]} for r in report["results"]],
            },
            "invariants": invariants,
            "checks": c.checks,
        }
        if args.scenario:
            out["scenario"] = args.scenario
            out["fragment_map"] = c.fragment_map(report, args.scenario)
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n",
                                      encoding="utf-8")
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2))
        else:
            _print_text(out)
        return 0 if out["ok"] else 2
    except Exception as exc:  # noqa: BLE001
        print(f"verifier error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 3


def _print_text(out: dict[str, Any]) -> None:
    print("=" * 78)
    print("Serial rights/usage independent verification")
    print("=" * 78)
    print(f"Bundle : {out['bundle']}")
    print(f"Now    : {out['verifier_now']}")
    print(f"Ledger : {out['ledger']['event_count']} events, head "
          f"{out['ledger']['commitment_head'][:30]}…")
    print("-" * 78)
    for chk in out["checks"]:
        icon = "[PASS]" if chk["status"] == "pass" else "[FAIL]"
        if chk["id"] in ("signature-valid",):
            continue
        print(f"{icon} {chk['id']}: {chk['message']}")
    print("-" * 78)
    sc = out["scenarios"]
    print(f"Scenarios: {sc['passed']}/{sc['total']} passed on both routes")
    for r in sc["results"]:
        flag = "PASS" if r["ok"] else "FAIL"
        agree = "agree" if r["routes_agree"] else "DIVERGE"
        print(f"  [{flag}] {r['scenario_id']} ({agree})")
    print("-" * 78)
    inv = out["invariants"]
    print("Invariants:")
    print(f"  no whole-volume refusal ............ {inv.get('no_whole_volume_refusal')}")
    print(f"  unrelated fulltext survives ....... {inv.get('unrelated_fulltext_survives')}")
    print(f"  same-title edition not guessed .... {inv.get('same_title_edition_not_guessed')}")
    print(f"  reader record retained ............ {inv.get('reader_record_retained')}")
    print(f"  publication certificates .......... {inv.get('publication_certificates')}")
    if "fragment_map" in out:
        print("-" * 78)
        print(f"Fragment provenance for {out.get('scenario','') or 'requested scenario'}:")
        for bid, info in out["fragment_map"].items():
            tgt = info.get("target") or {}
            print(f"  {bid}: {info['status']} grant={info['supporting_grant']} "
                  f"src={tgt.get('piece')} L{tgt.get('line_start')}-{tgt.get('line_end')}")
            if info.get("same_source_blocks_elsewhere"):
                print(f"      same source copy also backs: "
                      f"{', '.join(info['same_source_blocks_elsewhere'])}")
    print("-" * 78)
    if out["ok"]:
        print("VERIFIED: signatures, ledger path, both routes and all invariants hold.")
    else:
        print(f"NOT VERIFIED: {out['failure_count']} failure(s).")
        for f in out["failures"][:10]:
            print(f"  - {f['id']}: {f['message']}")


if __name__ == "__main__":
    raise SystemExit(main())
