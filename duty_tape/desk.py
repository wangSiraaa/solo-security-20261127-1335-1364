"""Branch opening desk: consumes dispatch credentials and issues real tickets.

The desk keeps its own durable, append-only state and knows three local facts:

* the **mounted official catalog** (the still-pinned old locker generation);
* the **physical asset id** actually read during inventory at the cabinet;
* the per-cabinet **control state** (is the local cabinet-control address
  reachable / allowed, is the cabinet known to be open?).

It issues an :class:`OpeningTicket` only when it can prove that (a) the dispatch
credential is genuine and still unused, (b) the cabinet it is actually standing
at is the same *physical* entity the credential authorises -- matched by
``asset_id``, never by a re-used paper number, and (c) it actually holds a live
control address for that cabinet.  Tickets are one-shot: a second claimant for
the same nonce is refused while the first is pending, and a late field receipt
can only settle its own asset.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .canonical import canonical_bytes, sha256_bytes
from .dispatch import DispatchError, verify_dispatch
from .reconcile import locker_view
from .sealer import ReceiptError, TestSealer

TICKET_SCHEMA = "duty-tape.opening-ticket/v1"
RECEIPT_SCHEMA = "duty-tape.opening-receipt/v1"

# Ticket states.
PENDING = "pending"      # ticket issued, no field receipt yet
OPENED = "opened"        # field receipt says the cabinet is actually open
REJECTED = "rejected"    # desk refused the request
RECOVERED = "recovered"  # a stale pending ticket was closed out before reuse

_OPEN_STATES = (PENDING, OPENED)


class DeskError(RuntimeError):
    pass


class DispatchRejected(DeskError):
    """The desk refused to issue a ticket; nothing was opened."""

    def __init__(self, reasons: List[str], *, ticket: Optional[Dict[str, Any]] = None):
        super().__init__("; ".join(reasons))
        self.reasons = reasons
        self.ticket = ticket


def utc_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _atomic_write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class OpeningDesk:
    """A single branch counter with durable ticket/receipt state."""

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        sealer: TestSealer,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self.root = Path(root)
        self.sealer = sealer
        self.clock = clock
        self.state_path = self.root / "desk-state.json"
        self.log_path = self.root / "desk-ledger.jsonl"
        self.root.mkdir(parents=True, exist_ok=True)
        if not self.state_path.exists():
            _atomic_write_json(
                self.state_path,
                {"schema": "duty-tape.desk-state/v1", "tickets": {}},
            )
        if not self.log_path.exists():
            self.log_path.touch()

    # -------------------------------------------------------------- state IO

    def _state(self) -> Dict[str, Any]:
        with self.state_path.open("r", encoding="utf-8") as f:
            return json.load(f)

    def _save(self, state: Dict[str, Any]) -> None:
        _atomic_write_json(self.state_path, state)

    def _log(self, event_type: str, **fields: Any) -> Dict[str, Any]:
        state = self._state()
        events = state.setdefault("events", [])
        prev_hash = events[-1]["event_hash"] if events else "sha256:GENESIS"
        event = {
            "seq": len(events) + 1,
            "time": self.clock(),
            "event": event_type,
            "prev_hash": prev_hash,
        }
        event.update(fields)
        event["event_hash"] = sha256_bytes(canonical_bytes(event))
        events.append(event)
        self._save(state)
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return event

    def tickets(self) -> Dict[str, Any]:
        return self._state().get("tickets", {})

    def ticket(self, ticket_id: str) -> Optional[Dict[str, Any]]:
        return self.tickets().get(ticket_id)

    def verify_ledger(self) -> Dict[str, Any]:
        prev_hash = "sha256:GENESIS"
        count = 0
        with self.log_path.open("r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, 1):
                if not line.strip():
                    continue
                event = json.loads(line)
                if event.get("prev_hash") != prev_hash:
                    raise DeskError(f"desk ledger prev_hash mismatch at line {lineno}")
                claimed = event.pop("event_hash", None)
                actual = sha256_bytes(canonical_bytes(event))
                event["event_hash"] = claimed
                if claimed != actual:
                    raise DeskError(f"desk ledger hash mismatch at line {lineno}")
                prev_hash = claimed
                count += 1
        return {"events": count, "tip": prev_hash, "valid": True}

    # --------------------------------------------------------------- helpers

    def _authorized_entities(self, payload: Dict[str, Any]) -> List[Dict[str, Any]]:
        nonce = payload["nonce"]
        issued = self._state().get("nonce_assets", {}).get(nonce)
        if issued is None:
            return list(payload["entities"])
        # Only the first ticket against a nonce fixes which entities it may
        # ever open; later tickets may not redirect it onto another asset.
        return [e for e in payload["entities"] if e["asset_id"] in set(issued)]

    def _existing_ticket(self, nonce: str) -> Optional[Dict[str, Any]]:
        for ticket in self.tickets().values():
            if ticket.get("nonce") == nonce:
                return ticket
        return None

    # ------------------------------------------------------------- opening

    def request_open(
        self,
        credential: Dict[str, Any],
        *,
        asset_id: str,
        observed_asset_id: Optional[str] = None,
        paper_key: Optional[str] = None,
        mode: str = "offline_paper",
        holder: str = "",
        control_ok: bool = True,
        control_address: str = "",
        catalog_lockers_body: str,
        mount_state: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Try to issue a real opening ticket for one physical cabinet.

        :param asset_id: entity named by the credential the holder intends to open.
        :param observed_asset_id: physical id read at the cabinet during inventory.
        :param catalog_lockers_body: the desk's mounted (old) locker catalog body,
            used to independently re-derive the paper number -> asset mapping.
        """
        try:
            payload = verify_dispatch(self.sealer, credential)
        except (ReceiptError, DispatchError) as e:
            ticket = self._refuse(
                nonce="?",
                asset_id=asset_id,
                reasons=[f"dispatch credential not trusted: {e}"],
                mode=mode,
                holder=holder,
            )
            raise DispatchRejected(ticket["reasons"], ticket=ticket)

        nonce = payload["nonce"]
        reasons: List[str] = []

        # 1. Is this physical asset actually authorised by this credential?
        ent = next(
            (e for e in self._authorized_entities(payload) if e["asset_id"] == asset_id),
            None,
        )
        if ent is None:
            reasons.append(
                f"asset {asset_id} is not an authorised entity of dispatch {nonce[:12]}"
            )

        # 2. Does the physical cabinet we are standing at match the asset?
        if observed_asset_id is not None and observed_asset_id != asset_id:
            reasons.append(
                f"inventory reads asset {observed_asset_id!r}, but dispatch is bound "
                f"to {asset_id!r}; a re-used paper number is not the same cabinet"
            )

        # 3. Independent catalog re-derivation must not contradict the asset.
        #    Catch the "old paper key now points at another body" case even if
        #    the caller supplied a matching asset_id by mistake.
        catalog_asset: Optional[str] = None
        if paper_key is not None:
            catalog_asset = self._catalog_asset(catalog_lockers_body, paper_key)
            if catalog_asset is not None and catalog_asset != asset_id:
                reasons.append(
                    f"mounted catalog maps {paper_key!r} to asset {catalog_asset!r}, "
                    f"not the dispatched {asset_id!r}"
                )
        elif ent is not None:
            # Re-derive by the entity's own paper id.
            catalog_asset = self._catalog_asset(catalog_lockers_body, ent["locker_id"])
            if catalog_asset is not None and catalog_asset != ent["asset_id"]:
                reasons.append(
                    f"mounted catalog no longer agrees that {ent['locker_id']!r} is "
                    f"asset {ent['asset_id']!r}"
                )

        # 4. Interface mode accepted by the credential.
        if mode not in payload.get("modes", []):
            reasons.append(f"interface mode {mode!r} not accepted by this dispatch")

        # 5. The desk must actually control this cabinet's address.
        if not control_ok:
            reasons.append(
                f"no live control address for {asset_id!r}; cannot register a success"
            )

        # 6. One-shot capability: a nonce may not be claimed twice.
        existing = self._existing_ticket(nonce)
        if existing is not None:
            if existing["state"] == PENDING:
                reasons.append(
                    f"dispatch {nonce[:12]} is already pending on asset "
                    f"{existing['asset_id']!r}; a second claimant cannot take it"
                )
            elif existing["state"] == OPENED:
                reasons.append(
                    f"dispatch {nonce[:12]} was already opened on asset "
                    f"{existing['asset_id']!r}"
                )
            elif existing["state"] == RECOVERED:
                reasons.append(
                    f"dispatch {nonce[:12]} was recovered after a stale pending ticket"
                )
            else:  # REJECTED: the earlier refusal did not spend the capability,
                # but re-using it here still needs a clean pass on all checks.
                pass

        if reasons:
            ticket = self._refuse(
                nonce=nonce, asset_id=asset_id, reasons=reasons, mode=mode, holder=holder
            )
            raise DispatchRejected(reasons, ticket=ticket)

        # Passed every check: mint a real, verifiable ticket.
        assert ent is not None
        ticket = {
            "schema": TICKET_SCHEMA,
            "ticket_id": f"tkt-{nonce[:12]}-{asset_id}",
            "nonce": nonce,
            "asset_id": asset_id,
            "locker_id": ent["locker_id"],
            "locker_number": ent["locker_number"],
            "expected_location": ent["expected_location"],
            "mode": mode,
            "holder": holder,
            "control_address": control_address,
            "state": PENDING,
            "issued_at": self.clock(),
            "opened_at": None,
            "receipt": None,
            "credential_digest": sha256_bytes(canonical_bytes(credential)),
            "batch_id": payload.get("batch_id"),
            "date": payload.get("date"),
            "shift": payload.get("shift"),
            "supersedes": None,
            "recovered_reason": None,
            "mount_state": mount_state,
        }
        ticket["seal"] = self.sealer.seal(
            {k: v for k, v in ticket.items() if k != "seal"}
        )

        state = self._state()
        state["tickets"][ticket["ticket_id"]] = ticket
        state.setdefault("nonce_assets", {}).setdefault(nonce, [])
        if asset_id not in state["nonce_assets"][nonce]:
            state["nonce_assets"][nonce].append(asset_id)
        self._save(state)
        self._log(
            "ticket_issued",
            ticket_id=ticket["ticket_id"],
            nonce=nonce,
            asset_id=asset_id,
            holder=holder,
            mode=mode,
        )
        return ticket

    def _catalog_asset(self, catalog_body: str, paper_key: str) -> Optional[str]:
        for row in locker_view(catalog_body):
            if paper_key in (row["locker_id"], row["locker_number"]):
                return row["asset_id"]
        return None

    def _refuse(
        self,
        *,
        nonce: str,
        asset_id: str,
        reasons: List[str],
        mode: str,
        holder: str,
    ) -> Dict[str, Any]:
        ticket = {
            "schema": TICKET_SCHEMA,
            "ticket_id": None,
            "nonce": nonce,
            "asset_id": asset_id,
            "state": REJECTED,
            "mode": mode,
            "holder": holder,
            "issued_at": self.clock(),
            "reasons": reasons,
        }
        self._log(
            "ticket_refused",
            nonce=nonce,
            asset_id=asset_id,
            holder=holder,
            reasons=reasons,
        )
        return ticket

    # ------------------------------------------------------------- receipts

    def deliver_receipt(
        self,
        ticket_id: str,
        *,
        opened_asset_id: str,
        controller_id: str = "",
        observed_at: str = "",
        sealed: bool = True,
    ) -> Dict[str, Any]:
        """Record a (possibly late, offline) field receipt for a ticket.

        The receipt can only settle the ticket whose **own** asset it names.
        A receipt for U7 can never be booked as an opening of U9.
        """
        state = self._state()
        ticket = state["tickets"].get(ticket_id)
        if ticket is None:
            raise DeskError(f"unknown ticket {ticket_id!r}")

        if opened_asset_id != ticket["asset_id"]:
            self._log(
                "receipt_asset_mismatch",
                ticket_id=ticket_id,
                expected=ticket["asset_id"],
                got=opened_asset_id,
            )
            raise DispatchRejected(
                [
                    f"receipt names asset {opened_asset_id!r} but ticket "
                    f"{ticket_id!r} is for {ticket['asset_id']!r}; refusing to "
                    "book one cabinet's opening as another's"
                ]
            )

        if ticket["state"] == OPENED:
            # Idempotent re-delivery of the same physical fact.
            return ticket
        if ticket["state"] != PENDING:
            raise DeskError(
                f"cannot accept a receipt for ticket in state {ticket['state']!r}"
            )

        receipt_payload: Dict[str, Any] = {
            "schema": RECEIPT_SCHEMA,
            "ticket_id": ticket_id,
            "asset_id": opened_asset_id,
            "controller_id": controller_id,
            "observed_at": observed_at or self.clock(),
            "ticket_batch_id": ticket.get("batch_id"),
        }
        receipt = self.sealer.seal(receipt_payload) if sealed else receipt_payload

        ticket = dict(ticket)
        ticket["state"] = OPENED
        ticket["opened_at"] = self.clock()
        ticket["receipt"] = receipt
        state["tickets"][ticket_id] = ticket
        self._save(state)
        self._log(
            "ticket_opened",
            ticket_id=ticket_id,
            asset_id=opened_asset_id,
            controller_id=controller_id,
        )
        return ticket

    def recover_pending(
        self,
        ticket_id: str,
        *,
        replacement_asset_id: Optional[str] = None,
        replacement_nonce: Optional[str] = None,
        note: str = "",
    ) -> Dict[str, Any]:
        """Close out a stale pending ticket before a replacement may be used.

        A pending ticket (no field receipt yet) blocks a second claimant.  It may
        only be released explicitly; if the cabinet is still in repair and a new
        dispatch is to be honoured, the stale ticket is marked ``recovered`` and
        optionally superseded by a new ticket for the same physical asset.
        """
        state = self._state()
        ticket = state["tickets"].get(ticket_id)
        if ticket is None:
            raise DeskError(f"unknown ticket {ticket_id!r}")
        if ticket["state"] != PENDING:
            raise DeskError(
                f"only a pending ticket can be recovered; {ticket_id!r} is "
                f"{ticket['state']!r}"
            )

        # Validate any requested replacement *before* mutating state, so a
        # refused redirect leaves the pending ticket pending.
        reviving = replacement_asset_id is not None and replacement_nonce is not None
        if reviving and replacement_asset_id != ticket["asset_id"]:
            # A recovered capability may be revived for the *same* physical
            # asset only; this is the "cabinet stays in repair, re-dispatch"
            # path.  Anything else must mint a fresh credential instead.
            raise DispatchRejected(
                [
                    f"cannot revive dispatch for asset {replacement_asset_id!r}; "
                    f"the recovered ticket is bound to {ticket['asset_id']!r}"
                ]
            )

        old = dict(ticket)
        old["state"] = RECOVERED
        old["recovered_reason"] = note or "stale pending ticket released"
        old["recovered_at"] = self.clock()
        state["tickets"][ticket_id] = old
        self._save(state)
        self._log(
            "ticket_recovered",
            ticket_id=ticket_id,
            asset_id=ticket["asset_id"],
            note=old["recovered_reason"],
        )

        replacement: Optional[Dict[str, Any]] = None
        if reviving:
            replacement = {
                "schema": TICKET_SCHEMA,
                "ticket_id": f"tkt-{replacement_nonce[:12]}-{replacement_asset_id}",
                "nonce": replacement_nonce,
                "asset_id": replacement_asset_id,
                "locker_id": ticket.get("locker_id"),
                "locker_number": ticket.get("locker_number"),
                "expected_location": ticket.get("expected_location"),
                "mode": ticket.get("mode"),
                "holder": ticket.get("holder"),
                "control_address": ticket.get("control_address"),
                "state": PENDING,
                "issued_at": self.clock(),
                "opened_at": None,
                "receipt": None,
                "credential_digest": ticket.get("credential_digest"),
                "batch_id": replacement_nonce,
                "date": ticket.get("date"),
                "shift": ticket.get("shift"),
                "supersedes": ticket_id,
                "recovered_reason": None,
                "mount_state": ticket.get("mount_state"),
            }
            replacement["seal"] = self.sealer.seal(
                {k: v for k, v in replacement.items() if k != "seal"}
            )
            state = self._state()
            state["tickets"][replacement["ticket_id"]] = replacement
            state.setdefault("nonce_assets", {}).setdefault(replacement_nonce, [])
            if replacement_asset_id not in state["nonce_assets"][replacement_nonce]:
                state["nonce_assets"][replacement_nonce].append(replacement_asset_id)
            self._save(state)
            self._log(
                "ticket_issued",
                ticket_id=replacement["ticket_id"],
                nonce=replacement_nonce,
                asset_id=replacement_asset_id,
                holder=replacement.get("holder"),
                mode=replacement.get("mode"),
                supersedes=ticket_id,
            )
        return {"recovered": old, "replacement": replacement}

    def verify_ticket(self, ticket: Dict[str, Any]) -> Dict[str, Any]:
        """Check a ticket's own seal and structure (for an external checker)."""
        seal = ticket.get("seal")
        if not isinstance(seal, dict):
            raise DeskError("ticket has no seal")
        payload = self.sealer.verify(seal)
        if payload.get("schema") != TICKET_SCHEMA:
            raise DeskError("not an opening ticket")
        if payload.get("ticket_id") != ticket.get("ticket_id"):
            raise DeskError("ticket seal/id mismatch")
        if payload.get("asset_id") != ticket.get("asset_id"):
            raise DeskError("ticket seal/asset mismatch")
        return payload

    def register_success(
        self,
        ticket_id: str,
        *,
        control_ok: bool = True,
        asset_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Register a real opening success at the desk.

        Used by the online handoff path.  It refuses if the local cabinet control
        is blocked, or if the success is being registered against a different
        entity than the ticket is bound to.
        """
        state = self._state()
        ticket = state["tickets"].get(ticket_id)
        if ticket is None:
            raise DeskError(f"unknown ticket {ticket_id!r}")
        if not control_ok:
            raise DispatchRejected(
                [
                    f"local control address for {ticket['asset_id']!r} is blocked; "
                    "a blocked address cannot register a success"
                ]
            )
        if asset_id is not None and asset_id != ticket["asset_id"]:
            raise DispatchRejected(
                [
                    f"success registered for asset {asset_id!r} but ticket "
                    f"{ticket_id!r} is for {ticket['asset_id']!r}"
                ]
            )
        if ticket["state"] == OPENED:
            return ticket
        if ticket["state"] != PENDING:
            raise DeskError(
                f"cannot register success for ticket in state {ticket['state']!r}"
            )
        ticket = dict(ticket)
        ticket["state"] = OPENED
        ticket["opened_at"] = self.clock()
        ticket["receipt"] = {
            "schema": RECEIPT_SCHEMA,
            "ticket_id": ticket_id,
            "asset_id": ticket["asset_id"],
            "controller_id": ticket.get("control_address"),
            "observed_at": self.clock(),
            "online": True,
        }
        state["tickets"][ticket_id] = ticket
        self._save(state)
        self._log(
            "ticket_opened",
            ticket_id=ticket_id,
            asset_id=ticket["asset_id"],
            online=True,
        )
        return ticket
