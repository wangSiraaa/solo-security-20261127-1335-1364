"""Club scenario orchestration used by the demo and end-to-end tests."""

from __future__ import annotations

import copy
from fractions import Fraction

from .bench import IdentityResult, ReceiptError, ReceiptJournal, distinguish, identify
from .fixture import Fixture, verify_signature
from .loading_desk import CargoBrief, seek_robust_commitments
from .model import build_catalog


STANDARD_SUITE = [
    (0, 1),
    (1, 8),
    (-1, 8),
]


def make_challenge(challenge_id: str) -> dict:
    return {
        "challenge_id": challenge_id,
        # One batch-able standard set of oblique attitudes.
        "attitudes": STANDARD_SUITE,
    }


def build_fixture(key: bytes = b"club-registry-fixture-key") -> Fixture:
    return Fixture("trusted-clamp-01", key, build_catalog())


def capture_reference_library(
    fixture: Fixture,
    challenge: dict,
    reference_session_id: str = "ref-2026-11",
    sensor_direction: str = "forward-key",
) -> dict[str, list[dict]]:
    catalog = build_catalog()
    return {
        assembly_id: fixture.reference_observation(
            reference_session_id=(
                f"{reference_session_id}-{sensor_direction}-{assembly_id}"
            ),
            challenge=challenge,
            mount_id=f"ref-{sensor_direction}-{assembly_id}",
            assembly_id=assembly_id,
            sensor_direction=sensor_direction,
        )
        for assembly_id in catalog
    }


def identify_mounting(
    fixture: Fixture,
    journal: ReceiptJournal,
    challenge: dict,
    reference_library: dict[str, list[dict]],
    session_id: str,
    mount_id: str,
    assembly_id: str,
    sensor_direction: str = "forward-key",
    socket_direction: str = "forward-key",
) -> tuple[IdentityResult, list[dict], str]:
    fixture.begin_session(session_id, challenge)
    token = fixture.mount(
        session_id,
        mount_id,
        assembly_id,
        sensor_direction=sensor_direction,
        socket_direction=socket_direction,
    )
    observations = fixture.observe_suite(session_id, token)
    result = identify(
        journal,
        mount_id,
        observations,
        reference_library,
        session_id,
        fixture.tolerance,
        candidate_ids=tuple(build_catalog()),
    )
    return result, observations, token


def splice_old_side(current_receipt: dict, old_receipt: dict) -> dict:
    tampered = copy.deepcopy(current_receipt)
    tampered["readings"]["left_draft"] = old_receipt["readings"]["left_draft"]
    # Signature is deliberately left stale to demonstrate atomicity.
    return tampered


def attempt_old_receipt(
    journal: ReceiptJournal,
    mount_id: str,
    current_session_id: str,
    old_receipt: dict,
) -> str:
    try:
        journal.record_identity(old_receipt, current_session_id, mount_id)
    except ReceiptError as exc:
        return str(exc)
    return "unexpectedly accepted"


def loading_scenario(
    fixture: Fixture,
    journal: ReceiptJournal,
    session_id: str,
    ambiguity_set: tuple[str, ...],
    brief: CargoBrief,
) -> list[dict]:
    commitments = seek_robust_commitments(
        fixture, session_id, ambiguity_set, brief
    )
    for receipt in commitments:
        journal.record_other(receipt, session_id)
    return commitments


def verify_reference_signatures(
    fixture_key: bytes, reference_library: dict[str, list[dict]]
) -> bool:
    return all(
        verify_signature(fixture_key, receipt)
        for receipts in reference_library.values()
        for receipt in receipts
    )


def equivalence_partition(
    reference_library: dict[str, list[dict]], tolerance: dict[str, str]
) -> list[tuple[str, ...]]:
    return [
        tuple(sorted(group))
        for group in distinguish(reference_library, tolerance).values()
    ]


def filter_reference_library(
    reference_library: dict[str, list[dict]], assembly_ids: tuple[str, ...]
) -> dict[str, list[dict]]:
    return {
        assembly_id: receipts
        for assembly_id, receipts in reference_library.items()
        if assembly_id in assembly_ids
    }
