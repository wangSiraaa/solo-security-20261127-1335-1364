#!/usr/bin/env python3
"""Independent verifier for sealed contest intake and post-results unsealing.

Standard library + the system ``openssl`` executable only.  It never imports
the cooperative's private code and never reads a hard-coded path.

Two claims are supported, selected by the bundle's ``manifest.json``:

``sealed-intake``  (public front page)
    * the page exposes exactly the pinned public field set;
    * the arrival date / contest number / opaque commitment agree across the
      witnessed arrival receipt, the clerk commitment, and the page;
    * no digest, randomizer or carrier hash appears on the public page.

``sealed-unseal``  (post-roster opening)
    * everything above, plus the page cannot be swapped (compare against the
      originally published front page with ``--page``);
    * the results roster announces this exact commitment;
    * the unseal authorization references that roster and this holder;
    * the released manuscript hashes to the opening digest, and the opening
      (digest + randomizer) recomputes the public commitment;
    * the released carrier bytes hash to the witnessed carrier SHA-256.

Typical use:
    python3 verify_sealed.py BUNDLE_DIR [--page INTAKE_PAGE_DIR] [--json]

Exit status: 0 verified, 2 not verified, 3 command/environment error.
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
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


# ----------------------------- small utilities -----------------------------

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


def canonical_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def openssl_bin() -> str:
    exe = shutil.which("openssl")
    if not exe:
        raise RuntimeError("openssl executable not found on PATH")
    return exe


def verify_ed25519(data: Any, signature_b64: str, pub_path: Path) -> tuple[bool, str]:
    if not pub_path.is_file():
        return False, f"public key file missing: {pub_path}"
    try:
        sig = base64.b64decode(signature_b64, validate=True)
    except Exception as exc:  # noqa: BLE001
        return False, f"signature is not valid base64: {exc}"
    with tempfile.TemporaryDirectory(prefix="sealed-verify-") as td:
        root = Path(td)
        data_file = root / "data.json"
        sig_file = root / "sig.bin"
        data_file.write_bytes(canonical_bytes(data))
        sig_file.write_bytes(sig)
        proc = subprocess.run(
            [openssl_bin(), "pkeyutl", "-verify", "-pubin", "-inkey", str(pub_path),
             "-rawin", "-in", str(data_file), "-sigfile", str(sig_file)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        if proc.returncode == 0:
            return True, "valid Ed25519 signature"
        detail = (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()
        return False, detail or "OpenSSL rejected signature"


def make_commitment(digest_hex: str, randomizer_hex: str, cryptosystem: str) -> str:
    return sha256_bytes(canonical_bytes({
        "cryptosystem": cryptosystem,
        "digest": digest_hex,
        "randomizer": randomizer_hex,
    }))


def open_carrier(carrier_bytes: bytes, carrier_key: bytes) -> bytes:
    """Decrypt a coop-sealed-carrier/1 container with the opening key."""
    carrier = json.loads(carrier_bytes.decode("utf-8"))
    if carrier.get("format") != "coop-sealed-carrier/1":
        raise ValueError("unrecognized carrier format")
    salt = base64.b64decode(carrier["salt_b64"], validate=True)
    ct = base64.b64decode(carrier["ct_b64"], validate=True)
    stream = hashlib.scrypt(carrier_key, salt=salt, n=2 ** 14, r=8, p=1, dklen=len(ct))
    return bytes(a ^ b for a, b in zip(ct, stream))


# ------------------------------- report model -------------------------------

class Report:
    def __init__(self, bundle: Path, now: datetime):
        self.bundle = bundle
        self.now = now
        self.checks: list[dict[str, Any]] = []
        self.ok = False
        self.summary = ""
        self.break_at: dict[str, Any] | None = None

    def add(self, cid: str, status: str, message: str, **extra: Any) -> None:
        item = {"id": cid, "status": status, "message": message}
        item.update(extra)
        self.checks.append(item)

    def fail(self, cid: str, message: str, *, break_at: dict[str, Any] | None = None,
             **extra: Any) -> None:
        self.add(cid, "fail", message, **extra)
        if break_at and self.break_at is None:
            self.break_at = break_at

    def pass_(self, cid: str, message: str, **extra: Any) -> None:
        self.add(cid, "pass", message, **extra)

    def warn(self, cid: str, message: str, **extra: Any) -> None:
        self.add(cid, "warn", message, **extra)

    def to_dict(self) -> dict[str, Any]:
        failures = [c for c in self.checks if c["status"] == "fail"]
        return {
            "ok": self.ok,
            "summary": self.summary,
            "bundle": str(self.bundle),
            "verifier_now": self.now.isoformat().replace("+00:00", "Z"),
            "break_at": self.break_at,
            "failure_count": len(failures),
            "failures": failures,
            "checks": self.checks,
        }

    def print_text(self) -> None:
        print("=" * 78)
        print("Sealed contest intake / unsealing independent verification")
        print("=" * 78)
        print(f"Bundle : {self.bundle}")
        if self.break_at:
            print(f"BREAK  : {self.break_at.get('artifact_id')}: {self.break_at.get('reason')}")
        print("-" * 78)
        icons = {"pass": "[PASS]", "fail": "[FAIL]", "warn": "[WARN]"}
        for c in self.checks:
            print(f"{icons.get(c['status'], '[....]')} {c['id']}: {c['message']}")
        print("-" * 78)
        print(self.summary)


# ------------------------------- verification -------------------------------

class SealedVerifier:
    def __init__(self, bundle: Path, page_dir: Path | None, report: Report):
        self.bundle = bundle.resolve()
        self.page_dir = page_dir
        self.r = report
        self.manifest: dict[str, Any] = {}
        self.key_map: dict[str, str] = {}
        self.anchors: dict[str, Any] = {}
        self.policy: dict[str, Any] = {}

    # ---- path / trust helpers ----
    def path(self, rel: str | None) -> Path | None:
        if not rel:
            return None
        p = Path(rel)
        return p if p.is_absolute() else self.bundle / p

    def pub_path(self, key_id: str) -> Path:
        trust = self.path(self.manifest.get("trust_dir", "trust"))
        assert trust is not None
        rel = self.key_map.get(key_id, f"{key_id}.pub.pem")
        p = Path(rel)
        return p if p.is_absolute() else trust / p

    def load_inputs(self) -> bool:
        if not self.bundle.is_dir():
            self.r.fail("bundle-shape", f"bundle directory does not exist: {self.bundle}")
            return False
        mp = self.bundle / "manifest.json"
        if not mp.is_file():
            self.r.fail("bundle-shape", "manifest.json is missing")
            return False
        try:
            self.manifest = load_json(mp)
        except Exception as exc:  # noqa: BLE001
            self.r.fail("bundle-shape", f"manifest.json invalid: {exc}")
            return False
        trust = self.path(self.manifest.get("trust_dir", "trust"))
        assert trust is not None
        kj = trust / "keys.json"
        if kj.is_file():
            self.key_map = load_json(kj)
        aj = trust / "anchors.json"
        if aj.is_file():
            self.anchors = load_json(aj)
        pj = self.path(self.manifest.get("policy", "policy.json"))
        if pj and pj.is_file():
            env = load_json(pj)
            if isinstance(env.get("data"), dict):
                self.policy = env["data"]
        self.verify_anchors()
        self.verify_policy_signature(pj)
        self.r.pass_("bundle-shape", "manifest and trust material are readable")
        return True

    def verify_anchors(self) -> None:
        if not self.anchors:
            self.r.warn("trust-anchors", "no anchors.json; public-key fingerprints not pinned in-bundle")
            return
        bad = 0
        for key_id, anchor in self.anchors.items():
            expected = anchor.get("sha256") if isinstance(anchor, dict) else None
            p = self.pub_path(key_id)
            if not p.is_file():
                bad += 1
                self.r.fail("trust-anchor-key-missing", f"{key_id}: {p}")
                continue
            if expected and sha256_file(p) != expected:
                bad += 1
                self.r.fail("trust-anchor-fingerprint", f"{key_id}: fingerprint differs from anchors.json")
        if bad == 0:
            self.r.pass_("trust-anchor-fingerprint", f"{len(self.anchors)} pinned keys match")

    def verify_envelope(self, aid: str, env: dict[str, Any], *, expected_key: str | None = None,
                        when_field: str = "issued_at") -> bool:
        if env.get("schema") != "archive-coop-envelope/1":
            self.r.fail("envelope-schema", f"{aid}: unsupported envelope schema", artifact_id=aid)
            return False
        key_id = env.get("key_id")
        data = env.get("data")
        sig = env.get("signature_b64")
        if not isinstance(data, dict) or not sig:
            self.r.fail("envelope-shape", f"{aid}: missing data/signature", artifact_id=aid)
            return False
        if expected_key and key_id != expected_key:
            self.r.fail("wrong-signer", f"{aid}: signed by {key_id!r}, expected {expected_key!r}",
                        artifact_id=aid)
            return False
        ok, detail = verify_ed25519(data, sig, self.pub_path(key_id))
        if not ok:
            self.r.fail("signature-invalid", f"{aid}: {detail}", artifact_id=aid,
                        break_at={"artifact_id": aid, "reason": "signature does not verify"})
            return False
        auth = (self.policy.get("authorities") or {}).get(key_id) or {}
        issued = parse_iso(data.get(when_field) or data.get("generated_at")
                           or data.get("created_at") or data.get("witnessed_at"))
        vf = parse_iso(auth.get("valid_from"))
        ta = parse_iso(auth.get("trust_not_after"))
        if issued and vf and issued < vf:
            self.r.fail("authority-not-yet-valid", f"{aid}: {key_id} signed before valid_from",
                        artifact_id=aid)
            return False
        if issued and ta and issued > ta:
            self.r.fail("authority-after-trust-end", f"{aid}: {key_id} signed after trust_not_after",
                        artifact_id=aid,
                        break_at={"artifact_id": aid, "reason": "signature after authority admissibility end"})
            return False
        self.r.pass_("signature-valid", f"{aid}: {detail} by {key_id}", artifact_id=aid)
        return True

    def verify_policy_signature(self, path: Path | None) -> None:
        if not path or not path.is_file():
            self.r.warn("policy-missing", "no policy file; skipping policy-signature check")
            return
        env = load_json(path)
        if env.get("key_id"):
            self.verify_envelope("policy", env, expected_key="coop-governance-2026",
                                 when_field="generated_at")

    # ---- shared public-page checks ----
    def load_page(self) -> dict[str, Any] | None:
        rel = self.manifest.get("page", "page.json")
        p = self.path(rel)
        assert p is not None
        if not p.is_file():
            self.r.fail("page-missing", f"public page not found: {rel}")
            return None
        env = load_json(p)
        if not self.verify_envelope("public-page", env, expected_key="sealed-witness-2026",
                                    when_field="arrival_date"):
            return None
        return env

    def check_public_page(self, page_env: dict[str, Any]) -> dict[str, Any]:
        page = page_env["data"]
        pinned = self.manifest.get("public_page_fields") or []
        if pinned:
            actual = sorted(page.keys())
            if actual != sorted(pinned):
                self.r.fail("page-field-set",
                            f"public page fields {actual} differ from pinned set {sorted(pinned)}",
                            break_at={"artifact_id": "public-page",
                                      "reason": "public front-page field set changed"})
            else:
                self.r.pass_("page-field-set", f"public page exposes exactly the pinned {len(pinned)} fields")
        prohibited = {"digest", "sha256", "randomizer", "carrier_sha256",
                      "content_digest", "nonce", "secret"}
        leaked = sorted(k for k in page.keys() if k.lower() in prohibited)
        if leaked:
            self.r.fail("page-leak", f"public page exposes prohibited fields: {leaked}",
                        break_at={"artifact_id": "public-page",
                                  "reason": "public page leaks manuscript-selecting material"})
        else:
            self.r.pass_("page-no-secret", "public page carries no digest, randomizer or carrier hash")

        commit_rel = self.manifest.get("commitment", "commitment.json")
        cp = self.path(commit_rel)
        assert cp is not None
        if cp.is_file():
            cenv = load_json(cp)
            if self.verify_envelope("sealed-commitment", cenv, expected_key="intake-clerk-2026",
                                    when_field="created_at"):
                cd = cenv["data"]
                agree = (cd.get("seal_commitment") == page.get("seal_commitment")
                         and cd.get("commit_id") == page.get("commit_id")
                         and cd.get("submission_id") == page.get("submission_id")
                         and cd.get("arrival_no") == page.get("arrival_no"))
                if agree:
                    self.r.pass_("commitment-agrees", "clerk commitment agrees with the page")
                else:
                    self.r.fail("commitment-agrees", "clerk commitment disagrees with the page",
                                break_at={"artifact_id": "sealed-commitment",
                                          "reason": "page commitment and signed commitment differ"})
        else:
            self.r.fail("commitment-missing", "commitment.json is missing")

        ap = self.path("arrival-receipt.json")
        assert ap is not None
        if ap.is_file():
            aenv = load_json(ap)
            if self.verify_envelope("arrival-receipt", aenv, expected_key="sealed-witness-2026",
                                    when_field="arrival_date"):
                ad = aenv["data"]
                if (ad.get("arrival_date") == page.get("arrival_date")
                        and ad.get("arrival_no") == page.get("arrival_no")
                        and ad.get("seal_commitment") == page.get("seal_commitment")):
                    self.r.pass_("arrival-date-witnessed",
                                 f"arrival {ad.get('arrival_date')} / no {ad.get('arrival_no')} is witnessed")
                else:
                    self.r.fail("arrival-date-witnessed", "witnessed arrival receipt disagrees with the page",
                                break_at={"artifact_id": "arrival-receipt",
                                          "reason": "arrival date/ticket not bound to the page"})
        else:
            self.r.fail("arrival-receipt-missing", "arrival-receipt.json is missing")
        return page

    # ---- unseal-specific ----
    def check_initial_page(self, page_env: dict[str, Any]) -> None:
        if not self.page_dir:
            self.r.warn("initial-page-unpinned",
                        "no --page given; relying on the page embedded in the release bundle")
            return
        pdir = self.page_dir
        orig = pdir / "page.json" if pdir.is_dir() else pdir
        if not orig.is_file():
            self.r.fail("initial-page-missing", f"original front page not found at {orig}")
            return
        try:
            orig_env = load_json(orig)
        except Exception as exc:  # noqa: BLE001
            self.r.fail("initial-page", f"original front page invalid: {exc}")
            return
        if canonical_bytes(orig_env.get("data")) == canonical_bytes(page_env.get("data")):
            self.r.pass_("initial-page-match",
                         "released page is identical (canonical data) to the originally published page")
        else:
            self.r.fail("initial-page-match",
                        "released page differs from the originally published page",
                        break_at={"artifact_id": "public-page",
                                  "reason": "release page was swapped relative to the original front page"})

    def artifact(self, aid: str) -> dict[str, Any] | None:
        for entry in self.manifest.get("artifacts", []):
            if entry.get("id") == aid:
                p = self.path(entry.get("path"))
                if p and p.is_file():
                    return {"path": p, "env": load_json(p)}
        return None

    def check_unseal(self, page: dict[str, Any]) -> None:
        holder_id = self.manifest.get("holder_id")

        roster = self.artifact("results-roster")
        if not roster:
            self.r.fail("results-roster-missing", "results roster artifact is absent")
            return
        if not self.verify_envelope("results-roster", roster["env"],
                                    expected_key="contest-roster-2026", when_field="published_at"):
            return
        rd = roster["env"]["data"]
        if rd.get("selected_commitment") != page.get("seal_commitment"):
            self.r.fail("roster-commitment",
                        "results roster announces a different commitment than the public page",
                        break_at={"artifact_id": "results-roster",
                                  "reason": "roster does not announce this submission's commitment"})
            return
        self.r.pass_("roster-commitment", "results roster announces the same commitment as the page")

        grant = self.artifact("unseal-authorization")
        if not grant:
            self.r.fail("authorization-missing", "unseal authorization is absent",
                        break_at={"artifact_id": "unseal-authorization",
                                  "reason": "no authorization: evidence must not be released"})
            return
        if not self.verify_envelope("unseal-authorization", grant["env"],
                                    expected_key="unseal-office-2026", when_field="issued_at"):
            return
        gd = grant["env"]["data"]
        roster_hash = sha256_file(roster["path"])
        ref = gd.get("results_announcement") or {}
        if ref.get("sha256") != roster_hash:
            self.r.fail("authorization-roster-ref",
                        "authorization does not reference the exact results roster",
                        break_at={"artifact_id": "unseal-authorization",
                                  "reason": "authorization is not bound to the published roster"})
        else:
            self.r.pass_("authorization-roster-ref", "authorization references the exact results roster")
        if gd.get("holder_id") != holder_id:
            self.r.fail("authorization-holder",
                        f"authorization is for {gd.get('holder_id')!r}, bundle claims {holder_id!r}",
                        break_at={"artifact_id": "unseal-authorization",
                                  "reason": "holder is not the authorized ticket holder"})
        else:
            self.r.pass_("authorization-holder", f"authorization names the bundle holder {holder_id!r}")
        # Authorization must name the same ticket/submission/commitment as the page.
        if (gd.get("submission_id") == page.get("submission_id")
                and gd.get("commit_id") == page.get("commit_id")
                and gd.get("arrival_no") == page.get("arrival_no")):
            self.r.pass_("authorization-ticket",
                         f"authorization is bound to ticket {gd.get('arrival_no')} and commit {gd.get('commit_id')}")
        else:
            self.r.fail("authorization-ticket",
                        "authorization does not name this page's ticket/submission/commitment",
                        break_at={"artifact_id": "unseal-authorization",
                                  "reason": "presented ticket does not match the authorization"})
        nbf = parse_iso((gd.get("evidence_release") or {}).get("not_before"))
        if nbf and self.r.now < nbf:
            self.r.fail("authorization-not-yet-effective",
                        f"authorization not effective until {nbf.isoformat()}",
                        break_at={"artifact_id": "unseal-authorization",
                                  "reason": "release attempted before authorization effective time"})
        else:
            self.r.pass_("authorization-effective", "authorization is effective at verification time")
        pub = parse_iso(rd.get("published_at"))
        iss = parse_iso(gd.get("issued_at"))
        if pub and iss and iss < pub:
            self.r.fail("authorization-before-roster",
                        "authorization predates the results roster publication")
        else:
            self.r.pass_("authorization-after-roster", "authorization follows roster publication")

        opening = self.artifact("opening")
        if not opening:
            self.r.fail("opening-missing",
                        "no signed opening (digest+randomizer) was released; cannot bind bytes to the commitment",
                        break_at={"artifact_id": "opening",
                                  "reason": "without the opening the commitment cannot be checked "
                                            "against the bytes; a bare backup print or bare commitment fails"})
            return
        if not self.verify_envelope("opening", opening["env"],
                                    expected_key="unseal-office-2026", when_field="issued_at"):
            return
        od = opening["env"]["data"]
        man_rel = self.manifest.get("released_manuscript")
        mp = self.path(man_rel)
        if not mp or not mp.is_file():
            self.r.fail("released-manuscript-missing", "released manuscript bytes are absent",
                        break_at={"artifact_id": "released-manuscript",
                                  "reason": "no bytes were released to check against the opening"})
            return
        actual_digest = sha256_file(mp)
        if actual_digest != od.get("digest"):
            self.r.fail("opening-digest-mismatch",
                        f"released bytes hash to {actual_digest}, but the opening covers {od.get('digest')}",
                        break_at={"artifact_id": "opening",
                                  "reason": "released bytes are a different edition than the opening"})
            return
        self.r.pass_("opening-digest", f"released bytes hash to the opening digest {actual_digest}")
        recomputed = make_commitment(od.get("digest"), od.get("randomizer"),
                                     od.get("cryptosystem") or self.manifest.get("cryptosystem"))
        if recomputed != page.get("seal_commitment"):
            self.r.fail("commitment-recompute",
                        "opening + digest do not recompute the public commitment",
                        break_at={"artifact_id": "opening",
                                  "reason": "randomizer/digest do not open the original commitment"})
            return
        self.r.pass_("commitment-recompute",
                     "opening (digest + randomizer) recomputes the original public commitment")

        cw = self.artifact("carrier-witness")
        carrier_rel = self.manifest.get("carrier")
        car = self.path(carrier_rel)
        if not cw:
            self.r.fail("carrier-witness-missing", "carrier witness artifact is absent")
            return
        if not self.verify_envelope("carrier-witness", cw["env"],
                                    expected_key="sealed-witness-2026", when_field="witnessed_at"):
            return
        expected_carrier = cw["env"]["data"].get("carrier_sha256")
        if not car or not car.is_file():
            self.r.fail("carrier-missing",
                        "the original witnessed carrier was not supplied; a bare re-sealed print "
                        "cannot replace the exact sealed carrier bytes",
                        break_at={"artifact_id": "carrier-witness",
                                  "reason": "original sealed carrier not produced"})
            return
        actual_carrier = sha256_file(car)
        if actual_carrier != expected_carrier:
            self.r.fail("carrier-mismatch",
                        f"released carrier hashes to {actual_carrier}, but the witness covers {expected_carrier}",
                        break_at={"artifact_id": "carrier-witness",
                                  "reason": "released carrier is not the originally witnessed sealed carrier"})
            return
        self.r.pass_("carrier-bytes",
                     "released carrier bytes hash to the witnessed carrier SHA-256")

        # Independently decrypt the carrier with the opening's key and confirm it
        # reproduces the released bytes.  This proves the carrier really is the
        # sealed form of the opened text, not merely an unrelated blob.
        try:
            opened = open_carrier(car.read_bytes(), bytes.fromhex(od.get("carrier_key", "")))
        except Exception as exc:  # noqa: BLE001
            self.r.fail("carrier-decrypt",
                        f"cannot decrypt the released carrier with the opening key: {exc}",
                        break_at={"artifact_id": "opening",
                                  "reason": "released carrier is not decryptable to the opened text"})
            return
        if opened != mp.read_bytes():
            self.r.fail("carrier-plaintext",
                        "decrypted carrier does not equal the released manuscript bytes",
                        break_at={"artifact_id": "opening",
                                  "reason": "carrier and released bytes disagree"})
            return
        self.r.pass_("carrier-decrypt",
                     "opening key decrypts the released carrier to the released bytes")

        leak_keys = {"digest", "randomizer", "carrier_sha256"}
        values = [str(v) for k, v in page.items() if k not in {"schema", "type"}]
        leak = (od.get("digest") in values) or (od.get("randomizer") in values) or \
               any(k in page for k in leak_keys)
        if leak:
            self.r.fail("page-post-hoc-leak", "public page contained manuscript-selecting material")
        else:
            self.r.pass_("page-post-hoc-leak",
                         "public page never contained the digest, randomizer or carrier hash")

    def run(self) -> bool:
        try:
            if not self.load_inputs():
                self.r.summary = "NOT VERIFIED: bundle shape is invalid."
                return False
            page_env = self.load_page()
            if page_env is None:
                self.r.summary = "NOT VERIFIED: public page missing or not signed."
                return False
            page = self.check_public_page(page_env)
            claim = self.manifest.get("claim")
            if claim == "sealed-unseal":
                self.check_initial_page(page_env)
                self.check_unseal(page)
            failures = [c for c in self.r.checks if c["status"] == "fail"]
            if failures:
                self.r.ok = False
                first = self.r.break_at["artifact_id"] if self.r.break_at else "shown above"
                self.r.summary = f"NOT VERIFIED ({len(failures)} failure(s)); first break: {first}."
                return False
            self.r.ok = True
            if claim == "sealed-intake":
                self.r.summary = ("VERIFIED: public front page exposes a witnessed arrival date and "
                                  "an independent contest number with an opaque commitment, and no "
                                  "manuscript-selecting material.")
            else:
                self.r.summary = ("VERIFIED: authorized opening binds the released bytes and the exact "
                                  "witnessed carrier to the originally published commitment and roster.")
            return True
        except Exception as exc:  # noqa: BLE001
            self.r.fail("verifier-exception", f"{type(exc).__name__}: {exc}")
            self.r.ok = False
            self.r.summary = "ERROR: verifier could not complete; not a valid proof."
            return False


# --------------------------------- CLI ---------------------------------

def resolve_bundle_input(raw: str) -> tuple[Path, str | None]:
    p = Path(raw).resolve()
    cleanup: str | None = None
    if p.is_file() and p.suffix.lower() == ".zip":
        td = tempfile.mkdtemp(prefix="sealed-bundle-zip-")
        cleanup = td
        with zipfile.ZipFile(p) as zf:
            zf.extractall(td)
        p = Path(td)
    if p.is_file() and p.name == "manifest.json":
        p = p.parent
    if p.is_dir() and not (p / "manifest.json").is_file():
        manifests = [q for q in p.glob("**/manifest.json") if q.is_file()]
        manifests.sort(key=lambda q: len(q.relative_to(p).parts))
        if manifests:
            p = manifests[0].parent
    return p, cleanup


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Independently verify sealed intake/unseal bundles")
    ap.add_argument("bundle", help="unseal bundle dir/ZIP, or public intake dir")
    ap.add_argument("--page", help="originally published front page dir (containing page.json)")
    ap.add_argument("--now", help="ISO datetime used as verification time")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out")
    args = ap.parse_args(argv)

    cleanup: str | None = None
    try:
        bundle, cleanup = resolve_bundle_input(args.bundle)
        now = parse_iso(args.now) or datetime.now(timezone.utc)
        page_dir = Path(args.page).resolve() if args.page else None
        report = Report(bundle, now)
        SealedVerifier(bundle, page_dir, report).run()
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
        return 0 if report.ok else 2
    finally:
        if cleanup:
            shutil.rmtree(cleanup, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
