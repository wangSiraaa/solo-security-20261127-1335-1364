"""Slot-managed, multi-tenant staging service for a shared tape receiver.

The recovery terminal already keeps *unverified* tape fragments in a throw-away
``tmp/`` area and only mounts an artifact after the original sealer receipt
checks out.  This module adds the missing resource contract for two (or more)
duty rooms that share one receiver and one small staging disk:

* accounting is per ``(tenant, work order, original artifact)``;
* only complete body lines occupy data slots -- issuance heads, receipts,
  partial byte buffers and resubmission notes live in a separate control area;
* a line is counted once, so re-submitting the same line after a break costs no
  extra slot;
* holds carry a deadline.  A ``non-returnable`` hold is honoured across a
  restart until that moment and may never be reclaimed for someone else's
  guarantee.  A ``returnable`` hold can be reclaimed, and the sender is told
  exactly which line index to re-submit from;
* a guarantee order is accepted only if every room's commitments (guaranteed
  slots plus preserved non-returnable lines) still fit the disk.

Contract chosen here (the second one allowed by the exercise): an ordinary
volume may borrow unused urgent space, but when the urgent volume needs room
only the *re-submittable* part of an ordinary hold may be returned.  Before
promising a non-returnable ordinary line the service checks the commitment
budget; if it would over-promise it refuses and suggests a returnable hold.

``staging.json`` is the accounting document and is atomically replaced, so a
different process can always read actual occupancy, the next resumable line
position and the retention deadline.  Control blobs live under ``control/`` and
never consume a slot.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

STATE_SCHEMA = "duty-tape.staging/v1"
HOLD_RETURNABLE = "returnable"
HOLD_NON_RETURNABLE = "non-returnable"
DEFAULT_SLOTS = 4
DEFAULT_HOLD_SECONDS = 24 * 3600


class StagingError(RuntimeError):
    pass


def parse_time(text: str) -> datetime:
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def format_time(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _now_text() -> str:
    return format_time(datetime.now(timezone.utc))


class StagingService:
    """Durable slot accounting shared by every room on one receiver."""

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        clock: Callable[[], str] | None = None,
    ) -> None:
        self.root = Path(root)
        self.path = self.root / "staging.json"
        self.control = self.root / "control"
        self.resubmit_path = self.control / "resubmit.jsonl"
        self.clock = clock or _now_text
        self.root.mkdir(parents=True, exist_ok=True)
        self.control.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self._write(self._empty())

    # ------------------------------------------------------------- plumbing

    @staticmethod
    def _empty() -> Dict[str, Any]:
        return {
            "schema": STATE_SCHEMA,
            "slots": 0,
            "default_hold_seconds": DEFAULT_HOLD_SECONDS,
            "tenants": {},
            "guarantees": {},
            "holds": [],
        }

    def _load(self) -> Dict[str, Any]:
        try:
            with self.path.open("r", encoding="utf-8") as f:
                state = json.load(f)
        except FileNotFoundError as e:  # pragma: no cover - defensive
            raise StagingError("staging state is missing") from e
        if not isinstance(state, dict) or state.get("schema") != STATE_SCHEMA:
            raise StagingError("staging state is corrupt or from another schema")
        return state

    def _write(self, state: Dict[str, Any]) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, sort_keys=True, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def _now(self) -> datetime:
        return parse_time(self.clock())

    def state(self) -> Dict[str, Any]:
        """Read the raw accounting document (a deep copy)."""
        return json.loads(json.dumps(self._load()))

    # ---------------------------------------------------------------- setup

    def set_slots(self, slots: int) -> Dict[str, Any]:
        if slots < 1:
            raise StagingError("slots must be positive")
        state = self._load()
        used = self._used_slots(state)
        if slots < used:
            raise StagingError(
                f"cannot shrink the shared disk to {slots}: {used} line slots occupied"
            )
        state["slots"] = int(slots)
        self._write(state)
        return {"slots": int(slots), "used_slots": used}

    def set_default_hold(self, seconds: int) -> Dict[str, Any]:
        if seconds < 0:
            raise StagingError("hold seconds must be non-negative")
        state = self._load()
        state["default_hold_seconds"] = int(seconds)
        self._write(state)
        return {"default_hold_seconds": int(seconds)}

    # ------------------------------------------------------------- lookups

    @staticmethod
    def _order_key(tenant: str, work_order: str, kind: str, digest: str) -> str:
        return f"{tenant}/{work_order}/{kind}/{digest}"

    @staticmethod
    def _used_slots(state: Dict[str, Any]) -> int:
        return sum(
            len(order.get("lines", {}))
            for bucket in state["tenants"].values()
            for order in bucket.get("orders", {}).values()
        )

    def _find_guarantee(self, state: Dict[str, Any], work_order: str) -> Optional[Dict[str, Any]]:
        for guarantee in state["guarantees"].values():
            if guarantee.get("work_order") == work_order:
                return guarantee
        return None

    def _find_order(
        self, state: Dict[str, Any], *, tenant: str, work_order: str, kind: str, digest: str
    ) -> Optional[Dict[str, Any]]:
        order = state["tenants"].get(tenant, {}).get("orders", {}).get(
            self._order_key(tenant, work_order, kind, digest)
        )
        return order

    def _digest_owner(self, state: Dict[str, Any], digest: str) -> Optional[str]:
        for tenant, bucket in state["tenants"].items():
            for order in bucket.get("orders", {}).values():
                if order.get("digest") == digest:
                    return tenant
        return None

    @staticmethod
    def next_resume_index(state: Dict[str, Any], order: Dict[str, Any]) -> int:
        total = int(order.get("line_count", 0))
        present = {int(i) for i in order.get("lines", {})}
        i = 0
        while i in present:
            i += 1
        return min(i, total) if total else i

    # ---------------------------------------------------------- commitments

    def _tenant_usage(self, state: Dict[str, Any], tenant: str) -> Dict[str, Any]:
        orders = state["tenants"].get(tenant, {}).get("orders", {})
        guarantee = state["guarantees"].get(tenant)
        guaranteed_work_order = guarantee["work_order"] if guarantee else None
        preserved = sum(
            1
            for order in orders.values()
            if order.get("hold_kind") == HOLD_NON_RETURNABLE
            and order.get("work_order") != guaranteed_work_order
            for _ in order.get("lines", {})
        )
        return {
            "tenant": tenant,
            "slots_used": sum(len(o.get("lines", {})) for o in orders.values()),
            "lines_preserved_non_returnable": preserved,
            "guaranteed_slots": int(guarantee["slots"]) if guarantee else 0,
            "guarantee_work_order": guaranteed_work_order,
            "orders": len(orders),
        }

    def _commitments_of(self, state: Dict[str, Any]) -> Dict[str, Any]:
        tenants = set(state["tenants"]) | set(state["guarantees"])
        committed = 0
        for tenant in tenants:
            usage = self._tenant_usage(state, tenant)
            committed += usage["guaranteed_slots"] + usage["lines_preserved_non_returnable"]
        return {
            "slots": int(state["slots"]),
            "committed": committed,
            "available": int(state["slots"]) - committed,
        }

    def commitments(self) -> Dict[str, Any]:
        return self._commitments_of(self._load())

    # --------------------------------------------------------------- expiry

    def _expire(self, state: Dict[str, Any]) -> None:
        now = self._now()
        live: List[Dict[str, Any]] = []
        for hold in state["holds"]:
            try:
                expired = parse_time(hold["hold_until"]) <= now
            except (KeyError, ValueError):
                expired = True
            order = (
                state["tenants"].get(hold["tenant"], {})
                .get("orders", {})
                .get(hold["key"])
            )
            if expired:
                if order is not None and order.get("hold_kind") == HOLD_NON_RETURNABLE:
                    # The signed promise has lapsed; the line stays staged but
                    # becomes reclaimable.
                    order["hold_kind"] = HOLD_RETURNABLE
                    order["hold_expired"] = True
                if order is not None and order.get("hold_until") is not None:
                    order["hold_until"] = None
                continue
            live.append(hold)
        state["holds"] = live

    def _live_hold_for(self, state: Dict[str, Any], key: str) -> Optional[Dict[str, Any]]:
        now = self._now()
        for hold in state["holds"]:
            if hold.get("key") != key:
                continue
            try:
                if parse_time(hold["hold_until"]) > now:
                    return hold
            except (KeyError, ValueError):
                return None
        return None

    # -------------------------------------------------------------- status

    def status(self, *, tenant: Optional[str] = None) -> Dict[str, Any]:
        """Actual occupancy, next resumable position and retention deadlines."""
        state = self._load()
        self._expire(state)
        tenants = sorted(set(state["tenants"]) | set(state["guarantees"]))
        if tenant is not None:
            tenants = [t for t in tenants if t == tenant]
        views = []
        for name in tenants:
            usage = self._tenant_usage(state, name)
            detail = []
            for order in state["tenants"].get(name, {}).get("orders", {}).values():
                hold = self._live_hold_for(state, self._order_key(
                    order["tenant"], order["work_order"], order["kind"], order["digest"]
                ))
                detail.append(
                    {
                        "work_order": order["work_order"],
                        "kind": order["kind"],
                        "digest": order["digest"],
                        "received_lines": len(order.get("lines", {})),
                        "line_count": int(order.get("line_count", 0)),
                        "next_resume_index": self.next_resume_index(state, order),
                        "hold_kind": order.get("hold_kind"),
                        "hold_until": hold["hold_until"] if hold else order.get("hold_until"),
                        "complete": bool(order.get("complete")),
                    }
                )
            usage["orders_detail"] = detail
            views.append(usage)
        used = self._used_slots(state)
        return {
            "schema": state["schema"],
            "slots": int(state["slots"]),
            "used_slots": used,
            "free_slots": int(state["slots"]) - used,
            "commitments": self._commitments_of(state),
            "tenants": views,
        }

    def next_resume(
        self, *, tenant: str, work_order: str, kind: str, digest: str
    ) -> Dict[str, Any]:
        state = self._load()
        self._expire(state)
        order = self._find_order(
            state, tenant=tenant, work_order=work_order, kind=kind, digest=digest
        )
        if order is None:
            raise StagingError("no matching work order in staging")
        hold = self._live_hold_for(state, self._order_key(tenant, work_order, kind, digest))
        return {
            "tenant": tenant,
            "work_order": work_order,
            "kind": kind,
            "digest": digest,
            "next_resume_index": self.next_resume_index(state, order),
            "received_lines": len(order.get("lines", {})),
            "line_count": int(order.get("line_count", 0)),
            "hold_kind": order.get("hold_kind"),
            "hold_until": hold["hold_until"] if hold else order.get("hold_until"),
            "complete": bool(order.get("complete")),
        }

    # ----------------------------------------------------------- registration

    def register_order(
        self,
        *,
        tenant: str,
        work_order: str,
        kind: str,
        digest: str,
        line_count: int,
        batch: Optional[str] = None,
        artifact_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not tenant or not work_order or not digest:
            raise StagingError("tenant, work_order and digest are required")
        if line_count < 0:
            raise StagingError("line_count must be non-negative")
        state = self._load()
        self._expire(state)
        order = self._find_order(
            state, tenant=tenant, work_order=work_order, kind=kind, digest=digest
        )
        if order is None:
            orders = state["tenants"].setdefault(tenant, {"orders": {}})["orders"]
            order = {
                "tenant": tenant,
                "work_order": work_order,
                "kind": kind,
                "digest": digest,
                "batch": batch,
                "artifact_id": artifact_id,
                "line_count": int(line_count),
                "lines": {},
                "hold_kind": None,
                "hold_until": None,
                "complete": False,
                "receipt_active": True,
                "registered_at": self.clock(),
            }
            orders[self._order_key(tenant, work_order, kind, digest)] = order
        else:
            order["line_count"] = max(int(order.get("line_count", 0)), int(line_count))
            if batch is not None:
                order["batch"] = batch
            if artifact_id is not None:
                order["artifact_id"] = artifact_id
        self._write(state)
        return json.loads(json.dumps(order))

    def get_order(
        self, *, tenant: str, work_order: str, kind: str, digest: str
    ) -> Optional[Dict[str, Any]]:
        state = self._load()
        order = self._find_order(
            state, tenant=tenant, work_order=work_order, kind=kind, digest=digest
        )
        return json.loads(json.dumps(order)) if order is not None else None

    def get_order_any(self, *, tenant: str, work_order: str) -> Dict[str, Any]:
        state = self._load()
        for order in state["tenants"].get(tenant, {}).get("orders", {}).values():
            if order.get("work_order") == work_order:
                return json.loads(json.dumps(order))
        raise StagingError(f"no work order {work_order!r} for room {tenant!r}")

    def set_receipt_active(
        self, *, tenant: str, work_order: str, kind: str, digest: str, active: bool
    ) -> Dict[str, Any]:
        """Flip whether the original issuance receipt may be mounted.

        Withdrawing a receipt stops the mount but leaves every occupied line
        slot in place; restoring the receipt lets a later delivery/restore
        mount the same fully-staged work order again.
        """
        state = self._load()
        order = self._find_order(
            state, tenant=tenant, work_order=work_order, kind=kind, digest=digest
        )
        if order is None:
            raise StagingError("no matching work order in staging")
        order["receipt_active"] = bool(active)
        self._write(state)
        return json.loads(json.dumps(order))

    def receipt_active(
        self, *, tenant: str, work_order: str, kind: str, digest: str
    ) -> bool:
        state = self._load()
        order = self._find_order(
            state, tenant=tenant, work_order=work_order, kind=kind, digest=digest
        )
        return bool(order.get("receipt_active", True)) if order else True

    # ------------------------------------------------------------ guarantee

    def guarantee(
        self,
        *,
        tenant: str,
        slots: int,
        work_order: str,
        kind: str,
        digest: str,
        line_count: int = 0,
        batch: Optional[str] = None,
        artifact_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Accept an urgent space guarantee only if all commitments fit."""
        if slots < 1:
            raise StagingError("a guarantee must reserve at least one slot")
        state = self._load()
        self._expire(state)

        # Commitments of every *other* room plus this room's preserved lines
        # outside the guaranteed work order, plus the requested slots.
        others = 0
        for name in (set(state["tenants"]) | set(state["guarantees"])) - {tenant}:
            usage = self._tenant_usage(state, name)
            others += usage["guaranteed_slots"] + usage["lines_preserved_non_returnable"]
        own_preserved = sum(
            1
            for order in state["tenants"].get(tenant, {}).get("orders", {}).values()
            if order.get("hold_kind") == HOLD_NON_RETURNABLE
            and order.get("work_order") != work_order
            for _ in order.get("lines", {})
        )
        projected = others + slots + own_preserved
        if projected > int(state["slots"]):
            raise StagingError(
                f"cannot promise {slots} slots to {tenant}: "
                f"{projected} slots would be committed of {state['slots']} on the "
                "shared staging disk"
            )

        orders = state["tenants"].setdefault(tenant, {"orders": {}})["orders"]
        key = self._order_key(tenant, work_order, kind, digest)
        if key not in orders:
            orders[key] = {
                "tenant": tenant,
                "work_order": work_order,
                "kind": kind,
                "digest": digest,
                "batch": batch,
                "artifact_id": artifact_id,
                "line_count": int(line_count),
                "lines": {},
                "hold_kind": None,
                "hold_until": None,
                "complete": False,
                "receipt_active": True,
                "registered_at": self.clock(),
            }
        elif line_count:
            orders[key]["line_count"] = max(int(orders[key].get("line_count", 0)), int(line_count))
        state["guarantees"][tenant] = {
            "tenant": tenant,
            "slots": int(slots),
            "work_order": work_order,
            "kind": kind,
            "digest": digest,
            "granted_at": self.clock(),
        }
        self._write(state)
        return {
            "tenant": tenant,
            "slots": int(slots),
            "work_order": work_order,
            "kind": kind,
            "digest": digest,
            "commitments": self._commitments_of(state),
        }

    # -------------------------------------------------------------- receipt

    def receive_line(
        self,
        *,
        tenant: str,
        work_order: str,
        kind: str,
        digest: str,
        index: int,
        text: str,
        hold_kind: Optional[str] = None,
        hold_seconds: Optional[int] = None,
        line_count: Optional[int] = None,
        batch: Optional[str] = None,
        artifact_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Admit one complete body line, or explain why it cannot be held."""
        if index < 0:
            raise StagingError("line index must be non-negative")
        if hold_kind not in (None, HOLD_RETURNABLE, HOLD_NON_RETURNABLE):
            raise StagingError(f"unknown hold kind {hold_kind!r}")
        state = self._load()
        self._expire(state)

        owner = self._digest_owner(state, digest)
        if owner is not None and owner != tenant:
            raise StagingError(
                f"artifact {digest} already belongs to room {owner!r}; "
                "another room's same-name artifact cannot fill this room's lines"
            )

        orders = state["tenants"].setdefault(tenant, {"orders": {}})["orders"]
        key = self._order_key(tenant, work_order, kind, digest)
        order = orders.get(key)
        if order is None:
            order = {
                "tenant": tenant,
                "work_order": work_order,
                "kind": kind,
                "digest": digest,
                "batch": batch,
                "artifact_id": artifact_id,
                "line_count": int(line_count or 0),
                "lines": {},
                "hold_kind": None,
                "hold_until": None,
                "complete": False,
                "registered_at": self.clock(),
            }
            orders[key] = order
        elif line_count is not None:
            order["line_count"] = max(int(order.get("line_count", 0)), int(line_count))

        duplicate = str(index) in order["lines"]
        if duplicate:
            # A re-submitted line never costs a second slot and never rewrites
            # the existing promise.
            hold = self._live_hold_for(state, key)
            return {
                "accepted": True,
                "tenant": tenant,
                "work_order": work_order,
                "index": index,
                "duplicate": True,
                "received_lines": len(order["lines"]),
                "line_count": int(order["line_count"]),
                "next_resume_index": self.next_resume_index(state, order),
                "hold_kind": order.get("hold_kind"),
                "hold_until": hold["hold_until"] if hold else order.get("hold_until"),
                "complete": bool(order["complete"]),
                "used_slots": self._used_slots(state),
            }
        if self._used_slots(state) >= int(state["slots"]):
            self._write(state)
            return self._reclaim_and_retry(
                state, tenant=tenant, work_order=work_order, kind=kind, digest=digest,
                index=index, text=text, hold_kind=hold_kind, hold_seconds=hold_seconds,
                line_count=line_count, batch=batch, artifact_id=artifact_id,
            )

        guarantee = state["guarantees"].get(tenant)
        covered = guarantee is not None and guarantee["work_order"] == work_order

        effective = hold_kind
        if effective is None:
            effective = HOLD_NON_RETURNABLE if covered else HOLD_RETURNABLE

        if effective == HOLD_NON_RETURNABLE and not covered:
            # Budget check: guarantee slots plus preserved ordinary lines
            # across all rooms must still fit after this promise.
            base = 0
            for name in (set(state["tenants"]) | set(state["guarantees"])):
                usage = self._tenant_usage(state, name)
                if name == tenant:
                    continue
                base += usage["guaranteed_slots"] + usage["lines_preserved_non_returnable"]
            own = self._tenant_usage(state, tenant)
            projected = (
                base
                + own["guaranteed_slots"]
                + own["lines_preserved_non_returnable"]
                + 1
            )
            if projected > int(state["slots"]):
                self._write(state)
                return {
                    "accepted": False,
                    "reason": "commitment budget would be exceeded",
                    "needs_returnable_hold": True,
                    "next_resume_index": index,
                    "commitments": self._commitments_of(state),
                    "hint": "hold this ordinary line as returnable, or free a "
                            "non-returnable line first",
                }

        order["lines"][str(index)] = {"text": text, "received_at": self.clock()}

        seconds = state["default_hold_seconds"] if hold_seconds is None else int(hold_seconds)
        hold_until = format_time(self._now() + timedelta(seconds=seconds))

        # A stronger existing promise is never weakened by an ordinary line.
        if order.get("hold_kind") == HOLD_NON_RETURNABLE and effective == HOLD_RETURNABLE:
            effective = HOLD_NON_RETURNABLE
        order["hold_kind"] = effective
        if covered:
            # The guarantee itself is the promise; no per-line deadline.
            order["hold_until"] = None
            state["holds"] = [h for h in state["holds"] if h.get("key") != key]
        else:
            order["hold_until"] = hold_until
            state["holds"] = [h for h in state["holds"] if h.get("key") != key]
            state["holds"].append(
                {
                    "key": key,
                    "tenant": tenant,
                    "work_order": work_order,
                    "kind": kind,
                    "digest": digest,
                    "hold_kind": effective,
                    "hold_until": hold_until,
                }
            )

        if order["line_count"] and len(order["lines"]) >= int(order["line_count"]):
            order["complete"] = True

        self._write(state)
        hold = self._live_hold_for(state, key)
        return {
            "accepted": True,
            "tenant": tenant,
            "work_order": work_order,
            "index": index,
            "duplicate": duplicate,
            "received_lines": len(order["lines"]),
            "line_count": int(order["line_count"]),
            "next_resume_index": self.next_resume_index(state, order),
            "hold_kind": order.get("hold_kind"),
            "hold_until": hold["hold_until"] if hold else order.get("hold_until"),
            "complete": bool(order["complete"]),
            "used_slots": self._used_slots(state),
        }

    def _reclaim_and_retry(
        self,
        state: Dict[str, Any],
        *,
        tenant: str,
        work_order: str,
        kind: str,
        digest: str,
        index: int,
        text: str,
        hold_kind: Optional[str],
        hold_seconds: Optional[int],
        line_count: Optional[int],
        batch: Optional[str],
        artifact_id: Optional[str],
    ) -> Dict[str, Any]:
        guarantee = state["guarantees"].get(tenant)
        if guarantee is None:
            return {
                "accepted": False,
                "reason": "shared staging disk is full",
                "needs_guarantee": True,
                "next_resume_index": index,
                "commitments": self._commitments_of(state),
                "hint": "obtain a space guarantee for this room before urgent lines arrive",
            }
        victim: Optional[Dict[str, Any]] = None
        victim_index = -1
        for name, bucket in state["tenants"].items():
            for order in bucket.get("orders", {}).values():
                if name == tenant and order.get("work_order") == work_order:
                    continue
                if order.get("hold_kind") != HOLD_RETURNABLE:
                    continue  # never break an active non-returnable promise
                if not order.get("lines"):
                    continue
                # Prefer the most recently received line, cheapest to re-send.
                candidate = max(int(i) for i in order["lines"])
                if candidate > victim_index:
                    victim, victim_index = order, candidate
        if victim is None:
            self._write(state)
            return {
                "accepted": False,
                "reason": "shared staging disk is full and no returnable line may be reclaimed",
                "needs_guarantee": True,
                "next_resume_index": index,
                "commitments": self._commitments_of(state),
            }
        returned_text = victim["lines"].pop(str(victim_index)).get("text", "")
        victim["complete"] = False
        note = {
            "tenant": victim["tenant"],
            "work_order": victim["work_order"],
            "kind": victim["kind"],
            "digest": victim["digest"],
            "returned_index": victim_index,
            "returned_text": returned_text,
            "resume_from_index": self.next_resume_index(state, victim),
            "reason": f"slot reclaimed for guarantee of room {tenant!r}",
            "at": self.clock(),
        }
        with self.resubmit_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(note, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        self._write(state)
        result = self.receive_line(
            tenant=tenant, work_order=work_order, kind=kind, digest=digest,
            index=index, text=text, hold_kind=hold_kind, hold_seconds=hold_seconds,
            line_count=line_count, batch=batch, artifact_id=artifact_id,
        )
        result["reclaimed"] = note
        return result

    # ------------------------------------------------------------- control

    def _control_name(self, tenant: str, work_order: str, kind: str, digest: str, what: str) -> str:
        key = f"{tenant}\x00{work_order}\x00{kind}\x00{digest}"
        return f"{what}-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:24]}.json"

    def store_control(
        self, what: str, *, tenant: str, work_order: str, kind: str, digest: str, value: Any
    ) -> str:
        path = self.control / self._control_name(tenant, work_order, kind, digest, what)
        tmp = path.with_name(path.name + ".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return str(path)

    def load_control(
        self, what: str, *, tenant: str, work_order: str, kind: str, digest: str
    ) -> Optional[Any]:
        path = self.control / self._control_name(tenant, work_order, kind, digest, what)
        if not path.exists():
            return None
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)

    def drop_control(
        self, what: str, *, tenant: str, work_order: str, kind: str, digest: str
    ) -> bool:
        path = self.control / self._control_name(tenant, work_order, kind, digest, what)
        if path.exists():
            path.unlink()
            return True
        return False

    def resubmit_notes(
        self, *, tenant: Optional[str] = None, work_order: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        if not self.resubmit_path.exists():
            return []
        notes: List[Dict[str, Any]] = []
        with self.resubmit_path.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                note = json.loads(line)
                if tenant is not None and note.get("tenant") != tenant:
                    continue
                if work_order is not None and note.get("work_order") != work_order:
                    continue
                notes.append(note)
        return notes

    def order_lines(
        self, *, tenant: str, work_order: str, kind: str, digest: str
    ) -> Dict[str, Any]:
        state = self._load()
        order = self._find_order(
            state, tenant=tenant, work_order=work_order, kind=kind, digest=digest
        )
        if order is None:
            raise StagingError("no matching work order in staging")
        texts = [order["lines"][str(i)]["text"] for i in sorted(int(k) for k in order["lines"])]
        return {
            "tenant": tenant,
            "work_order": work_order,
            "kind": kind,
            "digest": digest,
            "lines": texts,
            "received_lines": len(texts),
            "line_count": int(order.get("line_count", 0)),
            "complete": bool(order.get("complete")),
            "hold_kind": order.get("hold_kind"),
            "hold_until": order.get("hold_until"),
        }
