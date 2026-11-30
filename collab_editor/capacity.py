"""Small integer capacity accounting for the shared public disk.

The model deliberately separates three facts:

* the public ticket authority may read only public events and the public quota;
* the receiving disk may inspect its own physical free space and private staging;
* a public answer is durable only after an atomic public file and receipt exist.

Private annotations are therefore useful to the local receiver's placement
decision, but they are never copied into a ticket or a public response.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .privacy import public_op_view, safe_json_dumps

TOTAL_UNITS = 12
PROTECTED_PUBLIC_UNITS = 4
TRANSITION_UNITS = 2
STEADY_PRIVATE_UNITS = TOTAL_UNITS - PROTECTED_PUBLIC_UNITS - TRANSITION_UNITS
PUBLIC_PEAK_UNITS = PROTECTED_PUBLIC_UNITS + TRANSITION_UNITS

PUBLIC_EVENT_TYPES = {
    "public_merge",
    "retained_history",
    "sent_unacked_public",
    "validation_receipt",
}
TICKET_SCHEMA = "collab-capacity-ticket/v1"
LEDGER_SCHEMA = "collab-capacity-ledger/v1"
RECEIPT_SCHEMA = "collab-public-receipt/v1"


class CapacityError(RuntimeError):
    """An error whose public response contains no private placement facts."""

    def __init__(self, status: str, reason: str, **details: Any):
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.details = details
        self.public_response = {
            "status": status,
            "reason": reason,
            **details,
        }


def _non_negative_int(value: Any, name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def public_event_view(event: Dict[str, Any]) -> Dict[str, Any]:
    """Return the allowlisted public capacity-event fields."""
    event_type = event.get("type")
    if event_type not in PUBLIC_EVENT_TYPES | {"public_commit_request"}:
        raise ValueError(f"unknown public capacity event type: {event_type!r}")
    units = _non_negative_int(event.get("units"), "event.units")
    view = {
        "id": str(event["id"]),
        "type": event_type,
        "units": units,
    }
    if "acknowledges" in event:
        view["acknowledges"] = str(event["acknowledges"])
    return view


def calculate_public_usage(events: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Calculate public reservations from public facts only.

    ``sent_unacked_public`` is included in both steady and peak reservations.
    A packet that has left the building but has no receipt is still public work
    that cannot be reclaimed as temporary garbage.
    """
    safe_events = [public_event_view(event) for event in events]
    by_type = {name: 0 for name in sorted(PUBLIC_EVENT_TYPES)}
    for event in safe_events:
        if event["type"] in by_type:
            by_type[event["type"]] += event["units"]

    steady_reservation = (
        by_type["public_merge"]
        + by_type["retained_history"]
        + by_type["sent_unacked_public"]
        + by_type["validation_receipt"]
    )
    return {
        "events": safe_events,
        "by_type": by_type,
        "steady_reservation": steady_reservation,
        "peak_reservation": steady_reservation,
        "in_flight_public": by_type["sent_unacked_public"],
    }


def _ticket_digest(payload: Dict[str, Any]) -> str:
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def issue_capacity_ticket(
    *,
    request_id: str,
    units: int,
    public_events: Sequence[Dict[str, Any]],
    public_quota: int = PUBLIC_PEAK_UNITS,
    protected_quota: int = PROTECTED_PUBLIC_UNITS,
    transition_quota: int = TRANSITION_UNITS,
) -> Dict[str, Any]:
    """Issue a ticket using only public events and this shift's public quota."""
    units = _non_negative_int(units, "units")
    public_quota = _non_negative_int(public_quota, "public_quota")
    protected_quota = _non_negative_int(protected_quota, "protected_quota")
    transition_quota = _non_negative_int(transition_quota, "transition_quota")
    if protected_quota + transition_quota != public_quota:
        raise ValueError("protected and transition quota must sum to public quota")

    usage = calculate_public_usage(public_events)
    request_event = {"id": request_id, "type": "public_commit_request", "units": units}
    requested_usage = calculate_public_usage([*usage["events"], request_event])
    requested_reservation = requested_usage["steady_reservation"] + units
    if requested_reservation > public_quota:
        raise CapacityError(
            "public-reservation-insufficient",
            "public reservation is insufficient for the requested commit",
            request_id=request_id,
            requested_units=units,
            public_quota=public_quota,
            current_public_reservation=usage["peak_reservation"],
            projected_public_reservation=requested_reservation,
        )

    payload = {
        "schema": TICKET_SCHEMA,
        "ticket_id": f"TKT-{request_id}",
        "request_id": str(request_id),
        "units": units,
        "public_quota": public_quota,
        "protected_quota": protected_quota,
        "transition_quota": transition_quota,
        "public_usage": {
            "by_type": usage["by_type"],
            "steady_reservation": usage["steady_reservation"],
            "peak_reservation": usage["peak_reservation"],
            "in_flight_public": usage["in_flight_public"],
        },
        "projected_events": requested_usage["events"],
        "available_after": public_quota - requested_reservation,
    }
    return {**payload, "digest": _ticket_digest(payload)}


def verify_capacity_ticket(ticket: Dict[str, Any]) -> None:
    if ticket.get("schema") != TICKET_SCHEMA:
        raise CapacityError("invalid-capacity-ticket", "ticket schema is not recognized")
    digest = ticket.get("digest")
    payload = {key: value for key, value in ticket.items() if key != "digest"}
    if not digest or digest != _ticket_digest(payload):
        raise CapacityError(
            "invalid-capacity-ticket",
            "ticket digest does not match public payload",
        )


class PublicCapacityLedger:
    """Public-only append/ack ledger used to build ticket inputs."""

    def __init__(self, events: Optional[Sequence[Dict[str, Any]]] = None):
        self.events: List[Dict[str, Any]] = [public_event_view(event) for event in (events or [])]

    def add(self, event_id: str, event_type: str, units: int) -> Dict[str, Any]:
        if event_type not in PUBLIC_EVENT_TYPES:
            raise ValueError(f"unknown public event type: {event_type}")
        event = {"id": event_id, "type": event_type, "units": _non_negative_int(units, "units")}
        self.events.append(event)
        return dict(event)

    def acknowledge_sent(self, event_id: str) -> Dict[str, Any]:
        for event in self.events:
            if event["id"] == event_id:
                if event["type"] != "sent_unacked_public":
                    raise CapacityError(
                        "invalid-public-acknowledgment",
                        "only a sent but unacknowledged public event can be acknowledged",
                        event_id=event_id,
                    )
                event["type"] = "validation_receipt"
                event["acknowledges"] = event_id
                return dict(event)
        raise KeyError(event_id)

    def usage(self) -> Dict[str, Any]:
        return calculate_public_usage(self.events)


def _atomic_write(path: Path, value: Any, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(safe_json_dumps(value))
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


@dataclass
class PrivateSegment:
    segment_id: str
    units: int
    durable: bool
    committed: bool = False
    borrowed_units: int = 0


class CapacityLayout:
    """Two physical implementations of the same 12-unit public promise."""

    def __init__(self, mode: str):
        if mode not in {"fixed-protected", "reclaimable"}:
            raise ValueError("mode must be fixed-protected or reclaimable")
        self.mode = mode
        self.public_units = 0
        self.private_units = 0
        self.durable_private_units = 0
        self.evicted: List[Dict[str, Any]] = []
        self._segments: Dict[str, PrivateSegment] = {}

    @property
    def protected_used(self) -> int:
        return min(self.public_units, PROTECTED_PUBLIC_UNITS)

    @property
    def transition_used(self) -> int:
        return max(0, self.public_units - PROTECTED_PUBLIC_UNITS)

    @property
    def borrowed_private_units(self) -> int:
        if self.mode != "reclaimable":
            return 0
        return max(0, self.private_units - STEADY_PRIVATE_UNITS)

    @property
    def idle_private_slots(self) -> int:
        private_capacity = STEADY_PRIVATE_UNITS
        if self.mode == "reclaimable":
            private_capacity += max(0, TRANSITION_UNITS - self.transition_used)
        return private_capacity - self.private_units

    def snapshot(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "total_units": TOTAL_UNITS,
            "public_units": self.public_units,
            "protected_used": self.protected_used,
            "transition_used": self.transition_used,
            "private_units": self.private_units,
            "durable_private_units": self.durable_private_units,
            "borrowed_private_units": self.borrowed_private_units,
            "idle_private_slots": self.idle_private_slots,
            "segments": [asdict(segment) for segment in self._segments.values()],
            "evicted": list(self.evicted),
        }

    def stage_private(self, segment_id: str, units: int, *, durable: bool) -> None:
        units = _non_negative_int(units, "units")
        if segment_id in self._segments:
            raise KeyError(f"private segment already exists: {segment_id}")
        if self.mode == "fixed-protected":
            private_capacity = STEADY_PRIVATE_UNITS
        else:
            if durable and self.durable_private_units + units > STEADY_PRIVATE_UNITS:
                raise CapacityError(
                    "private-capacity-full",
                    "durable private notes cannot occupy reclaimable transition slots",
                    requested_units=units,
                )
            private_capacity = STEADY_PRIVATE_UNITS + max(
                0, TRANSITION_UNITS - self.transition_used
            )
        if self.private_units + units > private_capacity:
            if durable:
                raise CapacityError(
                    "private-capacity-full",
                    "durable private notes cannot occupy reclaimable transition slots",
                    requested_units=units,
                )
            raise CapacityError(
                "private-capacity-full",
                "private capacity is full",
                requested_units=units,
            )
        borrowed_units = 0
        if self.mode == "reclaimable":
            borrowed_units = max(0, self.private_units + units - STEADY_PRIVATE_UNITS)
        segment = PrivateSegment(
            segment_id,
            units,
            durable=durable,
            committed=durable,
            borrowed_units=borrowed_units,
        )
        self._segments[segment_id] = segment
        self.private_units += units
        if durable:
            self.durable_private_units += units

    def allocate_public(self, units: int, *, reason: str) -> None:
        units = _non_negative_int(units, "units")
        new_public = self.public_units + units
        if new_public > PUBLIC_PEAK_UNITS:
            raise CapacityError(
                "public-reservation-insufficient",
                "physical public reservation is insufficient",
                request_id=reason,
                requested_units=units,
            )
        needed_transition = max(0, new_public - PROTECTED_PUBLIC_UNITS)
        transition_delta = max(0, needed_transition - self.transition_used)
        if self.mode == "reclaimable" and transition_delta:
            # Reclaim only temporary private bytes currently borrowed beyond
            # the six steady private units.  Durable signed private material is
            # never placed in these slots and cannot be silently overwritten.
            uncommitted_borrow = sum(
                segment.borrowed_units
                for segment in self._segments.values()
                if not segment.committed
            )
            if uncommitted_borrow < transition_delta:
                raise CapacityError(
                    "must-abandon-uncommitted-private",
                    "an uncommitted private note must be abandoned to honor "
                    "the signed public promise",
                    request_id=reason,
                    required_reclaim=transition_delta,
                    available_borrowed=uncommitted_borrow,
                )
            candidates = [
                segment
                for segment in self._segments.values()
                if not segment.committed and segment.borrowed_units > 0
            ]
            remaining = transition_delta
            for segment in candidates:
                take = min(segment.borrowed_units, remaining)
                if take <= 0:
                    continue
                segment.units -= take
                segment.borrowed_units -= take
                self.private_units -= take
                self.evicted.append(
                    {
                        "segment_id": segment.segment_id,
                        "units": take,
                        "reason": reason,
                    }
                )
                remaining -= take
                if remaining == 0:
                    break
            if remaining:
                raise CapacityError(
                    "must-abandon-uncommitted-private",
                    "an uncommitted private note must be abandoned to honor "
                    "the signed public promise",
                    request_id=reason,
                    required_reclaim=transition_delta,
                )
        self.public_units = new_public


class CapacityReceiver:
    """Durable receiver that consumes a public ticket and modification packet."""

    def __init__(self, root: str | Path, layout_mode: str):
        self.root = Path(root)
        self.layout = CapacityLayout(layout_mode)
        self.state_path = self.root / "capacity" / "state.json"
        self.public_dir = self.root / "public-commits"
        self.receipt_dir = self.root / "receipts"
        self.private_dir = self.root / "private-staging"
        self.fault_path = self.root / "capacity" / "announced-fault.json"
        self.consumed: List[str] = []
        self.reservations: Dict[str, int] = {}
        self.pending_commits: Dict[str, Dict[str, Any]] = {}
        for path in (self.root / "capacity", self.public_dir, self.receipt_dir):
            path.mkdir(parents=True, exist_ok=True)
        self.private_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.private_dir, 0o700)
        if self.state_path.exists():
            self._load_state()
        self._save_state()

    @classmethod
    def open(cls, root: str | Path, layout_mode: str) -> "CapacityReceiver":
        return cls(root, layout_mode)

    def _load_state(self) -> None:
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        layout = state.get("layout", {})
        if layout.get("mode") != self.layout.mode:
            raise ValueError("stored capacity layout mode does not match opener")
        self.layout.public_units = int(layout.get("public_units", 0))
        self.layout.private_units = int(layout.get("private_units", 0))
        self.layout.durable_private_units = int(layout.get("durable_private_units", 0))
        self.layout.evicted = list(layout.get("evicted", []))
        self.layout._segments = {
            item["segment_id"]: PrivateSegment(**item) for item in layout.get("segments", [])
        }
        reservations = dict(state.get("reservations", {}))
        pending = dict(state.get("pending_commits", {}))
        self.reservations = {}
        self.pending_commits = {}
        self.consumed = []
        for ticket_id, units in reservations.items():
            request_id = ticket_id.removeprefix("TKT-")
            if (self.receipt_dir / f"{request_id}.json").exists():
                self.reservations[ticket_id] = int(units)
                self.consumed.append(ticket_id)
        for ticket_id, before in pending.items():
            if ticket_id not in self.reservations:
                self.pending_commits[ticket_id] = before
                self._restore_layout(before)

    def _restore_layout(self, snapshot: Dict[str, Any]) -> None:
        self.layout.public_units = int(snapshot["public_units"])
        self.layout.private_units = int(snapshot["private_units"])
        self.layout.durable_private_units = int(snapshot["durable_private_units"])
        self.layout.evicted = list(snapshot.get("evicted", []))
        self.layout._segments = {
            item["segment_id"]: PrivateSegment(**item)
            for item in snapshot.get("segments", [])
        }

    def _save_state(self) -> None:
        _atomic_write(
            self.state_path,
            {
                "schema": LEDGER_SCHEMA,
                "layout": self.layout.snapshot(),
                "consumed_tickets": list(self.consumed),
                "reservations": dict(self.reservations),
                "pending_commits": dict(self.pending_commits),
            },
        )

    def announce_fault(self, fault_id: str, detail: str) -> None:
        _atomic_write(
            self.fault_path,
            {"schema": "collab-announced-fault/v1", "fault_id": fault_id, "detail": detail},
        )

    def clear_fault(self) -> None:
        if self.fault_path.exists():
            self.fault_path.unlink()

    def stage_private(
        self, segment_id: str, units: int, *, durable: bool = False
    ) -> Dict[str, Any]:
        self.layout.stage_private(segment_id, units, durable=durable)
        payload = {
            "schema": "collab-private-staging/v1",
            "segment_id": segment_id,
            "units": units,
            "durable": durable,
            "delivered_externally": False,
        }
        _atomic_write(self.private_dir / f"{segment_id}.json", payload, mode=0o600)
        os.chmod(self.private_dir / f"{segment_id}.json", 0o600)
        self._save_state()
        return payload

    def receive_public_commit(
        self,
        packet: Dict[str, Any],
        ticket: Dict[str, Any],
        *,
        persist: bool = True,
    ) -> Dict[str, Any]:
        verify_capacity_ticket(ticket)
        ticket_id = ticket["ticket_id"]
        request_id = ticket["request_id"]
        if packet.get("packet_id") != request_id:
            raise CapacityError(
                "invalid-capacity-ticket",
                "ticket request id does not match packet id",
                ticket_id=ticket_id,
            )
        if ticket_id in self.consumed:
            raise CapacityError(
                "invalid-capacity-ticket",
                "ticket has already been consumed",
                ticket_id=ticket_id,
            )
        if self.fault_path.exists():
            fault = json.loads(self.fault_path.read_text(encoding="utf-8"))
            return {
                "status": "announced-receiver-fault",
                "reason": "receiver has an independently announced fault; not delivered",
                "ticket_id": ticket_id,
                "fault_id": fault["fault_id"],
            }

        units = int(ticket["units"])
        before_snapshot = self.layout.snapshot()
        self.layout.allocate_public(units, reason=request_id)

        safe_changes = [public_op_view(change) for change in packet.get("changes", [])]
        commit = {
            "schema": "collab-public-commit/v1",
            "packet_id": packet["packet_id"],
            "ticket_id": ticket_id,
            "units": units,
            "changes": safe_changes,
        }
        receipt = {
            "schema": RECEIPT_SCHEMA,
            "status": "committed",
            "packet_id": packet["packet_id"],
            "ticket_id": ticket_id,
            "units": units,
            "public_digest": _ticket_digest({"changes": safe_changes}),
        }
        if persist:
            # Journal the reservation and a rollback snapshot before any
            # externally visible file is written.  The receipt is the final
            # marker; crash before it leaves no public settlement.
            self.pending_commits[ticket_id] = before_snapshot
            self._save_state()
            _atomic_write(self.public_dir / f"{request_id}.json", commit)
            _atomic_write(self.receipt_dir / f"{request_id}.json", receipt)
            self.pending_commits.pop(ticket_id, None)
            self.reservations[ticket_id] = units
            self.consumed.append(ticket_id)
            self._save_state()
        return receipt

    def simulate_power_loss_before_commit(
        self, packet: Dict[str, Any], ticket: Dict[str, Any]
    ) -> Dict[str, Any]:
        # Validation happens, but no public file, receipt, or consumed ticket is
        # written.  Private staging can remain local; it is not a public fact.
        verify_capacity_ticket(ticket)
        return {
            "status": "lost-before-durable-commit",
            "reason": "power loss occurred before public bytes were committed",
            "packet_id": packet.get("packet_id"),
            "ticket_id": ticket.get("ticket_id"),
        }

    def simulate_crash_after_journal(
        self,
        packet: Dict[str, Any],
        ticket: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Journal a reservation, then stop before receipt and public files."""
        verify_capacity_ticket(ticket)
        ticket_id = ticket["ticket_id"]
        request_id = ticket["request_id"]
        if packet.get("packet_id") != request_id:
            raise CapacityError(
                "invalid-capacity-ticket",
                "ticket request id does not match packet id",
                ticket_id=ticket_id,
            )
        before_snapshot = self.layout.snapshot()
        self.layout.allocate_public(int(ticket["units"]), reason=request_id)
        self.pending_commits[ticket_id] = before_snapshot
        self._save_state()
        return {
            "status": "lost-before-durable-commit",
            "reason": "journal exists, but no public receipt was written",
            "packet_id": packet.get("packet_id"),
            "ticket_id": ticket_id,
        }

    def has_public_receipt(self, request_id: str) -> bool:
        return (self.receipt_dir / f"{request_id}.json").exists()

    def snapshot(self) -> Dict[str, Any]:
        return {
            "layout": self.layout.snapshot(),
            "consumed_tickets": list(self.consumed),
            "announced_fault": self.fault_path.exists(),
        }
