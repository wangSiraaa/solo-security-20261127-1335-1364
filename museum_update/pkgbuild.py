"""Publisher-side helper: build an approved package directory.

The controller only ever *verifies* packages; this module is the fictional
publisher's side used by scripts, tests and demos to produce approved
packages with different component sets, orders and generations.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List

from .security import canonical_json, set_digest, sha256_bytes, sha256_file

DEFAULT_NOTE = "Fictional publisher approval. Digests, not filenames alone, authorize bytes."


def build_approved_package(
    root: str | Path,
    *,
    files: Dict[str, bytes],
    components: List[dict],
    order_id: str,
    generation: int,
    note: str = DEFAULT_NOTE,
) -> Path:
    """Write payload files, manifest.json and approval.json into ``root``.

    ``files`` maps payload-relative paths to bytes; ``components`` is the
    approved companion list (each entry needs name/path, role optional).
    """
    root = Path(root)
    payload = root / "files"
    for rel_path, data in files.items():
        path = payload / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    file_digests = {rel_path: sha256_bytes(data) for rel_path, data in files.items()}
    manifest = {
        "schema": "museum-update-manifest/v1",
        "order_id": order_id,
        "generation": generation,
        "payload_root": "files",
        "components": components,
        "files": file_digests,
    }
    manifest_path = root / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    component_set = [
        {
            "name": c["name"],
            "path": c["path"],
            "role": c.get("role", "companion"),
            "digest": file_digests[c["path"]],
        }
        for c in components
    ]
    approval = {
        "schema": "museum-update-approval/v1",
        "order_id": order_id,
        "generation": generation,
        "manifest_digest": sha256_file(manifest_path),
        "file_digests": file_digests,
        "components": components,
        "component_set_digest": sha256_bytes(canonical_json(component_set)),
        "approved_set_digest": set_digest(file_digests),
        "note": note,
    }
    (root / "approval.json").write_text(
        json.dumps(approval, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return root
