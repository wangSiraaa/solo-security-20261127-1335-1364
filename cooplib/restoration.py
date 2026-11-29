"""Preservation-vault, segment-provenance, and single-page restoration cases.

This module builds the "display case" evidence family that the exercise asks
for:

* a three-page manuscript (甲稿 ``jia-v1``) handed to the preservation vault
  with a cooperative whole-item receipt;
* a *sealed segment register* that fixes, at sealing time, each page's
  protected locator, digest, edition, and provenance;
* an *entrusted recovery set* naming exactly which spare pieces may be used to
  repair that edition (this is what a whole-item receipt alone cannot show);
* an issuance-side *spare basis*, an on-site *spare stock* snapshot, a damage
  report, and a *repair record*;
* retrieval records and optional stock-rotation events.

The second manuscript (乙稿 ``yi-v1``) is byte-identical to 甲稿 except for one
line on page 2.  It is deliberately packaged the same way (same filenames,
same envelope schema), so any accidental or malicious substitution of the
"same-named but later reflowed" page must be caught at the segment layer rather
than waved through by a whole-item digest.

Every variant is a self-contained ZIP whose ``manifest.json`` names a
``restoration`` claim.  ``verify_restoration.py`` is copied into each bundle so
a stranger can recompute the conclusion from the counter materials alone.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from .common import (
    BUNDLE_DIR,
    DELIVERABLES,
    TRUST_DIR,
    sha256_bytes,
    sha256_file,
    write_json,
)
from .scenario import (
    artifact_entry,
    private_key,
    put_artifact,
    write_manifest,
    zip_bundle,
)

# ------------------------------- material ----------------------------------

ZHAN_P1 = """\
展柜录·卷一（虚构）

第一章　设柜

县学旧藏法书名画，岁久散佚。今设展柜一，以存乡邦文献。
"""

ZHAN_P2_A = """\
第二章　题签

旧题签一行，墨色微昏，其字作「推」。
"""

ZHAN_P2_B = """\
第二章　题签

旧题签一行，墨色微昏，其字作「敲」。
"""

ZHAN_P3 = """\
第三章　存记

柜成于乙巳之春，凡三页，页各有识。
"""

PAGE_FILES = ["page-01.txt", "page-02.txt", "page-03.txt"]

JIA_PAGES = [ZHAN_P1, ZHAN_P2_A, ZHAN_P3]      # 甲稿: 推
YI_PAGES = [ZHAN_P1, ZHAN_P2_B, ZHAN_P3]       # 乙稿: 敲 (only page 2 differs)

EDITION_JIA = "jia-v1"
EDITION_YI = "yi-v1"
MANUSCRIPT_ID = "ZHAN-GUI-LU"

# Sealing / service times (kept comfortably inside each authority's window).
RECEIPT_AT = "2025-04-01T10:05:00Z"
SEAL_AT = "2025-04-01T10:10:00Z"
SET_AT = "2025-04-01T10:20:00Z"
REPAIR_AT = "2025-09-15T09:00:00Z"
ROTATION_AT = "2025-09-01T08:00:00Z"
REFRESHED_SET_AT = "2025-09-02T08:00:00Z"
REPAIR2_AT = "2025-10-05T09:00:00Z"
RETRIEVAL_AT = "2025-09-15T11:00:00Z"

# Locators for the sealed manuscript pages (protected position list).
PAGE_LOCATORS = ["VAULT-CAB1-SHELF2-P1", "VAULT-CAB1-SHELF2-P2", "VAULT-CAB1-SHELF2-P3"]
PAGE_ALT_LOCATORS = ["VAULT-CAB1-SHELF4-P1", "VAULT-CAB1-SHELF4-P2", "VAULT-CAB1-SHELF4-P3"]

SPARE_A2 = "SP-JIA-P2-01"
SPARE_A3 = "SP-JIA-P3-01"
SPARE_B2 = "SP-YI-P2-01"
SPARE_LATER = "SP-LATER-P2-99"
SPARE_RACK_A2 = "SPARE-RACK-1"
SPARE_RACK_A3 = "SPARE-RACK-3"
SPARE_RACK_A3_ROTATED = "SPARE-RACK-9"


def whole_digest(pages: list[str]) -> str:
    """Canonical whole-item digest: concatenate page bytes in order, then SHA-256."""
    return sha256_bytes(b"".join(p.encode("utf-8") for p in pages))


def _page_digests(pages: list[str]) -> list[str]:
    return [sha256_bytes(p.encode("utf-8")) for p in pages]


def _install_bundle_files(bundle: Path) -> None:
    bundle.mkdir(parents=True, exist_ok=True)
    shutil.copytree(TRUST_DIR, bundle / "trust", dirs_exist_ok=True)
    shutil.copy2(DELIVERABLES / "policy.json", bundle / "policy.json")
    shutil.copy2(DELIVERABLES / "verify_restoration.py", bundle / "verify_restoration.py")
    (bundle / "verify_restoration.py").chmod(0o755)


def _write_delivered(bundle: Path, files: list[str]) -> None:
    out = bundle / "delivered"
    out.mkdir(parents=True, exist_ok=True)
    for name, text in zip(PAGE_FILES, files):
        (out / name).write_text(text, encoding="utf-8")


# ------------------------------- builders ----------------------------------

def _build_common(
    bundle: Path,
    *,
    delivered_files: list[str],
    declared_pages: list[str],
    edition: str = EDITION_JIA,
    materialize: bool = True,
) -> dict[str, str]:
    """Write whole-item receipt, capability, and (when sealed) segment layers.

    Returns a map of artifact-id -> envelope-file SHA-256.
    """
    hashes: dict[str, str] = {}
    jia_hashes = _page_digests(JIA_PAGES)
    full = whole_digest(JIA_PAGES)

    # 1. Cooperative whole-item receipt.  Provenance of the *assembled* item.
    _, h = put_artifact(bundle, "artifacts/01-whole-item-receipt.json", {
        "type": "whole-item-receipt",
        "receipt_id": f"WHOLE-{MANUSCRIPT_ID}-2025",
        "issued_at": RECEIPT_AT,
        "authority": "old-witness-2023",
        "manuscript_id": MANUSCRIPT_ID,
        "edition": edition,
        "page_count": 3,
        "whole_item_digest": full,
        "hash_algorithm": "sha-256",
        "whole_item_digested": True,
        "note": "Binds the assembled bytes only; it does not enumerate spare physical pieces.",
    }, "old-witness-2023")
    hashes["whole-item-receipt"] = h

    # 3. Extraction capability: only in-house legacy equipment may be used.
    _, h = put_artifact(bundle, "artifacts/03-extraction-capability.json", {
        "type": "extraction-capability",
        "as_of": SET_AT,
        "device": "in-house-legacy-reader-2019",
        "extractable_methods": [
            "byte-copy-from-sealed-spare",
            "sha256-recompute",
            "signature-verify",
        ],
        "not_extractable": ["re-render", "reflow", "re-paginate"],
    }, "vault-keeper-2026")
    hashes["extraction-capability"] = h

    if not materialize:
        return hashes

    # 2. Sealed segment register: protected locators + per-page provenance.
    _, h = put_artifact(bundle, "artifacts/02-segment-register.json", {
        "type": "sealed-segment-register",
        "register_id": f"SEG-{MANUSCRIPT_ID}-{edition}",
        "sealed_at": SEAL_AT,
        "sealer": "vault-keeper-2026",
        "manuscript_id": MANUSCRIPT_ID,
        "edition": edition,
        "whole_item_receipt": {"artifact_id": "whole-item-receipt",
                               "sha256": hashes["whole-item-receipt"]},
        "reconstruction": "concatenate page bytes in page_order, then SHA-256",
        "protected_locators": True,
        "page_order": [
            {
                "page_index": i,
                "filename": PAGE_FILES[i],
                "sha256": jia_hashes[i],
                "locator": PAGE_LOCATORS[i],
                "allowed_locators": [PAGE_LOCATORS[i], PAGE_ALT_LOCATORS[i]],
                "edition": edition,
                "provenance": "sealed from the exact whole item at deposit",
            }
            for i in range(3)
        ],
    }, "vault-keeper-2026")
    hashes["segment-register"] = h

    # 4. Entrusted recovery set: the only spares authorized for this edition.
    _, h = put_artifact(bundle, "artifacts/04-entrusted-recovery-set.json", {
        "type": "entrusted-recovery-set",
        "set_id": f"RECOVERY-{edition}",
        "issued_at": SET_AT,
        "issuer": "vault-keeper-2026",
        "edition": edition,
        "register": {"artifact_id": "segment-register",
                     "sha256": hashes["segment-register"]},
        "members": [
            {"spare_id": SPARE_A2, "page_index": 1, "page_sha256": jia_hashes[1],
             "locator": SPARE_RACK_A2, "allowed_locators": [SPARE_RACK_A2]},
            {"spare_id": SPARE_A3, "page_index": 2, "page_sha256": jia_hashes[2],
             "locator": SPARE_RACK_A3, "allowed_locators": [SPARE_RACK_A3]},
        ],
        "note": "A later-picked piece outside this list is not part of the entrusted set.",
    }, "vault-keeper-2026")
    hashes["entrusted-recovery-set"] = h

    # 5. Damage report.
    _, h = put_artifact(bundle, "artifacts/05-damage-report.json", {
        "type": "damage-report",
        "issued_at": REPAIR_AT,
        "reporter": "repair-bench-2026",
        "manuscript_id": MANUSCRIPT_ID,
        "edition": edition,
        "page_index": 1,
        "damaged_locator": PAGE_LOCATORS[1],
        "cause": "ordinary-medium-damage",
        "single_page": True,
    }, "repair-bench-2026")
    hashes["damage-report"] = h

    return hashes


def _write_delivery_manifest(
    bundle: Path,
    *,
    delivered_files: list[str],
    declared_pages: list[str],
) -> None:
    declared = _page_digests(declared_pages)
    write_json(bundle / "manifest-delivery.json", {
        "delivered_whole_item_digest": whole_digest(declared_pages),
        "delivered_pages": [
            {"page_index": i, "filename": PAGE_FILES[i], "sha256": declared[i]}
            for i in range(3)
        ],
    })


def build_zhan_case(variant: str) -> Path:
    """Build the single-repair display-case variants.

    variant in:
      ok, basis-b2, spare-withdrawn, reflowed-page, unentrusted-spare,
      rotation-stale-set, whole-item-only
    """
    bundle = BUNDLE_DIR / f"zhan-gui-{variant}"
    if bundle.exists():
        shutil.rmtree(bundle)
    _install_bundle_files(bundle)

    declared_pages = JIA_PAGES
    written_pages = list(JIA_PAGES)
    if variant == "reflowed-page":
        # Same filename / same packaging, but the physical page-02 is the 乙稿
        # reflow.  Labels still claim 甲二; only the bytes betray it.
        written_pages[1] = ZHAN_P2_B
    _write_delivered(bundle, written_pages)

    materialize = variant != "whole-item-only"
    hashes = _build_common(
        bundle,
        delivered_files=written_pages,
        declared_pages=declared_pages,
        edition=EDITION_JIA,
        materialize=materialize,
    )

    jia_h2 = _page_digests(JIA_PAGES)[1]
    jia_h3 = _page_digests(JIA_PAGES)[2]

    repair_members: list[dict[str, Any]] = []
    if materialize:
        # On-site spare stock (what is actually on the rack right now).
        stock_items = [
            {"spare_id": SPARE_A2, "page_index": 1, "page_sha256": jia_h2,
             "locator": SPARE_RACK_A2, "status": "on-rack", "edition": EDITION_JIA},
            {"spare_id": SPARE_A3, "page_index": 2, "page_sha256": jia_h3,
             "locator": SPARE_RACK_A3, "status": "on-rack", "edition": EDITION_JIA},
        ]
        if variant == "unentrusted-spare":
            stock_items.append({"spare_id": SPARE_LATER, "page_index": 1,
                                "page_sha256": jia_h2, "locator": "SPARE-RACK-B2",
                                "status": "on-rack", "edition": EDITION_JIA})
        if variant == "spare-withdrawn":
            stock_items[0] = {**stock_items[0], "status": "withdrawn"}

        # Issuance-side spare basis: normally 甲二.
        basis = {
            "type": "issuance-spare-basis",
            "issued_at": REPAIR_AT,
            "issuer": "repair-bench-2026",
            "manuscript_id": MANUSCRIPT_ID,
            "edition": EDITION_JIA,
            "page_index": 1,
            "spare_id": SPARE_A2,
            "page_sha256": jia_h2,
            "note": "Issuance side names which spare edition backs the repair.",
        }
        if variant == "basis-b2":
            # Issuance is told 乙二 is the basis; the physical on-site piece is
            # left untouched (still 甲二).  The two layers disagree.
            basis.update({
                "edition": EDITION_YI,
                "spare_id": SPARE_B2,
                "page_sha256": _page_digests(YI_PAGES)[1],
                "note": "Basis switched to 乙二 while the on-site spare stayed 甲二.",
            })

        used_spare = SPARE_A2
        used_spare_locator = SPARE_RACK_A2
        if variant == "unentrusted-spare":
            used_spare = SPARE_LATER
            used_spare_locator = "SPARE-RACK-B2"

        repair = {
            "type": "repair-record",
            "repair_id": f"REPAIR-{MANUSCRIPT_ID}-P2",
            "issued_at": REPAIR_AT,
            "technician": "repair-bench-2026",
            "manuscript_id": MANUSCRIPT_ID,
            "edition": EDITION_JIA,
            "page_index": 1,
            "damaged_locator": PAGE_LOCATORS[1],
            "used_spare_id": used_spare,
            "used_spare_sha256": jia_h2,
            "used_spare_locator": used_spare_locator,
            "method": "byte-copy-from-sealed-spare",
            "whole_item_receipt": {"artifact_id": "whole-item-receipt",
                                   "sha256": hashes["whole-item-receipt"]},
            "register": {"artifact_id": "segment-register",
                         "sha256": hashes["segment-register"]},
            "recovery_set": {"artifact_id": "entrusted-recovery-set",
                             "sha256": hashes["entrusted-recovery-set"]},
            "basis": {"artifact_id": "issuance-spare-basis", "sha256": ""},
            "damage_report": {"artifact_id": "damage-report",
                              "sha256": hashes["damage-report"]},
            "restored_whole_item_digest": whole_digest(JIA_PAGES),
            "result": "restored",
        }

        _, basis_hash = put_artifact(bundle, "artifacts/06-issuance-spare-basis.json",
                                     basis, "repair-bench-2026")
        hashes["issuance-spare-basis"] = basis_hash
        repair["basis"]["sha256"] = basis_hash

        _, stock_hash = put_artifact(bundle, "artifacts/07-on-site-spare-stock.json", {
            "type": "on-site-spare-stock",
            "as_of": REPAIR_AT,
            "issuer": "repair-bench-2026",
            "edition": EDITION_JIA,
            "items": stock_items,
        }, "repair-bench-2026")
        hashes["on-site-spare-stock"] = stock_hash

        _, repair_hash = put_artifact(bundle, "artifacts/08-repair-record.json",
                                      repair, "repair-bench-2026")
        hashes["repair-record"] = repair_hash
        repair_members.append(repair)

        # A stock rotation that relocates the 甲三 spare, after the set was
        # attested and before/around the repair.  The used spare here is 甲二,
        # so we additionally rotate 甲二 to illustrate a stale set when the
        # variant asks for it.
        rotation = None
        if variant == "rotation-stale-set":
            rotation = {
                "type": "stock-rotation",
                "issued_at": ROTATION_AT,
                "clerk": "inventory-clerk-2026",
                "edition": EDITION_JIA,
                "spare_id": SPARE_A2,
                "from_locator": SPARE_RACK_A2,
                "to_locator": "SPARE-RACK-7",
                "page_sha256": jia_h2,
                "note": "Physical relocation during the same stock rotation.",
            }
            put_artifact(bundle, "artifacts/09-stock-rotation.json", rotation,
                         "inventory-clerk-2026")

        # Retrieval: after consuming the preservation handover and reassembling
        # the item, an actual retrieval is performed and recorded.
        put_artifact(bundle, "artifacts/10-retrieval-record.json", {
            "type": "retrieval-record",
            "issued_at": RETRIEVAL_AT,
            "manuscript_id": MANUSCRIPT_ID,
            "edition": EDITION_JIA,
            "reassembled": True,
            "delivered_whole_item_digest": whole_digest(JIA_PAGES),
            "repair_record": {"artifact_id": "repair-record",
                              "sha256": repair_hash},
            "reader_acknowledged": True,
        }, "repair-bench-2026")

    _write_delivery_manifest(bundle, delivered_files=written_pages,
                             declared_pages=declared_pages)
    delivery = json.loads((bundle / "manifest-delivery.json").read_text(encoding="utf-8"))

    manifest = {
        "schema": "archive-coop-manifest/1",
        "case_id": f"ZHAN-GUI-{variant}",
        "title": "Preservation vault segment provenance and single-page repair",
        "claim": "restoration",
        "simulated": True,
        "manuscript_id": MANUSCRIPT_ID,
        "edition": EDITION_JIA,
        "policy": "policy.json",
        "trust_dir": "trust",
        "artifacts": [
            artifact_entry(aid, "artifacts/" + name)
            for aid, name in [
                ("whole-item-receipt", "01-whole-item-receipt.json"),
                ("segment-register", "02-segment-register.json"),
                ("extraction-capability", "03-extraction-capability.json"),
                ("entrusted-recovery-set", "04-entrusted-recovery-set.json"),
                ("damage-report", "05-damage-report.json"),
                ("issuance-spare-basis", "06-issuance-spare-basis.json"),
                ("on-site-spare-stock", "07-on-site-spare-stock.json"),
                ("repair-record", "08-repair-record.json"),
            ]
        ],
        "delivered_whole_item_digest": delivery["delivered_whole_item_digest"],
        "delivered_pages": delivery["delivered_pages"],
        "restoration_requirements": {"min_repairs": 1, "min_retrievals": 1},
    }
    if materialize:
        if variant == "rotation-stale-set":
            manifest["artifacts"].append(artifact_entry("stock-rotation", "artifacts/09-stock-rotation.json"))
        manifest["artifacts"].append(artifact_entry("retrieval-record", "artifacts/10-retrieval-record.json"))
    # Whole-item-only removes everything but the receipt and capability.
    if variant == "whole-item-only":
        manifest["artifacts"] = [
            e for e in manifest["artifacts"]
            if e["id"] in {"whole-item-receipt", "extraction-capability"}
        ]
    write_manifest(bundle, manifest)
    zip_bundle(bundle)
    return bundle


def build_two_repair_collection(variant: str = "ok") -> Path:
    """A collection: 3 physical retrievals and 2 separately-arriving page repairs.

    Page 2 is repaired first (甲二 spare).  A same-rotation relocates the 甲三
    spare.  Page 3 is then repaired; it must reference a recovery set refreshed
    *after* the rotation.  variant "stale-second" keeps the pre-rotation set for
    the second repair, which must fail re-verification while the whole-item
    proof stays valid.
    """
    bundle = BUNDLE_DIR / f"zhan-gui-two-repairs-{variant}"
    if bundle.exists():
        shutil.rmtree(bundle)
    _install_bundle_files(bundle)

    _write_delivered(bundle, JIA_PAGES)
    hashes = _build_common(bundle, delivered_files=JIA_PAGES,
                           declared_pages=JIA_PAGES, edition=EDITION_JIA)

    jia_h = _page_digests(JIA_PAGES)
    full = whole_digest(JIA_PAGES)

    # Extra recovery set covering 甲三 at its post-rotation locator.
    _, set2_hash = put_artifact(bundle, "artifacts/04b-entrusted-recovery-set-refreshed.json", {
        "type": "entrusted-recovery-set",
        "set_id": f"RECOVERY-{EDITION_JIA}-after-rotation",
        "issued_at": REFRESHED_SET_AT,
        "issuer": "vault-keeper-2026",
        "edition": EDITION_JIA,
        "register": {"artifact_id": "segment-register", "sha256": hashes["segment-register"]},
        "members": [
            {"spare_id": SPARE_A2, "page_index": 1, "page_sha256": jia_h[1],
             "locator": SPARE_RACK_A2, "allowed_locators": [SPARE_RACK_A2]},
            {"spare_id": SPARE_A3, "page_index": 2, "page_sha256": jia_h[2],
             "locator": SPARE_RACK_A3_ROTATED, "allowed_locators": [SPARE_RACK_A3_ROTATED]},
        ],
        "note": "Refreshed after the same-rotation inventory relocated 甲三.",
    }, "vault-keeper-2026")

    # Rotation relocates the 甲三 spare.
    put_artifact(bundle, "artifacts/09-stock-rotation.json", {
        "type": "stock-rotation",
        "issued_at": ROTATION_AT,
        "clerk": "inventory-clerk-2026",
        "edition": EDITION_JIA,
        "spare_id": SPARE_A3,
        "from_locator": SPARE_RACK_A3,
        "to_locator": SPARE_RACK_A3_ROTATED,
        "page_sha256": jia_h[2],
    }, "inventory-clerk-2026")

    # Stock snapshot after rotation.
    put_artifact(bundle, "artifacts/07-on-site-spare-stock.json", {
        "type": "on-site-spare-stock",
        "as_of": REPAIR2_AT,
        "issuer": "repair-bench-2026",
        "edition": EDITION_JIA,
        "items": [
            {"spare_id": SPARE_A2, "page_index": 1, "page_sha256": jia_h[1],
             "locator": SPARE_RACK_A2, "status": "on-rack", "edition": EDITION_JIA},
            {"spare_id": SPARE_A3, "page_index": 2, "page_sha256": jia_h[2],
             "locator": SPARE_RACK_A3_ROTATED, "status": "on-rack", "edition": EDITION_JIA},
        ],
    }, "repair-bench-2026")

    # Basis for each repair.
    _, basis1_hash = put_artifact(bundle, "artifacts/06-issuance-spare-basis.json", {
        "type": "issuance-spare-basis", "issued_at": REPAIR_AT,
        "issuer": "repair-bench-2026", "manuscript_id": MANUSCRIPT_ID,
        "edition": EDITION_JIA, "page_index": 1, "spare_id": SPARE_A2,
        "page_sha256": jia_h[1],
    }, "repair-bench-2026")
    _, basis2_hash = put_artifact(bundle, "artifacts/06b-issuance-spare-basis-2.json", {
        "type": "issuance-spare-basis", "issued_at": REPAIR2_AT,
        "issuer": "repair-bench-2026", "manuscript_id": MANUSCRIPT_ID,
        "edition": EDITION_JIA, "page_index": 2, "spare_id": SPARE_A3,
        "page_sha256": jia_h[2],
    }, "repair-bench-2026")

    repair1 = {
        "type": "repair-record", "repair_id": f"REPAIR-{MANUSCRIPT_ID}-P2-first",
        "issued_at": REPAIR_AT, "technician": "repair-bench-2026",
        "manuscript_id": MANUSCRIPT_ID, "edition": EDITION_JIA, "page_index": 1,
        "damaged_locator": PAGE_LOCATORS[1], "used_spare_id": SPARE_A2,
        "used_spare_sha256": jia_h[1], "used_spare_locator": SPARE_RACK_A2,
        "method": "byte-copy-from-sealed-spare",
        "whole_item_receipt": {"artifact_id": "whole-item-receipt", "sha256": hashes["whole-item-receipt"]},
        "register": {"artifact_id": "segment-register", "sha256": hashes["segment-register"]},
        "recovery_set": {"artifact_id": "entrusted-recovery-set", "sha256": hashes["entrusted-recovery-set"]},
        "basis": {"artifact_id": "issuance-spare-basis", "sha256": basis1_hash},
        "damage_report": {"artifact_id": "damage-report", "sha256": hashes["damage-report"]},
        "restored_whole_item_digest": full, "result": "restored",
    }
    _, r1_hash = put_artifact(bundle, "artifacts/08-repair-record.json", repair1, "repair-bench-2026")

    repair2 = {
        "type": "repair-record", "repair_id": f"REPAIR-{MANUSCRIPT_ID}-P3-second",
        "issued_at": REPAIR2_AT, "technician": "repair-bench-2026",
        "manuscript_id": MANUSCRIPT_ID, "edition": EDITION_JIA, "page_index": 2,
        "damaged_locator": PAGE_LOCATORS[2], "used_spare_id": SPARE_A3,
        "used_spare_sha256": jia_h[2], "used_spare_locator": SPARE_RACK_A3_ROTATED,
        "method": "byte-copy-from-sealed-spare",
        "whole_item_receipt": {"artifact_id": "whole-item-receipt", "sha256": hashes["whole-item-receipt"]},
        "register": {"artifact_id": "segment-register", "sha256": hashes["segment-register"]},
        "recovery_set": {"artifact_id": "entrusted-recovery-set-refreshed",
                         "sha256": set2_hash},
        "basis": {"artifact_id": "issuance-spare-basis-2", "sha256": basis2_hash},
        "damage_report": {"artifact_id": "damage-report", "sha256": hashes["damage-report"]},
        "restored_whole_item_digest": full, "result": "restored",
    }
    if variant == "stale-second":
        # Second repair still cites the pre-rotation set and the old locator.
        repair2["recovery_set"] = {"artifact_id": "entrusted-recovery-set",
                                   "sha256": hashes["entrusted-recovery-set"]}
        repair2["used_spare_locator"] = SPARE_RACK_A3
    _, r2_hash = put_artifact(bundle, "artifacts/08b-repair-record-2.json", repair2, "repair-bench-2026")

    # Three physical retrievals at distinct times.
    for n, t in enumerate(["2025-09-15T11:00:00Z", "2025-10-05T11:00:00Z", "2025-10-20T11:00:00Z"], 1):
        put_artifact(bundle, f"artifacts/1{n}-retrieval-record.json", {
            "type": "retrieval-record", "issued_at": t,
            "manuscript_id": MANUSCRIPT_ID, "edition": EDITION_JIA,
            "reassembled": True, "delivered_whole_item_digest": full,
            "retrieval_number": n, "reader_acknowledged": True,
        }, "repair-bench-2026")

    _write_delivery_manifest(bundle, delivered_files=JIA_PAGES, declared_pages=JIA_PAGES)
    delivery = json.loads((bundle / "manifest-delivery.json").read_text(encoding="utf-8"))
    write_manifest(bundle, {
        "schema": "archive-coop-manifest/1",
        "case_id": f"ZHAN-GUI-COLLECTION-two-repairs-{variant}",
        "title": "Collection with three retrievals and two single-page repairs",
        "claim": "restoration",
        "simulated": True,
        "manuscript_id": MANUSCRIPT_ID,
        "edition": EDITION_JIA,
        "policy": "policy.json",
        "trust_dir": "trust",
        "artifacts": [
            artifact_entry("whole-item-receipt", "artifacts/01-whole-item-receipt.json"),
            artifact_entry("segment-register", "artifacts/02-segment-register.json"),
            artifact_entry("extraction-capability", "artifacts/03-extraction-capability.json"),
            artifact_entry("entrusted-recovery-set", "artifacts/04-entrusted-recovery-set.json"),
            artifact_entry("entrusted-recovery-set-refreshed", "artifacts/04b-entrusted-recovery-set-refreshed.json"),
            artifact_entry("damage-report", "artifacts/05-damage-report.json"),
            artifact_entry("issuance-spare-basis", "artifacts/06-issuance-spare-basis.json"),
            artifact_entry("issuance-spare-basis-2", "artifacts/06b-issuance-spare-basis-2.json"),
            artifact_entry("on-site-spare-stock", "artifacts/07-on-site-spare-stock.json"),
            artifact_entry("repair-record", "artifacts/08-repair-record.json"),
            artifact_entry("repair-record-2", "artifacts/08b-repair-record-2.json"),
            artifact_entry("stock-rotation", "artifacts/09-stock-rotation.json"),
            artifact_entry("retrieval-record-1", "artifacts/11-retrieval-record.json"),
            artifact_entry("retrieval-record-2", "artifacts/12-retrieval-record.json"),
            artifact_entry("retrieval-record-3", "artifacts/13-retrieval-record.json"),
        ],
        "delivered_whole_item_digest": delivery["delivered_whole_item_digest"],
        "delivered_pages": delivery["delivered_pages"],
        "restoration_requirements": {"min_repairs": 2, "min_retrievals": 3},
    })
    zip_bundle(bundle)
    return bundle


def build_restoration_all() -> dict[str, Any]:
    variants = [
        "ok", "basis-b2", "spare-withdrawn", "reflowed-page",
        "unentrusted-spare", "rotation-stale-set", "whole-item-only",
    ]
    out: dict[str, Any] = {}
    for v in variants:
        out[f"zhan_gui_{v.replace('-', '_')}"] = build_zhan_case(v)
    out["zhan_gui_two_repairs_ok"] = build_two_repair_collection("ok")
    out["zhan_gui_two_repairs_stale_second"] = build_two_repair_collection("stale-second")
    return out
