#!/usr/bin/env python3
"""Create the fictional generation-6 publisher packages and approvals.

Three packages share the same generation number but differ in component bytes:

* ``packages/gen6``       -- the original package whose ``reader`` component is
  later recalled; this is the baseline the existing flows use.
* ``packages/gen6-recall`` -- a second ordinary package that passes normal
  package verification but whose ``reader`` bytes are the *recalled* digest.
* ``packages/gen6-clean``  -- an ordinary package whose ``reader`` bytes are
  the safe, un-recalled version.

Recall is keyed to bytes, so gen6 and gen6-recall can both be valid sixth
generation packages while only one reader digest is recalled.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from museum_update.security import canonical_json, set_digest, sha256_bytes, sha256_file  # noqa: E402


CORE = (
    "Museum terminal core, generation 6\n"
    "secure dual-slot update agent\n"
    "field-operation-contract: field-ops-v6\n"
).encode("utf-8")
SELFTEST = (
    "simulated self-test descriptor\n"
    "checks=hash-tree,peripheral-probe,archive-service\n"
).encode("utf-8")

# Safe reader bytes versus the recalled reader bytes.  They are deliberately
# different so a slot can be judged byte-by-byte, not generation-by-generation.
SAFE_READER = "gen6 reader component; approved companion\n".encode("utf-8")
RECALLED_READER = "gen6 reader component; recalled revision R7\n".encode("utf-8")

INDEX = "gen6 archive index component; approved companion\n".encode("utf-8")
FONTS = "gen6 font component; approved companion\n".encode("utf-8")

COMPONENTS = [
    {"name": "core", "path": "system/core.bin", "role": "system"},
    {"name": "selftest", "path": "system/selftest.bin", "role": "system"},
    {"name": "reader", "path": "components/reader.pack", "role": "companion"},
    {"name": "archive-index", "path": "components/index.pack", "role": "companion"},
    {"name": "fonts", "path": "components/fonts.pack", "role": "companion"},
]

PACKAGES = {
    "gen6": {
        "order_id": "ORD-G6-001",
        "reader": SAFE_READER,
        "note": "Original sixth-generation baseline package; its reader bytes are the safe revision.",
    },
    "gen6-recall": {
        "order_id": "ORD-G6-RECALL-R7",
        "reader": RECALLED_READER,
        "note": "Ordinary pass-verification sixth-generation package carrying the recalled reader.",
    },
    "gen6-clean": {
        "order_id": "ORD-G6-CLEAN",
        "reader": SAFE_READER,
        "note": "Ordinary pass-verification sixth-generation package with a safe reader revision.",
    },
}


def build(name: str, spec: dict) -> Path:
    package = ROOT / "packages" / name
    payload = package / "files"
    files = {
        "system/core.bin": CORE,
        "system/selftest.bin": SELFTEST,
        "components/reader.pack": spec["reader"],
        "components/index.pack": INDEX,
        "components/fonts.pack": FONTS,
    }
    for rel_path, data in files.items():
        path = payload / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    file_digests = {
        rel_path: "sha256:" + __import__("hashlib").sha256(data).hexdigest()
        for rel_path, data in files.items()
    }
    manifest = {
        "schema": "museum-update-manifest/v1",
        "order_id": spec["order_id"],
        "generation": 6,
        "payload_root": "files",
        "components": COMPONENTS,
        "files": file_digests,
    }
    manifest_path = package / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    component_set = [
        {"name": c["name"], "path": c["path"], "role": c["role"], "digest": file_digests[c["path"]]}
        for c in COMPONENTS
    ]
    approval = {
        "schema": "museum-update-approval/v1",
        "order_id": spec["order_id"],
        "generation": 6,
        "manifest_digest": sha256_file(manifest_path),
        "file_digests": file_digests,
        "components": COMPONENTS,
        "component_set_digest": sha256_bytes(canonical_json(component_set)),
        "approved_set_digest": set_digest(file_digests),
        "note": spec["note"],
    }
    (package / "approval.json").write_text(
        json.dumps(approval, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return package


def main() -> int:
    for name, spec in PACKAGES.items():
        build(name, spec)
        print(f"built packages/{name} with {len(PACKAGES[name]) and 5} files (order {spec['order_id']})")
    print(
        "reader digests: safe=",
        "sha256:" + __import__("hashlib").sha256(SAFE_READER).hexdigest(),
    )
    print(
        "reader digests: recalled=",
        "sha256:" + __import__("hashlib").sha256(RECALLED_READER).hexdigest(),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
