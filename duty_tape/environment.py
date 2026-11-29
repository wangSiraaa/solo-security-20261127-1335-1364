"""Exercise / production environment isolation.

The real business path is ``RecoveryTerminal`` (issue -> feed -> query).  This
module adds a *training* environment that re-uses the very same issuance,
segmented recovery, and query code, but is walled off so that a sealed exercise
deployment can never become production authority -- even when the locker
numbers are identical and the same trusted test sealer validates both sides.

Isolation lives in independent layers:

1. ``environment`` is bound into every signed artifact header and sealer
   receipt (see ``protocol.build_artifact``).  The base production terminal
   refuses exercise artifacts and the exercise terminal refuses production
   artifacts, at the record level.
2. ``ExerciseTerminal`` writes only to an exercise-owned directory, only mounts
   exercise artifacts that carry a locally issued *practice ticket*, and its
   query view reports ``production_authority = False``.
3. ``TrainingRegistry`` records the local device inventory, output ports,
   registered practice lockers, device bindings and seat accounting.  It
   decides whether a session is deliverable and why not -- distinguishing a
   genuine *environment mismatch* from an *unavailable counter* (which becomes
   a real pending task, never a fake success).
4. ``ProductionFrontDesk`` admits strictly from the real mounted catalog.  A
   practice ticket is always refused there and the attempt is traceable.  A
   production slip presented with the wrong roll is refused and traceable, so a
   "receipt signed on another roll" can be found but never opens a locker.

A practice ticket is a receipted, exercise-only capability.  It can only be
redeemed against registered *practice* lockers, its training receipt is only
signed while the active exercise roster still assigns those lockers to the
practising person, and it is never accepted by the production front desk.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Sequence, Tuple

from .canonical import canonical_bytes, sha256_bytes
from .protocol import (
    ENV_EXERCISE,
    ENV_PRODUCTION,
    ProtocolError,
    build_artifact,
    dependency_pin,
    seal_artifact,
)
from .receiver import RecoveryTerminal, _atomic_write_json, _load_json, utc_now
from .sealer import ReceiptError, TestSealer

TICKET_SCHEMA = "duty-tape.exercise-ticket/v1"
RECEIPT_SCHEMA = "duty-tape.exercise-receipt/v1"
REGISTRY_SCHEMA = "duty-tape.training-registry/v1"
SLIPBOOK_SCHEMA = "duty-tape.production-slipbook/v1"

# A whole-machine binding promises two concurrent delivery seats.
WHOLE_MACHINE_SEATS = 2

# Gate reason kinds.  These drive the business fallback:
#   environment    -> refuse; the tape/mark/cabin simply does not belong here
#   infrastructure -> queue a real pending task; the counter cannot serve now
#   evidence       -> refuse; the seal/message source needed is missing
#   authorization  -> refuse; active roster no longer authorises this
KIND_ENVIRONMENT = "environment"
KIND_INFRASTRUCTURE = "infrastructure"
KIND_EVIDENCE = "evidence"
KIND_AUTHORIZATION = "authorization"


class ExerciseError(RuntimeError):
    pass


def _normalise_tail(value: Any) -> str:
    """Canonicalise a short ticket number: '07', '7', 'T7' -> '7'."""
    if value is None:
        return ""
    s = str(value).strip()
    if s[:1] in ("T", "t"):
        s = s[1:]
    if s.isdigit():
        return str(int(s))
    return s


def _gate(ok: bool, kind: str, reason: str, message: str) -> Dict[str, Any]:
    return {"ok": ok, "kind": kind, "reason": reason, "message": message}


def _csv_rows(body: str) -> List[Dict[str, str]]:
    import csv
    import io

    return list(csv.DictReader(io.StringIO(body)))


def _locker_columns(artifact: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """Extract (locker ids, locker numbers) from a lockers or duty body."""
    rows = _csv_rows(artifact["body"])
    ids: List[str] = []
    numbers: List[str] = []
    kind = artifact["header"]["kind"]
    if kind == "lockers":
        for r in rows:
            lid = r.get("locker_id", "")
            num = r.get("locker_number") or r.get("number") or ""
            if lid:
                ids.append(lid)
            if num:
                numbers.append(num)
    elif kind == "duty":
        for r in rows:
            lid = r.get("locker_id", "")
            if lid:
                ids.append(lid)
    return list(dict.fromkeys(ids)), list(dict.fromkeys(numbers))


# ---------------------------------------------------------------------------
# Practice tickets and training receipts
# ---------------------------------------------------------------------------

def ticket_payload(
    *,
    ticket_number: str,
    artifact_digest: str,
    artifact_id: str,
    kind: str,
    batch: str,
    assignments: Sequence[Dict[str, Any]],
    locker_ids: Sequence[str],
    locker_numbers: Sequence[str],
    issued_at: str,
    device_id: str | None,
    output_port: str | None,
    offline: bool,
) -> Dict[str, Any]:
    return {
        "schema": TICKET_SCHEMA,
        "environment": ENV_EXERCISE,
        "production_authority": False,
        "ticket_number": ticket_number,
        "artifact_digest": artifact_digest,
        "artifact_id": artifact_id,
        "kind": kind,
        "batch": batch,
        "assignments": [dict(a) for a in assignments],
        "locker_ids": list(locker_ids),
        "locker_numbers": list(locker_numbers),
        "issued_at": issued_at,
        "device_id": device_id,
        "output_port": output_port,
        "offline_valid": bool(offline),
    }


def seal_ticket(sealer: TestSealer, payload: Dict[str, Any]) -> Dict[str, Any]:
    return sealer.seal(payload)


def verify_ticket(sealer: TestSealer, ticket: Dict[str, Any]) -> Dict[str, Any]:
    payload = sealer.verify(ticket)
    if payload.get("schema") != TICKET_SCHEMA:
        raise ReceiptError("not a practice ticket")
    if payload.get("environment") != ENV_EXERCISE:
        raise ReceiptError("practice ticket is not exercise-scoped")
    if payload.get("production_authority") is not False:
        raise ReceiptError("practice ticket must not carry production authority")
    return payload


def seal_training_receipt(
    sealer: TestSealer,
    *,
    ticket_number: str,
    assignments: Sequence[Dict[str, Any]],
    signed_at: str,
    device_id: str | None,
    output_port: str | None,
) -> Dict[str, Any]:
    return sealer.seal(
        {
            "schema": RECEIPT_SCHEMA,
            "environment": ENV_EXERCISE,
            "production_authority": False,
            "ticket_number": ticket_number,
            "assignments": [dict(a) for a in assignments],
            "signed_at": signed_at,
            "device_id": device_id,
            "output_port": output_port,
        }
    )


# ---------------------------------------------------------------------------
# Training registry / local inventory
# ---------------------------------------------------------------------------

class TrainingRegistry:
    """The training supervisor's local window.

    Holds the readable tape drives, the outward output ports, the registered
    practice lockers, the device bindings and seat accounting, the practice
    tickets, and the pending queue.  Deliberately separate from the production
    catalog so a borrowed machine can never inherit production authority.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        sealer: TestSealer | None = None,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self.path = Path(path)
        self.sealer = sealer or TestSealer()
        self.clock = clock
        self.ledger_path = self.path.with_suffix(".ledger.jsonl")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            _atomic_write_json(
                self.path,
                {
                    "schema": REGISTRY_SCHEMA,
                    "devices": {},
                    "output_ports": {},
                    "practice_lockers": [],
                    "disabled_exercise_lockers": [],
                    "tickets": {},
                    "redemptions": [],
                    "incidents": [],
                    "pending": [],
                },
            )
        if not self.ledger_path.exists():
            self.ledger_path.touch()

    # ------------------------------------------------------------- persistence

    def _load(self) -> Dict[str, Any]:
        data = _load_json(self.path, None)
        if not isinstance(data, dict):
            raise ExerciseError("training registry is corrupt")
        return data

    def _save(self, data: Dict[str, Any]) -> None:
        _atomic_write_json(self.path, data)

    def _event(self, event_type: str, **fields: Any) -> Dict[str, Any]:
        event = {"time": self.clock(), "event": event_type}
        event.update(fields)
        event["event_hash"] = sha256_bytes(canonical_bytes(event))
        with self.ledger_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return event

    def history(self) -> List[Dict[str, Any]]:
        if not self.ledger_path.exists():
            return []
        out: List[Dict[str, Any]] = []
        with self.ledger_path.open("r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    out.append(json.loads(line))
        return out

    # ------------------------------------------------------------- inventory

    def register_device(
        self,
        device_id: str,
        *,
        role: str = "read_drive",
        mark_output: bool = False,
        addressed_storage: bool = False,
        tail_characterization: str | None = None,
        available: bool = True,
        practice_cap: int | None = None,
        practice_lockers: Sequence[str] | None = None,
        options: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        data = self._load()
        data["devices"][device_id] = {
            "device_id": device_id,
            "role": role,
            "known": True,
            "mark_output": bool(mark_output),
            "addressed_storage": bool(addressed_storage),
            "tail_characterization": tail_characterization,
            "availability": "available" if available else "borrowed_elsewhere",
            "binding": None,
            "binding_active": False,
            "delivery_capability": 0,
            "sessions_used": 0,
            "practice": {"cap": practice_cap, "lockers": list(practice_lockers or [])},
            "options": dict(options or {}),
        }
        self._save(data)
        self._event("device_registered", device_id=device_id, role=role)
        return data["devices"][device_id]

    def device(self, device_id: str) -> Dict[str, Any] | None:
        return self._load()["devices"].get(device_id)

    def device_options(self, device_id: str) -> Dict[str, Any]:
        dev = self.device(device_id)
        return dict(dev.get("options", {})) if dev else {}

    def register_output_port(self, port_id: str, *, bound_tail: str | None = None) -> None:
        data = self._load()
        data["output_ports"][port_id] = {
            "port_id": port_id,
            "bound_tail": _normalise_tail(bound_tail) if bound_tail else None,
            "dedicated_to": "exercise" if bound_tail else None,
        }
        self._save(data)
        self._event("output_port_registered", port_id=port_id, bound_tail=bound_tail)

    def output_port(self, port_id: str) -> Dict[str, Any] | None:
        return self._load()["output_ports"].get(port_id)

    def register_practice_lockers(self, locker_ids: Sequence[str]) -> List[str]:
        """Register exercise counters; they may share numbers with business."""
        data = self._load()
        existing = list(data.get("practice_lockers", []))
        for lid in locker_ids:
            if lid not in existing:
                existing.append(lid)
        data["practice_lockers"] = existing
        self._save(data)
        self._event("practice_lockers_registered", locker_ids=list(locker_ids))
        return existing

    def practice_lockers(self) -> List[str]:
        return list(self._load().get("practice_lockers", []))

    def disable_exercise_locker(self, locker_id: str) -> None:
        data = self._load()
        if locker_id not in data["disabled_exercise_lockers"]:
            data["disabled_exercise_lockers"].append(locker_id)
        self._save(data)
        self._event("exercise_locker_disabled", locker_id=locker_id)

    def disabled_exercise_lockers(self) -> List[str]:
        return list(self._load().get("disabled_exercise_lockers", []))

    # ------------------------------------------------------------- bindings

    def bind_whole_machine(
        self,
        device_id: str,
        *,
        delivery_capability: int = WHOLE_MACHINE_SEATS,
        capability_source: str = "issuance_desk",
        training_commission: str | None = None,
        environment_source: str | None = None,
        expected_batch_prefix: str | None = None,
        expected_mark: str | None = None,
        allowed_lockers: Sequence[str] | None = None,
        output_port: str | None = None,
    ) -> Dict[str, Any]:
        """Fully dedicate one machine (reader + output + receipt authority).

        The ticket's provenance is then the machine identity, not text printed
        on the paper, so a borrowed machine cannot leak production authority.
        """
        dev = self._require_device(device_id)
        data = self._load()
        dev = data["devices"][device_id]
        dev.update(
            {
                "binding": "whole_machine",
                "binding_active": True,
                "delivery_capability": int(delivery_capability),
                "sessions_used": 0,
            }
        )
        dev["options"].update(
            {
                "require_batch_prefix": expected_batch_prefix,
                "require_mark": expected_mark,
                "allowed_lockers": list(allowed_lockers) if allowed_lockers else None,
                "output_port": output_port,
                "capability_source": capability_source,
                "training_commission": training_commission,
                "environment_source": environment_source,
                "issue_ticket": True,
            }
        )
        self._save(data)
        self._event(
            "whole_machine_bound",
            device_id=device_id,
            delivery_capability=delivery_capability,
            capability_source=capability_source,
            training_commission=training_commission,
            environment_source=environment_source,
        )
        return dev

    def bind_output_port(
        self,
        device_id: str,
        port_id: str,
        *,
        delivery_capability: int = WHOLE_MACHINE_SEATS,
        capability_source: str = "issuance_desk",
        training_commission: str | None = None,
        environment_source: str | None = None,
        expected_batch_prefix: str | None = None,
        expected_mark: str | None = None,
        allowed_lockers: Sequence[str] | None = None,
    ) -> Dict[str, Any]:
        """Isolate the run by dedicating the output port instead of the machine."""
        self._require_device(device_id)
        data = self._load()
        dev = data["devices"][device_id]
        dev.update(
            {
                "binding": "output_port",
                "binding_active": True,
                "delivery_capability": int(delivery_capability),
                "sessions_used": 0,
                "bound_port": port_id,
            }
        )
        dev["options"].update(
            {
                "require_batch_prefix": expected_batch_prefix,
                "require_mark": expected_mark,
                "allowed_lockers": list(allowed_lockers) if allowed_lockers else None,
                "output_port": port_id,
                "capability_source": capability_source,
                "training_commission": training_commission,
                "environment_source": environment_source,
                "issue_ticket": True,
            }
        )
        self._save(data)
        self._event(
            "output_port_bound",
            device_id=device_id,
            port_id=port_id,
            delivery_capability=delivery_capability,
            capability_source=capability_source,
            training_commission=training_commission,
            environment_source=environment_source,
        )
        return dev

    def _require_device(self, device_id: str) -> Dict[str, Any]:
        dev = self.device(device_id)
        if dev is None:
            raise ExerciseError(f"unknown device {device_id!r}")
        return dev

    def release_device(self, device_id: str, *, availability: str = "borrowed_elsewhere") -> None:
        """Detach a machine.  It keeps its identity; it loses delivery authority."""
        self._require_device(device_id)
        data = self._load()
        dev = data["devices"][device_id]
        dev["binding_active"] = False
        dev["availability"] = availability
        dev["delivery_capability"] = 0
        self._save(data)
        self._event("device_released", device_id=device_id, availability=availability)

    def replace_output_port(self, port_id: str, *, new_port_id: str) -> None:
        """Swap the dedicated output port; bindings follow the port identity."""
        data = self._load()
        old = data["output_ports"].get(port_id, {})
        data["output_ports"][new_port_id] = {
            "port_id": new_port_id,
            "bound_tail": old.get("bound_tail"),
            "dedicated_to": "exercise",
        }
        # Re-point any binding that referenced the old port.
        for dev in data["devices"].values():
            if dev.get("options", {}).get("output_port") == port_id:
                dev["options"]["output_port"] = new_port_id
            if dev.get("bound_port") == port_id:
                dev["bound_port"] = new_port_id
        self._save(data)
        self._event("output_port_replaced", old_port=port_id, new_port=new_port_id)

    def borrow_seat(self, device_id: str, *, seat: str = "night") -> None:
        """Record a borrowed external seat (still a local, non-production grant)."""
        self._require_device(device_id)
        data = self._load()
        dev = data["devices"][device_id]
        dev["delivery_capability"] = int(dev.get("delivery_capability", 0)) + 1
        dev.setdefault("borrowed_seats", []).append(seat)
        self._save(data)
        self._event("seat_borrowed", device_id=device_id, seat=seat)

    # ------------------------------------------------------------- gating

    def attempt(
        self,
        device_id: str | None,
        *,
        output_port: str | None = None,
        practice_lockers: Sequence[str] | None = None,
        rely_on: str = "dedicated_exit",
        for_delivery: bool = True,
    ) -> Dict[str, Any]:
        """Decide whether a training action can be delivered, and why not."""
        if not device_id:
            return _gate(True, "", "no_device_binding", "no local device binding")
        dev = self.device(device_id)
        if dev is None or not dev.get("known"):
            return _gate(
                False,
                KIND_ENVIRONMENT,
                "unknown_device",
                f"device {device_id!r} is not on the local training inventory",
            )
        if dev.get("availability") == "borrowed_elsewhere":
            return _gate(
                False,
                KIND_INFRASTRUCTURE,
                "device_borrowed_elsewhere",
                f"device {device_id!r} is currently lent out; the counter is unavailable",
            )
        # The two-seat cap bounds concurrent *delivery* sessions, not a
        # receipt-signing action against an already-delivered ticket.
        if for_delivery and dev.get("binding_active"):
            cap = int(dev.get("delivery_capability", 0))
            used = int(dev.get("sessions_used", 0))
            if used >= cap:
                return _gate(
                    False,
                    KIND_INFRASTRUCTURE,
                    "device_session_cap_reached",
                    f"binding can hold {cap} seat(s); already used {used}",
                )
        if rely_on == "message_source":
            if not dev.get("mark_output") or not dev.get("tail_characterization"):
                return _gate(
                    False,
                    KIND_EVIDENCE,
                    "missing_source_evidence",
                    "the seal / message source on the borrowed drive is unreadable",
                )
        practice = dev.get("practice", {})
        cap = practice.get("cap")
        if practice_lockers is not None and cap is not None:
            if len(set(practice_lockers)) > int(cap):
                return _gate(
                    False,
                    KIND_ENVIRONMENT,
                    "outside_practice_cap",
                    f"exercise scoped to {cap} locker(s); got {len(set(practice_lockers))}",
                )
        return _gate(True, "", "ok", "deliverable")

    def note_session(self, device_id: str | None, output_port: str | None, *, seats: int = 1) -> None:
        if not device_id:
            return
        data = self._load()
        dev = data["devices"].get(device_id)
        if dev is None:
            return
        if dev.get("binding_active"):
            dev["sessions_used"] = int(dev.get("sessions_used", 0)) + int(seats)
        self._save(data)
        self._event("session_noted", device_id=device_id, output_port=output_port, seats=seats)

    # ------------------------------------------------------------- pending

    def queue_pending(self, task: Dict[str, Any]) -> Dict[str, Any]:
        """Enqueue a real pending task for work the counter cannot serve now."""
        data = self._load()
        pending = data.setdefault("pending", [])
        record = dict(task)
        record["task_id"] = f"pending-{len(pending) + 1:04d}"
        record["queued_at"] = self.clock()
        pending.append(record)
        self._save(data)
        self._event("pending_task_queued", **record)
        return record

    def pending_tasks(self) -> List[Dict[str, Any]]:
        return list(self._load().get("pending", []))

    # ------------------------------------------------------------- tickets

    def next_ticket_number(self) -> str:
        data = self._load()
        return f"{len(data.get('tickets', {})) + 1:02d}"

    def ticket(self, number: str) -> Dict[str, Any] | None:
        return self._load().get("tickets", {}).get(_normalise_tail(number))

    def ticket_for_digest(self, digest: str) -> Dict[str, Any] | None:
        for payload in self._load().get("tickets", {}).values():
            if payload.get("artifact_digest") == digest:
                return payload
        return None

    def record_ticket(self, ticket: Dict[str, Any]) -> Dict[str, Any]:
        payload = verify_ticket(self.sealer, ticket)
        data = self._load()
        number = _normalise_tail(payload["ticket_number"])
        stored = dict(payload)
        stored["ticket_number"] = number
        stored["mac"] = ticket["mac"]
        stored["sealer_id"] = ticket.get("sealer_id")
        data["tickets"][number] = stored
        self._save(data)
        self._event(
            "ticket_delivered",
            ticket_number=number,
            artifact_digest=payload.get("artifact_digest"),
            kind=payload.get("kind"),
            locker_numbers=payload.get("locker_numbers"),
            locker_ids=payload.get("locker_ids"),
            offline=payload.get("offline_valid"),
            production_authority=False,
        )
        return stored

    def redeems_of(self, number: str) -> List[Dict[str, Any]]:
        number = _normalise_tail(number)
        return [r for r in self._load().get("redemptions", []) if r.get("ticket_number") == number]

    def record_redemption(self, record: Dict[str, Any]) -> Dict[str, Any]:
        data = self._load()
        data.setdefault("redemptions", []).append(record)
        self._save(data)
        self._event("ticket_redeemed", **record)
        return record

    def lookup(self, number: str) -> Dict[str, Any]:
        """Coach lookup by short number: what was actually practised."""
        number = _normalise_tail(number)
        data = self._load()
        ticket = data.get("tickets", {}).get(number)
        if ticket is None:
            raise ExerciseError(f"no practice ticket with number {number!r}")
        return {
            "ticket_number": number,
            "environment": ENV_EXERCISE,
            "production_authority": False,
            "locker_ids": ticket.get("locker_ids", []),
            "locker_numbers": ticket.get("locker_numbers", []),
            "assignments": ticket.get("assignments", []),
            "delivered_at": ticket.get("issued_at"),
            "device_id": ticket.get("device_id"),
            "batch": ticket.get("batch"),
            "redeemed": bool(self.redeems_of(number)),
            "redemptions": self.redeems_of(number),
            "disabled": any(
                lid in data.get("disabled_exercise_lockers", [])
                for lid in ticket.get("locker_ids", [])
            ),
        }

    # ------------------------------------------------------------- production present

    def record_production_present(
        self, number: str, *, user: str = "business-desk", reason: str = "exercise_ticket_not_production"
    ) -> Dict[str, Any]:
        """Record an attempt to cash an exercise ticket at the business counter.

        Always denied and always traceable by number, so a wrong cabin number
        can never become business authority.
        """
        number = _normalise_tail(number)
        data = self._load()
        known = number in data.get("tickets", {})
        incident = {
            "time": self.clock(),
            "ticket_number": number,
            "user": user,
            "reason": reason,
            "known_exercise_ticket": known,
            "allowed": False,
        }
        data.setdefault("incidents", []).append(incident)
        self._save(data)
        self._event("cross_environment_presented", **incident)
        return {
            "opened": False,
            "allowed": False,
            "reason": reason,
            "ticket_number": number,
            "incident": incident,
            "traceable": True,
            "known_exercise_ticket": known,
        }

    def incidents(self) -> List[Dict[str, Any]]:
        return list(self._load().get("incidents", []))

    def status(self) -> Dict[str, Any]:
        data = self._load()
        return {
            "schema": data.get("schema"),
            "devices": data.get("devices", {}),
            "output_ports": data.get("output_ports", {}),
            "practice_lockers": data.get("practice_lockers", []),
            "disabled_exercise_lockers": data.get("disabled_exercise_lockers", []),
            "tickets": data.get("tickets", {}),
            "incidents": data.get("incidents", []),
            "pending": data.get("pending", []),
        }


# ---------------------------------------------------------------------------
# Exercise terminal (reuses the real issue / feed / query code)
# ---------------------------------------------------------------------------

class ExerciseTerminal(RecoveryTerminal):
    """Recovery terminal on the exercise side.

    Re-uses ``RecoveryTerminal``'s verification, staging, receipt checking and
    query surface, but its catalog only contains exercise artifacts that carry
    a locally issued practice ticket, and ``production_authority`` is ``False``.
    """

    ENVIRONMENT = ENV_EXERCISE

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        sealer: TestSealer | None = None,
        registry: TrainingRegistry | None = None,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self._registry_override = registry
        self._explicit_clock = clock
        base = Path(root)
        # Must exist before ``super().__init__`` calls our overridden activate.
        self.tickets_dir = base / "tickets"
        self.active_dir = base / "active"
        self.view_path = base / "view.json"
        self.tickets_dir.mkdir(parents=True, exist_ok=True)
        self.active_dir.mkdir(parents=True, exist_ok=True)
        super().__init__(root, sealer=sealer, clock=clock)
        if not self.view_path.exists():
            _atomic_write_json(self.view_path, self._empty_view())
        self.activate(reason="exercise_startup")

    def _empty_view(self) -> Dict[str, Any]:
        return {
            "schema": self.CATALOG_SCHEMA,
            "environment": ENV_EXERCISE,
            "production_authority": False,
            "version": 0,
            "artifacts": {},
        }

    @property
    def registry(self) -> TrainingRegistry:
        if self._registry_override is not None:
            return self._registry_override
        return TrainingRegistry(
            self.root / "training-registry.json",
            sealer=self.sealer,
            clock=self._explicit_clock,
        )

    # The parent's activate would build a production catalog; replace it with
    # a ticket-gated exercise view.
    def activate(self, *, reason: str = "activate") -> Dict[str, Any]:
        return self._rebuild_view(reason=reason)

    # ------------------------------------------------------------- view

    def _ticket_path(self, digest: str) -> Path:
        return self.tickets_dir / (self._safe_digest_name(digest) + ".json")

    def _has_ticket(self, digest: str) -> bool:
        return self._ticket_path(digest).exists()

    def _exercise_index(self) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for art in self.verified_artifacts():
            if self.is_revoked(art):
                continue
            if art["header"].get("environment") != ENV_EXERCISE:
                continue
            if not self._has_ticket(art["digest"]):
                continue
            out[art["digest"]] = art
        return out

    def _ready_exercise(self, duty: Dict[str, Any], by_digest: Dict[str, Dict[str, Any]]) -> bool:
        for dep_obj in duty["header"].get("dependencies", []):
            dep = by_digest.get(dep_obj.get("digest"))
            if dep is None or dep["header"].get("environment") != ENV_EXERCISE:
                return False
        return True

    def _rebuild_view(self, *, reason: str = "activate") -> Dict[str, Any]:
        by_digest = self._exercise_index()
        selection: Dict[str, Dict[str, Any]] = {}
        current = self.current_manifest().get("artifacts", {})

        contacts = [a for a in by_digest.values() if a["header"]["kind"] == "contacts"]
        if contacts:
            cur = current.get("contacts", {}).get("digest")

            def contact_key(a: Dict[str, Any]) -> tuple:
                return (int(a["header"]["generation"]), 1 if a["digest"] == cur else 0,
                        a["header"].get("issued_at", ""), a["digest"])

            selection["contacts"] = max(contacts, key=contact_key)

        cur_duty = current.get("duty", {}).get("digest")

        def gen_key(a: Dict[str, Any]) -> tuple:
            return (int(a["header"]["generation"]), 1 if a["digest"] == cur_duty else 0,
                    a["header"].get("issued_at", ""), a["digest"])

        duties = sorted(
            (a for a in by_digest.values() if a["header"]["kind"] == "duty"),
            key=gen_key,
            reverse=True,
        )
        for duty in duties:
            if self._ready_exercise(duty, by_digest):
                selection["duty"] = duty
                for dep_obj in duty["header"].get("dependencies", []):
                    selection[dep_obj["kind"]] = by_digest[dep_obj["digest"]]
                break
        if "duty" not in selection:
            lockers = [a for a in by_digest.values() if a["header"]["kind"] == "lockers"]
            if lockers:
                cur_lockers = current.get("lockers", {}).get("digest")
                selection["lockers"] = max(
                    lockers,
                    key=lambda a: (int(a["header"]["generation"]),
                                   1 if a["digest"] == cur_lockers else 0,
                                   a["header"].get("issued_at", ""), a["digest"]),
                )

        manifest = self._empty_view()
        manifest["reason"] = reason
        manifest["created_at"] = self.clock()
        for kind, art in sorted(selection.items()):
            filename = f"{kind}.csv"
            (self.active_dir / filename).write_text(art["body"], encoding="utf-8")
            manifest["artifacts"][kind] = {
                "file": str((self.active_dir / filename).resolve()),
                "artifact_id": art["artifact_id"],
                "digest": art["digest"],
                "batch": art["header"]["batch"],
                "generation": art["header"]["generation"],
                "issued_at": art["header"]["issued_at"],
                "body_sha256": art["header"]["body_sha256"],
                "environment": ENV_EXERCISE,
                "production_authority": False,
                "dependencies": art["header"].get("dependencies", []),
            }
        _atomic_write_json(self.view_path, manifest)
        return {
            "environment": ENV_EXERCISE,
            "production_authority": False,
            "active": {k: v["digest"] for k, v in manifest["artifacts"].items()},
        }

    def current_manifest(self) -> Dict[str, Any]:
        return _load_json(self.view_path, self._empty_view())

    def view(self) -> Dict[str, Any]:
        return self.current_manifest()

    def feed_file(
        self,
        path: str | os.PathLike[str],
        *,
        device_id: str | None = None,
        options: Dict[str, Any] | None = None,
        expected_batch: str | None = None,
        strict: bool = False,
        rely_on: str = "dedicated_exit",
    ) -> Dict[str, Any]:
        return self.feed_bytes(
            Path(path).read_bytes(),
            source=str(path),
            device_id=device_id,
            options=options,
            expected_batch=expected_batch,
            strict=strict,
            rely_on=rely_on,
        )

    def active_assignments(self) -> List[Dict[str, Any]]:
        """The (person, locker, date) assignments of the mounted exercise duty."""
        manifest = self.current_manifest()
        arts = manifest.get("artifacts", {})
        if "duty" not in arts:
            return []
        duty_art = self.get_artifact(arts["duty"]["digest"])
        if duty_art is None:
            return []
        locker_numbers: Dict[str, str] = {}
        for dep_obj in duty_art["header"].get("dependencies", []):
            dep = self.get_artifact(dep_obj.get("digest", ""))
            if dep is not None:
                for r in _csv_rows(dep["body"]):
                    lid = r.get("locker_id", "")
                    num = r.get("locker_number") or r.get("number") or ""
                    if lid:
                        locker_numbers[lid] = num
        out: List[Dict[str, Any]] = []
        for r in _csv_rows(duty_art["body"]):
            lid = r.get("locker_id", "")
            out.append(
                {
                    "person_id": r.get("person_id"),
                    "date": r.get("date"),
                    "shift": r.get("shift"),
                    "locker_id": lid,
                    "locker_number": locker_numbers.get(lid, ""),
                }
            )
        return out

    # ------------------------------------------------------------- feed gate

    def feed_bytes(
        self,
        data: bytes,
        *,
        source: str = "<bytes>",
        device_id: str | None = None,
        options: Dict[str, Any] | None = None,
        expected_batch: str | None = None,
        strict: bool = False,
        rely_on: str = "dedicated_exit",
    ) -> Dict[str, Any]:
        merged: Dict[str, Any] = {}
        if device_id:
            merged.update(self.registry.device_options(device_id))
        if options:
            merged.update(options)
        output_port = merged.get("output_port")

        result: Dict[str, Any] = {
            "source": source,
            "environment": ENV_EXERCISE,
            "production_authority": False,
            "accepted": True,
            "exercised": False,
            "records": 0,
            "verified": [],
            "already_verified": [],
            "rejected": [],
            "reasons": [],
            "delivered": [],
            "device_id": device_id,
            "pending_task": None,
        }

        gate = self.registry.attempt(
            device_id,
            output_port=output_port,
            practice_lockers=merged.get("allowed_lockers"),
            rely_on=rely_on,
        )
        if not gate["ok"]:
            result["accepted"] = False
            result["kind"] = gate["kind"]
            result["reasons"].append(gate["reason"])
            result["rejected"].append(
                {"error": gate["message"], "reason": gate["reason"], "kind": gate["kind"]}
            )
            if gate["kind"] == KIND_INFRASTRUCTURE:
                # Not an environment refusal: this is real work to be queued.
                result["pending_task"] = self.registry.queue_pending(
                    {
                        "device_id": device_id,
                        "output_port": output_port,
                        "reason": gate["reason"],
                        "source": source,
                    }
                )
            self._event(
                "exercise_feed_blocked",
                device_id=device_id,
                reason=gate["reason"],
                kind=gate["kind"],
            )
            return result

        self.tmp.mkdir(parents=True, exist_ok=True)
        self.staging.mkdir(parents=True, exist_ok=True)
        previous = self.buffer_path.read_bytes() if self.buffer_path.exists() else b""
        blob = previous + data
        if b"\n" in blob:
            complete, remainder = blob.rsplit(b"\n", 1)
            lines = complete.split(b"\n")
        else:
            lines = []
            remainder = blob
        self.buffer_path.write_bytes(remainder)

        for raw in lines:
            if not raw.strip():
                continue
            result["records"] += 1
            try:
                record = json.loads(raw.decode("utf-8"))
                if not isinstance(record, dict):
                    raise ProtocolError("tape record is not an object")
                status = self._ingest_record(record, merged)
                if status in ("verified", "already_verified"):
                    result[status].append(record["digest"])
            except (ProtocolError, ReceiptError, ExerciseError, KeyError, ValueError) as e:
                result["rejected"].append({"error": str(e)})
                result["reasons"].append(str(e))
                self._event("exercise_record_rejected", source=source, error=str(e))
                if strict:
                    raise ExerciseError(str(e)) from e

        if result["verified"]:
            delivered_ok = False
            for digest in result["verified"]:
                try:
                    delivery = self._maybe_deliver(digest, merged, device_id)
                except ExerciseError as e:
                    result["rejected"].append({"error": str(e)})
                    result["reasons"].append(str(e))
                    self._event("exercise_delivery_refused", digest=digest, error=str(e))
                    continue
                if delivery is not None:
                    result["delivered"].append(delivery)
                    result["exercised"] = True
                    delivered_ok = True
            self.activate(reason="after_exercise_feed")
            if delivered_ok and any(d.get("new") for d in result["delivered"]):
                # A whole-volume feed is one delivery session / seat.
                self.registry.note_session(device_id, output_port, seats=1)

        if not result["exercised"] and not result["rejected"]:
            result["reasons"].append("no_deliverable_exercise_artifact")
        return result

    def _ingest_record(self, record: Dict[str, Any], options: Dict[str, Any]) -> str:
        kind = record.get("record")
        digest = record.get("digest")
        if not isinstance(digest, str) or not digest.startswith("sha256:"):
            raise ProtocolError("tape record lacks a valid digest")

        expected_mark = options.get("require_mark")
        if expected_mark is not None and record.get("mark") != expected_mark:
            raise ExerciseError(f"wrong mark {record.get('mark')!r}; expected {expected_mark!r}")

        if kind == "head":
            header = record.get("header") or {}
            env = header.get("environment", ENV_PRODUCTION)
            if env != ENV_EXERCISE:
                raise ExerciseError("production artifact cannot run in the exercise environment")
            prefix = options.get("require_batch_prefix")
            if prefix is not None and not str(header.get("batch", "")).startswith(prefix):
                raise ExerciseError(
                    f"wrong roll {header.get('batch')!r}; expected prefix {prefix!r}"
                )

        return self.feed_record(record).get("status", "")

    def _maybe_deliver(
        self, digest: str, options: Dict[str, Any], device_id: str | None
    ) -> Dict[str, Any] | None:
        if options.get("issue_ticket") is False:
            return None
        art = self.get_artifact(digest)
        if art is None or art["header"].get("environment") != ENV_EXERCISE:
            return None

        assignments = self._assignments(art)
        locker_ids = list(dict.fromkeys(a["locker_id"] for a in assignments if a.get("locker_id")))
        locker_numbers = list(dict.fromkeys(a["locker_number"] for a in assignments if a.get("locker_number")))

        allowed = options.get("allowed_lockers")
        if allowed is not None:
            outside = [lid for lid in locker_ids if lid not in set(allowed)]
            if outside:
                raise ExerciseError(f"artifact touches lockers outside the practice scope: {outside}")

        output_port = options.get("output_port")
        existing = self.registry.ticket_for_digest(digest)
        if existing is not None:
            number, is_new = existing["ticket_number"], False
        else:
            number, is_new = self.registry.next_ticket_number(), True

        payload = ticket_payload(
            ticket_number=number,
            artifact_digest=digest,
            artifact_id=art["artifact_id"],
            kind=art["header"]["kind"],
            batch=art["header"]["batch"],
            assignments=assignments,
            locker_ids=locker_ids,
            locker_numbers=locker_numbers,
            issued_at=existing["issued_at"] if existing else self.clock(),
            device_id=device_id,
            output_port=output_port,
            offline=bool(options.get("offline", False)),
        )
        ticket = seal_ticket(self.sealer, payload)
        registered = self.registry.record_ticket(ticket)
        _atomic_write_json(self._ticket_path(digest), {"ticket": ticket, "payload": registered})
        index = self.tickets_dir / "tickets.jsonl"
        with index.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ticket": ticket, "payload": registered}, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        self._event(
            "exercise_ticket_issued",
            ticket_number=registered["ticket_number"],
            artifact_digest=digest,
            kind=art["header"]["kind"],
            production_authority=False,
        )
        return {
            "ticket_number": registered["ticket_number"],
            "artifact_digest": digest,
            "artifact_id": art["artifact_id"],
            "kind": art["header"]["kind"],
            "locker_ids": locker_ids,
            "locker_numbers": locker_numbers,
            "offline_valid": bool(options.get("offline", False)),
            "production_authority": False,
            "new": is_new,
        }

    def _assignments(self, artifact: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Resolve (person, locker id, locker number, date, shift) assignments."""
        kind = artifact["header"]["kind"]
        rows = _csv_rows(artifact["body"])
        if kind == "duty":
            numbers: Dict[str, str] = {}
            for dep_obj in artifact["header"].get("dependencies", []):
                dep = self.get_artifact(dep_obj.get("digest", ""))
                if dep is not None:
                    for r in _csv_rows(dep["body"]):
                        lid = r.get("locker_id", "")
                        if lid:
                            numbers[lid] = r.get("locker_number") or r.get("number") or ""
            return [
                {
                    "person_id": r.get("person_id"),
                    "date": r.get("date"),
                    "shift": r.get("shift"),
                    "locker_id": r.get("locker_id", ""),
                    "locker_number": numbers.get(r.get("locker_id", ""), ""),
                }
                for r in rows
            ]
        if kind == "lockers":
            return [
                {
                    "person_id": None,
                    "date": None,
                    "shift": None,
                    "locker_id": r.get("locker_id", ""),
                    "locker_number": r.get("locker_number") or r.get("number") or "",
                }
                for r in rows
            ]
        return []

    # ------------------------------------------------------------- redeem

    def redeem(
        self,
        number: str,
        *,
        device_id: str | None = None,
        output_port: str | None = None,
        rely_on: str = "dedicated_exit",
        person_id: str | None = None,
        date: str | None = None,
    ) -> Dict[str, Any]:
        """Sign a training receipt for a practice ticket, if still authorised.

        A ticket keeps its acceptance number even when the receipt cannot be
        signed (disabled locker, or the active exercise roster no longer
        assigns those lockers to the practising person).
        """
        number = _normalise_tail(number)
        ticket = self.registry.ticket(number)
        if ticket is None:
            return {
                "redeemed": False,
                "signed": False,
                "kind": KIND_ENVIRONMENT,
                "reason": "unknown_ticket",
                "message": f"no practice ticket {number!r}",
                "production_authority": False,
            }

        disabled = [
            lid
            for lid in ticket.get("locker_ids", [])
            if lid in self.registry.disabled_exercise_lockers()
        ]
        if disabled:
            self._event("exercise_redeem_refused", ticket_number=number, reason="exercise_locker_disabled")
            return {
                "redeemed": False,
                "signed": False,
                "ticket_number": number,
                "kind": KIND_INFRASTRUCTURE,
                "reason": "exercise_locker_disabled",
                "message": f"practice locker(s) {disabled} are switched off; acceptance number "
                f"{number} is kept but cannot be signed as redeemed",
                "production_authority": False,
            }

        gate = self.registry.attempt(
            device_id,
            output_port=output_port,
            practice_lockers=ticket.get("locker_ids"),
            rely_on=rely_on,
            for_delivery=False,
        )
        if not gate["ok"]:
            self._event("exercise_redeem_refused", ticket_number=number, reason=gate["reason"])
            return {
                "redeemed": False,
                "signed": False,
                "ticket_number": number,
                "kind": gate["kind"],
                "reason": gate["reason"],
                "message": gate["message"],
                "production_authority": False,
            }

        if rely_on == "dedicated_exit" and output_port:
            port = self.registry.output_port(output_port)
            if port is None or port.get("dedicated_to") != "exercise":
                return {
                    "redeemed": False,
                    "signed": False,
                    "ticket_number": number,
                    "kind": KIND_ENVIRONMENT,
                    "reason": "output_port_not_dedicated",
                    "message": f"output port {output_port!r} is not dedicated to training",
                    "production_authority": False,
                }

        # Authorisation: the active exercise roster must still contain the
        # ticket's assignments (optionally narrowed to one person).
        active = self.active_assignments()
        wanted = [
            a
            for a in ticket.get("assignments", [])
            if (person_id is None or a.get("person_id") == person_id)
            and (date is None or a.get("date") == date)
        ]
        if ticket.get("assignments") and not wanted:
            return {
                "redeemed": False,
                "signed": False,
                "ticket_number": number,
                "kind": KIND_ENVIRONMENT,
                "reason": "no_matching_assignment",
                "message": f"ticket {number} has no assignment for the requested practitioner",
                "production_authority": False,
            }
        if wanted:
            active_keys = {
                (a.get("person_id"), a.get("locker_id"), a.get("date"), a.get("shift"))
                for a in active
            }
            missing = [
                a
                for a in wanted
                if (a.get("person_id"), a.get("locker_id"), a.get("date"), a.get("shift"))
                not in active_keys
            ]
            if missing:
                self._event(
                    "exercise_redeem_refused",
                    ticket_number=number,
                    reason="authorization_changed",
                )
                return {
                    "redeemed": False,
                    "signed": False,
                    "ticket_number": number,
                    "kind": KIND_AUTHORIZATION,
                    "reason": "authorization_changed",
                    "message": "the active exercise roster no longer assigns these lockers to "
                    "the practising person; the practice receipt cannot be signed",
                    "missing_assignments": missing,
                    "production_authority": False,
                }

        signed = seal_training_receipt(
            self.sealer,
            ticket_number=number,
            assignments=wanted or ticket.get("assignments", []),
            signed_at=self.clock(),
            device_id=device_id,
            output_port=output_port,
        )
        effective = wanted or ticket.get("assignments", [])
        effective_numbers = list(
            dict.fromkeys(a["locker_number"] for a in effective if a.get("locker_number"))
        )
        record = {
            "ticket_number": number,
            "time": self.clock(),
            "device_id": device_id,
            "output_port": output_port,
            "rely_on": rely_on,
            "assignments": effective,
            "locker_ids": ticket.get("locker_ids", []),
            "locker_numbers": effective_numbers or ticket.get("locker_numbers", []),
            "environment": ENV_EXERCISE,
            "production_authority": False,
        }
        self.registry.record_redemption(record)
        return {
            "redeemed": True,
            "signed": True,
            "ticket_number": number,
            "locker_ids": record["locker_ids"],
            "locker_numbers": record["locker_numbers"],
            "assignments": record["assignments"],
            "environment": ENV_EXERCISE,
            "production_authority": False,
            "opened_lockers": record["locker_numbers"],
            "receipt": signed,
            "receipt_valid": self._verify_receipt(signed),
        }

    def _verify_receipt(self, receipt: Dict[str, Any]) -> bool:
        try:
            payload = self.sealer.verify(receipt)
        except ReceiptError:
            return False
        return (
            payload.get("schema") == RECEIPT_SCHEMA
            and payload.get("environment") == ENV_EXERCISE
            and payload.get("production_authority") is False
        )


def build_exercise_batch(
    *,
    batch: str,
    contacts_body: str,
    lockers_body: str,
    duty_body: str,
    issued_at: str,
    sealer: TestSealer,
    contacts_gen: int = 1,
    lockers_gen: int = 1,
    duty_gen: int = 1,
    issuer: str = "exercise-issuing-seat",
) -> List[Dict[str, Any]]:
    """Build a fully sealed exercise volume (same code path as production)."""
    contacts = build_artifact(
        batch=batch,
        kind="contacts",
        generation=contacts_gen,
        body=contacts_body,
        issued_at=issued_at,
        issuer=issuer,
        environment=ENV_EXERCISE,
    )
    lockers = build_artifact(
        batch=batch,
        kind="lockers",
        generation=lockers_gen,
        body=lockers_body,
        issued_at=issued_at,
        issuer=issuer,
        environment=ENV_EXERCISE,
    )
    duty = build_artifact(
        batch=batch,
        kind="duty",
        generation=duty_gen,
        body=duty_body,
        issued_at=issued_at,
        issuer=issuer,
        environment=ENV_EXERCISE,
        dependencies=[dependency_pin(lockers)],
    )
    for art in (contacts, lockers, duty):
        seal_artifact(art, sealer)
    return [contacts, lockers, duty]


# ---------------------------------------------------------------------------
# Production front desk (the real business counter)
# ---------------------------------------------------------------------------

class ProductionFrontDesk:
    """The business counter.  It admits strictly from the real catalog.

    A production *paper slip* is a short number tied to a roll (issuance batch)
    and, through the real roster, to a person and locker.  Origin is resolved
    from the presented roll/port, never from the digits: a practice ticket or a
    slip from another roll is refused and made traceable.
    """

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        sealer: TestSealer | None = None,
        training_registry: TrainingRegistry | None = None,
        slipbook_path: str | os.PathLike[str] | None = None,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        from .query import QueryEndpoint

        self.terminal = RecoveryTerminal(root, sealer=sealer, clock=clock)
        self.query = QueryEndpoint(root, terminal=self.terminal)
        self.registry = training_registry
        self.clock = clock
        self.slipbook_path = Path(slipbook_path) if slipbook_path else self.terminal.root / "production-slipbook.json"
        if not self.slipbook_path.exists():
            _atomic_write_json(
                self.slipbook_path,
                {"schema": SLIPBOOK_SCHEMA, "slips": {}, "incidents": []},
            )

    # ------------------------------------------------------------- slipbook

    def _book(self) -> Dict[str, Any]:
        return _load_json(self.slipbook_path, {"schema": SLIPBOOK_SCHEMA, "slips": {}, "incidents": []})

    def _save_book(self, book: Dict[str, Any]) -> None:
        _atomic_write_json(self.slipbook_path, book)

    def issue_slip(
        self,
        number: str,
        *,
        locker_id: str,
        person_id: str,
        batch: str,
        date: str | None = None,
    ) -> Dict[str, Any]:
        """Record a real paper slip tied to one production roll."""
        number = _normalise_tail(number)
        book = self._book()
        slip = {
            "number": number,
            "environment": ENV_PRODUCTION,
            "locker_id": locker_id,
            "person_id": person_id,
            "batch": batch,
            "date": date,
            "issued_at": self.clock(),
        }
        book["slips"][number] = slip
        self._save_book(book)
        return slip

    def _incident(self, number: str, reason: str, **extra: Any) -> Dict[str, Any]:
        book = self._book()
        incident = {"time": self.clock(), "number": _normalise_tail(number), "reason": reason}
        incident.update(extra)
        book.setdefault("incidents", []).append(incident)
        self._save_book(book)
        return incident

    def incidents(self) -> List[Dict[str, Any]]:
        return list(self._book().get("incidents", []))

    def trace(self, number: str) -> Dict[str, Any]:
        """Look up everything known about a short number (production side)."""
        number = _normalise_tail(number)
        book = self._book()
        slip = book.get("slips", {}).get(number)
        exercise = self.registry.ticket(number) if self.registry else None
        registry_incidents = self.registry.incidents() if self.registry else []
        incidents = [
            i
            for i in book.get("incidents", []) + registry_incidents
            if i.get("number") == number or i.get("ticket_number") == number
        ]
        return {
            "number": number,
            "production_slip": slip,
            "exercise_ticket": exercise,
            "origins": [
                o
                for o, present in (("production", slip), ("exercise", exercise))
                if present
            ],
            "incidents": incidents,
            "production_authority": slip is not None,
        }

    # ------------------------------------------------------------- admitting

    def open_locker(self, locker_id: str, *, date: str | None = None, person_id: str | None = None) -> Dict[str, Any]:
        """Open only if the *real* mounted duty roster assigns this locker."""
        try:
            roster = self.query.duty_roster(date)
        except Exception as e:  # noqa: BLE001 - surface the business reason
            return {"opened": False, "reason": str(e), "source": "production"}
        for row in roster:
            if row.get("locker_id") != locker_id:
                continue
            if person_id is not None and row.get("person_id") != person_id:
                return {
                    "opened": False,
                    "locker_id": locker_id,
                    "reason": "locker is not assigned to this person on the real roster",
                    "source": "production",
                }
            return {
                "opened": True,
                "locker_id": locker_id,
                "locker_number": row.get("locker_number"),
                "person_id": row.get("person_id"),
                "source": "production",
                "artifact_id": row.get("duty_artifact_id"),
            }
        return {
            "opened": False,
            "locker_id": locker_id,
            "reason": "locker is not on the real duty roster",
            "source": "production",
        }

    def present_slip(
        self,
        number: str,
        *,
        origin_batch: str | None = None,
        origin_port: str | None = None,
        user: str = "business-desk",
    ) -> Dict[str, Any]:
        """Present a short-numbered item at the business counter.

        Origin is decided by the roll it was printed from (or the output port
        that produced it), never by the digits.  Exercise origin is always
        refused; a production slip from the wrong roll is refused but the
        attempt is recorded and traceable.
        """
        number = _normalise_tail(number)

        # 1. Output-port origin: a port dedicated to training can only carry
        #    exercise output.
        if origin_port is not None and self.registry is not None:
            port = self.registry.output_port(origin_port)
            if port is not None and port.get("dedicated_to") == "exercise":
                return self.registry.record_production_present(
                    number, user=user, reason="exercise_output_port_not_production"
                )

        book = self._book()
        slip = book.get("slips", {}).get(number)
        exercise = self.registry.ticket(number) if self.registry else None

        # 2. Explicit roll origin disambiguates same-digit collisions.
        if origin_batch is not None:
            if exercise is not None and origin_batch == exercise.get("batch"):
                return self.registry.record_production_present(number, user=user)
            if slip is None:
                incident = self._incident(number, "unknown_slip", user=user, presented_roll=origin_batch)
                return {
                    "opened": False,
                    "allowed": False,
                    "reason": "unknown_slip",
                    "number": number,
                    "incident": incident,
                    "traceable": True,
                    "source": "production",
                }
            if origin_batch != slip["batch"]:
                incident = self._incident(
                    number,
                    "another_roll_receipt",
                    presented_roll=origin_batch,
                    slip_roll=slip["batch"],
                )
                return {
                    "opened": False,
                    "allowed": False,
                    "reason": "another_roll_receipt",
                    "number": number,
                    "incident": incident,
                    "traceable": True,
                    "source": "production",
                }
            return self._admit_slip(number, slip)

        # 3. No roll origin: digits alone are not enough when the number is
        #    ambiguous across environments.
        if slip is not None and exercise is not None:
            incident = self._incident(number, "ambiguous_origin")
            return {
                "opened": False,
                "allowed": False,
                "reason": "ambiguous_origin",
                "number": number,
                "incident": incident,
                "traceable": True,
                "source": "production",
            }
        if exercise is not None:
            return self.registry.record_production_present(number, user=user)
        if slip is None:
            incident = self._incident(number, "unknown_slip", user=user)
            return {
                "opened": False,
                "allowed": False,
                "reason": "unknown_slip",
                "number": number,
                "incident": incident,
                "traceable": True,
                "source": "production",
            }
        return self._admit_slip(number, slip)

    def _admit_slip(self, number: str, slip: Dict[str, Any]) -> Dict[str, Any]:
        opened = self.open_locker(
            slip["locker_id"],
            date=slip.get("date"),
            person_id=slip.get("person_id"),
        )
        return {
            **opened,
            "number": number,
            "allowed": opened.get("opened", False),
            "source": "production",
        }

    def present_ticket(self, number: str, *, user: str = "business-desk") -> Dict[str, Any]:
        """Exercise tickets are always refused here, and the attempt is logged."""
        if self.registry is None:
            return {"opened": False, "allowed": False, "reason": "no training registry attached", "source": "production"}
        result = self.registry.record_production_present(number, user=user)
        result["source"] = "production"
        return result
