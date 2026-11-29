#!/usr/bin/env python3
"""Independent verifier for preservation / single-page restoration bundles.

This file is self-contained: it imports only the Python standard library and
invokes OpenSSL for Ed25519 verification.  It never reads the cooperative's
private cabinet code and never assumes a hard-coded workspace path.

It answers a narrower question than a whole-item existence proof:

    After a page broke and was replaced from a spare, may the display case still
    be labelled as *that* deposited edition?

The answer is yes only when every layer below holds:

  trust            enrolled signatures and pinned key fingerprints are valid;
  whole-item       the delivered assembled bytes reconstruct to the sealed whole
                   digest that the cooperative receipt bound;
  segment          each delivered page matches the *sealed segment register*
                   (per-page digest, page order) -- this is what a whole-item
                   receipt alone cannot give;
  spare-auth       every repair used a spare that is a member of an *entrusted
                   recovery set* for that edition/page with the same digest;
  basis            the issuance-side spare basis agrees with the spare actually
                   used and with the on-site stock;
  stock-locator    the used spare is present and on-rack (not withdrawn) and its
                   current locator, after every stock rotation up to the repair
                   time, is the one the repair cited and is still authorised;
  retrieval        after consuming the handover the item was actually reassembled
                   and retrieved, and the retrieved whole digest matches the
                   original-edition receipt;
  coverage         the declared number of single-page repairs and physical
                   retrievals is met.

Usage:
    python3 verify_restoration.py BUNDLE_DIR [--now ISO] [--json] [--out FILE]

Exit status:
    0  the restoration claim is verified for every required layer
    2  evidence is readable and the program finished, but a layer fails
       (including "whole-item receipt alone is insufficient")
    3  command / environment error
"""
from __future__ import annotations

import argparse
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

# Layer names in evaluation order.
LAYERS = [
    "trust",
    "whole-item",
    "segment",
    "spare-auth",
    "basis",
    "stock-locator",
    "retrieval",
    "coverage",
]


# ----------------------------- small utilities -----------------------------

def eprint(msg: str) -> None:
    print(msg, file=sys.stderr)


def parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def canonical_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def openssl_bin() -> str:
    exe = shutil.which("openssl")
    if not exe:
        raise RuntimeError("openssl executable was not found on PATH")
    return exe


def verify_ed25519(data: Any, signature_b64: str, pub_path: Path) -> tuple[bool, str]:
    if not pub_path.is_file():
        return False, f"public key file is missing: {pub_path}"
    try:
        sig = base64.b64decode(signature_b64, validate=True)
    except Exception as exc:  # noqa: BLE001
        return False, f"signature is not valid base64: {exc}"
    with tempfile.TemporaryDirectory(prefix="restore-verify-") as td:
        root = Path(td)
        in_file = root / "canonical.json"
        sig_file = root / "signature.bin"
        in_file.write_bytes(canonical_bytes(data))
        sig_file.write_bytes(sig)
        proc = subprocess.run(
            [openssl_bin(), "pkeyutl", "-verify", "-pubin", "-inkey",
             str(pub_path), "-rawin", "-in", str(in_file),
             "-sigfile", str(sig_file)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        if proc.returncode == 0:
            return True, "valid Ed25519 signature"
        detail = (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()
        return False, detail or "OpenSSL rejected signature"


def reconstruct_whole(page_bytes: list[bytes]) -> str:
    """Sealed reconstruction: concatenate page bytes in order, then SHA-256."""
    return sha256_bytes(b"".join(page_bytes))


# ------------------------------- report model -------------------------------

class Report:
    def __init__(self, bundle: Path, now: datetime):
        self.bundle = bundle
        self.now = now
        self.checks: list[dict[str, Any]] = []
        self.layers: dict[str, str] = {name: "skip" for name in LAYERS}
        self.break_at: dict[str, Any] | None = None
        self.ok = False
        self.summary = ""
        self.claim = "restoration"
        self.retained: list[str] = []

    def add(self, check_id: str, status: str, message: str, *, layer: str | None = None,
            **extra: Any) -> None:
        item = {"id": check_id, "status": status, "message": message}
        if layer:
            item["layer"] = layer
        item.update(extra)
        self.checks.append(item)

    def fail(self, check_id: str, message: str, *, layer: str | None = None,
             break_at: dict[str, Any] | None = None, **extra: Any) -> None:
        self.add(check_id, "fail", message, layer=layer, **extra)
        if layer:
            self.layers[layer] = "fail"
        if break_at and self.break_at is None:
            self.break_at = break_at

    def pass_(self, check_id: str, message: str, *, layer: str | None = None, **extra: Any) -> None:
        self.add(check_id, "pass", message, layer=layer, **extra)
        if layer and self.layers[layer] != "fail":
            self.layers[layer] = "pass"

    def warn(self, check_id: str, message: str, *, layer: str | None = None, **extra: Any) -> None:
        self.add(check_id, "warn", message, layer=layer, **extra)
        if layer and self.layers[layer] == "skip":
            self.layers[layer] = "warn"

    def to_dict(self) -> dict[str, Any]:
        failures = [c for c in self.checks if c["status"] == "fail"]
        return {
            "ok": self.ok,
            "claim": self.claim,
            "summary": self.summary,
            "bundle": str(self.bundle),
            "verifier_now": self.now.isoformat().replace("+00:00", "Z"),
            "layers": self.layers,
            "retained_valid_proofs": self.retained,
            "break_at": self.break_at,
            "failure_count": len(failures),
            "failures": failures,
            "checks": self.checks,
        }

    def print_text(self) -> None:
        print("=" * 78)
        print("Preservation restoration independent verification")
        print("=" * 78)
        print(f"Bundle : {self.bundle}")
        print(f"Claim  : {self.claim}")
        if self.break_at:
            b = self.break_at
            print(f"BREAK  : {b.get('artifact_id')} {b.get('path', '')}")
            print(f"         {b.get('reason')}")
        print("Layers : " + ", ".join(f"{k}={v}" for k, v in self.layers.items()))
        print("-" * 78)
        icons = {"pass": "[PASS]", "fail": "[FAIL]", "warn": "[WARN]", "info": "[INFO]"}
        for c in self.checks:
            print(f"{icons.get(c['status'], '[....]')} {c['id']}: {c['message']}")
        if self.retained:
            print("-" * 78)
            print("Still-valid proofs retained: " + ", ".join(self.retained))
        print("-" * 78)
        print(self.summary)


# ------------------------------- verification -------------------------------

class RestorationVerifier:
    def __init__(self, bundle: Path, args: argparse.Namespace, report: Report):
        self.bundle = bundle.resolve()
        self.args = args
        self.r = report
        self.manifest: dict[str, Any] = {}
        self.policy: dict[str, Any] = {}
        self.key_map: dict[str, str] = {}
        self.anchors: dict[str, Any] = {}
        self.artifacts: dict[str, dict[str, Any]] = {}
        self.envelopes: dict[str, dict[str, Any]] = {}
        self.datas: dict[str, dict[str, Any]] = {}
        self.file_hashes: dict[str, str] = {}
        self.now = report.now

        # Derived state
        self.delivered: dict[str, bytes] = {}          # filename -> raw bytes
        self.delivered_digest: dict[str, str] = {}     # filename -> sha256
        self.sealed_full: str | None = None
        self.register: dict[str, Any] | None = None
        self.repairs: list[tuple[str, dict[str, Any]]] = []
        self.retrievals: list[tuple[str, dict[str, Any]]] = []
        self.rotations: list[dict[str, Any]] = []

    # -- path helpers
    def path(self, rel: str | None) -> Path | None:
        if not rel:
            return None
        p = Path(rel)
        return p if p.is_absolute() else (self.bundle / p)

    def public_key_path(self, key_id: str) -> Path:
        trust_dir = self.path(self.manifest.get("trust_dir", "trust")) or (self.bundle / "trust")
        rel = self.key_map.get(key_id, f"{key_id}.pub.pem")
        p = Path(rel)
        return p if p.is_absolute() else trust_dir / p

    def authority(self, key_id: str) -> dict[str, Any] | None:
        return (self.policy.get("authorities") or {}).get(key_id)

    # -- top-level flow
    def run(self) -> bool:
        try:
            self.load_inputs()
            self.r.claim = self.manifest.get("claim") or "restoration"
            self.verify_trust_layer()
            self.load_delivered()
            self.verify_whole_item_layer()
            self.verify_segment_layer()
            self.collect_records()
            self.verify_repairs()
            self.verify_retrievals()
            self.verify_coverage()
            self.evaluate()
        except Exception as exc:  # noqa: BLE001 - CLI should always report
            self.r.fail("verifier-exception", f"{type(exc).__name__}: {exc}")
            self.r.summary = "ERROR: verifier could not complete; this is not a valid proof."
            self.r.ok = False
        return self.r.ok

    def load_inputs(self) -> None:
        if not self.bundle.is_dir():
            self.r.fail("bundle-shape", f"bundle directory does not exist: {self.bundle}")
            return
        mp = self.bundle / "manifest.json"
        if not mp.is_file():
            self.r.fail("bundle-shape", "manifest.json is missing; refusing to guess evidence order")
            return
        try:
            self.manifest = load_json(mp)
        except Exception as exc:  # noqa: BLE001
            self.r.fail("bundle-shape", f"manifest.json invalid JSON: {exc}")
            return

        trust_dir = self.path(self.manifest.get("trust_dir", "trust")) or (self.bundle / "trust")
        kj = trust_dir / "keys.json"
        if kj.is_file():
            self.key_map = load_json(kj)
        aj = trust_dir / "anchors.json"
        if aj.is_file():
            self.anchors = load_json(aj)

        for entry in self.manifest.get("artifacts", []):
            aid = entry.get("id")
            rel = entry.get("path")
            if not aid or not rel:
                self.r.fail("manifest-artifact", f"artifact entry lacks id/path: {entry!r}")
                continue
            p = self.path(rel)
            self.artifacts[aid] = {**entry, "abs_path": p}
            if not p.is_file():
                if entry.get("required", True):
                    self.r.fail("artifact-missing", f"{aid}: missing file {rel}",
                                artifact_id=aid, path=rel)
                continue
            self.file_hashes[aid] = sha256_file(p)
            try:
                env = load_json(p)
                data = env.get("data")
                if not isinstance(data, dict):
                    raise ValueError("signed envelope has no object-valued data")
                self.envelopes[aid] = env
                self.datas[aid] = data
            except Exception as exc:  # noqa: BLE001
                self.r.fail("artifact-json", f"{aid}: cannot load signed envelope: {exc}",
                            artifact_id=aid, path=rel)

        pp = self.path(self.manifest.get("policy", "policy.json"))
        if pp and pp.is_file():
            try:
                env = load_json(pp)
                self.envelopes["policy"] = env
                data = env.get("data")
                if isinstance(data, dict):
                    self.policy = data
                    self.datas["policy"] = data
                    self.file_hashes["policy"] = sha256_file(pp)
            except Exception as exc:  # noqa: BLE001
                self.r.fail("policy-json", f"cannot load policy: {exc}")
        else:
            self.r.fail("policy-missing", "policy.json is required to judge authority windows")

    # -- signature helpers reused across layers
    def verify_envelope(self, aid: str, envelope: dict[str, Any], *, layer: str = "trust") -> bool:
        key_id = envelope.get("key_id")
        data = envelope.get("data")
        sig = envelope.get("signature_b64")
        if envelope.get("schema") != "archive-coop-envelope/1":
            self.r.fail("envelope-schema", f"{aid}: unsupported envelope schema", layer=layer,
                        artifact_id=aid)
            return False
        if not key_id or not isinstance(data, dict) or not sig:
            self.r.fail("envelope-shape", f"{aid}: missing key_id/data/signature_b64", layer=layer,
                        artifact_id=aid)
            return False
        ok, detail = verify_ed25519(data, sig, self.public_key_path(key_id))
        if not ok:
            self.r.fail("signature-invalid", f"{aid}: {detail}", layer=layer, artifact_id=aid,
                        path=self.artifacts.get(aid, {}).get("path"), key_id=key_id,
                        break_at={"artifact_id": aid,
                                  "path": self.artifacts.get(aid, {}).get("path"),
                                  "reason": "signature does not verify against pinned key"})
            return False
        auth = self.authority(key_id)
        if auth is None:
            self.r.fail("authority-unknown", f"{aid}: {key_id} not in policy", layer=layer,
                        artifact_id=aid)
            return False
        issued = parse_iso(data.get("issued_at") or data.get("sealed_at")
                           or data.get("as_of") or data.get("generated_at"))
        valid_from = parse_iso(auth.get("valid_from"))
        trust_after = parse_iso(auth.get("trust_not_after"))
        if issued and valid_from and issued < valid_from:
            self.r.fail("authority-not-yet-valid",
                        f"{aid}: signed {issued.isoformat()} before {key_id} valid_from",
                        layer=layer, artifact_id=aid)
            return False
        if issued and trust_after and issued > trust_after:
            self.r.fail("authority-after-trust-end",
                        f"{aid}: signed {issued.isoformat()} after {key_id} admissibility end "
                        f"{trust_after.isoformat()}", layer=layer, artifact_id=aid,
                        break_at={"artifact_id": aid,
                                  "path": self.artifacts.get(aid, {}).get("path"),
                                  "reason": "statement made after its authority's trust window"})
            return False
        return True

    def verify_trust_layer(self) -> None:
        if not self.anchors:
            self.r.warn("trust-anchor-distribution",
                        "no anchors.json; public keys are present but fingerprints were not pinned",
                        layer="trust")
        else:
            bad = 0
            for key_id, anchor in self.anchors.items():
                expected = anchor.get("sha256") if isinstance(anchor, dict) else None
                p = self.public_key_path(key_id)
                if not p.is_file():
                    self.r.fail("trust-anchor-key-missing", f"{key_id}: {p}", layer="trust")
                    bad += 1
                    continue
                actual = sha256_file(p)
                if expected and actual != expected:
                    self.r.fail("trust-anchor-fingerprint",
                                f"{key_id}: public key differs from anchors.json", layer="trust",
                                expected=expected, actual=actual)
                    bad += 1
            if bad == 0:
                self.r.pass_("trust-anchor-fingerprint",
                             f"{len(self.anchors)} pinned key(s) match anchors.json", layer="trust")

        # Signatures and internal hash references for every listed artifact.
        for aid, env in self.envelopes.items():
            self.verify_envelope(aid, env)

        for aid, data in self.datas.items():
            if aid == "policy":
                continue
            for ref in self.iter_references(data):
                target = ref.get("artifact_id")
                expected = ref.get("sha256") or ref.get("envelope_sha256")
                if not target or not expected:
                    continue
                actual = self.file_hashes.get(target)
                if actual is None:
                    self.r.fail("reference-missing", f"{aid}: references absent {target}", layer="trust",
                                artifact_id=aid)
                elif actual != expected:
                    self.r.fail("reference-hash", f"{aid}: reference to {target} hash mismatch",
                                layer="trust", artifact_id=aid, expected=expected, actual=actual,
                                break_at={"artifact_id": aid,
                                          "path": self.artifacts.get(aid, {}).get("path"),
                                          "reason": f"signed hash reference to {target} is broken"})
        if no_fail_in(self.r, "trust"):
            self.r.pass_("trust-chain", "all signatures and internal hash references verify",
                         layer="trust")

    def iter_references(self, obj: Any):
        if isinstance(obj, dict):
            if "artifact_id" in obj and ("sha256" in obj or "envelope_sha256" in obj):
                yield obj
            for v in obj.values():
                yield from self.iter_references(v)
        elif isinstance(obj, list):
            for v in obj:
                yield from self.iter_references(v)

    # -- delivered bytes & whole-item layer
    def load_delivered(self) -> None:
        pages = self.manifest.get("delivered_pages") or []
        base = self.bundle
        for item in pages:
            name = item.get("filename")
            p = base / "delivered" / name if name else None
            if not name:
                continue
            if p is None or not p.is_file():
                self.r.fail("delivered-missing", f"delivered page {name} is absent", layer="whole-item")
                continue
            raw = p.read_bytes()
            self.delivered[name] = raw
            self.delivered_digest[name] = sha256_bytes(raw)

    def verify_whole_item_layer(self) -> None:
        pages = self.manifest.get("delivered_pages") or []
        if not pages:
            self.r.fail("delivered-not-listed", "manifest lists no delivered pages", layer="whole-item")
            return
        # Reconstruction must follow page order (page_index ascending).
        ordered = sorted(pages, key=lambda x: x.get("page_index", 0))
        raw_list: list[bytes] = []
        missing = False
        for item in ordered:
            name = item.get("filename")
            if name not in self.delivered:
                missing = True
                continue
            raw_list.append(self.delivered[name])
        if missing:
            return
        actual_full = reconstruct_whole(raw_list)
        declared_full = self.manifest.get("delivered_whole_item_digest")
        if declared_full and declared_full != actual_full:
            self.r.fail("delivered-digest-mismatch",
                        "delivered pages do not reconstruct to the declared whole digest; a page "
                        "is not the bytes the label claims (a reflowed edition)", layer="whole-item",
                        break_at={"artifact_id": "segment-register",
                                  "reason": "delivered page bytes differ from the declared edition"})
            return

        receipt = self.datas.get("whole-item-receipt")
        if receipt is None:
            self.r.warn("whole-item-receipt-missing",
                        "no cooperative whole-item receipt present", layer="whole-item")
            self.sealed_full = actual_full
        else:
            self.sealed_full = receipt.get("whole_item_digest")
            if self.sealed_full != actual_full:
                self.r.fail("receipt-digest-mismatch",
                            "delivered assembled bytes do not match the cooperative whole-item "
                            "receipt; the delivery cannot be checked against the original edition",
                            layer="whole-item", artifact_id="whole-item-receipt",
                            expected=self.sealed_full, actual=actual_full,
                            break_at={"artifact_id": "whole-item-receipt",
                                      "reason": "delivered whole item differs from the original-edition receipt"})
                return
        if no_fail_in(self.r, "whole-item"):
            self.r.pass_("whole-item-reconstruct",
                         f"delivered pages reconstruct to sealed whole digest {actual_full}",
                         layer="whole-item")

    def verify_segment_layer(self) -> None:
        reg = None
        for aid, data in self.datas.items():
            if data.get("type") == "sealed-segment-register":
                reg = data
                self.register = data
                break
        if reg is None:
            # This is the central insufficiency of a whole-item receipt alone.
            self.r.fail("segment-register-missing",
                        "no sealed segment register: a whole-item receipt proves the assembled "
                        "draft existed, but it cannot point the repair bench at which spare/label "
                        "belongs to each page, nor prove the picked piece was in the entrusted "
                        "recovery set", layer="segment",
                        break_at={"artifact_id": "segment-register",
                                  "reason": "whole-item receipt alone cannot localize spare/label or authorize the used piece"})
            return

        order = reg.get("page_order") or []
        if len(order) != len(self.manifest.get("delivered_pages") or []):
            self.r.fail("segment-page-count",
                        "sealed register page count differs from delivered page count", layer="segment")
        for item in sorted(order, key=lambda x: x.get("page_index", 0)):
            idx = item.get("page_index")
            name = item.get("filename")
            expected = item.get("sha256")
            if name not in self.delivered_digest:
                self.r.fail("segment-page-missing", f"page {idx} ({name}) was not delivered",
                            layer="segment", artifact_id="segment-register")
                continue
            actual = self.delivered_digest[name]
            if expected != actual:
                self.r.fail("segment-digest-mismatch",
                            f"delivered page {name} is not the sealed edition page {idx}: "
                            "a same-packaged different edition is being passed as the old edition",
                            layer="segment", artifact_id="segment-register",
                            expected=expected, actual=actual,
                            break_at={"artifact_id": "segment-register",
                                      "path": self.artifacts.get("segment-register", {}).get("path"),
                                      "reason": f"delivered {name} bytes differ from sealed page {idx}"})
            else:
                self.r.pass_("segment-page-match",
                             f"page {idx} ({name}) matches sealed digest", layer="segment")
        if no_fail_in(self.r, "segment"):
            self.r.pass_("segment-register", "all delivered pages match the sealed segment register",
                         layer="segment")

    # -- repair records
    def collect_records(self) -> None:
        for aid, data in self.datas.items():
            if data.get("type") == "repair-record":
                self.repairs.append((aid, data))
            elif data.get("type") == "retrieval-record":
                self.retrievals.append((aid, data))
            elif data.get("type") == "stock-rotation":
                self.rotations.append(data)
        self.repairs.sort(key=lambda x: parse_iso(x[1].get("issued_at")) or self.now)

    def current_locator(self, spare_id: str, at: datetime) -> tuple[str | None, str | None]:
        """Latest rotation at or before `at` for this spare: (to_locator, artifact-cause)."""
        latest: tuple[datetime, str, str] | None = None
        for rot in self.rotations:
            if rot.get("spare_id") != spare_id:
                continue
            rt = parse_iso(rot.get("issued_at"))
            if not rt or rt > at:
                continue
            to_loc = rot.get("to_locator")
            if not to_loc:
                continue
            if latest is None or rt > latest[0]:
                latest = (rt, to_loc, rot.get("rotation_id") or "stock-rotation")
        if latest is None:
            return None, None
        return latest[1], latest[2]

    def verify_repairs(self) -> None:
        if not self.repairs:
            self.r.fail("repair-record-missing",
                        "no single-page repair record is present; cannot claim a restored page",
                        layer="spare-auth",
                        break_at={"artifact_id": "repair-record",
                                  "reason": "no repair record to authorize"})
            return
        for aid, rep in self.repairs:
            self.verify_one_repair(aid, rep)

    def verify_one_repair(self, aid: str, rep: dict[str, Any]) -> None:
        idx = rep.get("page_index")
        used_id = rep.get("used_spare_id")
        used_sha = rep.get("used_spare_sha256")
        used_loc = rep.get("used_spare_locator")
        issued = parse_iso(rep.get("issued_at"))

        # (A) Seal: the spare digest must equal the sealed page digest.
        reg_page = None
        if self.register:
            for item in self.register.get("page_order") or []:
                if item.get("page_index") == idx:
                    reg_page = item
                    break
        if reg_page is None:
            self.r.fail("repair-no-register", f"{aid}: no sealed page {idx} to compare", layer="segment")
        elif reg_page.get("sha256") != used_sha:
            self.r.fail("repair-spare-wrong-edition",
                        f"{aid}: spare digest is not the sealed page {idx} digest; the replacement "
                        "is a different edition", layer="segment", artifact_id=aid,
                        break_at={"artifact_id": aid,
                                  "path": self.artifacts.get(aid, {}).get("path"),
                                  "reason": "used spare is not the sealed edition page"})
        else:
            self.r.pass_("repair-spare-matches-seal",
                         f"{aid}: spare matches sealed page {idx} digest", layer="segment")

        # (B) Entrusted recovery set membership.
        rs_ref = rep.get("recovery_set") or {}
        rs_aid = rs_ref.get("artifact_id")
        rs = self.datas.get(rs_aid) if rs_aid else None
        member = None
        if rs is None:
            self.r.fail("recovery-set-missing",
                        f"{aid}: cites recovery set {rs_aid!r}, which is absent or unsigned",
                        layer="spare-auth", artifact_id=aid,
                        break_at={"artifact_id": aid,
                                  "path": self.artifacts.get(aid, {}).get("path"),
                                  "reason": "repair does not cite a present, signed recovery set"})
        else:
            for m in rs.get("members") or []:
                if (m.get("spare_id") == used_id
                        and m.get("page_index") == idx
                        and m.get("page_sha256") == used_sha):
                    member = m
                    break
            if member is None:
                self.r.fail("spare-not-in-entrusted-set",
                            f"{aid}: used spare {used_id} is not a member of the entrusted recovery "
                            "set for this edition/page; a later-picked piece outside the list cannot "
                            "back the repair", layer="spare-auth", artifact_id=aid,
                            break_at={"artifact_id": aid,
                                      "path": self.artifacts.get(aid, {}).get("path"),
                                      "reason": "used spare was never part of the entrusted recovery set"})
            else:
                self.r.pass_("spare-in-entrusted-set",
                             f"{aid}: {used_id} is a member of {rs_aid}", layer="spare-auth")

        # (C) Issuance-side basis must agree with the spare actually used.
        b_ref = rep.get("basis") or {}
        b_aid = b_ref.get("artifact_id")
        basis = self.datas.get(b_aid) if b_aid else None
        if basis is None:
            self.r.fail("basis-missing", f"{aid}: cites issuance spare basis {b_aid!r}, absent",
                        layer="basis", artifact_id=aid,
                        break_at={"artifact_id": b_aid or aid,
                                  "reason": "issuance spare basis is missing"})
        else:
            if (basis.get("spare_id") != used_id
                    or basis.get("page_sha256") != used_sha
                    or basis.get("page_index") != idx
                    or basis.get("edition") != rep.get("edition")):
                self.r.fail("basis-disagrees-with-used-spare",
                            f"{aid}: issuance basis says spare {basis.get('spare_id')} "
                            f"({basis.get('edition')}), but the repair used {used_id} "
                            f"({rep.get('edition')}); the on-site piece was not changed",
                            layer="basis", artifact_id=b_aid,
                            break_at={"artifact_id": b_aid,
                                      "path": self.artifacts.get(b_aid, {}).get("path"),
                                      "reason": "issuance basis points at a different spare edition than the one used"})
            else:
                self.r.pass_("basis-agrees-with-used-spare",
                             f"{aid}: issuance basis agrees with the used spare", layer="basis")

        # (D) On-site stock: the used spare must be present and on-rack.
        stock = None
        for s_aid, s_data in self.datas.items():
            if s_data.get("type") == "on-site-spare-stock":
                stock = s_data
                stock_aid = s_aid
                break
        if stock is None:
            self.r.fail("stock-missing", f"{aid}: no on-site spare stock snapshot", layer="stock-locator")
            return
        used_item = None
        for item in stock.get("items") or []:
            if item.get("spare_id") == used_id:
                used_item = item
                break
        if used_item is None:
            self.r.fail("used-spare-not-on-rack",
                        f"{aid}: used spare {used_id} is not in the on-site stock snapshot",
                        layer="stock-locator", artifact_id=aid,
                        break_at={"artifact_id": aid,
                                  "path": self.artifacts.get(aid, {}).get("path"),
                                  "reason": "used spare is absent from the on-site stock"})
            return
        if used_item.get("status") != "on-rack":
            self.r.fail("used-spare-withdrawn",
                        f"{aid}: used spare {used_id} is {used_item.get('status')!r}, not on-rack; "
                        "a withdrawn piece cannot be used to sign 'restored'", layer="stock-locator",
                        artifact_id=aid,
                        break_at={"artifact_id": stock_aid,
                                  "path": self.artifacts.get(stock_aid, {}).get("path"),
                                  "reason": "the on-rack piece backing the repair was withdrawn"})
            return
        if used_item.get("page_sha256") != used_sha:
            self.r.fail("stock-digest-mismatch",
                        f"{aid}: on-site spare {used_id} digest differs from the repair claim",
                        layer="stock-locator", artifact_id=stock_aid)
            return
        self.r.pass_("used-spare-on-rack",
                     f"{aid}: {used_id} is present and on-rack", layer="stock-locator")

        # (E) Locator after rotations up to repair time must equal the cited locator.
        if issued is None:
            self.r.fail("repair-time-missing", f"{aid}: repair has no usable issued_at",
                        layer="stock-locator")
            return
        cur_loc, cause = self.current_locator(used_id, issued)
        effective_loc = cur_loc if cur_loc is not None else used_item.get("locator")
        if effective_loc and used_loc != effective_loc:
            self.r.fail("stale-locator-after-rotation",
                        f"{aid}: repair cites locator {used_loc!r}, but after the in-house stock "
                        f"rotation the piece is at {effective_loc!r}; the recovery set/group must be "
                        "re-verified after a rotation before signing 'restored'", layer="stock-locator",
                        artifact_id=aid,
                        break_at={"artifact_id": aid,
                                  "path": self.artifacts.get(aid, {}).get("path"),
                                  "reason": "the used locator is stale after a stock rotation; re-verify the group"})
            return
        # And the cited locator must be authorised by the cited recovery set.
        if member is not None:
            allowed = member.get("allowed_locators") or ([member.get("locator")] if member.get("locator") else [])
            if used_loc not in allowed:
                self.r.fail("locator-not-authorised",
                            f"{aid}: locator {used_loc!r} is not in the recovery set's authorised "
                            "locations; movement may not leave the protected list", layer="stock-locator",
                            artifact_id=aid,
                            break_at={"artifact_id": aid,
                                      "path": self.artifacts.get(aid, {}).get("path"),
                                      "reason": "locator is outside the authorised set (list escape)"})
                return
        self.r.pass_("locator-current-and-authorised",
                     f"{aid}: locator {effective_loc!r} is current and authorised", layer="stock-locator")

        # (F) The repair must be a legal single-page repair, not an edition swap.
        if rep.get("method") != "byte-copy-from-sealed-spare":
            self.r.fail("repair-method-invalid",
                        f"{aid}: repair method {rep.get('method')!r} is not an allowed in-house "
                        "extraction method", layer="spare-auth", artifact_id=aid)
        if rep.get("restored_whole_item_digest") and self.sealed_full \
                and rep.get("restored_whole_item_digest") != self.sealed_full:
            self.r.fail("repair-restored-digest-mismatch",
                        f"{aid}: claimed restored whole digest is not the sealed whole digest",
                        layer="whole-item", artifact_id=aid)

    # -- retrieval layer
    def verify_retrievals(self) -> None:
        if not self.retrievals:
            self.r.fail("retrieval-missing",
                        "no retrieval record: after consuming the preservation handover the item "
                        "must be reassembled and actually retrieved", layer="retrieval",
                        break_at={"artifact_id": "retrieval-record",
                                  "reason": "no physical retrieval was performed after reassembly"})
            return
        for aid, rec in self.retrievals:
            if not rec.get("reassembled"):
                self.r.fail("retrieval-not-reassembled",
                            f"{aid}: retrieval did not reassemble the whole item", layer="retrieval",
                            artifact_id=aid)
                continue
            got = rec.get("delivered_whole_item_digest")
            if self.sealed_full and got != self.sealed_full:
                self.r.fail("retrieval-digest-mismatch",
                            f"{aid}: retrieved whole digest does not match the original-edition "
                            "receipt", layer="retrieval", artifact_id=aid,
                            expected=self.sealed_full, actual=got)
            else:
                self.r.pass_("retrieval-reassembled",
                             f"{aid}: reassembled and retrieved, digest matches receipt",
                             layer="retrieval")

    # -- coverage
    def verify_coverage(self) -> None:
        req = self.manifest.get("restoration_requirements") or {"min_repairs": 1, "min_retrievals": 1}
        min_rep = int(req.get("min_repairs", 1))
        min_ret = int(req.get("min_retrievals", 1))
        # Count only repairs that raised no failure of their own.
        failed_ids = {c.get("artifact_id") for c in self.r.checks if c["status"] == "fail"}
        good_repairs = [aid for aid, _ in self.repairs if aid not in failed_ids]
        good_retrievals = [aid for aid, _ in self.retrievals if aid not in failed_ids]
        if len(good_repairs) < min_rep:
            self.r.fail("coverage-repairs",
                        f"declared at least {min_rep} valid single-page repair(s), found "
                        f"{len(good_repairs)}", layer="coverage",
                        break_at={"artifact_id": (self.repairs[0][0] if self.repairs else "repair-record"),
                                  "reason": "not enough valid single-page repairs"})
        elif len(good_retrievals) < min_ret:
            self.r.fail("coverage-retrievals",
                        f"declared at least {min_ret} valid retrieval(s), found {len(good_retrievals)}",
                        layer="coverage")
        else:
            self.r.pass_("coverage-met",
                         f"{len(good_repairs)} valid repair(s), {len(good_retrievals)} valid retrieval(s)",
                         layer="coverage")

    # -- verdict
    def evaluate(self) -> None:
        # Record which proofs remain valid even when a later layer fails.
        valid_pages = [c["id"] for c in self.r.checks
                       if c["status"] == "pass" and c["id"] == "segment-page-match"]
        if no_fail_in(self.r, "whole-item"):
            self.r.retained.append("whole-item existence (receipt + reconstructed bytes)")
        if valid_pages and no_fail_in(self.r, "segment"):
            self.r.retained.append("sealed per-page provenance (segment register)")
        for aid, _ in self.repairs:
            if not any(c.get("artifact_id") == aid and c["status"] == "fail" for c in self.r.checks):
                self.r.retained.append(f"repair {aid} (authorised spare + current locator)")
        for aid, _ in self.retrievals:
            if not any(c.get("artifact_id") == aid and c["status"] == "fail" for c in self.r.checks):
                self.r.retained.append(f"retrieval {aid}")

        any_fail = any(c["status"] == "fail" for c in self.r.checks)
        if any_fail:
            self.r.ok = False
            first = self.r.break_at
            where = first.get("artifact_id") if first else "a layer above"
            self.r.summary = (f"NOT RESTORED: the display case may not be labelled as the deposited "
                              f"edition; first break at {where}. "
                              f"Still valid: {len(self.r.retained)} proof fragment(s) retained.")
            return
        # No failures: require the required layers to be pass (not skip).
        missing = [name for name in ("whole-item", "segment", "spare-auth", "basis",
                                     "stock-locator", "retrieval", "coverage")
                   if self.r.layers.get(name) != "pass"]
        if missing:
            self.r.ok = False
            self.r.summary = ("NOT RESTORED: layers did not all verify: " + ", ".join(missing))
            return
        self.r.ok = True
        self.r.summary = ("RESTORED: delivered bytes match the sealed whole item and the sealed "
                          "per-page provenance; every repair used an entrusted, on-rack spare at its "
                          "current authorised locator; and a physical retrieval reassembled to the "
                          "original-edition digest.")


def no_fail_in(report: Report, layer: str) -> bool:
    return not any(c["status"] == "fail" and c.get("layer") == layer for c in report.checks)


# --------------------------------- CLI ---------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Independently verify a preservation / single-page restoration bundle")
    p.add_argument("bundle", help="bundle directory or manifest.json")
    p.add_argument("--now", help="ISO datetime used as verifier current time")
    p.add_argument("--json", action="store_true", help="write machine-readable JSON to stdout")
    p.add_argument("--out", help="also write JSON report to this file")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        bundle = Path(args.bundle).resolve()
        if bundle.is_file() and bundle.name == "manifest.json":
            bundle = bundle.parent
        now = parse_iso(args.now) or datetime.now(timezone.utc)
        report = Report(bundle, now)
        verifier = RestorationVerifier(bundle, args, report)
        verifier.run()
    except Exception as exc:  # noqa: BLE001
        eprint(f"verifier error: {type(exc).__name__}: {exc}")
        return 3

    try:
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(
                json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if args.json:
            print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        else:
            report.print_text()
        return 0 if report.ok else 2
    except Exception as exc:  # noqa: BLE001
        eprint(f"verifier output error: {type(exc).__name__}: {exc}")
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
