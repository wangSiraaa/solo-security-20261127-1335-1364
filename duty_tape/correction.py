"""Approved correction (errata) issuance and handoff documents.

The recovery terminal answers "which sealed generation is safe to mount".  A
formal duty paper goes one step further: a branch has signed for it, and the
issuing desk now wants to amend only the fields it owns.  This module builds
the signed *correction handoff* (交接件) that carries:

* the exact original artifact (provenance / 出件来由),
* the original meaning of every amended field (原义),
* the approved correction (已核准更正), and
* the applicable target branch/period/person (适用对象).

The issuer may amend only :data:`ISSUER_FIELDS`.  The on-site contact seat
(``contact_slot``) is branch-owned and is never accepted here.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from .protocol import verify_artifact
from .sealer import TestSealer

CORRECTION_SCHEMA = "duty-tape.correction/v1"

# Fields the issuing desk owns and may correct.
ISSUER_FIELDS = ("time", "locker_id")
# Fields only the branch on site may confirm; issuing corrections cannot touch.
BRANCH_FIELDS = ("contact_slot",)

TIME_FIELD = "time"
CONTACT_FIELD = "contact_slot"
LOCKER_FIELD = "locker_id"

# Canonical column order for a formal duty paper body.
PAPER_COLUMNS = [
    "date",
    "shift",
    "person_id",
    "name",
    "locker_id",
    "time",
    "contact_slot",
]


class CorrectionError(ValueError):
    pass


def parse_rows(body: str) -> List[Dict[str, str]]:
    """Parse a duty-paper CSV body into plain string rows."""
    import csv
    import io

    return [dict(row) for row in csv.DictReader(io.StringIO(body))]


def render_rows(rows: Sequence[Dict[str, str]]) -> str:
    """Render rows back to a canonical, newline-terminated CSV body."""
    import csv
    import io

    columns = list(PAPER_COLUMNS)
    extras = sorted({k for r in rows for k in r if k not in columns})
    columns.extend(extras)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({c: row.get(c, "") for c in columns})
    return buf.getvalue()


def normalize_time(value: str) -> str:
    """Normalise loose time spellings such as ``8``/``8点``/``8:0`` to HH:MM."""
    s = (value or "").strip()
    if not s:
        return s
    s = s.replace("点", ":").replace("时", ":")
    if ":" in s:
        hour, _, minute = s.partition(":")
        return f"{hour.strip().zfill(2)}:{minute.strip().zfill(2)}"
    return s.zfill(2) + ":00"


def canonical_value(field: str, value: str) -> str:
    if field == TIME_FIELD:
        return normalize_time(value)
    return (value or "").strip()


def _find_row(
    rows: Sequence[Dict[str, str]],
    period: str,
    person_id: str,
    shift: Optional[str],
) -> Dict[str, str]:
    matches = [
        r
        for r in rows
        if r.get("date") == period
        and r.get("person_id") == person_id
        and (shift is None or r.get("shift") == shift)
    ]
    if not matches:
        raise CorrectionError(
            f"no duty row for period={period!r} person={person_id!r} shift={shift!r}"
        )
    if len(matches) > 1:
        raise CorrectionError(
            f"ambiguous duty row for period={period!r} person={person_id!r}; "
            "specify shift"
        )
    return matches[0]


def build_correction(
    sealer: TestSealer,
    *,
    original_artifact: Dict[str, Any],
    change_id: str,
    period: str,
    person_id: str,
    field_values: Dict[str, str],
    evidence: str,
    issued_at: str,
    shift: Optional[str] = None,
    branch: Optional[str] = None,
    approved_external: Sequence[str] = (),
    lockers_artifact: Optional[Dict[str, Any]] = None,
    issuing_desk: str = "issuing-desk",
) -> Dict[str, Any]:
    """Build and seal an approved correction handoff.

    ``original_artifact`` must be a sealed duty paper.  The handoff pins its
    exact digest so a substantively different same-name paper cannot stand in.
    """
    verify_artifact(original_artifact, sealer)
    if original_artifact["header"]["kind"] != "duty":
        raise CorrectionError("correction can only reference a duty paper")
    if not change_id:
        raise CorrectionError("change_id is required")
    if not field_values:
        raise CorrectionError("at least one correction is required")

    invalid = [f for f in field_values if f not in ISSUER_FIELDS]
    if invalid:
        raise CorrectionError(
            "issuing desk may only correct "
            f"{', '.join(ISSUER_FIELDS)}; refused {', '.join(sorted(invalid))}"
        )

    rows = parse_rows(original_artifact["body"])
    row = _find_row(rows, period, person_id, shift)

    # Person/locker dependency: the row's locker id must exist in the pinned
    # locker table when one is supplied, and that table must be the exact
    # dependency the duty paper nailed down.
    dependencies = {
        d["kind"]: d for d in original_artifact["header"].get("dependencies", [])
    }
    if lockers_artifact is not None:
        verify_artifact(lockers_artifact, sealer)
        if lockers_artifact["header"]["kind"] != "lockers":
            raise CorrectionError("lockers_artifact is not a lockers table")
        locker_ids = {r.get("locker_id") for r in parse_rows(lockers_artifact["body"])}
        if row.get(LOCKER_FIELD) not in locker_ids:
            raise CorrectionError(
                f"row locker {row.get(LOCKER_FIELD)!r} is absent from the locker table"
            )
        pinned = dependencies.get("lockers")
        if pinned is not None and pinned["digest"] != lockers_artifact["digest"]:
            raise CorrectionError(
                "locker table does not match the duty paper's pinned dependency"
            )

    original_meaning = {
        field: canonical_value(field, row.get(field, "")) for field in field_values
    }
    corrected = {
        field: canonical_value(field, value) for field, value in field_values.items()
    }
    for field, value in corrected.items():
        if value == original_meaning[field]:
            raise CorrectionError(f"correction for {field!r} does not change its value")

    payload = {
        "schema": CORRECTION_SCHEMA,
        "change_id": change_id,
        "batch": original_artifact["header"]["batch"],
        "issuing_desk": issuing_desk,
        "issued_at": issued_at,
        "evidence": evidence,
        "original": {
            "artifact_id": original_artifact["artifact_id"],
            "digest": original_artifact["digest"],
            "generation": original_artifact["header"]["generation"],
            "batch": original_artifact["header"]["batch"],
        },
        "target": {
            "branch": branch,
            "period": period,
            "person_id": person_id,
            "shift": shift,
            "name": row.get("name"),
        },
        "original_meaning": original_meaning,
        "corrected": corrected,
        "approved_external": sorted(approved_external),
    }
    return sealer.seal(payload)


def verify_correction(handoff: Dict[str, Any], sealer: TestSealer) -> Dict[str, Any]:
    """Verify the sealer receipt and shape of a correction handoff."""
    payload = sealer.verify(handoff)
    if payload.get("schema") != CORRECTION_SCHEMA:
        raise CorrectionError("not a correction handoff")
    if not payload.get("change_id"):
        raise CorrectionError("correction handoff lacks change_id")
    if not payload.get("original", {}).get("digest"):
        raise CorrectionError("correction handoff lacks original provenance")
    corrected = payload.get("corrected", {})
    if not corrected:
        raise CorrectionError("correction handoff has no corrected fields")
    for field in corrected:
        if field not in ISSUER_FIELDS:
            raise CorrectionError(f"handoff tries to correct forbidden field {field!r}")
    return payload


def issue_correction(
    terminal: Any,
    *,
    change_id: str,
    period: str,
    person_id: str,
    field_values: Dict[str, str],
    evidence: str,
    issued_at: str,
    shift: Optional[str] = None,
    branch: Optional[str] = None,
    approved_external: Sequence[str] = (),
) -> Dict[str, Any]:
    """Convenience entry point over a live :class:`RecoveryTerminal`.

    It reads the *currently effective* duty paper from the mounted catalog,
    verifies it, and loads its exact pinned locker dependency before building
    the handoff.
    """
    manifest = terminal.current_manifest()
    entry = manifest.get("artifacts", {}).get("duty")
    if entry is None:
        raise CorrectionError("no effective duty paper is mounted")
    duty = terminal.get_artifact(entry["digest"])
    if duty is None:
        raise CorrectionError("effective duty paper is missing from the store")
    if duty["digest"] != entry["digest"]:
        raise CorrectionError("mounted duty entry does not match its artifact")

    lockers = None
    for dep in duty["header"].get("dependencies", []):
        if dep["kind"] == "lockers":
            lockers = terminal.get_artifact(dep["digest"])
    return build_correction(
        terminal.sealer,
        original_artifact=duty,
        change_id=change_id,
        period=period,
        person_id=person_id,
        field_values=field_values,
        evidence=evidence,
        issued_at=issued_at,
        shift=shift,
        branch=branch,
        approved_external=approved_external,
        lockers_artifact=lockers,
    )
