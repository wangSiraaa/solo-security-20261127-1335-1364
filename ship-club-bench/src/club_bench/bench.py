"""Offline identification logic on the untrusted test-bench side.

The bench has no geometry engine and no access to the mounted assembly's true
identifier.  It receives only signed receipts, calibrated per-channel
tolerances, and a reference library captured before the current challenge.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Iterable

from .fixture import verify_signature
from .rationals import frac


class ReceiptError(ValueError):
    """Raised when a receipt cannot establish the requested identity fact."""


@dataclass(frozen=True)
class IdentityResult:
    mount_id: str
    status: str
    candidate_ids: tuple[str, ...]
    decisive_nonce: str | None


class ReceiptJournal:
    """Append-only verifier and audit journal for fixture receipts."""

    def __init__(self, fixture_id: str, fixture_key: bytes):
        self.fixture_id = fixture_id
        self._key = fixture_key
        self.identity_receipts: list[dict] = []
        self.rejected: list[tuple[dict, str]] = []
        self.other_receipts: list[dict] = []

    def accept(self, receipt: dict, expected_session_id: str) -> dict:
        if receipt.get("fixture_id") != self.fixture_id:
            raise ReceiptError("receipt came from a different fixture")
        if not verify_signature(self._key, receipt):
            raise ReceiptError("signature does not cover receipt payload")
        if receipt.get("session_id") != expected_session_id:
            raise ReceiptError("receipt belongs to another session/challenge")
        return receipt

    def record_identity(
        self, receipt: dict, expected_session_id: str, mount_id: str
    ) -> dict:
        try:
            self.accept(receipt, expected_session_id)
            if receipt.get("receipt_type") != "identity_observation":
                raise ReceiptError("not an identity observation receipt")
            if receipt.get("mount_id") != mount_id:
                raise ReceiptError("receipt belongs to another mounting/clamp")
            if any(
                existing["nonce"] == receipt["nonce"]
                and existing["mount_id"] == receipt["mount_id"]
                for existing in self.identity_receipts
            ):
                raise ReceiptError(
                    "receipt has already been recorded for this mounting"
                )
        except ReceiptError as exc:
            self.rejected.append((receipt, str(exc)))
            raise
        self.identity_receipts.append(receipt)
        return receipt

    def record_other(self, receipt: dict, expected_session_id: str) -> dict:
        self.accept(receipt, expected_session_id)
        self.other_receipts.append(receipt)
        return receipt


def _within_tolerance(actual: str, reference: str, tolerance: str) -> bool:
    return abs(frac(actual) - frac(reference)) <= frac(tolerance)


def _matches_reference(
    observation: dict, reference: dict, tolerance: dict[str, str]
) -> bool:
    if observation["sensor_direction"] != reference["sensor_direction"]:
        return False
    if observation["actual_attitude"] != reference["actual_attitude"]:
        return False
    actual = observation["readings"]
    expected = reference["readings"]
    return all(
        channel in actual
        and _within_tolerance(
            actual[channel], expected[channel], tolerance[channel]
        )
        for channel in tolerance
    )


def distinguish(
    reference_library: dict[str, list[dict]],
    tolerance: dict[str, str],
    sensor_direction: str = "forward-key",
) -> dict[frozenset[str], tuple[str, ...]]:
    """Partition catalog assemblies into observation-equivalence classes.

    Equal readings for some attitudes are legal.  Two assemblies are only in
    different classes when at least one suite attitude separates them.
    """
    ids = tuple(reference_library)
    classes: list[list[str]] = []
    for assembly_id in ids:
        refs = [
            r
            for r in reference_library[assembly_id]
            if r["sensor_direction"] == sensor_direction
        ]
        placed = False
        for group in classes:
            representative = [
                r
                for r in reference_library[group[0]]
                if r["sensor_direction"] == sensor_direction
            ]
            if all(
                _matches_reference(obs, ref, tolerance)
                for obs, ref in zip(representative, refs)
            ):
                group.append(assembly_id)
                placed = True
                break
        if not placed:
            classes.append([assembly_id])
    return {frozenset(group): tuple(group) for group in classes}


def identify(
    journal: ReceiptJournal,
    mount_id: str,
    observations: list[dict],
    reference_library: dict[str, list[dict]],
    expected_session_id: str,
    tolerance: dict[str, str],
    candidate_ids: tuple[str, ...] | None = None,
) -> IdentityResult:
    if not observations:
        raise ReceiptError("no observations supplied for mounting")
    for receipt in observations:
        journal.record_identity(receipt, expected_session_id, mount_id)

    candidates = tuple(reference_library) if candidate_ids is None else tuple(candidate_ids)
    decisive_nonce: str | None = None
    for observation in observations:
        still_possible = tuple(
            assembly_id
            for assembly_id in candidates
            if any(
                _matches_reference(observation, ref, tolerance)
                for ref in reference_library.get(assembly_id, ())
            )
        )
        if not still_possible:
            raise ReceiptError(
                f"mounting {mount_id}: no catalog assembly matches signed readings"
            )
        if len(still_possible) == 1 and len(candidates) != 1:
            decisive_nonce = observation["nonce"]
        candidates = still_possible

    status = "identified" if len(candidates) == 1 else "pending_distinction"
    return IdentityResult(
        mount_id=mount_id,
        status=status,
        candidate_ids=candidates,
        decisive_nonce=decisive_nonce,
    )
