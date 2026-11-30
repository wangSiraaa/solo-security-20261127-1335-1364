"""Signed dual-station shift records and their verification.

Physical / trust model
----------------------
* Each pressure pulse is read at two probe stations (``"N"`` north and
  ``"S"`` south).  A :class:`Sample` is a real, locally attested observation:
  local clock time, engineering value, the fixture *combination* the pulse
  ran on, and the mounted probe's identity with a fresh nonce-bound receipt.
* A :class:`MissingCell` is an explicit, signed gap: the station honestly
  attests "this sampling slot produced no reading".  Like the bench's
  ``None`` bit in the main package, a missing cell only removes information;
  it is never used to manufacture a pairing.
* Each station signs *its own observations* (times, values, combinations,
  marker sightings, and the locally measured shift start/end reference
  instants) under its station key, bound to a per-shift nonce.  A record from
  another shift carries a foreign nonce and is rejected.
* The fixture contributes two kinds of independently reviewable timing
  signal, both signed under the fixture key:
    - :class:`JointMarkerFact` -- one short marker the fixture emits and both
      stations log; it binds one north local time to one south local time;
    - :class:`OffsetApproval` -- an approved statement about the south-minus-
      north clock offset (exact or bounded) for this shift, derived from the
      start/end reference instants and/or jointly accepted markers.
* Probe receipts authenticate "this mounted probe answered this shift"; they
  never carry a partner station or a pairing.  A stale/forged receipt does
  not invalidate the signed observation -- it only removes the grounds to
  *name* the probe (and hence to apply its private calibration curve).

Nothing here consults any hidden ground truth: verification only checks
signatures and nonces against the supplied keybook.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from ..crypto import mac, verify_mac

NORTH = "N"
SOUTH = "S"
STATIONS = (NORTH, SOUTH)
_FIXTURE_NAME = "dual-fixture-line"
REF_KINDS = ("start", "end")


# --------------------------------------------------------------------------
# Station-side observations (signed by each station)
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Sample:
    """One real reading, attested at one station under its local clock."""

    station: str
    sample_id: str
    local_time: int
    value: float
    combo: str
    probe_id: str
    challenge_id: str
    receipt: Optional[dict] = None

    def signed_body(self) -> dict:
        """What the station signs (the receipt is a separate proof)."""
        return {
            "kind": "sample",
            "station": self.station,
            "sample_id": self.sample_id,
            "local_time": self.local_time,
            "value": self.value,
            "combo": self.combo,
            "probe_id": self.probe_id,
            "challenge_id": self.challenge_id,
        }


@dataclass(frozen=True)
class MissingCell:
    """An explicit, signed missing-read cell (no value, no local time)."""

    station: str
    cell_id: str
    probe_id: str
    challenge_id: str
    receipt: Optional[dict] = None
    note: str = "missing read"

    def signed_body(self) -> dict:
        return {
            "kind": "missing",
            "station": self.station,
            "cell_id": self.cell_id,
            "probe_id": self.probe_id,
            "challenge_id": self.challenge_id,
            "note": self.note,
        }


@dataclass(frozen=True)
class StationShiftRecord:
    """Everything one station hands over for one shift, station-signed."""

    station: str
    shift_id: str
    nonce: str
    samples: Tuple[Sample, ...]
    missing: Tuple[MissingCell, ...]
    markers: Tuple[Tuple[str, int], ...]  # (marker_id, local_time)
    refs: Dict[str, int]  # "start" / "end" -> local reference time
    station_tag: str

    def signed_body(self) -> dict:
        return {
            "station": self.station,
            "shift_id": self.shift_id,
            "nonce": self.nonce,
            "samples": [s.signed_body() for s in self.samples],
            "missing": [m.signed_body() for m in self.missing],
            "markers": [{"marker_id": mid, "local_time": t} for mid, t in self.markers],
            "refs": {k: self.refs[k] for k in REF_KINDS if k in self.refs},
        }

    def as_dict(self) -> dict:
        d = self.signed_body()
        d["station_tag"] = self.station_tag
        d["receipts"] = {
            **{s.challenge_id: s.receipt for s in self.samples if s.receipt is not None},
            **{m.challenge_id: m.receipt for m in self.missing if m.receipt is not None},
        }
        return d


class StationKeybook:
    """Public keys the verifier is allowed to use: two stations + fixture."""

    def __init__(
        self,
        station_keys: Dict[str, bytes],
        fixture_key: bytes,
        registry=None,
    ):
        if set(station_keys) != set(STATIONS):
            raise ValueError("a key is required for each station")
        self.station_keys = dict(station_keys)
        self.fixture_key = fixture_key
        self.registry = registry  # ProbeRegistry | None


def build_station_record(
    station: str,
    shift_id: str,
    nonce: str,
    samples: Sequence[Sample],
    missing: Sequence[MissingCell],
    markers: Sequence[Tuple[str, int]],
    refs: Dict[str, int],
    key: bytes,
) -> StationShiftRecord:
    """Sign one station's shift observations under its station key."""
    rec = StationShiftRecord(
        station=station,
        shift_id=shift_id,
        nonce=nonce,
        samples=tuple(samples),
        missing=tuple(missing),
        markers=tuple(markers),
        refs=dict(refs),
        station_tag="",
    )
    tag = mac(key, rec.signed_body())
    return StationShiftRecord(
        station, shift_id, nonce, rec.samples, rec.missing, rec.markers, rec.refs, tag
    )


# --------------------------------------------------------------------------
# Fixture-side timing signals (signed by the fixture line)
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class JointMarkerFact:
    """One short marker jointly accepted: north time and south time bound."""

    marker_id: str
    north_time: int
    south_time: int
    fixture_tag: str

    def signed_body(self) -> dict:
        return {
            "kind": "joint_marker",
            "marker_id": self.marker_id,
            "north_time": self.north_time,
            "south_time": self.south_time,
            "fixture": _FIXTURE_NAME,
        }


def sign_joint_marker(
    fixture_key: bytes, marker_id: str, north_time: int, south_time: int
) -> JointMarkerFact:
    fact = JointMarkerFact(marker_id, north_time, south_time, "")
    return JointMarkerFact(marker_id, north_time, south_time, mac(fixture_key, fact.signed_body()))


@dataclass(frozen=True)
class OffsetApproval:
    """An approved clock-offset statement for this shift.

    ``half_width`` widens the approved interval to express timing
    uncertainty: south-minus-north is approved within
    ``[offset_min - half_width, offset_max + half_width]`` at every anchor.
    """

    label: str
    offset_min: int
    offset_max: int
    half_width: int
    basis: Tuple[str, ...]  # marker ids / ref kinds this statement rests on
    anchor: Optional[Tuple[int, int]] = None  # (north_time, south_time) if pointwise
    fixture_tag: str = ""

    def signed_body(self) -> dict:
        return {
            "kind": "offset_approval",
            "label": self.label,
            "offset_min": self.offset_min,
            "offset_max": self.offset_max,
            "half_width": self.half_width,
            "basis": list(self.basis),
            "anchor": list(self.anchor) if self.anchor is not None else None,
            "fixture": _FIXTURE_NAME,
        }


def approve_offset(
    fixture_key: bytes,
    label: str,
    offset_min: int,
    offset_max: Optional[int] = None,
    half_width: int = 0,
    basis: Sequence[str] = (),
    anchor: Optional[Tuple[int, int]] = None,
) -> OffsetApproval:
    if offset_max is None:
        offset_max = offset_min
    fact = OffsetApproval(label, offset_min, offset_max, half_width, tuple(basis), anchor, "")
    return OffsetApproval(
        label, offset_min, offset_max, half_width, tuple(basis), anchor,
        mac(fixture_key, fact.signed_body()),
    )


@dataclass
class DualStationShift:
    """The full hand-off: two station records plus fixture timing signals."""

    shift_id: str
    fixture_id: str
    nonce: str
    north: StationShiftRecord
    south: StationShiftRecord
    joint_markers: List[JointMarkerFact] = field(default_factory=list)
    approvals: List[OffsetApproval] = field(default_factory=list)


# --------------------------------------------------------------------------
# Verified counterparts (only these reach the pairing machinery)
# --------------------------------------------------------------------------
@dataclass
class RejectedItem:
    kind: str
    label: str
    reason: str


@dataclass
class VerifiedStation:
    station: str
    shift_id: str
    samples: List[Sample]
    missing: List[MissingCell]
    markers: Dict[str, int]
    refs: Dict[str, int]
    authenticated: set  # probe ids with a valid this-shift receipt
    untrusted: List[Tuple[str, str]]  # (probe_id, reason)


@dataclass
class VerifiedJointMarker:
    marker_id: str
    north_time: int
    south_time: int


@dataclass
class VerifiedApproval:
    label: str
    offset_min: int
    offset_max: int
    half_width: int
    basis: Tuple[str, ...]
    anchor: Optional[Tuple[int, int]]


@dataclass
class VerifiedShift:
    shift_id: str
    fixture_id: str
    nonce: str
    north: VerifiedStation
    south: VerifiedStation
    markers: List[VerifiedJointMarker]
    approvals: List[VerifiedApproval]
    rejected: List[RejectedItem]

    def station(self, name: str) -> VerifiedStation:
        return self.north if name == NORTH else self.south

    def samples(self, name: str) -> List[Sample]:
        return self.station(name).samples

    def missing_cells(self, name: str) -> List[MissingCell]:
        return self.station(name).missing


# --------------------------------------------------------------------------
# Verification
# --------------------------------------------------------------------------
def _verify_station(
    rec: StationShiftRecord,
    expected_nonce: str,
    keybook: StationKeybook,
) -> Tuple[Optional[VerifiedStation], List[RejectedItem]]:
    rejected: List[RejectedItem] = []
    if rec.nonce != expected_nonce:
        return None, [RejectedItem("station", rec.station, "stale nonce (not this shift)")]
    if not verify_mac(keybook.station_keys[rec.station], rec.signed_body(), rec.station_tag):
        return None, [RejectedItem("station", rec.station, "station tag does not verify")]

    authenticated: set = set()
    untrusted: List[Tuple[str, str]] = []
    registry = keybook.registry

    def _check_receipt(obs, probe_id: str, challenge_id: str):
        rc = obs.receipt
        if rc is None or registry is None:
            untrusted.append((probe_id, "no receipt"))
            return
        if not registry.verify_answer(rc, expected_nonce, challenge_id):
            untrusted.append((probe_id, "receipt fails this shift/nonce"))
            return
        authenticated.add(probe_id)

    for s in rec.samples:
        _check_receipt(s, s.probe_id, s.challenge_id)
    for m in rec.missing:
        _check_receipt(m, m.probe_id, m.challenge_id)

    refs: Dict[str, int] = {}
    for k in REF_KINDS:
        if k in rec.refs:
            refs[k] = rec.refs[k]
    if "start" in refs and "end" in refs and refs["start"] >= refs["end"]:
        rejected.append(RejectedItem("refs", f"{rec.station}-window", "start must precede end"))
        refs = {}

    return (
        VerifiedStation(
            station=rec.station,
            shift_id=rec.shift_id,
            samples=list(rec.samples),
            missing=list(rec.missing),
            markers=dict(rec.markers),
            refs=refs,
            authenticated=authenticated,
            untrusted=untrusted,
        ),
        rejected,
    )


def verify_dual_shift(
    shift: DualStationShift, keybook: StationKeybook, expected_nonce: Optional[str] = None
) -> VerifiedShift:
    """Verify a full dual-station hand-off.

    Station records must verify under the fresh nonce or they are rejected
    outright (the whole station is untrusted).  Fixture timing signals are
    checked independently: a marker that is not genuinely logged at *both*
    stations, or whose locked order is inconsistent across the two clocks, is
    dropped as a rejected item instead of being trusted; an offset approval
    with a bad fixture tag is dropped the same way.  Pairing later only sees
    the surviving, jointly confirmed facts -- unconfirmed regions stay open.
    """
    nonce = expected_nonce or shift.nonce
    rejected: List[RejectedItem] = []

    north_v, rj_n = _verify_station(shift.north, nonce, keybook)
    south_v, rj_s = _verify_station(shift.south, nonce, keybook)
    rejected.extend(rj_n)
    rejected.extend(rj_s)
    if north_v is None or south_v is None:
        # A station record is session-critical: nothing can be paired.
        return VerifiedShift(
            shift.shift_id, shift.fixture_id, nonce,
            north_v or VerifiedStation(NORTH, shift.shift_id, [], [], {}, {}, set(), []),
            south_v or VerifiedStation(SOUTH, shift.shift_id, [], [], {}, {}, set(), []),
            [], [], rejected,
        )

    # ---- jointly accepted markers: both stations must actually log them ----
    markers: List[VerifiedJointMarker] = []
    for fact in shift.joint_markers:
        if not verify_mac(keybook.fixture_key, fact.signed_body(), fact.fixture_tag):
            rejected.append(RejectedItem("marker", fact.marker_id, "fixture tag does not verify"))
            continue
        if north_v.markers.get(fact.marker_id) != fact.north_time:
            rejected.append(RejectedItem("marker", fact.marker_id, "not confirmed at north station"))
            continue
        if south_v.markers.get(fact.marker_id) != fact.south_time:
            rejected.append(RejectedItem("marker", fact.marker_id, "not confirmed at south station"))
            continue
        markers.append(VerifiedJointMarker(fact.marker_id, fact.north_time, fact.south_time))

    # ---- order lock: a single shared marker order must hold on both clocks ----
    by_north = sorted(markers, key=lambda m: m.north_time)
    if any(
        by_north[i].south_time >= by_north[i + 1].south_time
        for i in range(len(by_north) - 1)
    ):
        bad = tuple(m.marker_id for m in by_north)
        rejected.append(RejectedItem("marker", ",".join(bad), "marker order disagrees across clocks"))
        markers.clear()
    else:
        markers = by_north

    # ---- approved offset statements ---------------------------------------
    approvals: List[VerifiedApproval] = []
    for ap in shift.approvals:
        if not verify_mac(keybook.fixture_key, ap.signed_body(), ap.fixture_tag):
            rejected.append(RejectedItem("approval", ap.label, "fixture tag does not verify"))
            continue
        if ap.offset_min > ap.offset_max or ap.half_width < 0:
            rejected.append(RejectedItem("approval", ap.label, "malformed offset interval"))
            continue
        approvals.append(
            VerifiedApproval(
                ap.label, ap.offset_min, ap.offset_max, ap.half_width, ap.basis, ap.anchor
            )
        )

    return VerifiedShift(
        shift.shift_id, shift.fixture_id, nonce, north_v, south_v,
        markers, approvals, rejected,
    )
