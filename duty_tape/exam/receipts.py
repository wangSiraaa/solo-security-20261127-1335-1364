"""Sealed terminal receipts and take-away material packets.

A *terminal receipt* is the evidence a candidate hands over after actually
working the recovery terminal.  It carries the query input, the answer the
mounted catalog produced (or a structured failure), the exact active catalog
digests, and the recovery ledger tip at issue time, all under the trusted
sealer.  The grading desk therefore needs no live terminal: it verifies the
seal and re-checks every claimed digest against the journal.

A *release packet* is used only under the open-walkthrough contract.  It lists
the real fault materials handed to an admitted candidate so an external judge
on an independent terminal can rebuild the same scenario.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Sequence

from ..canonical import canonical_bytes, sha256_bytes
from ..receiver import RecoveryTerminal
from ..sealer import TestSealer

RECEIPT_SCHEMA = "duty-tape.exam.query-receipt/v1"
PACKET_SCHEMA = "duty-tape.exam.release-packet/v1"


def sealed_query_receipt(
    terminal: RecoveryTerminal,
    *,
    exam_id: str,
    query_kind: str,
    query_input: Dict[str, Any],
    result: Dict[str, Any],
    status: str,
    error: str | None = None,
) -> Dict[str, Any]:
    """Issue a sealed receipt for one terminal query operation."""
    chain = terminal.verify_history()
    active = terminal.current_manifest().get("artifacts", {})
    payload = {
        "schema": RECEIPT_SCHEMA,
        "exam_id": exam_id,
        "query_kind": query_kind,
        "query_input": query_input,
        "status": status,
        "result": result,
        "error": error,
        "active_digests": {kind: entry["digest"] for kind, entry in active.items()},
        "ledger_tip": chain["tip"],
        "ledger_events": chain["events"],
        "issued_at": terminal.clock(),
    }
    return terminal.sealer.seal(payload)


def person_query_receipt(
    terminal: RecoveryTerminal,
    *,
    exam_id: str,
    identifier: str,
    date: str | None,
) -> Dict[str, Any]:
    """Run a ``person`` query on the real catalog and seal whatever it returns."""
    from ..query import QueryError, QueryEndpoint, TableUnavailable

    endpoint = QueryEndpoint(terminal.root, terminal=terminal)
    query_input = {"identifier": identifier, "date": date}
    try:
        result = endpoint.person(identifier, date)
        return sealed_query_receipt(
            terminal,
            exam_id=exam_id,
            query_kind="person",
            query_input=query_input,
            result=result,
            status="ok",
        )
    except (TableUnavailable, QueryError) as e:
        return sealed_query_receipt(
            terminal,
            exam_id=exam_id,
            query_kind="person",
            query_input=query_input,
            result={},
            status="unavailable",
            error=str(e),
        )


def locker_query_receipt(
    terminal: RecoveryTerminal,
    *,
    exam_id: str,
    locker_id: str,
) -> Dict[str, Any]:
    """Run a locker-number query and seal either the answer or the failure."""
    from ..query import QueryError, QueryEndpoint, TableUnavailable

    endpoint = QueryEndpoint(terminal.root, terminal=terminal)
    query_input = {"locker_id": locker_id}
    try:
        result = endpoint.locker_number(locker_id)
        return sealed_query_receipt(
            terminal,
            exam_id=exam_id,
            query_kind="locker",
            query_input=query_input,
            result=result,
            status="ok",
        )
    except (TableUnavailable, QueryError) as e:
        return sealed_query_receipt(
            terminal,
            exam_id=exam_id,
            query_kind="locker",
            query_input=query_input,
            result={},
            status="unavailable",
            error=str(e),
        )


@dataclass(frozen=True)
class ReleasedMaterial:
    label: str
    tape_path: str
    sha256: str
    artifact_digests: List[str]


def build_release_packet(
    sealer: TestSealer,
    *,
    exam_id: str,
    contract_mode: str,
    candidate: str,
    materials: Sequence[ReleasedMaterial],
    issued_at: str,
) -> Dict[str, Any]:
    """Seal the manifest of real fault materials given to a candidate."""
    material_list = [
        {
            "label": m.label,
            "tape_path": m.tape_path,
            "sha256": m.sha256,
            "artifact_digests": list(m.artifact_digests),
        }
        for m in materials
    ]
    packet = {
        "schema": PACKET_SCHEMA,
        "exam_id": exam_id,
        "contract_mode": contract_mode,
        "candidate": candidate,
        "issued_at": issued_at,
        "materials": material_list,
    }
    packet["packet_digest"] = sha256_bytes(canonical_bytes(packet))
    return sealer.seal(packet)


def material_file_sha256(path: str | Path) -> str:
    return sha256_bytes(Path(path).read_bytes())
