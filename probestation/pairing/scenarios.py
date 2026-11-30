"""Worked dual-station shifts: build, verify, pair, and release.

These constructors are the pairing analogue of the main package's
``scenarios.py``: disposable keys and a fresh shift nonce, two signed station
records, independently reviewable fixture timing signals, and the exact
decision each downstream step must reach.

The headline small shift (the task's worked numbers):

* north reads at local times 10, 14, 18;
* south holds real readings at 12, 16 and one explicit signed missing cell;
* with a verifiable constant south-minus-north offset of +2, north 14 is the
  same event as south 16 and the missing cell belongs at the shift end;
* if the approved evidence only says the offset is -2 or +2, north 14 may
  meet south 12 or south 16 and must stay pending;
* a certain pair on a combination the receiver cannot view is still withheld.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from ..entities import ProbeRegistry
from .delivery import DeliveryPolicy, PairRequest
from .matching import Pairing, pair_shift
from .records import (
    NORTH,
    SOUTH,
    DualStationShift,
    JointMarkerFact,
    MissingCell,
    OffsetApproval,
    Sample,
    StationKeybook,
    build_station_record,
    approve_offset,
    sign_joint_marker,
    verify_dual_shift,
)

# Fixed narrative ids so tests and the demo can refer to rows directly.
N10, N14, N18 = "N-10", "N-14", "N-18"
S12, S16 = "S-12", "S-16"
SOUTH_GAP = "S-gap"
MARK_A, MARK_B = "MK-A", "MK-B"
COMBO_X = "FX-1"
FIXTURE = "fixture-F1"
SHIFT_ID = "shift-small"
NORTH_PROBE = "P-A1"
SOUTH_PROBE = "P-B2"
RECEIVER_ALLOWED = "receiver-x"
RECEIVER_RESTRICTED = "receiver-r"


# --------------------------------------------------------------------------
# Generic builder
# --------------------------------------------------------------------------
@dataclass
class BuiltShift:
    shift: DualStationShift
    keybook: StationKeybook
    registry: ProbeRegistry
    station_keys: Dict[str, bytes]
    fixture_key: bytes
    nonce: str


def _sample(
    station: str,
    sample_id: str,
    local_time: int,
    value: float,
    combo: str,
    probe_id: str,
    nonce: str,
    registry: Optional[ProbeRegistry],
    stale_nonce: Optional[str] = None,
) -> Sample:
    challenge = f"ch-{station}-{sample_id}"
    receipt = None
    if registry is not None:
        use_nonce = stale_nonce or nonce
        receipt = registry.probe(probe_id).answer(use_nonce, challenge)
    return Sample(station, sample_id, local_time, value, combo, probe_id, challenge, receipt)


def _missing(
    station: str,
    cell_id: str,
    probe_id: str,
    nonce: str,
    registry: Optional[ProbeRegistry],
    stale_nonce: Optional[str] = None,
) -> MissingCell:
    challenge = f"ch-{station}-{cell_id}"
    receipt = None
    if registry is not None:
        use_nonce = stale_nonce or nonce
        receipt = registry.probe(probe_id).answer(use_nonce, challenge)
    return MissingCell(station, cell_id, probe_id, challenge, receipt)


def build_shift(
    shift_id: str = SHIFT_ID,
    fixture_id: str = FIXTURE,
    nonce: Optional[str] = None,
    north_rows: Optional[Sequence[Tuple[str, int, float, str, str]]] = None,
    south_rows: Optional[Sequence[Tuple[str, int, float, str, str]]] = None,
    south_missing: Optional[Sequence[Tuple[str, str]]] = None,
    marker_times: Optional[Sequence[Tuple[str, int, int]]] = None,
    ref_window: Tuple[Tuple[int, int], Tuple[int, int]] = ((8, 20), (10, 22)),
    north_refs: Optional[Dict[str, int]] = None,
    south_refs: Optional[Dict[str, int]] = None,
    approvals: Sequence[OffsetApproval] = (),
    unconfirmed_markers: Sequence[str] = (),
    stale_probe: Optional[str] = None,
    registry: Optional[ProbeRegistry] = None,
    station_keys: Optional[Dict[str, bytes]] = None,
    fixture_key: Optional[bytes] = None,
) -> BuiltShift:
    """Assemble and sign a complete dual-station shift.

    Row tuples are ``(sample_id, local_time, value, combo, probe_id)``.
    ``marker_times`` gives ``(marker_id, north_time, south_time)``; the two
    station records log the corresponding local sightings.  A marker in
    ``unconfirmed_markers`` still arrives as a *signed* fixture fact but one
    station's sighting is withheld, so verification explicitly rejects it and
    the region it bounded stays open (a documented gap, never a silent one).
    """
    nonce = nonce or secrets.token_hex(16)
    registry = registry or ProbeRegistry()
    registry.start_exercise(shift_id)
    old_nonce = secrets.token_hex(16)
    station_keys = station_keys or {NORTH: secrets.token_bytes(32), SOUTH: secrets.token_bytes(32)}
    fixture_key = fixture_key or secrets.token_bytes(32)

    (n_start, n_end), (s_start, s_end) = ref_window
    if north_refs is None:
        north_refs = {"start": n_start, "end": n_end}
    if south_refs is None:
        south_refs = {"start": s_start, "end": s_end}

    def stale_for(probe_id: str) -> Optional[str]:
        return old_nonce if probe_id == stale_probe else None

    n_samples = tuple(
        _sample(NORTH, sid, t, v, combo, pid, nonce, registry, stale_for(pid))
        for sid, t, v, combo, pid in (north_rows or ())
    )
    s_samples = tuple(
        _sample(SOUTH, sid, t, v, combo, pid, nonce, registry, stale_for(pid))
        for sid, t, v, combo, pid in (south_rows or ())
    )
    s_missing = tuple(
        _missing(SOUTH, cell_id, pid, nonce, registry, stale_for(pid))
        for cell_id, pid in (south_missing or ())
    )
    n_markers = tuple((mid, tn) for mid, tn, _ts in (marker_times or ()))
    s_markers = tuple(
        (mid, ts) for mid, _tn, ts in (marker_times or ())
        if mid not in set(unconfirmed_markers)
    )

    north_rec = build_station_record(
        NORTH, shift_id, nonce, n_samples, (), n_markers,
        dict(north_refs), station_keys[NORTH],
    )
    south_rec = build_station_record(
        SOUTH, shift_id, nonce, s_samples, s_missing, s_markers,
        dict(south_refs), station_keys[SOUTH],
    )

    # Every marker arrives as a signed fixture fact, including the one the
    # south station did not confirm; verification rejects it on record.
    joint: List[JointMarkerFact] = [
        sign_joint_marker(fixture_key, mid, tn, ts)
        for mid, tn, ts in (marker_times or ())
    ]

    shift = DualStationShift(
        shift_id, fixture_id, nonce, north_rec, south_rec, joint, list(approvals)
    )
    keybook = StationKeybook(station_keys, fixture_key, registry)
    return BuiltShift(shift, keybook, registry, station_keys, fixture_key, nonce)


# --------------------------------------------------------------------------
# The headline shift: north 10/14/18, south 12/16 + one missing cell
# --------------------------------------------------------------------------
def _headline_rows() -> Tuple[list, list]:
    north = [
        (N10, 10, 3.1, COMBO_X, NORTH_PROBE),
        (N14, 14, 2.4, COMBO_X, NORTH_PROBE),  # the low point
        (N18, 18, 3.8, COMBO_X, NORTH_PROBE),
    ]
    south = [
        (S12, 12, 5.9, COMBO_X, SOUTH_PROBE),
        (S16, 16, 5.2, COMBO_X, SOUTH_PROBE),
    ]
    return north, south


def _headline_markers(offset: int = 2) -> List[Tuple[str, int, int]]:
    # Two short markers, outside the sampling window, carrying the same offset.
    return [
        (MARK_A, 9, 9 + offset),
        (MARK_B, 19, 19 + offset),
    ]


def worked_shift_exact_plus2() -> BuiltShift:
    """Reliable timing: south is exactly +2 on north (refs + both markers)."""
    north, south = _headline_rows()
    built = build_shift(
        north_rows=north,
        south_rows=south,
        south_missing=[(SOUTH_GAP, SOUTH_PROBE)],
        marker_times=_headline_markers(2),
        ref_window=((8, 20), (10, 22)),
    )
    built.shift.approvals = [
        approve_offset(
            built.fixture_key, "exact-plus2", 2, 2, 0,
            basis=("start", "end", MARK_A, MARK_B),
        )
    ]
    return built


def worked_shift_ambiguous_sign() -> BuiltShift:
    """Approved timing allows delta in {-2, +2}: one model per statement."""
    north, south = _headline_rows()
    built = build_shift(
        north_rows=north,
        south_rows=south,
        south_missing=[(SOUTH_GAP, SOUTH_PROBE)],
        marker_times=_headline_markers(2),
        ref_window=((8, 20), (10, 22)),
    )
    built.shift.approvals = [
        approve_offset(built.fixture_key, "approve-minus2", -2, -2, 0, basis=("start",)),
        approve_offset(built.fixture_key, "approve-plus2", 2, 2, 0, basis=("end",)),
    ]
    return built


def worked_shift_marker_gap() -> BuiltShift:
    """The second in-window marker is not jointly confirmed: its region is a gap.

    Both stations keep their start/end references, so the offset-bound
    envelope still spans the whole shift.  The marker-lock strategy only
    trusts jointly accepted markers: with one marker at north time 12 the
    rows inside [start, marker] can be locked, while readings after the last
    joint fact have no bracketing joint marker and stay open as a gap.
    """
    north, south = _headline_rows()
    built = build_shift(
        north_rows=north,
        south_rows=south,
        south_missing=[(SOUTH_GAP, SOUTH_PROBE)],
        marker_times=[(MARK_A, 12, 14), (MARK_B, 16, 18)],
        ref_window=((8, 20), (10, 22)),
        south_refs={"start": 10},  # no locally measured end reference
        unconfirmed_markers=(MARK_B,),
    )
    return built


def worked_shift_wrong_combo() -> BuiltShift:
    """A certain pair exists but the only south row sits on another combo."""
    north, _south = _headline_rows()
    south = [
        (S12, 12, 5.9, "FX-OTHER", SOUTH_PROBE),
        (S16, 16, 5.2, "FX-OTHER", SOUTH_PROBE),
    ]
    built = build_shift(
        north_rows=north,
        south_rows=south,
        south_missing=[(SOUTH_GAP, SOUTH_PROBE)],
        marker_times=_headline_markers(2),
        ref_window=((8, 20), (10, 22)),
    )
    built.shift.approvals = [
        approve_offset(built.fixture_key, "exact-plus2", 2, 2, 0, basis=("start", "end"))
    ]
    return built


def worked_shift_stale_probe() -> BuiltShift:
    """The north probe's receipt is from another shift: times still verify."""
    north, south = _headline_rows()
    built = build_shift(
        north_rows=north,
        south_rows=south,
        south_missing=[(SOUTH_GAP, SOUTH_PROBE)],
        marker_times=_headline_markers(2),
        ref_window=((8, 20), (10, 22)),
        stale_probe=NORTH_PROBE,
    )
    built.shift.approvals = [
        approve_offset(built.fixture_key, "exact-plus2", 2, 2, 0, basis=("start", "end"))
    ]
    return built


def recheck_with_new_probes(previous: BuiltShift) -> BuiltShift:
    """Acceptance clerk swaps probes and re-runs: fresh nonce, fresh records."""
    north, south = _headline_rows()
    # New mounted probe identities on both ends; same fixture, new session.
    north = [(sid, t, v, combo, "P-C3") for sid, t, v, combo, _ in north]
    south = [(sid, t, v, combo, "P-D4") for sid, t, v, combo, _ in south]
    return build_shift(
        shift_id=previous.shift.shift_id + "-recheck",
        north_rows=north,
        south_rows=south,
        south_missing=[(SOUTH_GAP, "P-D4")],
        marker_times=_headline_markers(2),
        ref_window=((8, 20), (10, 22)),
        fixture_key=previous.fixture_key,
        station_keys=previous.station_keys,
    )


# --------------------------------------------------------------------------
# End-to-end convenience
# --------------------------------------------------------------------------
def run_pairing(
    built: BuiltShift, strategy: str = "offset-bound", expected_nonce: Optional[str] = None
) -> Tuple[object, Pairing]:
    """Verify the hand-off, then pair with the requested strategy."""
    verified = verify_dual_shift(built.shift, built.keybook, expected_nonce)
    pairing = pair_shift(verified, strategy)
    return verified, pairing


def standard_policy(allowed: Sequence[str] = (COMBO_X,)) -> DeliveryPolicy:
    return DeliveryPolicy.from_map(
        {
            RECEIVER_ALLOWED: tuple(allowed),
            RECEIVER_RESTRICTED: ("FX-NONE",),
        }
    )


def request_for_north14(application_id: str = "APP-1", receiver: str = RECEIVER_ALLOWED,
                        quantity: int = 1) -> PairRequest:
    return PairRequest(
        application_id=application_id,
        receiver=receiver,
        north_ids=(N14,),
        quantity=quantity,
        combos=(COMBO_X,),
    )
