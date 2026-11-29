"""Versioned plate credentials (制版凭据) issued from sealed locks.

A credential is a *snapshot of one actual locked canvas plus its run
configuration*.  It is deliberately more than the final matrix: two package
revisions can print exactly the same pixels yet be different plate orders.  The
archive must therefore key on ``credential_id``/``version`` and never on matrix
equality alone.

The credential records, for the archive:

* the package revision (``package_hash``) and ``admission_id`` the plate came from;
* the run profile (font size / line width / mode) and the actual machine slice;
* the viewport the plate was printed into;
* the final matrix and its hash;
* a per-glyph classification (whole ``committed`` vs ``substituted``) at the
  exact position it was inked.

``version`` is assigned per *lineage* (package id + profile key).  Issuing a
revised package that happens to print identically yields a new version and a
distinct ``credential_id``; the earlier credential is explicitly ``supersedes``
linked.  Expiry is explicit and never automatic: an expired plate still backs
historical verification of already-enrolled prints but cannot stand for a fresh
print.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
import copy
import json

from .canonical import canonical_hash
from .errors import ExpiredCredentialError, StudioError


def _glyph_records(lock: dict[str, Any]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for glyph in lock["glyph_results"]:
        records.append(
            {
                "index": glyph["index"],
                "requested_char": glyph["requested_char"],
                "rendered_char": glyph["rendered_char"],
                "outcome": glyph["outcome"],
                "promised_whole": bool(glyph["promised_whole"]),
                "advance": glyph["advance"],
                "x": glyph["x"],
                "y": glyph["y"],
            }
        )
    return records


def _identity_from_lock(lock: dict[str, Any]) -> dict[str, Any]:
    canvas = lock["canvas"]
    profile = lock["profile"]
    return {
        "package_id": lock["package_id"],
        "package_hash": lock["package_hash"],
        "admission_id": lock["admission_id"],
        "profile": {
            "font_size": profile["font_size"],
            "line_width": profile["line_width"],
            "mode": profile["mode"],
            "profile_key": profile["profile_key"],
        },
        "machine": {
            "canvas_width": canvas["width"],
            "canvas_height": canvas["height"],
            "work_budget": profile.get("work_budget"),
            "cell_budget": profile.get("cell_budget"),
        },
        "matrix": canvas["matrix"],
        "glyphs": _glyph_records(lock),
    }


def _identity_from_plate(plate: dict[str, Any]) -> dict[str, Any]:
    return {
        "package_id": plate["package_id"],
        "package_hash": plate["package_hash"],
        "admission_id": plate["admission_id"],
        "profile": {
            "font_size": plate["profile"]["font_size"],
            "line_width": plate["profile"]["line_width"],
            "mode": plate["profile"]["mode"],
            "profile_key": plate["profile"]["profile_key"],
        },
        "machine": {
            "canvas_width": plate["machine"]["canvas_width"],
            "canvas_height": plate["machine"]["canvas_height"],
            "work_budget": plate["machine"]["work_budget"],
            "cell_budget": plate["machine"]["cell_budget"],
        },
        "matrix": plate["matrix"],
        "glyphs": plate["glyphs"],
    }


def credential_id_for(identity: dict[str, Any]) -> str:
    return "plt_" + canonical_hash(identity)[:24]


def lineage_for(identity: dict[str, Any]) -> str:
    return canonical_hash(
        {
            "package_id": identity["package_id"],
            "profile_key": identity["profile"]["profile_key"],
        }
    )


def plate_from_lock(
    lock: dict[str, Any],
    *,
    version: int,
    supersedes: str | None = None,
    issued_seq: int = 0,
    press_id: str | None = None,
) -> dict[str, Any]:
    identity = _identity_from_lock(lock)
    cid = credential_id_for(identity)
    matrix = identity["matrix"]
    glyphs = identity["glyphs"]
    whole = sum(1 for g in glyphs if g["promised_whole"])
    machine = identity["machine"]
    return {
        "kind": "plate_credential",
        "credential_id": cid,
        "lineage": lineage_for(identity),
        "version": version,
        "supersedes": supersedes,
        "issued_seq": issued_seq,
        "lock_id": lock.get("lock_id"),
        "package_id": identity["package_id"],
        "package_hash": identity["package_hash"],
        "admission_id": identity["admission_id"],
        "profile": identity["profile"],
        "machine": machine,
        "viewport": {
            "width": machine["canvas_width"],
            "height": machine["canvas_height"],
        },
        "matrix": matrix,
        "matrix_hash": canonical_hash(matrix),
        "filled_cells": sum(sum(row) for row in matrix),
        "glyphs": glyphs,
        "whole_count": whole,
        "substituted_count": len(glyphs) - whole,
        "all_whole": whole == len(glyphs),
        "press_id": press_id,
        "expired": False,
    }


def validate_plate(plate: dict[str, Any]) -> dict[str, Any]:
    """Recompute the identity hash and check the credential was not altered."""

    if not isinstance(plate, dict) or plate.get("kind") != "plate_credential":
        raise StudioError("not a plate credential")
    identity = _identity_from_plate(plate)
    expected = credential_id_for(identity)
    if expected != plate.get("credential_id"):
        raise StudioError(
            f"plate credential {plate.get('credential_id')} failed integrity check "
            f"(recomputed {expected})"
        )
    if canonical_hash(plate["matrix"]) != plate["matrix_hash"]:
        raise StudioError("plate matrix hash does not match stored matrix")
    return {
        "valid": True,
        "credential_id": plate["credential_id"],
        "version": plate["version"],
        "package_id": plate["package_id"],
        "package_hash": plate["package_hash"],
        "matrix_hash": plate["matrix_hash"],
        "viewport": plate["viewport"],
        "whole_count": plate["whole_count"],
        "substituted_count": plate["substituted_count"],
        "expired": bool(plate.get("expired", False)),
    }


def require_usable(plate: dict[str, Any]) -> None:
    """Raise if this plate may no longer stand for a *fresh* print."""

    validate_plate(plate)
    if plate.get("expired"):
        raise ExpiredCredentialError(
            f"plate credential {plate['credential_id']} (v{plate['version']}) is expired; "
            "it may back historical verification but cannot stand for a new print"
        )


class PlateLedger:
    """Assign versions per lineage and persist issued credentials."""

    def __init__(self, store_dir: str | Path | None = None):
        self.store_dir = Path(store_dir) if store_dir is not None else None
        self._plates: dict[str, dict[str, Any]] = {}
        self._lineages: dict[str, list[str]] = {}
        self._seq = 0
        if self.store_dir is not None:
            self.store_dir.mkdir(parents=True, exist_ok=True)
            self._path = self.store_dir / "plates.json"
            if self._path.exists():
                self._load()
        else:
            self._path = None

    # ---------- persistence ----------

    def _load(self) -> None:
        assert self._path is not None
        state = json.loads(self._path.read_text(encoding="utf-8"))
        self._plates = state.get("plates", {})
        self._lineages = state.get("lineages", {})
        self._seq = state.get("seq", 0)

    def _persist(self) -> None:
        if self._path is None:
            return
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(
                {"seq": self._seq, "lineages": self._lineages, "plates": self._plates},
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        tmp.replace(self._path)

    # ---------- issuance ----------

    def issue(self, lock: dict[str, Any], *, press_id: str | None = None) -> dict[str, Any]:
        identity = _identity_from_lock(lock)
        cid = credential_id_for(identity)
        existing = self._plates.get(cid)
        if existing is not None:
            # Identical plate (same revision, profile, machine and pixels).
            return copy.deepcopy(existing)

        lineage = lineage_for(identity)
        prior = self._lineages.get(lineage, [])
        version = max((self._plates[pid]["version"] for pid in prior), default=0) + 1
        supersedes = self._plates[prior[-1]]["credential_id"] if prior else None

        self._seq += 1
        plate = plate_from_lock(
            lock,
            version=version,
            supersedes=supersedes,
            issued_seq=self._seq,
            press_id=press_id,
        )
        self._plates[cid] = plate
        self._lineages.setdefault(lineage, []).append(cid)
        self._persist()
        return copy.deepcopy(plate)

    def get(self, credential_id: str) -> dict[str, Any]:
        plate = self._plates.get(credential_id)
        if plate is None:
            raise StudioError(f"unknown plate credential {credential_id!r}")
        return copy.deepcopy(plate)

    def list(self) -> list[dict[str, Any]]:
        rows = [
            {
                "credential_id": p["credential_id"],
                "version": p["version"],
                "package_id": p["package_id"],
                "matrix_hash": p["matrix_hash"],
                "viewport": p["viewport"],
                "whole_count": p["whole_count"],
                "substituted_count": p["substituted_count"],
                "expired": bool(p.get("expired")),
            }
            for p in self._plates.values()
        ]
        rows.sort(key=lambda r: (r["package_id"], r["version"]))
        return rows

    def expire(self, credential_id: str) -> dict[str, Any]:
        plate = self._plates.get(credential_id)
        if plate is None:
            raise StudioError(f"unknown plate credential {credential_id!r}")
        plate["expired"] = True
        self._persist()
        return copy.deepcopy(plate)

    def verify(self, credential_id: str, *, matrix: list[list[int]] | None = None) -> dict[str, Any]:
        plate = self.get(credential_id)
        result = validate_plate(plate)
        if matrix is not None:
            if canonical_hash(matrix) != plate["matrix_hash"]:
                raise StudioError("provided matrix does not match the credential plate")
            result["matrix_matches"] = True
        return result
