#!/usr/bin/env python3
"""Self-contained crypto, envelope, digest and registry-path primitives.

Only the Python standard library plus the system ``openssl`` executable are
used.  Nothing here imports the cooperative's private cabinet code, so the same
file can be copied verbatim into a published bundle and run by a stranger.
"""
from __future__ import annotations

import base64
import hashlib
import json
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

ENVELOPE_SCHEMA = "archive-coop-envelope/1"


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


def canonical_sha256(obj: Any) -> str:
    return hashlib.sha256(canonical_bytes(obj)).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path: str | Path, obj: Any) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def openssl_bin() -> str:
    exe = shutil.which("openssl")
    if not exe:
        raise RuntimeError("openssl executable was not found on PATH")
    return exe


def sign_canonical(data: Any, key_path: str | Path) -> str:
    with tempfile.TemporaryDirectory(prefix="rights-sign-") as td:
        inp = Path(td) / "data"
        sig = Path(td) / "sig"
        inp.write_bytes(canonical_bytes(data))
        proc = subprocess.run(
            [openssl_bin(), "pkeyutl", "-sign", "-inkey", str(key_path),
             "-rawin", "-in", str(inp), "-out", str(sig)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        if proc.returncode != 0:
            raise RuntimeError("openssl signing failed: "
                               + (proc.stderr or proc.stdout).decode("utf-8", "replace"))
        return base64.b64encode(sig.read_bytes()).decode("ascii")


def verify_signature(data: Any, signature_b64: str, pub_path: str | Path) -> tuple[bool, str]:
    if not Path(pub_path).is_file():
        return False, f"public key file is missing: {pub_path}"
    try:
        sig = base64.b64decode(signature_b64, validate=True)
    except Exception as exc:  # noqa: BLE001
        return False, f"signature is not valid base64: {exc}"
    with tempfile.TemporaryDirectory(prefix="rights-verify-") as td:
        inp = Path(td) / "canonical.json"
        sigfile = Path(td) / "signature.bin"
        inp.write_bytes(canonical_bytes(data))
        sigfile.write_bytes(sig)
        proc = subprocess.run(
            [openssl_bin(), "pkeyutl", "-verify", "-pubin", "-inkey", str(pub_path),
             "-rawin", "-in", str(inp), "-sigfile", str(sigfile)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        if proc.returncode == 0:
            return True, "valid Ed25519 signature"
        detail = (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()
        return False, detail or "OpenSSL rejected signature"


def make_envelope(data: dict[str, Any], key_id: str, key_path: str | Path) -> dict[str, Any]:
    return {
        "schema": ENVELOPE_SCHEMA,
        "algorithm": "Ed25519",
        "key_id": key_id,
        "data": data,
        "signature_b64": sign_canonical(data, key_path),
    }


# --------------------------- registry path model ---------------------------
#
# A ledger is a content-addressed second delivery channel.  It is deliberately
# *not* a live statement endpoint and it can be written offline: it models a
# registry that fully closed on its closure date but whose already-ledgered
# evidence stays readable.  Ordering is represented by an append index, not by
# a wall clock, so a closed registry can still accept an issuance that was
# committed earlier by a party who was offline at closure time.

def ledger_state(entries: Iterable[dict[str, Any]]) -> dict[str, Any]:
    entries = list(entries)
    return {
        "event_count": len(entries),
        "commitment_head": entries[-1]["commitment"] if entries else "GENESIS",
        "events": entries,
    }


def registry_path(facts: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Validate a ledger event list and return the ordered event path.

    Each event must carry ``index``, ``kind`` and ``commitment``.  The index
    must be contiguous from 0.  Commitments may be any stable strings; the
    builder derives them by hashing the corresponding receipt envelope.
    """
    facts = list(facts)
    path: list[dict[str, Any]] = []
    for pos, ev in enumerate(facts):
        if not isinstance(ev, dict):
            raise ValueError(f"ledger event {pos} is not an object")
        if ev.get("index") != pos:
            raise ValueError(f"ledger event {pos} has index {ev.get('index')!r}")
        if not ev.get("commitment"):
            raise ValueError(f"ledger event {pos} has no commitment")
        path.append({
            "index": pos,
            "kind": ev.get("kind"),
            "commitment": ev["commitment"],
            "ref": ev.get("ref"),
            "at": ev.get("at"),
            "summary": ev.get("summary"),
        })
    return path


def latest_event(facts: Iterable[dict[str, Any]], *kinds: str) -> dict[str, Any] | None:
    chosen = None
    for ev in facts:
        if not kinds or ev.get("kind") in kinds:
            chosen = ev
    return chosen


def has_event(facts: Iterable[dict[str, Any]], grant_id: str, kind: str) -> bool:
    for ev in facts:
        if ev.get("kind") == kind and ev.get("ref") == grant_id:
            return True
    return False
