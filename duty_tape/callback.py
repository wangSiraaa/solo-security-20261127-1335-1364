"""Callback delivery for answered duty calls.

The duty tape terminal answers only one narrow question: *given the approved
roster, who is entitled to the post on a date/shift?*  That is enough to decide
**entitlement**, but it is not enough to decide **who actually answered the
call**, and it must never be used to guess an identity from a shared name or
abbreviation.  This module adds the missing delivery machinery on top of the
approved tape:

* a private extension book (``ExtensionBook``) that parties register for
  themselves -- keyed by ``person_id``, never by name or abbreviation;
* a switchboard (``CallbackSwitchboard``, 总机) that, at connection time, turns
  the approved roster plus the *actual answerer* into an intake item that can
  only reach that original legitimate answerer;
* an intake desk (``IntakeDesk``, 受理台) that physically accepts customer
  material, hands it to the bound answerer, and keeps a private receipt of who
  actually received it;
* role-scoped reads: a teller view whose receipts cannot be joined back to one
  person, a front-desk work-order export that never contains private
  extensions, and a self-service query that only the holder of an order's
  continuation credential can use.

Delivery model chosen: **per-order continuation credentials, unlinkable across
orders** (the second alternative in the brief).  At connection time the
switchboard issues one fresh secret credential for the order and seals that
order's routing record *under that credential*.  The persistent order store
therefore contains:

* no ``person_id`` / name / abbreviation,
* no plaintext endpoint,
* no stable cross-order addressing key.

It contains only an opaque order id, an opaque credential *commitment* (a
SHA-256 of an unguessable secret), a sealed routing blob, and operational
status.  Without the credential the switchboard itself cannot decrypt any
order's route, so it cannot decide "are these two orders the same person?".
Two orders for the same person are sealed under independent random keys and
share no plaintext.

Consequences that the rest of this file implements:

* To re-route an existing order after a phone/endpoint change, the holder must
  present that order's *original* continuation credential (the approval
  boundary); ``revoke_credential`` is the revocation boundary.  A credential
  from a different order never opens this order's sealed route.
* If the original credential is genuinely lost, the order has no legal way to
  address any endpoint, so the material simply stays at the intake desk.
* The teller store is written scrubbed from the start; there is nothing to
  "strip at export" because the identity was never handed to the teller.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

from .canonical import canonical_bytes, sha256_text

CALLBACK_SCHEMA = "duty-callback/v1"
CLAIM_NOTE_SCHEMA = "duty-callback.claim-note/v1"
SEALED_ROUTE_SCHEMA = "duty-callback.sealed-route/v1"

# Operational order states.  Only ``delivered`` and ``not_taken`` are terminal
# and only those may be reported as a *redeemable actual status*.
OPEN = "open"
MATERIAL_RECEIVED = "material_received"
DELIVERED = "delivered"
HELD = "held_at_desk"
NOT_TAKEN = "not_taken"

_TERMINAL = {DELIVERED, NOT_TAKEN}


class CallbackError(RuntimeError):
    """Base class for callback delivery failures."""


class NotEntitled(CallbackError):
    """The actual answerer is not on the approved roster for that post."""


class EndpointError(CallbackError):
    """A private endpoint is unknown, unverified, or removed."""


class OrderNotFound(CallbackError):
    pass


class AccessDenied(CallbackError):
    """A continuation credential does not control the order."""


class StateError(CallbackError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- io


def _atomic_write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _append_jsonl(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    out: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                out.append(json.loads(line))
    return out


# ---------------------------------------------------------------- extension book


class ExtensionBook:
    """Private, party-registered extension directory.

    Parties register endpoints for themselves.  Lookups are by ``person_id``
    (never by name or abbreviation), and every endpoint must be explicitly
    verified before it can receive material.  This book is private: it is never
    part of a teller receipt or a front-desk export.
    """

    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)

    @property
    def _data(self) -> Dict[str, Any]:
        return _load_json(self.path, {"schema": CALLBACK_SCHEMA, "endpoints": {}})

    def _save(self, data: Dict[str, Any]) -> None:
        _atomic_write_json(self.path, data)

    def register(self, person_id: str, endpoint_id: str, *, label: str | None = None) -> None:
        if not person_id or not endpoint_id:
            raise EndpointError("person_id and endpoint_id are required")
        data = self._data
        eps = data.setdefault("endpoints", {})
        if endpoint_id in eps and eps[endpoint_id].get("removed"):
            eps.pop(endpoint_id)
        eps[endpoint_id] = {
            "person_id": person_id,
            "verified": False,
            "label": label,
        }
        self._save(data)

    def verify(self, endpoint_id: str) -> None:
        data = self._data
        ep = data.get("endpoints", {}).get(endpoint_id)
        if ep is None or ep.get("removed"):
            raise EndpointError(f"unknown endpoint {endpoint_id!r}")
        ep["verified"] = True
        self._save(data)

    def remove(self, endpoint_id: str) -> None:
        data = self._data
        ep = data.get("endpoints", {}).get(endpoint_id)
        if ep is None:
            raise EndpointError(f"unknown endpoint {endpoint_id!r}")
        ep["removed"] = True
        ep["verified"] = False
        self._save(data)

    def owner(self, endpoint_id: str) -> Optional[str]:
        ep = self._data.get("endpoints", {}).get(endpoint_id)
        if ep is None or ep.get("removed"):
            return None
        return ep.get("person_id")

    def is_verified(self, endpoint_id: str) -> bool:
        ep = self._data.get("endpoints", {}).get(endpoint_id)
        return bool(ep and not ep.get("removed") and ep.get("verified"))

    def endpoints(self, person_id: str, *, verified_only: bool = False) -> List[str]:
        out: List[str] = []
        for eid, ep in sorted(self._data.get("endpoints", {}).items()):
            if ep.get("removed") or ep.get("person_id") != person_id:
                continue
            if verified_only and not ep.get("verified"):
                continue
            out.append(eid)
        return out


# ---------------------------------------------------------------- roster bridge


class DutyRosterAuthority:
    """Answer 'who is entitled?' from the currently mounted duty tape.

    Entitlement is membership in the approved roster for ``(date, shift)``.  It
    is deliberately based on ``person_id`` only, so two parties that happen to
    share a name or an abbreviation are still distinct.
    """

    def __init__(self, terminal: Any):
        # ``terminal`` is a duty_tape.receiver.RecoveryTerminal.
        self.terminal = terminal

    def entitled_persons(self, date: str, shift: str) -> Set[str]:
        from .query import QueryEndpoint

        endpoint = QueryEndpoint(self.terminal.root, terminal=self.terminal)
        rows = endpoint.duty_roster(date)
        return {
            row["person_id"]
            for row in rows
            if row.get("shift") == shift and row.get("person_id")
        }

    def is_entitled(self, date: str, shift: str, person_id: str) -> bool:
        return person_id in self.entitled_persons(date, shift)


# -------------------------------------------------------------------- switchboard


class CallbackSwitchboard:
    """总机: turns an actual answered call into a bound intake item.

    Order records deliberately contain no ``person_id``, name, abbreviation,
    plaintext endpoint, or stable cross-order addressing key.  Each order's
    routing record is sealed under a fresh per-order credential that only the
    answerer holds, so the switchboard itself cannot join two orders to one
    person.
    """

    def __init__(
        self,
        root: str | os.PathLike[str],
        extensions: ExtensionBook,
        roster: DutyRosterAuthority,
        *,
        clock: Callable[[], str] = _utc_now,
    ) -> None:
        self.root = Path(root)
        self.extensions = extensions
        self.roster = roster
        self.clock = clock

        self.orders_path = self.root / "orders.json"
        self.teller_path = self.root / "teller_receipts.json"
        self.private_receipts_path = self.root / "private_receipts.jsonl"
        self.materials_path = self.root / "materials.json"
        self.routes = self.root / "routes"
        self.private = self.root / "private"
        self.audit_path = self.root / "audit.jsonl"
        self.note_key_path = self.private / "note.key"

        for d in (self.root, self.routes, self.private):
            d.mkdir(parents=True, exist_ok=True)
        self._ensure_note_key()

    # -- note sealing (for the answerer's own attribution record) --------

    def _ensure_note_key(self) -> None:
        if not self.note_key_path.exists():
            self.private.mkdir(parents=True, exist_ok=True)
            self.note_key_path.write_bytes(secrets.token_bytes(32))

    def _note_key(self) -> bytes:
        return self.note_key_path.read_bytes()

    def _seal_note(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        note = dict(payload)
        note["mac"] = hmac.new(
            self._note_key(), canonical_bytes(payload), "sha256"
        ).hexdigest()
        return note

    def verify_note(self, note: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(note, dict) or note.get("schema") != CLAIM_NOTE_SCHEMA:
            raise AccessDenied("not a claim note")
        mac = note.get("mac")
        payload = {k: v for k, v in note.items() if k != "mac"}
        expected = hmac.new(
            self._note_key(), canonical_bytes(payload), "sha256"
        ).hexdigest()
        if not isinstance(mac, str) or not hmac.compare_digest(mac, expected):
            raise AccessDenied("claim note is not authentic")
        return payload

    # -- sealed per-order route ------------------------------------------

    @staticmethod
    def _keystream(credential: str, nonce: bytes, length: int) -> bytes:
        key = hashlib.sha256(credential.encode("utf-8")).digest()
        out = bytearray()
        counter = 0
        while len(out) < length:
            out.extend(
                hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
            )
            counter += 1
        return bytes(out[:length])

    def _seal_route(self, credential: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        nonce = secrets.token_bytes(16)
        plaintext = canonical_bytes(payload)
        stream = self._keystream(credential, nonce, len(plaintext))
        ciphertext = bytes(a ^ b for a, b in zip(plaintext, stream))
        tag = hmac.new(
            hashlib.sha256(credential.encode("utf-8")).digest(),
            nonce + ciphertext,
            hashlib.sha256,
        ).hexdigest()
        return {
            "schema": SEALED_ROUTE_SCHEMA,
            "nonce": nonce.hex(),
            "ciphertext": ciphertext.hex(),
            "tag": tag,
        }

    def _open_route(self, credential: str, sealed: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(sealed, dict) or sealed.get("schema") != SEALED_ROUTE_SCHEMA:
            raise AccessDenied("not a sealed route")
        nonce = bytes.fromhex(sealed["nonce"])
        ciphertext = bytes.fromhex(sealed["ciphertext"])
        expected = hmac.new(
            hashlib.sha256(credential.encode("utf-8")).digest(),
            nonce + ciphertext,
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, sealed.get("tag", "")):
            raise AccessDenied("continuation credential does not open this order")
        stream = self._keystream(credential, nonce, len(ciphertext))
        plaintext = bytes(a ^ b for a, b in zip(ciphertext, stream))
        return json.loads(plaintext.decode("utf-8"))

    # -- persistence -----------------------------------------------------

    def _orders(self) -> Dict[str, Any]:
        return _load_json(self.orders_path, {"schema": CALLBACK_SCHEMA, "orders": {}})

    def _save_orders(self, data: Dict[str, Any]) -> None:
        _atomic_write_json(self.orders_path, data)

    def _order(self, order_id: str) -> Dict[str, Any]:
        order = self._orders().get("orders", {}).get(order_id)
        if order is None:
            raise OrderNotFound(order_id)
        return order

    def _set_order(self, order_id: str, order: Dict[str, Any]) -> None:
        data = self._orders()
        data.setdefault("orders", {})[order_id] = order
        self._save_orders(data)

    def _route_path(self, order_id: str) -> Path:
        return self.routes / (order_id + ".json")

    def _materials(self) -> Dict[str, Any]:
        return _load_json(self.materials_path, {})

    def _teller_receipts(self) -> Dict[str, Any]:
        return _load_json(self.teller_path, {})

    def _audit(self, event: str, **fields: Any) -> None:
        record = {"time": self.clock(), "event": event}
        record.update(fields)
        _append_jsonl(self.audit_path, record)

    # -- teller projection ----------------------------------------------

    # Only these fields ever reach the teller.  The order store itself has no
    # identity either; this projection keeps the teller receipt minimal and
    # includes no date/shift that could be cross-referenced.
    def _teller_status(self, order: Dict[str, Any]) -> str:
        status = order["status"]
        if status in (OPEN, MATERIAL_RECEIVED):
            return "pending"
        if status == DELIVERED:
            return "delivered"
        if status == HELD:
            return "held_at_desk"
        return "not_taken"

    def _project_teller(self, order: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "order_id": order["order_id"],
            "status": self._teller_status(order),
            "claimed": order["status"] == DELIVERED,
            "reviewed_at": self.clock(),
        }

    def _refresh_teller(self, order: Dict[str, Any]) -> None:
        receipts = self._teller_receipts()
        receipts[order["order_id"]] = self._project_teller(order)
        _atomic_write_json(self.teller_path, receipts)

    # -- intake lifecycle ------------------------------------------------

    def open_order(
        self,
        *,
        date: str,
        shift: str,
        answerer_person_id: str,
        channel_note: str = "",
    ) -> Dict[str, Any]:
        """Create an intake item bound to the original legitimate answerer.

        Entitlement comes from the approved roster; the endpoint comes from the
        answerer's own private registration.  Neither name nor abbreviation is
        used anywhere.  The returned ``credential`` and ``claim_note`` are for
        the answerer to keep privately; the sealed route on disk reveals the
        endpoint only to a presenter of that credential.
        """
        if not self.roster.is_entitled(date, shift, answerer_person_id):
            raise NotEntitled(
                f"{answerer_person_id!r} is not on the approved roster for "
                f"{date} {shift}"
            )
        endpoints = self.extensions.endpoints(answerer_person_id, verified_only=True)
        if not endpoints:
            raise EndpointError(
                f"{answerer_person_id!r} has no verified private endpoint"
            )
        endpoint_id = endpoints[0]

        order_id = "ord-" + secrets.token_hex(9)
        credential = secrets.token_urlsafe(32)

        order = {
            "order_id": order_id,
            "created_at": self.clock(),
            # Operational coordinates only; never emitted to the teller.
            "date": date,
            "shift": shift,
            "status": OPEN,
            "has_material": False,
            "credential_hash": sha256_text(credential),
            "credential_revoked": False,
            "route_revoked": False,
            "delivered_at": None,
            "channel_note": channel_note,
        }
        self._set_order(order_id, order)
        # The routing record is sealed under the per-order credential.  With no
        # credential the switchboard cannot read the endpoint, so two orders for
        # one person stay cryptographically unlinkable here.
        sealed = self._seal_route(
            credential,
            {"order_id": order_id, "endpoint_id": endpoint_id},
        )
        _atomic_write_json(self._route_path(order_id), sealed)

        self._refresh_teller(order)
        note = self._seal_note(
            {
                "schema": CLAIM_NOTE_SCHEMA,
                "order_id": order_id,
                "person_id": answerer_person_id,
                "issued_at": self.clock(),
            }
        )
        self._audit("order_opened", order_id=order_id, date=date, shift=shift)
        return {
            "order": self.public_order(order_id),
            "credential": credential,
            "claim_note": note,
        }

    def public_order(self, order_id: str) -> Dict[str, Any]:
        order = self._order(order_id)
        return {
            "order_id": order["order_id"],
            "status": order["status"],
            "has_material": order["has_material"],
        }

    def receive_materials(
        self,
        order_id: str,
        *,
        description: str,
        received_from: str,
    ) -> Dict[str, Any]:
        order = self._order(order_id)
        if order["status"] in _TERMINAL:
            raise StateError(f"order {order_id} is already terminal")
        materials = self._materials()
        materials[order_id] = {
            "description": description,
            "received_from": received_from,
            "received_at": self.clock(),
        }
        _atomic_write_json(self.materials_path, materials)

        order["has_material"] = True
        if order["status"] == OPEN:
            order["status"] = MATERIAL_RECEIVED
        self._set_order(order_id, order)
        self._refresh_teller(order)
        self._audit("materials_received", order_id=order_id)
        return self.public_order(order_id)

    def _authorize(self, order: Dict[str, Any], credential: str | None) -> None:
        if credential is None:
            raise AccessDenied("a continuation credential must be presented")
        if order.get("credential_revoked"):
            raise AccessDenied("continuation credential has been revoked")
        if not hmac.compare_digest(order["credential_hash"], sha256_text(credential)):
            raise AccessDenied("continuation credential does not control this order")

    def _hold(self, order: Dict[str, Any], reason: str) -> Dict[str, Any]:
        order["status"] = HELD
        self._set_order(order["order_id"], order)
        self._refresh_teller(order)
        self._audit("delivery_held", order_id=order["order_id"], reason=reason)
        return {"order_id": order["order_id"], "status": HELD, "private_receipt": None}

    def deliver(self, order_id: str, *, credential: str | None) -> Dict[str, Any]:
        """Deliver material to the answerer who presents the order credential.

        A private receipt naming the *actual receiver* is returned to -- and
        stored only for -- the intake desk; the teller never sees it.  If no
        valid credential is presented, or the sealed route is unavailable, the
        material stays at the desk with no counterpart receipt.
        """
        order = self._order(order_id)
        if order["status"] == DELIVERED:
            return {"order_id": order_id, "status": DELIVERED, "private_receipt": None}
        if not order["has_material"]:
            raise StateError("no material has been received for this order")
        if credential is None:
            return self._hold(order, "no continuation proof presented")

        # A wrong credential is not silent: it must not fall back to a hold that
        # could be mistaken for "the desk simply could not reach them".
        self._authorize(order, credential)
        if order.get("route_revoked"):
            return self._hold(order, "intake endpoint revoked; no valid re-route")

        sealed = _load_json(self._route_path(order_id), None)
        if sealed is None:
            return self._hold(order, "sealed route unavailable")
        route = self._open_route(credential, sealed)
        endpoint_id = route.get("endpoint_id")
        if endpoint_id is None or not self.extensions.is_verified(endpoint_id):
            return self._hold(order, "bound endpoint is no longer verified")

        receiver = self.extensions.owner(endpoint_id)
        order["status"] = DELIVERED
        order["delivered_at"] = self.clock()
        self._set_order(order_id, order)
        self._refresh_teller(order)

        receipt = {
            "order_id": order_id,
            "received_by_person": receiver,
            "endpoint_id": endpoint_id,
            "delivered_at": order["delivered_at"],
        }
        _append_jsonl(self.private_receipts_path, receipt)

        # Scrub the sealed route so no residual (even encrypted) endpoint binding
        # survives a completed order.
        route_path = self._route_path(order_id)
        if route_path.exists():
            route_path.unlink()
        self._audit("material_delivered", order_id=order_id)
        return {"order_id": order_id, "status": DELIVERED, "private_receipt": receipt}

    def mark_not_taken(self, order_id: str, *, by: str) -> Dict[str, Any]:
        order = self._order(order_id)
        if order["status"] == DELIVERED:
            raise StateError("order was already delivered")
        order["status"] = NOT_TAKEN
        self._set_order(order_id, order)
        self._refresh_teller(order)
        route_path = self._route_path(order_id)
        if route_path.exists():
            route_path.unlink()
        self._audit("not_taken", order_id=order_id, by=by)
        return self.public_order(order_id)

    def revoke_route(self, order_id: str, *, reason: str) -> Dict[str, Any]:
        """Revoke the current intake endpoint without issuing a new proof."""
        order = self._order(order_id)
        order["route_revoked"] = True
        if order["status"] in (OPEN, MATERIAL_RECEIVED):
            order["status"] = HELD
        self._set_order(order_id, order)
        self._refresh_teller(order)
        self._audit("route_revoked", order_id=order_id, reason=reason)
        return self.public_order(order_id)

    def revoke_credential(self, order_id: str, *, reason: str) -> Dict[str, Any]:
        """Revocation boundary: disable further credential-based re-routing."""
        order = self._order(order_id)
        order["credential_revoked"] = True
        self._set_order(order_id, order)
        self._audit("credential_revoked", order_id=order_id, reason=reason)
        return self.public_order(order_id)

    def reroute_with_credential(
        self,
        order_id: str,
        *,
        credential: str,
        new_endpoint_id: str,
    ) -> Dict[str, Any]:
        """Real re-delivery for an existing order after an endpoint change.

        The approval boundary is possession of the order's *original* per-order
        continuation credential; the revocation boundary is
        ``revoke_credential``.  A credential from a different order never opens
        this order's sealed route, so one order's holder cannot redirect
        another.
        """
        order = self._order(order_id)
        self._authorize(order, credential)
        if order["status"] == DELIVERED:
            raise StateError("order has already been delivered")
        if not self.extensions.is_verified(new_endpoint_id):
            raise EndpointError(f"endpoint {new_endpoint_id!r} is not verified")

        # Reseal the route under the SAME credential, now pointing at the new
        # endpoint, and clear the route revocation.
        sealed = self._seal_route(
            credential,
            {"order_id": order_id, "endpoint_id": new_endpoint_id},
        )
        _atomic_write_json(self._route_path(order_id), sealed)
        order["route_revoked"] = False
        if order["status"] == HELD:
            order["status"] = MATERIAL_RECEIVED if order["has_material"] else OPEN
        self._set_order(order_id, order)
        self._refresh_teller(order)
        self._audit("order_rerouted", order_id=order_id)
        return {"order_id": order_id, "status": order["status"]}

    def order_record(self, order_id: str) -> Dict[str, Any]:
        """Raw internal record (no identity fields exist in it)."""
        return dict(self._order(order_id))

    # -- role-scoped reads ----------------------------------------------

    def teller_receipts(self) -> Dict[str, Any]:
        return self._teller_receipts()

    def private_receipts(self) -> List[Dict[str, Any]]:
        """Intake-desk only: the private record of who actually received what."""
        return _read_jsonl(self.private_receipts_path)


# ------------------------------------------------------------------- intake desk


class IntakeDesk:
    """受理台: the actual material intake and delivery entry point."""

    def __init__(self, switchboard: CallbackSwitchboard):
        self.switchboard = switchboard

    def accept(
        self,
        order_id: str,
        *,
        description: str,
        received_from: str,
    ) -> Dict[str, Any]:
        return self.switchboard.receive_materials(
            order_id, description=description, received_from=received_from
        )

    def hand_over(self, order_id: str, *, credential: str | None) -> Dict[str, Any]:
        """Physically hand material to the answerer who presents the credential.

        The successor on the new shift is never consulted; delivery only opens
        the sealed route under this order's own credential.  Without it the
        material stays at the desk and no private receipt is produced.
        """
        return self.switchboard.deliver(order_id, credential=credential)

    def decline(self, order_id: str, *, by: str) -> Dict[str, Any]:
        return self.switchboard.mark_not_taken(order_id, by=by)

    def private_receipt_for(self, order_id: str) -> Optional[Dict[str, Any]]:
        for receipt in self.switchboard.private_receipts():
            if receipt["order_id"] == order_id:
                return receipt
        return None


# ------------------------------------------------------------------ teller read


class TellerView:
    """柜员 read surface: per-order receipts with no cross-order identity.

    The store it reads was written scrubbed; there is no person field to remove
    at export.  Consequently the teller can look up each order independently but
    cannot piece two receipts back to one person.
    """

    _FORBIDDEN = {
        "person_id",
        "name",
        "abbr",
        "abbreviation",
        "endpoint_id",
        "date",
        "shift",
    }

    def __init__(self, switchboard: CallbackSwitchboard):
        self.switchboard = switchboard

    def receipt(self, order_id: str) -> Dict[str, Any]:
        receipts = self.switchboard.teller_receipts()
        receipt = receipts.get(order_id)
        if receipt is None:
            raise OrderNotFound(order_id)
        leaked = self._FORBIDDEN.intersection(receipt)
        if leaked:
            raise CallbackError(f"teller receipt leaked {sorted(leaked)}")
        return dict(receipt)

    def linkage(self, order_a: str, order_b: str) -> Dict[str, Any]:
        """Answer a teller's "are these two the same person?" request.

        With the chosen model there is no retained persistent cross-order
        addressing evidence, so the honest answer is "cannot be determined",
        and it cannot be manufactured by combining the receipts.
        """
        self.receipt(order_a)
        self.receipt(order_b)
        return {
            "linked": False,
            "determinable": False,
            "basis": (
                "per-order continuation credentials; routed records are sealed "
                "under independent per-order keys and no global person "
                "correspondence is retained"
            ),
        }


# ------------------------------------------------------------- front-desk export


class FrontDeskExport:
    """Export work orders for the front desk without private extensions."""

    def __init__(self, switchboard: CallbackSwitchboard):
        self.switchboard = switchboard

    def work_order(self, order_id: str) -> Dict[str, Any]:
        order = self.switchboard.order_record(order_id)
        # Build explicitly by allow-list; the private endpoint is never read.
        return {
            "order_id": order["order_id"],
            "date": order["date"],
            "shift": order["shift"],
            "status": order["status"],
            "recipient_contact": None,  # private extension is never exported
        }

    def export_all(self) -> List[Dict[str, Any]]:
        orders = self.switchboard._orders().get("orders", {})
        return [self.work_order(oid) for oid in sorted(orders)]


# --------------------------------------------------------------- self-service


class SelfServiceQuery:
    """A party's own records: verify delivery and original order attribution.

    Only the holder of an order's continuation credential may use this; it is
    how each person checks "did *my* order actually arrive, and is it mine?".
    The redeemable actual status is reported only once the order is terminal
    (delivered, or explicitly not taken); before that it reports pending and
    never rewrites "entitled" as "claimed".
    """

    def __init__(self, switchboard: CallbackSwitchboard):
        self.switchboard = switchboard

    def _authorize(self, order_id: str, credential: str) -> Dict[str, Any]:
        order = self.switchboard.order_record(order_id)
        if not hmac.compare_digest(order["credential_hash"], sha256_text(credential)):
            raise AccessDenied("credential does not control this order")
        return order

    def redeemable_status(
        self,
        order_id: str,
        *,
        credential: str,
        claim_note: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        order = self._authorize(order_id, credential)
        result: Dict[str, Any] = {"order_id": order_id}
        if claim_note is not None:
            note = self.switchboard.verify_note(claim_note)
            if note.get("order_id") != order_id:
                raise AccessDenied("claim note is for a different order")
            result["original_answerer"] = note.get("person_id")
        status = order["status"]
        if status == DELIVERED:
            result.update(
                available=True,
                state="delivered",
                claimed=True,
                delivered_at=order.get("delivered_at"),
            )
        elif status == NOT_TAKEN:
            result.update(available=True, state="not_taken", claimed=False)
        else:
            result.update(
                available=False,
                state="pending",
                claimed=False,
                note=(
                    "redeemable actual status becomes available only after "
                    "delivery or an explicit not-taken"
                ),
            )
        return result
