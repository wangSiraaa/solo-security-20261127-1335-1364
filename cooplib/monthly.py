"""Scoped trust-correction exercise: a monthly journal deposited at two stations.

The story implemented here:

* ``YUEKAN-QIXI`` is a monthly journal registered before the 12th of the month.
* It was lodged, separately, at station A and station B (two independent seats).
* Station A made an independent receipt on the 6th; station B on the 9th.  Either
  one is enough under the receiving library's registration policy, so a single
  later "scope correction" that strikes one work interval leaves the other.
* Corrections arrive as signed *gazettes* that name one seat and one work-date
  interval.  A gazette never voids every receipt of an institution merely by
  institution name.
* Independence is a property of the *basis*, not the source count: a later
  transcription that merely depends on station A's 6th receipt collapses onto
  that same basis and adds nothing.
* The fixed pre-trip package may be either (a) raw historical copies or (b) a
  currently qualified review seat's signed basis detail.  The receiving policy
  accepts both.

The verifier evaluates these under the ``scoped-redundant-witness`` claim; this
module only builds the signed artifacts and the negative variants.
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from .common import (
    BUNDLE_DIR,
    READER_DIR,
    sha256_file,
    write_signed_json,
)
from .scenario import (
    GAZETTE,
    GAZETTE_DIR,
    RECEIVING,
    REVIEW_SEAT,
    STATION_A,
    STATION_B,
    YUEKAN_CLASS,
    YUEKAN_ID,
    artifact_entry,
    install_common_bundle_files,
    private_key,
    put_artifact,
    write_manifest,
    zip_bundle,
)

YUEKAN_TEXT = """\
栖霞月刊·第一号（虚构）

一、县东十二里栖霞渡，春水初涨，舟人言旧碑半没。
二、西岗烽燧故址，父老指其处，土阜犹存。
三、治平寺壁残墨，与故纸所录山川道里多合，因录以备考。

编者识。
"""

YUEKAN_DIGEST_REFERENCE_DATE = "2025-06-12T00:00:00Z"


def _digest() -> str:
    # The reader originals directory holds the canonical bytes; write once.
    READER_DIR.mkdir(parents=True, exist_ok=True)
    p = READER_DIR / "YUEKAN-QIXI-v1.txt"
    p.write_text(YUEKAN_TEXT, encoding="utf-8")
    return sha256_file(p)


# ------------------------------- authorities -------------------------------

def _station_receipt(bundle: Path, rel: str, aid: str, *, seat: str,
                     work_date: str, issued_at: str, digest: str,
                     receipt_id: str) -> str:
    data = {
        "type": "station-receipt",
        "receipt_id": receipt_id,
        "seat": seat,
        "work_date": work_date,
        "issued_at": issued_at,
        "manuscript_id": YUEKAN_ID,
        "manuscript_class": YUEKAN_CLASS,
        "edition": "v1",
        "whole_item_digested": True,
        "hash_algorithm": "sha-256",
        "digest": digest,
        "simulated_public_receipt": True,
    }
    _, h = put_artifact(bundle, rel, data, seat)
    return h


def _deposit_record(bundle: Path, digest: str, *, rel: str = "artifacts/09-deposit-identity.json") -> str:
    data = {
        "type": "deposit-record",
        "deposit_id": "DEPOSIT-YUEKAN-2025-06",
        "issued_at": "2025-06-02T08:00:00Z",
        "owner_key": "owner-qixia",
        "manuscript_id": YUEKAN_ID,
        "manuscript_class": YUEKAN_CLASS,
        "edition": "v1",
        "digest": digest,
        "deposit_identity": "owner-qixia/registered-correspondent",
        "deposits": [
            {"station": STATION_A, "deposited_at": "2025-06-02T08:10:00Z"},
            {"station": STATION_B, "deposited_at": "2025-06-03T09:00:00Z"},
        ],
    }
    _, h = put_artifact(bundle, rel, data, "owner-qixia")
    return h


def _base_manifest(case_id: str, *, material_form: str, form: str,
                   digest: str, artifacts: list[dict[str, Any]],
                   basis_detail_id: str | None = None) -> dict[str, Any]:
    manifest: dict[str, Any] = {
        "schema": "archive-coop-manifest/1",
        "case_id": case_id,
        "title": "Monthly journal with scoped trust corrections",
        "claim": "scoped-redundant-witness",
        "cutoff": YUEKAN_DIGEST_REFERENCE_DATE,
        "simulated": True,
        "manuscript_id": YUEKAN_ID,
        "manuscript_class": YUEKAN_CLASS,
        "material_form": material_form,
        "registration_policy": {
            "registration_reference": YUEKAN_DIGEST_REFERENCE_DATE,
            "accepts_material_forms": ["raw-copies", "review-basis-detail"],
            "min_independent_bases": 2,
            "require_continuity_after_single_interval_strike": True,
            "accepted_gazette_publishers": [GAZETTE],
            "accepted_authorities": [RECEIVING],
            "accepted_review_seats": [REVIEW_SEAT],
        },
        "custody_summary": {
            "owner": "may retain the original; lodged identical bytes separately at stations A and B",
            "journal": "the fixed pre-trip package carries either raw historical copies or a signed basis detail",
            "foreign_reader": "feeds arriving gazettes into a separately opened verification process",
        },
        "original": {
            "path": "originals/YUEKAN-QIXI-v1.txt",
            "required": True,
            "sha256": digest,
            "manuscript_id": YUEKAN_ID,
            "edition": "v1",
        },
        "policy": "policy.json",
        "trust_dir": "trust",
        "artifacts": artifacts,
        "basis_detail": basis_detail_id,
    }
    return manifest


def _install_original(bundle: Path) -> str:
    rel = "originals/YUEKAN-QIXI-v1.txt"
    p = bundle / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(YUEKAN_TEXT, encoding="utf-8")
    return sha256_file(p)


# --------------------------------- gazettes --------------------------------

def build_gazettes() -> dict[str, Path]:
    GAZETTE_DIR.mkdir(parents=True, exist_ok=True)
    out: dict[str, Path] = {}

    def gazette(name: str, *, gid: str, published_at: str, seat: str,
                wf: str, wt: str, reason: str, mentioned: str) -> Path:
        path = GAZETTE_DIR / name
        write_signed_json(path, {
            "type": "scope-correction-gazette",
            "gazette_id": gid,
            "published_at": published_at,
            "corrects": {
                "seat": seat,
                "work_date_from": wf,
                "work_date_to": wt,
                "reason": reason,
            },
            # The institution is mentioned for human readers, but the binding
            # scope is only the (seat, work_date interval) above.
            "institution_mentioned": mentioned,
            "independent_check_basis": (
                "Published register reconciliation; the correction is scoped to the "
                "named seat and the named work-date interval only."
            ),
        }, GAZETTE, private_key(GAZETTE))
        out[name] = path
        return path

    gazette("gaz-a6-strike.json", gid="GAZ-2026-0901-A6",
            published_at="2026-09-01T06:00:00Z", seat=STATION_A,
            wf="2025-06-06", wt="2025-06-06",
            reason="Station A's 6 June work interval is withdrawn as a basis.",
            mentioned=STATION_A)
    gazette("gaz-b9-strike.json", gid="GAZ-2026-0902-B9",
            published_at="2026-09-02T06:00:00Z", seat=STATION_B,
            wf="2025-06-09", wt="2025-06-09",
            reason="Station B's 9 June work interval is withdrawn as a basis.",
            mentioned=STATION_B)
    # Third, unrelated correction used for the third on-site check.  It mentions
    # station A again but scopes a May interval, so no June basis is struck.
    gazette("gaz-a-may-strike.json", gid="GAZ-2026-0903-A5",
            published_at="2026-09-03T06:00:00Z", seat=STATION_A,
            wf="2025-05-01", wt="2025-05-31",
            reason="Station A's May work interval is withdrawn with no June effect.",
            mentioned=STATION_A)
    return out


def build_receiving_cancellation() -> Path:
    GAZETTE_DIR.mkdir(parents=True, exist_ok=True)
    path = GAZETTE_DIR / "receiving-cancels-b-monthly.json"
    write_signed_json(path, {
        "type": "receiving-scope-cancellation",
        "cancellation_id": "RX-2026-CANCEL-B-MONTHLY",
        "issued_at": "2026-09-04T07:00:00Z",
        "scope": {
            "seats": [STATION_B],
            "manuscript_classes": [YUEKAN_CLASS],
        },
        "reason": ("The receiving library withdraws station B's qualification "
                   "for this class of monthly journal only; station B's other "
                   "classes and other seats are unaffected."),
    }, RECEIVING, private_key(RECEIVING))
    return path


# --------------------------------- bundles ---------------------------------

def _new_bundle(name: str) -> Path:
    bundle = BUNDLE_DIR / name
    if bundle.exists():
        shutil.rmtree(bundle)
    install_common_bundle_files(bundle)
    return bundle


def build_dual_source() -> Path:
    """Raw historical copies: A on the 6th and B on the 9th, both independent."""
    bundle = _new_bundle("yuekan-dual-source")
    digest = _install_original(bundle)
    a_hash = _station_receipt(bundle, "artifacts/01-station-a-06.json", "station-a-06",
                              seat=STATION_A, work_date="2025-06-06",
                              issued_at="2025-06-06T10:00:00Z", digest=digest,
                              receipt_id="RC-A-2025-06-06")
    b_hash = _station_receipt(bundle, "artifacts/02-station-b-09.json", "station-b-09",
                              seat=STATION_B, work_date="2025-06-09",
                              issued_at="2025-06-09T11:00:00Z", digest=digest,
                              receipt_id="RC-B-2025-06-09")
    _deposit_record(bundle, digest)
    manifest = _base_manifest(
        "YUEKAN-dual-source-raw-copies", material_form="raw-copies", form="dual",
        digest=digest,
        artifacts=[
            artifact_entry("station-a-06", "artifacts/01-station-a-06.json"),
            artifact_entry("station-b-09", "artifacts/02-station-b-09.json"),
            artifact_entry("deposit", "artifacts/09-deposit-identity.json"),
        ],
    )
    manifest["source_hashes"] = {"station-a-06": a_hash, "station-b-09": b_hash}
    write_manifest(bundle, manifest)
    zip_bundle(bundle)
    return bundle


def build_date_scoped() -> Path:
    """Two station-A receipts on different dates: a name-only strike must not void both."""
    bundle = _new_bundle("yuekan-date-scoped")
    digest = _install_original(bundle)
    _station_receipt(bundle, "artifacts/01-station-a-06.json", "station-a-06",
                     seat=STATION_A, work_date="2025-06-06",
                     issued_at="2025-06-06T10:00:00Z", digest=digest,
                     receipt_id="RC-A-2025-06-06")
    _station_receipt(bundle, "artifacts/02-station-a-10.json", "station-a-10",
                     seat=STATION_A, work_date="2025-06-10",
                     issued_at="2025-06-10T10:00:00Z", digest=digest,
                     receipt_id="RC-A-2025-06-10")
    _deposit_record(bundle, digest)
    manifest = _base_manifest(
        "YUEKAN-date-scoped-same-institution", material_form="raw-copies", form="date-scoped",
        digest=digest,
        artifacts=[
            artifact_entry("station-a-06", "artifacts/01-station-a-06.json"),
            artifact_entry("station-a-10", "artifacts/02-station-a-10.json"),
            artifact_entry("deposit", "artifacts/09-deposit-identity.json"),
        ],
    )
    write_manifest(bundle, manifest)
    zip_bundle(bundle)
    return bundle


def build_transcript_dependent() -> Path:
    """B's independent receipt replaced by a transcription that depends on A's 6th."""
    bundle = _new_bundle("yuekan-transcript-dependent")
    digest = _install_original(bundle)
    a_hash = _station_receipt(bundle, "artifacts/01-station-a-06.json", "station-a-06",
                              seat=STATION_A, work_date="2025-06-06",
                              issued_at="2025-06-06T10:00:00Z", digest=digest,
                              receipt_id="RC-A-2025-06-06")
    # The transcription claims to be station B's independent receipt on the 9th,
    # but its basis is station A's 6th receipt, so it is not independent.
    transcript_rel = "artifacts/02-transcript-b-09.json"
    put_artifact(bundle, transcript_rel, {
        "type": "transcript",
        "transcript_id": "TX-B-2025-06-09",
        "seat": STATION_B,
        "work_date": "2025-06-09",
        "issued_at": "2025-06-20T10:00:00Z",
        "manuscript_id": YUEKAN_ID,
        "manuscript_class": YUEKAN_CLASS,
        "edition": "v1",
        "digest": digest,
        "hash_algorithm": "sha-256",
        "derived_from": {"artifact_id": "station-a-06", "sha256": a_hash},
        "note": ("Later transcription prepared from station A's 6 June receipt; "
                 "it is not an independent station B observation."),
    }, STATION_B)
    _deposit_record(bundle, digest)
    manifest = _base_manifest(
        "YUEKAN-transcript-collapses-to-a6", material_form="raw-copies", form="transcript",
        digest=digest,
        artifacts=[
            artifact_entry("station-a-06", "artifacts/01-station-a-06.json"),
            artifact_entry("transcript-b-09", "artifacts/02-transcript-b-09.json"),
            artifact_entry("deposit", "artifacts/09-deposit-identity.json"),
        ],
    )
    write_manifest(bundle, manifest)
    zip_bundle(bundle)
    return bundle


def build_cancel_and_strike() -> Path:
    """Dual source, but the receiving library cancels B (class-scoped) and a
    gazette strikes A on the 6th, so no admissible basis remains."""
    bundle = _new_bundle("yuekan-cancel-and-strike")
    digest = _install_original(bundle)
    _station_receipt(bundle, "artifacts/01-station-a-06.json", "station-a-06",
                     seat=STATION_A, work_date="2025-06-06",
                     issued_at="2025-06-06T10:00:00Z", digest=digest,
                     receipt_id="RC-A-2025-06-06")
    _station_receipt(bundle, "artifacts/02-station-b-09.json", "station-b-09",
                     seat=STATION_B, work_date="2025-06-09",
                     issued_at="2025-06-09T11:00:00Z", digest=digest,
                     receipt_id="RC-B-2025-06-09")
    _deposit_record(bundle, digest)
    manifest = _base_manifest(
        "YUEKAN-cancel-and-strike-no-basis", material_form="raw-copies", form="cancel",
        digest=digest,
        artifacts=[
            artifact_entry("station-a-06", "artifacts/01-station-a-06.json"),
            artifact_entry("station-b-09", "artifacts/02-station-b-09.json"),
            artifact_entry("deposit", "artifacts/09-deposit-identity.json"),
        ],
    )
    write_manifest(bundle, manifest)
    zip_bundle(bundle)
    return bundle


def build_basis_detail() -> Path:
    """Material form 2: a currently qualified review seat's signed basis detail.

    The raw station receipts are intentionally not shipped; the review seat's
    signed, source-by-source detail is the material instead.  The detail still
    names two distinct bases (A-6 and B-9)."""
    bundle = _new_bundle("yuekan-basis-detail")
    digest = _install_original(bundle)
    rel = "artifacts/05-review-basis-detail.json"
    put_artifact(bundle, rel, {
        "type": "review-basis-detail",
        "detail_id": "RBD-YUEKAN-2025-06",
        "reviewed_at": "2026-08-30T09:00:00Z",
        "review_seat": REVIEW_SEAT,
        "manuscript_id": YUEKAN_ID,
        "manuscript_class": YUEKAN_CLASS,
        "edition": "v1",
        "digest": digest,
        "hash_algorithm": "sha-256",
        "sources": [
            {
                "basis_id": "A-2025-06-06",
                "seat": STATION_A,
                "work_date": "2025-06-06",
                "digest": digest,
                "independent": True,
                "verdict": "admit",
            },
            {
                "basis_id": "B-2025-06-09",
                "seat": STATION_B,
                "work_date": "2025-06-09",
                "digest": digest,
                "independent": True,
                "verdict": "admit",
            },
        ],
        "statement": ("The review seat re-examined each source separately and "
                      "records two independent bases; this detail stands in for "
                      "raw historical copies under the receiving policy."),
    }, REVIEW_SEAT)
    _deposit_record(bundle, digest)
    manifest = _base_manifest(
        "YUEKAN-review-basis-detail-form", material_form="review-basis-detail",
        form="detail", digest=digest,
        artifacts=[
            artifact_entry("basis-detail", rel),
            artifact_entry("deposit", "artifacts/09-deposit-identity.json"),
        ],
        basis_detail_id="basis-detail",
    )
    write_manifest(bundle, manifest)
    zip_bundle(bundle)
    return bundle


def build_preflight_qualified_only() -> Path:
    """Only a pre-trip 'qualified' label; no history, no basis detail => insufficient."""
    bundle = _new_bundle("yuekan-preflight-qualified-only")
    digest = _install_original(bundle)
    rel = "artifacts/01-preflight-qualification.json"
    put_artifact(bundle, rel, {
        "type": "preflight-qualification",
        "qualification_id": "PREFLIGHT-YUEKAN-QUALIFIED",
        "issued_at": "2026-08-31T09:00:00Z",
        "manuscript_id": YUEKAN_ID,
        "manuscript_class": YUEKAN_CLASS,
        "edition": "v1",
        "digest": digest,
        "label": "qualified",
        "statement": ("Pre-trip paperwork says 'qualified'; it carries no historical "
                      "basis and cannot itself issue a passing letter."),
    }, REVIEW_SEAT)
    manifest = _base_manifest(
        "YUEKAN-preflight-label-only", material_form="raw-copies", form="label",
        digest=digest,
        artifacts=[artifact_entry("preflight-qualification", rel)],
    )
    # A bare label declares a material form it does not actually supply.
    write_manifest(bundle, manifest)
    zip_bundle(bundle)
    return bundle


def build_all_monthly() -> dict[str, Path]:
    # Publish the canonical reader copy once, so the stranger/foreign process
    # can bring its own bytes to bind the surviving basis.
    _digest()
    gazettes = build_gazettes()
    cancellation = build_receiving_cancellation()
    bundles = {
        "yuekan_dual_source": build_dual_source(),
        "yuekan_date_scoped": build_date_scoped(),
        "yuekan_transcript_dependent": build_transcript_dependent(),
        "yuekan_cancel_and_strike": build_cancel_and_strike(),
        "yuekan_basis_detail": build_basis_detail(),
        "yuekan_preflight_qualified_only": build_preflight_qualified_only(),
    }
    bundles.update({f"gazette_{k}": v for k, v in gazettes.items()})
    bundles["receiving_cancellation"] = cancellation
    return bundles
