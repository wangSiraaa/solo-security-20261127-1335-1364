#!/usr/bin/env python3
"""Create the small fictional generation-6 publisher package and approvals."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from museum_update.pkgbuild import build_approved_package  # noqa: E402

PACKAGE = ROOT / "packages" / "gen6"

FILES: dict[str, bytes] = {
    "system/core.bin": (
        "Museum terminal core, generation 6\n"
        "secure dual-slot update agent\n"
        "field-operation-contract: field-ops-v6\n"
    ).encode("utf-8"),
    "system/selftest.bin": (
        "simulated self-test descriptor\n"
        "checks=hash-tree,peripheral-probe,archive-service\n"
    ).encode("utf-8"),
    "components/reader.pack": "gen6 reader component; approved companion\n".encode("utf-8"),
    "components/index.pack": "gen6 archive index component; approved companion\n".encode("utf-8"),
    "components/fonts.pack": "gen6 font component; approved companion\n".encode("utf-8"),
}

COMPONENTS = [
    {"name": "core", "path": "system/core.bin", "role": "system"},
    {"name": "selftest", "path": "system/selftest.bin", "role": "system"},
    {"name": "reader", "path": "components/reader.pack", "role": "companion"},
    {"name": "archive-index", "path": "components/index.pack", "role": "companion"},
    {"name": "fonts", "path": "components/fonts.pack", "role": "companion"},
]


def main() -> int:
    build_approved_package(
        PACKAGE,
        files=FILES,
        components=COMPONENTS,
        order_id="ORD-G6-001",
        generation=6,
    )
    print(f"built {PACKAGE} with {len(FILES)} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
