#!/usr/bin/env python3
"""Build approved publisher packages plus physical shipping bags.

The transport witness story needs material that is independently approved:

* ``packages/gen6-main``      — main-machine whole package (ORD-G6-MAIN)
* ``packages/gen6-standby``   — standby-machine package (ORD-G6-STANDBY)
* ``packages/gen6-spareslot`` — independently approved spare-slot pack
                                 (ORD-G6-SPARESLOT)
* ``packages/gen6``           — the original controller package, left intact

Each package is a normal publisher package and therefore passes the existing
``verify_package`` digest approval.  Physical bags under
``staging/<consignment>/<bag>`` carry only the approved file subset for their
role; the shipping desk re-verifies those bytes against the approval while
sealing a consignment.

Both main and standby assembly rules require the same single chassis bag
(role ``chassis``); the other roles fit only one package each.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from museum_update.security import canonical_json, set_digest, sha256_bytes, sha256_file  # noqa: E402

PACKAGES_ROOT = ROOT / "packages"
STAGING_ROOT = ROOT / "staging"


def _write(payload_root: Path, files: Dict[str, bytes]) -> Dict[str, str]:
    digests: Dict[str, str] = {}
    for rel, data in files.items():
        path = payload_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        digests[rel] = "sha256:" + hashlib.sha256(data).hexdigest()
    return digests


def build_package(
    name: str,
    *,
    order_id: str,
    generation: int,
    files: Dict[str, bytes],
    components: List[Dict[str, str]],
    note: str,
) -> Path:
    pkg = PACKAGES_ROOT / name
    payload = pkg / "files"
    if pkg.exists():
        import shutil

        shutil.rmtree(pkg)
    file_digests = _write(payload, files)
    manifest = {
        "schema": "museum-update-manifest/v1",
        "order_id": order_id,
        "generation": generation,
        "payload_root": "files",
        "components": components,
        "files": file_digests,
    }
    manifest_path = pkg / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    component_set = [
        {"name": c["name"], "path": c["path"], "role": c["role"], "digest": file_digests[c["path"]]}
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
    (pkg / "approval.json").write_text(
        json.dumps(approval, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return pkg


def build_bag(staging_consignment: str, bag_id: str, package_name: str, files: List[str]) -> Path:
    source_pkg = PACKAGES_ROOT / package_name / "files"
    target = STAGING_ROOT / staging_consignment / bag_id
    if target.exists():
        import shutil

        shutil.rmtree(target)
    for rel in files:
        src = source_pkg / rel
        dst = target / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())
    return target


# -- package contents ------------------------------------------------------- #

CHASSIS_FILES: Dict[str, bytes] = {
    "system/core.bin": (
        "Museum terminal core, generation 6 (shared chassis)\n"
        "secure dual-slot update agent\n"
        "field-operation-contract: field-ops-v6\n"
    ).encode("utf-8"),
    "system/selftest.bin": (
        "simulated self-test descriptor\n"
        "checks=hash-tree,peripheral-probe,archive-service\n"
    ).encode("utf-8"),
}

MAIN_ONLY: Dict[str, bytes] = {
    "components/main-console.pack": "gen6 main-machine console companion; approved\n".encode("utf-8"),
}
STANDBY_ONLY: Dict[str, bytes] = {
    "components/standby-io.pack": "gen6 standby-machine IO companion; approved\n".encode("utf-8"),
}
SPARESLOT_FILES: Dict[str, bytes] = {
    "components/spareslot.pack": "gen6 independently approved spare-slot companion\n".encode("utf-8"),
}

# Friday-A boxes and the healthy trip use two generic extra bags.
GENERIC_BAG_C: Dict[str, bytes] = {
    "components/reader.pack": "gen6 reader component; approved companion\n".encode("utf-8"),
}
GENERIC_BAG_D: Dict[str, bytes] = {
    "components/index.pack": "gen6 archive index component; approved companion\n".encode("utf-8"),
}


def _components(files: Dict[str, bytes]) -> List[Dict[str, str]]:
    comps = []
    for rel in sorted(files):
            name = Path(rel).stem
            role = "system" if rel.startswith("system/") else "companion"
            comps.append({"name": name, "path": rel, "role": role})
    return comps


def main() -> int:
    main_pkg = build_package(
        "gen6-main",
        order_id="ORD-G6-MAIN",
        generation=6,
        files={**CHASSIS_FILES, **MAIN_ONLY},
        components=_components({**CHASSIS_FILES, **MAIN_ONLY}),
        note="主机整包批准：底盘 + 主机专用袋。",
    )
    standby_pkg = build_package(
        "gen6-standby",
        order_id="ORD-G6-STANDBY",
        generation=6,
        files={**CHASSIS_FILES, **STANDBY_ONLY},
        components=_components({**CHASSIS_FILES, **STANDBY_ONLY}),
        note="备用机包批准：同一底盘 + 备用机专用袋。",
    )
    spareslot_pkg = build_package(
        "gen6-spareslot",
        order_id="ORD-G6-SPARESLOT",
        generation=6,
        files={**CHASSIS_FILES, **SPARESLOT_FILES},
        components=_components({**CHASSIS_FILES, **SPARESLOT_FILES}),
        note="独立批准的备用槽包：底盘 + 备用槽专用袋。",
    )

    # Physical bags for the split-capable three-bag trip (one vehicle,
    # three real inner bags; one chassis only).
    build_bag("trip-split", "BAG-CHASSIS", "gen6-main", list(CHASSIS_FILES))
    build_bag("trip-split", "BAG-MAIN", "gen6-main", list(MAIN_ONLY))
    build_bag("trip-split", "BAG-STANDBY", "gen6-standby", list(STANDBY_ONLY))

    # Friday A: whole-box trip with four bags.
    build_bag("friday-a", "BAG-A1", "gen6-main", list(CHASSIS_FILES))
    build_bag("friday-a", "BAG-A2", "gen6-main", list(MAIN_ONLY))
    build_bag("friday-a", "BAG-A3", "gen6-standby", list(STANDBY_ONLY))
    build_bag("friday-a", "BAG-A4", "gen6-spareslot", list(SPARESLOT_FILES))

    # Friday B: split route, three bags; the intact subset (chassis + spare
    # slot bag) exactly forms the independently approved spare-slot pack.
    build_bag("friday-b", "BAG-B1", "gen6-spareslot", list(CHASSIS_FILES))
    build_bag("friday-b", "BAG-B2", "gen6-spareslot", list(SPARESLOT_FILES))
    build_bag("friday-b", "BAG-B3", "gen6-standby", list(STANDBY_ONLY))

    # Healthy control trip: route and material both compatible, fully intact.
    build_bag("healthy", "BAG-H1", "gen6-main", list(CHASSIS_FILES))
    build_bag("healthy", "BAG-H2", "gen6-main", list(MAIN_ONLY))
    build_bag("healthy", "BAG-H3", "gen6-standby", list(STANDBY_ONLY))
    build_bag("healthy", "BAG-H4", "gen6-spareslot", list(SPARESLOT_FILES))

    # Extra generic bags available for misc scenarios.
    build_bag("extras", "BAG-C", "gen6", list(GENERIC_BAG_C))
    build_bag("extras", "BAG-D", "gen6", list(GENERIC_BAG_D))

    for pkg in (main_pkg, standby_pkg, spareslot_pkg):
        print(f"built {pkg.relative_to(ROOT)}")
    print(f"staged physical bags under {STAGING_ROOT.relative_to(ROOT)}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
