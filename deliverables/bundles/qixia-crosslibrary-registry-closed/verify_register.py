#!/usr/bin/env python3
"""Independent verifier for Archive Cooperative register-seal review bundles.

Self-contained: standard library + the system ``openssl`` for Ed25519.  It never
imports the cooperative's private cabinet code and never reads a fixed path.

Given one register-review bundle it decides, from signed evidence alone:

* whether the register seal and every artifact signature are valid;
* whether any revision silently dropped a previously committed entry;
* whether the applicant's opaque key is present, provably absent, or cannot
  yet be judged (register not completely sealed);
* whether a supplied receipt is genuine;
* therefore the ONE sound disposition, and whether the cabinet's issued
  disposition matches it (and is bound to the applicant's own case number).

Exit status:
    0  the bundle is sound and its disposition (if any) is the sound one
    2  the bundle is readable but the claim/disposition is unsound or tampered
    3  command/environment error
"""
from __future__ import annotations

import argparse
import bisect
import base64
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

FORBIDDEN_PUBLIC_FIELDS = {
    "name", "names", "title", "titles", "item_count", "item_counts",
    "contributor", "contributors", "author", "author_name", "subject",
}


# ------------------------------- utilities ---------------------------------

def canonical_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def canonical_sha256(obj: Any) -> str:
    return hashlib.sha256(canonical_bytes(obj)).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        v = value[:-1] + "+00:00" if value.endswith("Z") else value
        dt = datetime.fromisoformat(v)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def openssl_bin() -> str:
    exe = shutil.which("openssl")
    if not exe:
        raise RuntimeError("openssl executable was not found on PATH")
    return exe


def verify_ed25519(data: Any, signature_b64: str, pub_path: Path) -> tuple[bool, str]:
    if not pub_path.is_file():
        return False, f"public key file missing: {pub_path}"
    try:
        sig = base64.b64decode(signature_b64, validate=True)
    except Exception as exc:  # noqa: BLE001
        return False, f"signature not valid base64: {exc}"
    with tempfile.TemporaryDirectory(prefix="verify-register-") as td:
        root = Path(td)
        (root / "data").write_bytes(canonical_bytes(data))
        (root / "sig").write_bytes(sig)
        proc = subprocess.run(
            [openssl_bin(), "pkeyutl", "-verify", "-pubin", "-inkey", str(pub_path),
             "-rawin", "-in", str(root / "data"), "-sigfile", str(root / "sig")],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        if proc.returncode == 0:
            return True, "valid Ed25519 signature"
        detail = (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()
        return False, detail or "OpenSSL rejected signature"


# -------------------------------- merkle -----------------------------------

DOMAIN_LEAF = b"\x00"
DOMAIN_NODE = b"\x01"
EMPTY_LEAF = hashlib.sha256(b"\x00empty-leaf").digest()


def _h(b: bytes) -> bytes:
    return hashlib.sha256(b).digest()


def _leaf(key_hex: str) -> bytes:
    return _h(DOMAIN_LEAF + key_hex.encode("ascii"))


def _node(l: bytes, r: bytes) -> bytes:
    return _h(DOMAIN_NODE + l + r)


def merkle_root(keys_hex: list[str]) -> tuple[str, int]:
    leaves = [_leaf(k) for k in keys_hex]
    n = len(leaves)
    size = 1
    while size < max(1, n):
        size <<= 1
    layer = leaves + [EMPTY_LEAF] * (size - n)
    while len(layer) > 1:
        layer = [_node(layer[i], layer[i + 1]) for i in range(0, len(layer), 2)]
    return layer[0].hex(), size


def verify_inclusion(root: str, key: str, index: int, padded: int,
                     path: list[str]) -> bool:
    if index < 0 or index >= padded or (padded & (padded - 1)) != 0:
        return False
    if (1 << len(path)) != padded:
        return False
    node = _leaf(key)
    idx = index
    for sib in path:
        try:
            s = bytes.fromhex(sib)
        except ValueError:
            return False
        node = _node(s, node) if (idx & 1) else _node(node, s)
        idx >>= 1
    return idx == 0 and node.hex() == root


def verify_absence(proof: dict[str, Any]) -> tuple[bool, str]:
    try:
        target = proof["target_key"]
        root = proof["root"]
        leaf_count = int(proof["leaf_count"])
        padded = int(proof["padded_size"])
        pred = proof.get("predecessor")
        succ = proof.get("successor")
    except (KeyError, TypeError, ValueError) as exc:
        return False, f"malformed absence proof: {exc}"
    if leaf_count < 0:
        return False, "negative leaf count"
    if pred is None and succ is None:
        if leaf_count != 0:
            return False, "no neighbours but register non-empty"
    elif pred is None:
        if succ.get("index") != 0 or not (target < succ.get("key", "")):
            return False, "bad before-first boundary"
    elif succ is None:
        if pred.get("index") != leaf_count - 1 or not (pred.get("key", "") < target):
            return False, "bad after-last boundary"
    else:
        if succ.get("index") != pred.get("index", -2) + 1:
            return False, "neighbours not adjacent"
        if not (pred.get("key", "") < target < succ.get("key", "")):
            return False, "target not strictly bracketed"
    for name, node in (("predecessor", pred), ("successor", succ)):
        if node is None:
            continue
        try:
            ok = verify_inclusion(root, node["key"], int(node["index"]), padded, node["path"])
        except (KeyError, TypeError, ValueError) as exc:
            return False, f"{name} malformed: {exc}"
        if not ok:
            return False, f"{name} inclusion proof does not reach root"
    return True, "provably absent"


# -------------------------------- report -----------------------------------

class Report:
    def __init__(self, bundle: Path):
        self.bundle = bundle
        self.checks: list[dict[str, Any]] = []
        self.ok = False
        self.summary = ""
        self.decision: str | None = None
        self.failure = False

    def add(self, cid: str, status: str, msg: str, **extra: Any) -> None:
        item = {"id": cid, "status": status, "message": msg}
        item.update(extra)
        self.checks.append(item)

    def pass_(self, cid: str, msg: str, **e: Any) -> None:
        self.add(cid, "pass", msg, **e)

    def fail(self, cid: str, msg: str, **e: Any) -> None:
        self.failure = True
        self.add(cid, "fail", msg, **e)

    def info(self, cid: str, msg: str, **e: Any) -> None:
        self.add(cid, "info", msg, **e)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "summary": self.summary,
            "bundle": str(self.bundle),
            "computed_decision": self.decision,
            "failure_count": sum(1 for c in self.checks if c["status"] == "fail"),
            "failures": [c for c in self.checks if c["status"] == "fail"],
            "checks": self.checks,
        }

    def print_text(self) -> None:
        print("=" * 78)
        print("Archive Cooperative independent register-seal review")
        print("=" * 78)
        print(f"Bundle  : {self.bundle}")
        print(f"Decision: {self.decision}")
        print("-" * 78)
        icon = {"pass": "[PASS]", "fail": "[FAIL]", "warn": "[WARN]", "info": "[INFO]"}
        for c in self.checks:
            print(f"{icon.get(c['status'], '[....]')} {c['id']}: {c['message']}")
        print("-" * 78)
        print(self.summary)


# ------------------------------- verifier ----------------------------------

class RegisterVerifier:
    def __init__(self, bundle: Path, now: datetime, report: Report):
        self.bundle = bundle.resolve()
        self.now = now
        self.r = report
        self.manifest: dict[str, Any] = {}
        self.policy: dict[str, Any] = {}
        self.policy_env: dict[str, Any] = {}
        self.key_map: dict[str, str] = {}
        self.anchors: dict[str, Any] = {}
        self.artifacts: dict[str, dict[str, Any]] = {}
        self.envs: dict[str, dict[str, Any]] = {}
        self.datas: dict[str, dict[str, Any]] = {}
        self.hashes: dict[str, str] = {}

    def path(self, rel: str | None) -> Path | None:
        if rel is None:
            return None
        p = Path(rel)
        return p if p.is_absolute() else (self.bundle / p)

    def run(self) -> bool:
        try:
            self.load()
            self.verify_anchors()
            self.verify_policy()
            self.verify_signatures()
            if not self.r.failure:
                self.audit_privacy()
                self.check_supersession()
                self.decide()
        except Exception as exc:  # noqa: BLE001
            self.r.fail("verifier-exception", f"{type(exc).__name__}: {exc}")
        self.r.ok = not self.r.failure
        if self.r.ok:
            self.r.summary = (f"SOUND: register evidence verifies and the sound disposition is "
                              f"'{self.r.decision}'.")
        else:
            self.r.summary = f"UNSOUND: {self.r.decision or 'evidence'} — refusing the requested deed/supplement."
        return self.r.ok

    def load(self) -> None:
        man = self.bundle / "manifest.json"
        if not man.is_file():
            self.r.fail("bundle-shape", "manifest.json missing")
            return
        self.manifest = load_json(man)
        trust = self.path(self.manifest.get("trust_dir", "trust"))
        if trust and (trust / "keys.json").is_file():
            self.key_map = load_json(trust / "keys.json")
        if trust and (trust / "anchors.json").is_file():
            self.anchors = load_json(trust / "anchors.json")
        for entry in self.manifest.get("artifacts", []):
            aid, rel = entry.get("id"), entry.get("path")
            if not aid or not rel:
                self.r.fail("manifest-artifact", f"bad artifact entry {entry!r}")
                continue
            p = self.path(rel)
            assert p is not None
            self.artifacts[aid] = {**entry, "abs_path": p}
            if not p.is_file():
                if entry.get("required", True):
                    self.r.fail("artifact-missing", f"{aid}: {rel}")
                continue
            self.hashes[aid] = sha256_file(p)
            if rel.endswith(".txt"):
                continue
            try:
                env = load_json(p)
                self.envs[aid] = env
                if isinstance(env.get("data"), dict):
                    self.datas[aid] = env["data"]
            except Exception as exc:  # noqa: BLE001
                self.r.fail("artifact-json", f"{aid}: {exc}")
        pol = self.path(self.manifest.get("policy", "policy.json"))
        if pol and pol.is_file():
            self.policy_env = load_json(pol)
            if isinstance(self.policy_env.get("data"), dict):
                self.policy = self.policy_env["data"]
                self.datas["policy"] = self.policy
                self.envs["policy"] = self.policy_env
                self.hashes["policy"] = sha256_file(pol)
        else:
            self.r.fail("policy-missing", "policy.json missing")
        self.r.pass_("bundle-shape",
                     f"loaded {len(self.datas)} signed objects and {len(self.hashes)} artifacts")

    def pub(self, key_id: str) -> Path:
        trust = self.path(self.manifest.get("trust_dir", "trust"))
        assert trust is not None
        rel = self.key_map.get(key_id, f"{key_id}.pub.pem")
        p = Path(rel)
        return p if p.is_absolute() else trust / p

    def verify_anchors(self) -> None:
        bad = 0
        for key_id, anchor in self.anchors.items():
            expected = anchor.get("sha256") if isinstance(anchor, dict) else None
            p = self.pub(key_id)
            if not p.is_file():
                self.r.fail("anchor-key-missing", f"{key_id}: {p}")
                bad += 1
                continue
            if expected and sha256_file(p) != expected:
                self.r.fail("anchor-fingerprint", f"{key_id}: public key fingerprint mismatch")
                bad += 1
        if bad == 0 and self.anchors:
            self.r.pass_("anchor-fingerprint", f"{len(self.anchors)} pinned keys match anchors.json")

    def verify_policy(self) -> None:
        env = self.policy_env
        if not env.get("key_id"):
            self.r.fail("policy-unsigned", "policy is not signed")
            return
        ok, detail = verify_ed25519(env["data"], env.get("signature_b64", ""),
                                    self.pub(env["key_id"]))
        if not ok:
            self.r.fail("policy-signature", detail)
            return
        self.r.pass_("policy-signature", f"policy signed by {env['key_id']}")

    def authority(self, key_id: str) -> dict[str, Any] | None:
        return (self.policy.get("authorities") or {}).get(key_id)

    def verify_signatures(self) -> None:
        for aid, env in self.envs.items():
            if aid == "policy":
                continue
            key_id = env.get("key_id")
            ok, detail = verify_ed25519(env.get("data"), env.get("signature_b64", ""),
                                        self.pub(key_id or ""))
            if not ok:
                self.r.fail("signature-invalid", f"{aid}: {detail}", artifact_id=aid)
                continue
            auth = self.authority(key_id or "")
            if auth is None:
                self.r.fail("authority-unknown", f"{aid}: signer {key_id!r} not in policy",
                            artifact_id=aid)
                continue
            issued = parse_iso((env.get("data") or {}).get("issued_at")
                               or (env.get("data") or {}).get("sealed_at"))
            vf = parse_iso(auth.get("valid_from"))
            ta = parse_iso(auth.get("trust_not_after"))
            if issued and vf and issued < vf:
                self.r.fail("authority-not-yet-valid", f"{aid}: signed before {key_id} valid_from")
                continue
            if issued and ta and issued > ta:
                self.r.fail("authority-after-trust-end", f"{aid}: signed after {key_id} trust end")
                continue
            self.r.pass_("signature-valid", f"{aid}: {detail} by {key_id}", artifact_id=aid)
        # Verify receipt text signatures (they live in .txt artifacts).
        for aid, entry in self.artifacts.items():
            p = entry["abs_path"]
            if not str(entry.get("path", "")).endswith(".txt") or not p.is_file():
                continue
            parsed = parse_receipt_text(p.read_text(encoding="utf-8"))
            if parsed is None:
                self.r.fail("receipt-parse", f"{aid}: not a receipt")
                continue
            ok, detail = verify_ed25519(parsed["data"], parsed["signature_b64"],
                                        self.pub(parsed["key_id"]))
            if not ok:
                self.r.fail("receipt-signature", f"{aid}: {detail}", artifact_id=aid)
            elif self.authority(parsed["key_id"]) is None:
                self.r.fail("receipt-issuer", f"{aid}: issuer {parsed['key_id']!r} not in policy")
            else:
                self.r.pass_("receipt-signature", f"{aid}: genuine receipt by {parsed['key_id']}")

    def audit_privacy(self) -> None:
        leaked: list[str] = []

        def walk(obj: Any, where: str) -> None:
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if k in FORBIDDEN_PUBLIC_FIELDS:
                        leaked.append(f"{where}.{k}")
                    walk(v, f"{where}.{k}")
            elif isinstance(obj, list):
                for i, v in enumerate(obj):
                    walk(v, f"{where}[{i}]")

        for aid, data in self.datas.items():
            walk(data, aid)
        if leaked:
            self.r.fail("privacy-leak",
                        f"public bundle contains forbidden contributor fields: {leaked[:5]}")
        else:
            self.r.pass_("privacy-scope",
                        "no contributor name/title/item-count fields appear in the bundle")

    # ------------------------------ seal analysis ---------------------------

    def seal_artifact(self) -> tuple[str, dict[str, Any]] | None:
        best: tuple[str, dict[str, Any]] | None = None
        for aid, data in self.datas.items():
            if data.get("type") != "register-seal-evidence":
                continue
            if best is None or data.get("revision", 0) > best[1].get("revision", 0):
                best = (aid, data)
        return best

    def prior_seal(self) -> tuple[str, dict[str, Any]] | None:
        cur = self.seal_artifact()
        if cur is None:
            return None
        cur_rev = cur[1].get("revision", 0)
        best: tuple[str, dict[str, Any]] | None = None
        for aid, data in self.datas.items():
            if data.get("type") != "register-seal-evidence":
                continue
            rev = data.get("revision", 0)
            if rev < cur_rev and (best is None or rev > best[1].get("revision", 0)):
                best = (aid, data)
        return best

    def check_supersession(self) -> None:
        cur = self.seal_artifact()
        if cur is None:
            self.r.fail("seal-missing", "no register-seal-evidence artifact")
            return
        _, cur_d = cur
        prior = self.prior_seal()
        if prior is None:
            return
        _, pr_d = prior
        if cur_d.get("revision", 0) != pr_d.get("revision", 0) + 1:
            self.r.fail("supersession-gap",
                        f"revision {cur_d.get('revision')} does not directly supersede "
                        f"{pr_d.get('revision')}")
        expected_sup = f"{pr_d.get('register_id')}-rev{pr_d.get('revision')}"
        if cur_d.get("supersedes") != expected_sup:
            self.r.fail("supersession-ref",
                        f"supersedes={cur_d.get('supersedes')!r} != {expected_sup!r}")
        # The core rule: a new seal may add entries or withdraw completeness,
        # but it must never drop an entry already committed by a prior seal.
        if cur_d.get("route") == "commitment-reuse" and pr_d.get("route") == "commitment-reuse":
            dropped = sorted(set(pr_d.get("keys") or []) - set(cur_d.get("keys") or []))
            if dropped:
                self.r.fail("supersession-drops-entry",
                            f"revision {cur_d.get('revision')} silently drops "
                            f"{len(dropped)} committed entr(ies) from revision "
                            f"{pr_d.get('revision')}")
            else:
                self.r.pass_("supersession-monotonic",
                             "no previously committed entry was dropped")

    def verify_seal_commitment(self, seal: dict[str, Any]) -> bool:
        route = seal.get("route")
        if route == "commitment-reuse":
            keys = seal.get("keys") or []
            if keys != sorted(keys):
                self.r.fail("seal-key-order", "committed keys are not sorted")
                return False
            root, _ = merkle_root(keys)
            if root != seal.get("root"):
                self.r.fail("seal-root", "published root does not match committed keys")
                return False
            self.r.pass_("seal-root", f"{len(keys)} opaque keys hash to the published root")
            return True
        if route == "secret-shard-seat":
            sroots = seal.get("station_roots") or []
            root = canonical_sha256({"station_roots": sroots})
            if root != seal.get("global_root"):
                self.r.fail("seal-root", "global root does not match station subtree roots")
                return False
            self.r.pass_("seal-root",
                         f"{len(sroots)} station subtree roots hash to the published global root")
            return True
        self.r.fail("seal-route", f"unknown seal route {route!r}")
        return False

    # ------------------------------ scoped proof ----------------------------

    def scoped_result(self, seal: dict[str, Any], key: str) -> tuple[bool | None, str]:
        """Return (present, reason). present=None means indeterminate."""
        ev = None
        for aid, data in self.datas.items():
            if data.get("type") == "scoped-recheck-evidence":
                ev = data
                break
        if ev is None:
            return None, "secret-shard seal but no scoped-recheck-evidence present"
        if ev.get("receipt_key") != key:
            return None, "scoped evidence is for a different key"
        sroots = {s["station"]: s for s in seal.get("station_roots", [])}
        if ev.get("result") == "present":
            inc = ev.get("inclusion") or {}
            sr = sroots.get(inc.get("station"))
            if not sr:
                return None, "inclusion names an unknown station"
            if not verify_inclusion(sr["root"], key, int(inc.get("index", -1)),
                                    int(sr.get("padded_size", 0)), inc.get("path") or []):
                return None, "inclusion proof does not reach the station root"
            # To be honest, all other stations must also prove non-membership.
            covered = {a.get("station") for a in ev.get("absences", [])}
            need = set(sroots) - {inc.get("station")}
            if need - covered:
                return None, "other stations' non-membership not proven"
            for a in ev.get("absences", []):
                sr2 = sroots.get(a.get("station"))
                p = a.get("proof") or {}
                if not sr2 or p.get("root") != sr2.get("root"):
                    return None, "absence proof not bound to station root"
                ok, why = verify_absence(p)
                if not ok:
                    return None, f"station absence invalid: {why}"
            return True, "inclusion verified and all other stations exclude the key"
        # absent
        covered = {a.get("station") for a in ev.get("absences", [])}
        if not set(sroots).issubset(covered):
            return None, "absent result but not all stations provide exclusion proofs"
        for a in ev.get("absences", []):
            sr2 = sroots.get(a.get("station"))
            p = a.get("proof") or {}
            if not sr2 or p.get("root") != sr2.get("root"):
                return None, "absence proof not bound to station root"
            ok, why = verify_absence(p)
            if not ok:
                return None, f"station absence invalid: {why}"
        return False, "key is provably absent from every station subtree"

    # ------------------------------ decision --------------------------------

    def decide(self) -> None:
        seal_pair = self.seal_artifact()
        if seal_pair is None:
            return
        _, seal = seal_pair
        if not self.verify_seal_commitment(seal):
            return
        if self.r.failure:
            return

        claim = None
        for aid, data in self.datas.items():
            if data.get("type") == "applicant-intake-claim":
                claim = data
                break
        if claim is None:
            self.r.fail("claim-missing", "no applicant-intake-claim")
            return
        key = claim.get("claim_key")
        if not isinstance(key, str):
            self.r.fail("claim-key", "claim has no claim_key")
            return

        period_match = (claim.get("period_label") == seal.get("period_label"))
        if not period_match:
            self.r.fail("period-mismatch",
                        "applicant claim period differs from register period")
            return

        # Presence / absence
        complete = bool(seal.get("complete"))
        if seal.get("route") == "commitment-reuse":
            keys = seal.get("keys") or []
            if key in keys:
                present, why = True, "key is a committed leaf"
            elif complete:
                present, why = False, "key is provably absent from the complete register"
            else:
                present, why = None, "register is not completely sealed"
        elif seal.get("route") == "secret-shard-seat":
            present, why = self.scoped_result(seal, key)
            if present is None and self.datas.get("scoped-evidence") is not None:
                # A scoped proof that cannot be validated is a tamper, not
                # merely an incomplete register.
                self.r.fail("scoped-proof-invalid", f"scoped evidence is unsound: {why}")
                return
        else:
            self.r.fail("seal-route", "unknown route")
            return
        self.r.info("presence", f"present={present!r} ({why})")

        # Genuine receipt?
        genuine = False
        receipt = None
        for aid, entry in self.artifacts.items():
            if not str(entry.get("path", "")).endswith(".txt"):
                continue
            p = entry["abs_path"]
            if not p.is_file():
                continue
            parsed = parse_receipt_text(p.read_text(encoding="utf-8"))
            if parsed is None:
                continue
            receipt = parsed
            ok, detail = verify_ed25519(parsed["data"], parsed["signature_b64"],
                                        self.pub(parsed["key_id"]))
            d = parsed["data"]
            bound = (d.get("receipt_key") == key
                     and d.get("period_label") == seal.get("period_label")
                     and d.get("return_no") == claim.get("slip_return_no"))
            genuine = ok and self.authority(parsed["key_id"]) is not None and bound
            if ok and not bound:
                self.r.fail("receipt-not-bound",
                            "receipt signature is valid but it is not this applicant's "
                            "(key/period/return number mismatch)")
            elif ok:
                self.r.pass_("receipt-genuine",
                             f"genuine receipt for this applicant from {parsed['key_id']}")

        # Sound decision (one-sided rule).
        if present:
            sound = "recorded"
        elif present is None:
            sound = "pending"
        elif genuine:
            sound = "omission-supplement"
        else:
            sound = "not-recorded"
        self.r.decision = sound
        self.r.info("sound-decision", f"auditor computes sound decision = {sound}")

        # Check the issued disposition, if present, against the sound decision.
        disp = None
        disp_aid = None
        for aid, data in self.datas.items():
            if data.get("type") == "review-disposition":
                disp, disp_aid = data, aid
                break

        expected = self.manifest.get("expected_decision")
        if disp is None:
            if expected and expected != sound:
                self.r.fail("decision-mismatch",
                            f"expected '{expected}' but sound decision is '{sound}'")
            else:
                self.r.pass_("decision", f"classification-only bundle; sound decision '{sound}'")
            # For a classification of not-recorded / recorded we still require
            # supporting verifiable evidence captured above.
        else:
            iss = disp.get("decision")
            if iss != sound:
                self.r.fail("disposition-unsound",
                            f"cabinet issued '{iss}' but the only sound disposition is '{sound}'",
                            artifact_id=disp_aid)
            else:
                self.r.pass_("disposition-sound",
                             f"cabinet disposition '{iss}' matches the sound decision")

            # Bind the disposition to this applicant's own case number.
            if disp.get("claim_key") != key:
                self.r.fail("disposition-claim-binding",
                            "disposition claim_key differs from the applicant's claim")
            if disp.get("case_no") != claim.get("case_no"):
                self.r.fail("disposition-case-binding",
                            f"disposition case_no {disp.get('case_no')!r} does not match the "
                            f"applicant's on-site case {claim.get('case_no')!r}")
            # Bind the seal it relied on.
            sa = disp.get("seal_artifact") or {}
            if sa.get("artifact_id") and self.hashes.get(sa["artifact_id"]) != sa.get("sha256"):
                self.r.fail("disposition-seal-binding",
                            "disposition does not reference the seal file it was issued against")

            if sound == "not-recorded":
                deed = disp.get("deed") or {}
                proof = deed.get("absence_proof") or {}
                if not proof:
                    self.r.fail("deed-absence-missing", "not-recorded deed has no absence proof")
                else:
                    ok, why = verify_absence(proof)
                    if not ok:
                        self.r.fail("deed-absence-invalid", f"absence proof invalid: {why}")
                    elif seal.get("route") == "commitment-reuse" and \
                            proof.get("root") != seal.get("root"):
                        self.r.fail("deed-absence-root",
                                    "absence proof root differs from the seal root")
                    else:
                        self.r.pass_("deed-absence", f"non-inclusion deed proven valid: {why}")

            if sound == "omission-supplement":
                sup = disp.get("supplement") or {}
                if not sup.get("queue_no"):
                    self.r.fail("supplement-queue-missing",
                                "omission-supplement has no next-stage number")
                else:
                    self.r.pass_("supplement-queue",
                                 f"supplement routed with next-stage number {sup['queue_no']}")
                ra = sup.get("receipt_artifact") or {}
                if ra.get("artifact_id") and self.hashes.get(ra["artifact_id"]) != ra.get("sha256"):
                    self.r.fail("supplement-receipt-binding",
                                "supplement does not reference the receipt file it relied on")

            # A post-hoc recheck note can never substitute for a sealed range.
            for aid, data in self.datas.items():
                if data.get("type") == "post-hoc-recheck-note":
                    if not complete:
                        self.r.fail("late-note-cannot-attest",
                                    "a post-hoc recheck note cannot stand in for the sealed "
                                    "intake range while the register is incomplete")

        # If the sound decision demands a deed/supplement and the bundle is a
        # classification-only tamper, manifest expected may disagree; covered.


def parse_receipt_text(text: str) -> dict[str, Any] | None:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "archive-coop-receipt/1":
        return None
    fields: dict[str, str] = {}
    for line in lines[1:]:
        if not line.strip():
            continue
        if ":" not in line:
            return None
        k, _, v = line.partition(":")
        fields[k.strip()] = v.strip()
    if not all(k in fields for k in ("key_id", "data", "signature_b64")):
        return None
    try:
        data = json.loads(fields["data"])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    return {"key_id": fields["key_id"], "data": data,
            "signature_b64": fields["signature_b64"]}


def resolve_bundle(raw: str) -> tuple[Path, str | None]:
    p = Path(raw).resolve()
    cleanup = None
    import zipfile
    if p.is_file() and p.suffix.lower() == ".zip":
        td = tempfile.mkdtemp(prefix="verify-register-zip-")
        cleanup = td
        with zipfile.ZipFile(p) as zf:
            zf.extractall(td)
        p = Path(td)
    if p.is_file() and p.name == "manifest.json":
        p = p.parent
    if p.is_dir() and not (p / "manifest.json").is_file():
        mans = sorted((q for q in p.glob("**/manifest.json")), key=lambda q: len(q.relative_to(p).parts))
        if mans:
            p = mans[0].parent
    return p, cleanup


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Independently verify a register-seal review bundle")
    p.add_argument("bundle")
    p.add_argument("--now", help="ISO datetime used as verifier current time")
    p.add_argument("--json", action="store_true")
    p.add_argument("--out", help="also write JSON report here")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cleanup = None
    try:
        bpath, cleanup = resolve_bundle(args.bundle)
        now = parse_iso(args.now) or datetime.now(timezone.utc)
        report = Report(bpath)
        RegisterVerifier(bpath, now, report).run()
    except Exception as exc:  # noqa: BLE001
        print(f"verifier error: {type(exc).__name__}: {exc}", file=sys.stderr)
        if cleanup:
            shutil.rmtree(cleanup, ignore_errors=True)
        return 3
    try:
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n",
                                      encoding="utf-8")
        if args.json:
            print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        else:
            report.print_text()
        rc = 0 if report.ok else 2
    finally:
        if cleanup:
            shutil.rmtree(cleanup, ignore_errors=True)
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
