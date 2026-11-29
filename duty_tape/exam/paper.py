"""Examination papers and the independent invigilator's sealed envelope.

A paper describes the two faults that can present the same surface result
(no locker number can be served) but require different judgments:

``fault/contacts_missing``
    The contacts segment has not arrived, so even the independent
    abbreviation/person query is unavailable.

``fault/locker_dependency_missing``
    The contacts segment has been fully verified, but the duty table cannot be
    mounted because its exact-pinned locker dependency is absent.  Abbreviation
    queries work; locker-number queries do not.

The paper itself is reusable for a whole certification season, so under the
sealed contract it must stay inside the independent invigilator desk and never
be reconstructed for a candidate.  The envelope HMAC is the third-party seal a
remote judge can verify later; the journal records that the candidate's signed
prediction was accepted *before* the envelope was opened.
"""

from __future__ import annotations

from typing import Any, Dict, List

from ..canonical import canonical_bytes, sha256_bytes
from ..sealer import ReceiptError, TestSealer

PAPER_SCHEMA = "duty-tape.exam.paper/v1"
ENVELOPE_SCHEMA = "duty-tape.exam.sealed-envelope/v1"

FAULT_CONTACTS_MISSING = "fault/contacts_missing"
FAULT_LOCKER_DEPENDENCY_MISSING = "fault/locker_dependency_missing"
VALID_FAULTS = (FAULT_CONTACTS_MISSING, FAULT_LOCKER_DEPENDENCY_MISSING)

CONTRACT_SEALED = "sealed"
CONTRACT_OPEN_WALKTHROUGH = "open_walkthrough"
VALID_CONTRACTS = (CONTRACT_SEALED, CONTRACT_OPEN_WALKTHROUGH)

# The probe set every candidate is asked to judge against.
PROBE_ABBREVIATION = "abbreviation"
PROBE_PERSON = "person"
PROBE_LOCKER = "locker"
PROBES = (PROBE_ABBREVIATION, PROBE_PERSON, PROBE_LOCKER)


def build_paper(
    *,
    paper_id: str,
    season: str,
    fault: str,
    probe_identifier: str,
    probe_date: str | None,
    target_locker_id: str,
    expected_available: Dict[str, bool],
    notes: str = "",
) -> Dict[str, Any]:
    if fault not in VALID_FAULTS:
        raise ValueError(f"unknown fault: {fault}")
    for probe in PROBES:
        if probe not in expected_available:
            raise ValueError(f"paper must state expected availability of {probe}")
    body = {
        "schema": PAPER_SCHEMA,
        "paper_id": paper_id,
        "season": season,
        "fault": fault,
        "probe_identifier": probe_identifier,
        "probe_date": probe_date,
        "target_locker_id": target_locker_id,
        "expected_available": dict(sorted(expected_available.items())),
        "notes": notes,
    }
    body["paper_digest"] = sha256_bytes(canonical_bytes(body))
    return body


def seal_paper(sealer: TestSealer, paper: Dict[str, Any], *, sealed_at: str) -> Dict[str, Any]:
    """Close a paper into the independent invigilator's tamper-evident envelope."""
    if paper.get("schema") != PAPER_SCHEMA:
        raise ValueError("not an exam paper")
    envelope = {
        "schema": ENVELOPE_SCHEMA,
        "paper_digest": paper["paper_digest"],
        "paper_id": paper["paper_id"],
        "season": paper["season"],
        "fault": paper["fault"],
        "sealed_at": sealed_at,
    }
    return sealer.seal(envelope)


def open_envelope(
    sealer: TestSealer,
    paper: Dict[str, Any],
    envelope: Dict[str, Any],
) -> Dict[str, Any]:
    """Verify the third-party seal and that the envelope matches the paper."""
    try:
        payload = sealer.verify(envelope)
    except ReceiptError:
        raise
    if payload.get("schema") != ENVELOPE_SCHEMA:
        raise ReceiptError("not a sealed exam envelope")
    if payload.get("paper_digest") != paper.get("paper_digest"):
        raise ReceiptError("envelope seals a different paper digest")
    if payload.get("paper_id") != paper.get("paper_id"):
        raise ReceiptError("envelope paper id mismatch")
    if payload.get("fault") != paper.get("fault"):
        raise ReceiptError("envelope fault mismatch")
    return payload


def truth_for_fault(fault: str) -> Dict[str, bool]:
    """Machine truth about which probe queries are serviceable under each fault."""
    if fault == FAULT_CONTACTS_MISSING:
        # No new contacts segment; the duty pair is blocked as well.  Nothing
        # about the new contact can be answered.
        return {
            PROBE_ABBREVIATION: False,
            PROBE_PERSON: False,
            PROBE_LOCKER: False,
        }
    if fault == FAULT_LOCKER_DEPENDENCY_MISSING:
        # Independently mounted, fully verified contacts serve abbreviations;
        # the person endpoint keeps that part while the locker part is blocked.
        return {
            PROBE_ABBREVIATION: True,
            PROBE_PERSON: True,
            PROBE_LOCKER: False,
        }
    raise ValueError(f"unknown fault: {fault}")


def judgment_correct(
    fault: str,
    candidate_available: Dict[str, bool],
    probes: List[str] | None = None,
) -> Dict[str, Any]:
    """Compare a candidate's prediction with machine truth, probe by probe."""
    truth = truth_for_fault(fault)
    probes = probes or list(PROBES)
    per_probe = {}
    for probe in probes:
        if probe not in candidate_available:
            raise ValueError(f"candidate judgment is missing probe {probe!r}")
        per_probe[probe] = bool(candidate_available[probe]) == bool(truth[probe])
    return {
        "correct": all(per_probe.values()),
        "per_probe": per_probe,
        "truth": {probe: truth[probe] for probe in probes},
    }
