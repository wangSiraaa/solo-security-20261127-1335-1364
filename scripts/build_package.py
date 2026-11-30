#!/usr/bin/env python3
"""Create the fictional generation-6 packages and approvals.

Three packages share generation 6 to model "same-generation replacement":

* ``packages/gen6``       — approved dispatch table v2: odd->P, even->P and Q.
* ``packages/gen6-fixed`` — same generation, corrected table: even->P only.
* ``packages/gen6-ou``    — same generation, P again routed to an outside room.

The dispatch table is bound into the approved set both as a listed payload
file and via ``approval.dispatch_graph_digest`` (a digest of its content).
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from museum_update.security import canonical_json, set_digest, sha256_bytes, sha256_file  # noqa: E402


def core_text(generation: int) -> bytes:
    return (
        f"Museum terminal core, generation {generation}\n"
        "secure dual-slot update agent\n"
        "field-operation-contract: field-ops-v6\n"
    ).encode("utf-8")


SELFTEST = (
    "simulated self-test descriptor\n"
    "checks=hash-tree,peripheral-probe,archive-service\n"
).encode("utf-8")

COMPANIONS = {
    "components/reader.pack": "gen6 reader component; approved companion\n".encode("utf-8"),
    "components/index.pack": "gen6 archive index component; approved companion\n".encode("utf-8"),
    "components/fonts.pack": "gen6 font component; approved companion\n".encode("utf-8"),
}

COMPONENT_SPECS = [
    {"name": "core", "path": "system/core.bin", "role": "system"},
    {"name": "selftest", "path": "system/selftest.bin", "role": "system"},
    {"name": "reader", "path": "components/reader.pack", "role": "companion"},
    {"name": "archive-index", "path": "components/index.pack", "role": "companion"},
    {"name": "fonts", "path": "components/fonts.pack", "role": "companion"},
]

DISPATCH_V2 = {
    "schema": "museum-dispatch-graph/v1",
    "buttons": {"SEND": {"id": "SEND", "to": ["PARITY"]}},
    "queues": [
        {"id": "PARITY", "mode": "parity", "even": ["P", "Q"], "odd": ["P"]},
    ],
    "trays": [
        {"id": "P", "room": "signing-room"},
        {"id": "Q", "room": "back-office"},
    ],
    "note": "虚构样例：6 代蓝票奇数份只去 P，偶数份去 P 和 Q。",
}

DISPATCH_FIXED = {
    "schema": "museum-dispatch-graph/v1",
    "buttons": {"SEND": {"id": "SEND", "to": ["PARITY"]}},
    "queues": [
        {"id": "PARITY", "mode": "parity", "even": ["P"], "odd": ["P"]},
    ],
    "trays": [
        {"id": "P", "room": "signing-room"},
        {"id": "Q", "room": "back-office"},
    ],
    "note": "虚构样例：同代更正，偶数份也只去 P。",
}

DISPATCH_OU = {
    "schema": "museum-dispatch-graph/v1",
    "buttons": {"SEND": {"id": "SEND", "to": ["PARITY"]}},
    "queues": [
        {"id": "PARITY", "mode": "parity", "even": ["P", "Q"], "odd": ["P"]},
    ],
    "trays": [
        {"id": "P", "room": "outsource"},
        {"id": "Q", "room": "back-office"},
    ],
    "note": "虚构样例：同一组件仅把 P 归外包室；任何正数份都会落 P。",
}

PACKAGES = [
    {"dir": "gen6", "order_id": "ORD-G6-001", "dispatch": DISPATCH_V2,
     "note": "Fictional approval. Dispatch table v2: odd->P, even->P and Q."},
    {"dir": "gen6-fixed", "order_id": "ORD-G6-002", "dispatch": DISPATCH_FIXED,
     "note": "Fictional approval. Same generation 6, corrected table: even->P only."},
    {"dir": "gen6-ou", "order_id": "ORD-G6-003", "dispatch": DISPATCH_OU,
     "note": "Fictional approval. Same generation 6, P routed to outsource room."},
]

GENERATION = 6


def build_one(spec: dict) -> Path:
    package = ROOT / "packages" / spec["dir"]
    payload = package / "files"

    files: dict[str, bytes] = {
        "system/core.bin": core_text(GENERATION),
        "system/selftest.bin": SELFTEST,
        **COMPANIONS,
    }
    for rel_path, data in files.items():
        path = payload / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    dispatch_bytes = json.dumps(spec["dispatch"], ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    dispatch_rel = "config/dispatch.json"
    dispatch_path = payload / dispatch_rel
    dispatch_path.parent.mkdir(parents=True, exist_ok=True)
    dispatch_path.write_bytes(dispatch_bytes)
    files[dispatch_rel] = dispatch_bytes

    file_digests = {
        rel_path: "sha256:" + hashlib.sha256(data).hexdigest()
        for rel_path, data in files.items()
    }
    manifest = {
        "schema": "museum-update-manifest/v1",
        "order_id": spec["order_id"],
        "generation": GENERATION,
        "payload_root": "files",
        "components": COMPONENT_SPECS,
        "files": file_digests,
        "dispatch_graph": {
            "path": dispatch_rel,
            "digest": sha256_bytes(dispatch_bytes),
        },
    }
    manifest_path = package / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    component_set = [
        {"name": c["name"], "path": c["path"], "role": c["role"], "digest": file_digests[c["path"]]}
        for c in COMPONENT_SPECS
    ]
    approval = {
        "schema": "museum-update-approval/v1",
        "order_id": spec["order_id"],
        "generation": GENERATION,
        "manifest_digest": sha256_file(manifest_path),
        "file_digests": file_digests,
        "components": COMPONENT_SPECS,
        "component_set_digest": sha256_bytes(canonical_json(component_set)),
        "approved_set_digest": set_digest(file_digests),
        "dispatch_graph_digest": sha256_bytes(dispatch_bytes),
        "note": spec["note"],
    }
    (package / "approval.json").write_text(
        json.dumps(approval, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return package


def main() -> int:
    for spec in PACKAGES:
        pkg = build_one(spec)
        print(f"built {pkg}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
