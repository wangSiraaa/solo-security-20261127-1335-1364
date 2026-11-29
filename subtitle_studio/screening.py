from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .canonical import canonical_hash
from .errors import (
    EntitlementConflict,
    ProgramNotPlayable,
    ScreeningError,
    SlotUnavailable,
    TicketStateError,
    VenueOffline,
)
from .program import ProgramProof, program_id_for, Commission

OFFLINE_HANDOFF = "offline_handoff"
ONLINE_RESERVE = "online_reserve"
CONTRACTS = (OFFLINE_HANDOFF, ONLINE_RESERVE)


def entitlement_id_for(program_id: str) -> str:
    # One show, one demo.  Within one desk a program owns exactly one
    # entitlement; a refunded ticket frees it for a fresh sale.
    return "ent_" + canonical_hash({"program": program_id})[:20]


class ScreeningDesk:
    """Venue slots, online/duty status, ticket contracts, and a real start log.

    This desk does not draw glyphs.  It only decides whether a certified
    program proof may become a ticket and whether/where that ticket may start.
    Every start is recorded once and is idempotent across retries and process
    restarts.
    """

    def __init__(self, store_dir: str | Path | None = None):
        self.store_dir = Path(store_dir) if store_dir is not None else None
        self._data: dict[str, Any] = {
            "venues": {},
            "programs": {},
            "tickets": {},
            "entitlements": {},
            "starts": {},
            "seq": 0,
        }
        if self.store_dir is not None:
            self.store_dir.mkdir(parents=True, exist_ok=True)
            self._load()

    # ---------- persistence ----------

    def _path(self) -> Path:
        assert self.store_dir is not None
        return self.store_dir / "screening.json"

    def _load(self) -> None:
        path = self._path()
        if path.exists():
            loaded = json.loads(path.read_text(encoding="utf-8"))
            for key in self._data:
                if key in loaded:
                    self._data[key] = loaded[key]

    def _save(self) -> None:
        if self.store_dir is None:
            return
        tmp = self._path().with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        tmp.replace(self._path())

    def _next_seq(self) -> int:
        self._data["seq"] = int(self._data.get("seq", 0)) + 1
        return self._data["seq"]

    # ---------- venues ----------

    def register_venue(
        self,
        venue_id: str,
        *,
        slots: list[str] | None = None,
        online: bool = True,
        on_duty: bool = True,
    ) -> dict[str, Any]:
        if not isinstance(venue_id, str) or not venue_id:
            raise ValueError("venue_id must be a non-empty string")
        venue = self._data["venues"].get(venue_id) or {"slots": {}, "online": online, "on_duty": on_duty}
        venue["online"] = bool(online)
        venue["on_duty"] = bool(on_duty)
        for slot_id in slots or []:
            venue["slots"].setdefault(slot_id, {"state": "free", "ticket_id": None})
        self._data["venues"][venue_id] = venue
        self._save()
        return self._venue_view(venue_id)

    def _require_venue(self, venue_id: str) -> dict[str, Any]:
        venue = self._data["venues"].get(venue_id)
        if venue is None:
            raise ScreeningError(f"unknown venue {venue_id!r}")
        return venue

    def _venue_view(self, venue_id: str) -> dict[str, Any]:
        venue = self._require_venue(venue_id)
        return {
            "venue_id": venue_id,
            "online": venue["online"],
            "on_duty": venue["on_duty"],
            "slots": {sid: dict(s) for sid, s in venue["slots"].items()},
        }

    def set_venue_online(self, venue_id: str, online: bool) -> dict[str, Any]:
        self._require_venue(venue_id)["online"] = bool(online)
        self._save()
        return self._venue_view(venue_id)

    def set_venue_duty(self, venue_id: str, on_duty: bool) -> dict[str, Any]:
        self._require_venue(venue_id)["on_duty"] = bool(on_duty)
        self._save()
        return self._venue_view(venue_id)

    def cancel_slot(self, venue_id: str, slot_id: str) -> dict[str, Any]:
        venue = self._require_venue(venue_id)
        slot = venue["slots"].get(slot_id)
        if slot is None:
            raise SlotUnavailable(venue_id, slot_id, "no such slot")
        slot["state"] = "cancelled"
        self._save()
        return self._venue_view(venue_id)

    def venue_occupy_slot(self, venue_id: str, slot_id: str) -> dict[str, Any]:
        """A venue pre-occupies its own slot *without* a ticket.

        Occupying a slot is never itself an entitlement to start; it only
        makes the slot unavailable to another ticket.
        """

        venue = self._require_venue(venue_id)
        slot = venue["slots"].get(slot_id)
        if slot is None:
            raise SlotUnavailable(venue_id, slot_id, "no such slot")
        if slot["state"] == "cancelled":
            raise SlotUnavailable(venue_id, slot_id, "slot is cancelled")
        if slot.get("ticket_id") is not None or slot["state"] == "held":
            raise SlotUnavailable(venue_id, slot_id, "slot already held")
        slot["state"] = "squatted"
        slot["ticket_id"] = None
        self._save()
        return self._venue_view(venue_id)

    def _slot_free(self, venue_id: str, slot_id: str) -> bool:
        venue = self._require_venue(venue_id)
        slot = venue["slots"].get(slot_id)
        return slot is not None and slot["state"] == "free"

    def _hold_slot(self, venue_id: str, slot_id: str, ticket_id: str) -> None:
        venue = self._require_venue(venue_id)
        slot = venue["slots"].get(slot_id)
        if slot is None:
            raise SlotUnavailable(venue_id, slot_id, "no such slot")
        if slot["state"] != "free":
            raise SlotUnavailable(venue_id, slot_id, f"slot is {slot['state']}")
        slot["state"] = "held"
        slot["ticket_id"] = ticket_id

    def _release_slot(self, venue_id: str, slot_id: str) -> None:
        venue = self._data["venues"].get(venue_id)
        if venue is None:
            return
        slot = venue["slots"].get(slot_id)
        if slot is not None and slot.get("ticket_id") is not None:
            slot["state"] = "free"
            slot["ticket_id"] = None

    # ---------- programs ----------

    def register_program(self, proof: ProgramProof | dict[str, Any]) -> dict[str, Any]:
        program = proof if isinstance(proof, ProgramProof) else ProgramProof.from_dict(proof)
        self._data["programs"][program.program_id] = program.to_dict()
        self._save()
        return program.to_dict()

    # Public "intake" name for a foreign/unfamiliar program.  A stranger's
    # proof is re-derived locally: its ``playable`` flag is never trusted.
    accept_intake = register_program

    def _require_program(self, program_id: str) -> ProgramProof:
        raw = self._data["programs"].get(program_id)
        if raw is None:
            raise ScreeningError(f"unknown program {program_id!r}")
        return ProgramProof.from_dict(raw)

    # ---------- issuance ----------

    def issue_offline_handoff(
        self,
        program_id: str,
        venue_id: str,
        *,
        ticket_id: str | None = None,
    ) -> dict[str, Any]:
        """Sell an offline-handoff ticket: deliver entitlement + playable page.

        The venue may already be offline; it must be able to self-start later.
        """

        program = self._require_program(program_id)
        self._require_venue(venue_id)
        self._assert_playable(program)
        ent_id = self._claim_entitlement(program, ticket_id_hint=ticket_id)
        tid = ticket_id or ("tk_" + canonical_hash({"ent": ent_id, "venue": venue_id, "contract": OFFLINE_HANDOFF})[:20])
        ticket = {
            "ticket_id": tid,
            "entitlement_id": ent_id,
            "contract": OFFLINE_HANDOFF,
            "program_id": program.program_id,
            "venue_id": venue_id,
            "slot_id": None,
            "state": "handed_off",
            "artifact": {
                "lock_id": program.lock_id,
                "package_hash": program.package_hash,
                "page": program.page,
                "glyphs": program.glyphs,
                "playable": program.playable,
            },
            "start_id": None,
            "history": [],
        }
        self._data["tickets"][tid] = ticket
        self._data["entitlements"][ent_id].update(
            {"ticket_id": tid, "state": "handed_off", "contract": OFFLINE_HANDOFF}
        )
        self._save()
        return self._ticket_view(tid)

    def issue_online_reserve(
        self,
        program_id: str,
        venue_id: str,
        slot_id: str,
        *,
        ticket_id: str | None = None,
    ) -> dict[str, Any]:
        """Sell an online-reserve ticket: hold a slot, start at showtime."""

        program = self._require_program(program_id)
        self._require_venue(venue_id)
        self._assert_playable(program)
        if not self._slot_free(venue_id, slot_id):
            raise SlotUnavailable(venue_id, slot_id, "slot is not free")
        ent_id = self._claim_entitlement(program, ticket_id_hint=ticket_id)
        tid = ticket_id or (
            "tk_" + canonical_hash({"ent": ent_id, "venue": venue_id, "slot": slot_id, "contract": ONLINE_RESERVE})[:20]
        )
        self._hold_slot(venue_id, slot_id, tid)
        ticket = {
            "ticket_id": tid,
            "entitlement_id": ent_id,
            "contract": ONLINE_RESERVE,
            "program_id": program.program_id,
            "venue_id": venue_id,
            "slot_id": slot_id,
            "state": "reserved",
            "artifact": None,
            "start_id": None,
            "history": [],
        }
        self._data["tickets"][tid] = ticket
        self._data["entitlements"][ent_id].update(
            {"ticket_id": tid, "state": "reserved", "contract": ONLINE_RESERVE, "venue_id": venue_id}
        )
        self._save()
        return self._ticket_view(tid)

    def _assert_playable(self, program: ProgramProof) -> None:
        if not program.playable:
            raise ProgramNotPlayable(program.program_id, program.violations)

    def _claim_entitlement(self, program: ProgramProof, *, ticket_id_hint: str | None) -> str:
        ent_id = entitlement_id_for(program.program_id)
        existing = self._data["entitlements"].get(ent_id)
        if existing is not None and existing["state"] != "refunded":
            raise EntitlementConflict(
                existing.get("ticket_id") or ent_id,
                existing.get("venue_id") or "?",
                existing.get("start_id"),
            )
        self._data["entitlements"][ent_id] = {
            "entitlement_id": ent_id,
            "program_id": program.program_id,
            "ticket_id": None,
            "state": "free",
            "occupant_venue_id": None,
            "start_id": None,
            "venue_id": None,
        }
        return ent_id

    # ---------- reassignment ----------

    def reassign_online_ticket(
        self, ticket_id: str, new_venue_id: str, new_slot_id: str
    ) -> dict[str, Any]:
        """Move an online-reserve ticket to another venue *before* it starts.

        Only possible while the desk still holds the entitlement (no offline
        handoff yet, no start yet).  An offline handoff cannot be recalled.
        """

        ticket = self._require_ticket(ticket_id)
        if ticket["contract"] != ONLINE_RESERVE:
            raise TicketStateError(
                ticket_id,
                ticket["state"],
                "reassign",
                "an offline-handoff ticket cannot be recalled; refund it instead",
            )
        if ticket["state"] != "reserved":
            raise TicketStateError(ticket_id, ticket["state"], "reassign")
        self._require_venue(new_venue_id)
        if not self._slot_free(new_venue_id, new_slot_id):
            raise SlotUnavailable(new_venue_id, new_slot_id, "slot is not free")

        old_venue_id, old_slot_id = ticket["venue_id"], ticket["slot_id"]
        self._release_slot(old_venue_id, old_slot_id)
        self._hold_slot(new_venue_id, new_slot_id, ticket_id)
        ticket["venue_id"] = new_venue_id
        ticket["slot_id"] = new_slot_id
        ticket["history"].append(
            {"event": "reassigned", "from": [old_venue_id, old_slot_id], "to": [new_venue_id, new_slot_id]}
        )
        self._data["entitlements"][ticket["entitlement_id"]]["venue_id"] = new_venue_id
        self._save()
        return self._ticket_view(ticket_id)

    # Public "change venue" name.
    change_venue = reassign_online_ticket

    # ---------- start ----------

    def start_ticket(
        self,
        ticket_id: str,
        *,
        venue_id: str | None = None,
        self_start: bool | None = None,
    ) -> dict[str, Any]:
        """Start a show at most once.

        Offline handoff may self-start even when disconnected.  Online reserve
        requires the venue to be online and the on-duty desk to recognize it;
        it may not self-start while disconnected.
        """

        ticket = self._require_ticket(ticket_id)
        contract = ticket["contract"]
        start_venue = venue_id or ticket["venue_id"]

        # Idempotent retry: never mint a second start.
        if ticket["state"] == "started":
            start = self._data["starts"][ticket["start_id"]]
            if start_venue != start["venue_id"]:
                raise EntitlementConflict(ticket_id, start["venue_id"], start["start_id"])
            return dict(start)
        if ticket["state"] == "refunded":
            raise TicketStateError(ticket_id, ticket["state"], "start")

        if contract == OFFLINE_HANDOFF:
            if start_venue != ticket["venue_id"]:
                raise TicketStateError(
                    ticket_id,
                    ticket["state"],
                    "start",
                    f"offline artifact was handed to {ticket['venue_id']}, not {start_venue}",
                )
            # Self-start is the whole point: connectivity is irrelevant.
        else:  # ONLINE_RESERVE
            if self_start:
                raise TicketStateError(
                    ticket_id,
                    ticket["state"],
                    "start",
                    "an online-reserve show is started by the on-duty desk, not self-start",
                )
            venue = self._require_venue(start_venue)
            if start_venue != ticket["venue_id"]:
                raise TicketStateError(
                    ticket_id, ticket["state"], "start", f"ticket is not assigned to {start_venue}"
                )
            if not venue["online"]:
                raise VenueOffline(ticket_id, start_venue)
            slot = venue["slots"].get(ticket["slot_id"])
            if slot is None or slot.get("ticket_id") != ticket_id or slot["state"] != "held":
                raise SlotUnavailable(
                    start_venue, ticket["slot_id"], "the reserved slot is cancelled or no longer held"
                )

        return self._record_start(ticket, start_venue)

    def _record_start(self, ticket: dict[str, Any], venue_id: str) -> dict[str, Any]:
        ent_id = ticket["entitlement_id"]
        ent = self._data["entitlements"][ent_id]
        if ent["state"] == "started":
            # Another ticket already started this show's single demo.
            raise EntitlementConflict(ticket["ticket_id"], ent["occupant_venue_id"], ent["start_id"])

        seq = self._next_seq()
        start_id = "start_" + canonical_hash(
            {
                "ticket": ticket["ticket_id"],
                "entitlement": ent_id,
                "program": ticket["program_id"],
                "seq": seq,
            }
        )[:20]
        program = self._require_program(ticket["program_id"])
        start = {
            "start_id": start_id,
            "ticket_id": ticket["ticket_id"],
            "entitlement_id": ent_id,
            "program_id": ticket["program_id"],
            "lock_id": program.lock_id,
            "package_hash": program.package_hash,
            "venue_id": venue_id,
            "contract": ticket["contract"],
            "page": program.page,
            "playable": program.playable,
            "seq": seq,
        }
        self._data["starts"][start_id] = start
        ticket["state"] = "started"
        ticket["start_id"] = start_id
        ticket["history"].append({"event": "started", "venue_id": venue_id, "start_id": start_id})
        ent.update(
            {
                "state": "started",
                "occupant_venue_id": venue_id,
                "start_id": start_id,
            }
        )
        self._save()
        return dict(start)

    # ---------- refund ----------

    def refund_offline_ticket(self, ticket_id: str) -> dict[str, Any]:
        """Refund a not-yet-started offline ticket, freeing the entitlement.

        Until this happens the same demo entitlement may not be recognized for
        a neighbouring venue.
        """

        ticket = self._require_ticket(ticket_id)
        if ticket["contract"] != OFFLINE_HANDOFF:
            raise TicketStateError(ticket_id, ticket["state"], "refund", "only offline-handoff tickets are refunded here")
        if ticket["state"] == "started":
            raise TicketStateError(ticket_id, ticket["state"], "refund", "a started show cannot be refunded")
        if ticket["state"] == "refunded":
            return self._ticket_view(ticket_id)
        ticket["state"] = "refunded"
        ticket["history"].append({"event": "refunded"})
        ent = self._data["entitlements"][ticket["entitlement_id"]]
        ent.update({"state": "refunded", "ticket_id": None})
        self._save()
        return self._ticket_view(ticket_id)

    # ---------- queries ----------

    def _require_ticket(self, ticket_id: str) -> dict[str, Any]:
        ticket = self._data["tickets"].get(ticket_id)
        if ticket is None:
            raise ScreeningError(f"unknown ticket {ticket_id!r}")
        return ticket

    def _ticket_view(self, ticket_id: str) -> dict[str, Any]:
        ticket = self._require_ticket(ticket_id)
        ent = self._data["entitlements"].get(ticket["entitlement_id"], {})
        return {
            "ticket_id": ticket["ticket_id"],
            "entitlement_id": ticket["entitlement_id"],
            "contract": ticket["contract"],
            "program_id": ticket["program_id"],
            "venue_id": ticket["venue_id"],
            "slot_id": ticket["slot_id"],
            "state": ticket["state"],
            "start_id": ticket["start_id"],
            "artifact": ticket["artifact"],
            "entitlement_occupant_venue_id": ent.get("occupant_venue_id"),
            "history": list(ticket["history"]),
        }

    def get_ticket(self, ticket_id: str) -> dict[str, Any]:
        return self._ticket_view(ticket_id)

    def get_start(self, start_id: str) -> dict[str, Any]:
        start = self._data["starts"].get(start_id)
        if start is None:
            raise ScreeningError(f"unknown start {start_id!r}")
        return dict(start)

    def start_for_ticket(self, ticket_id: str) -> dict[str, Any] | None:
        """Look up the start credential a ticket produced, if any."""

        ticket = self._require_ticket(ticket_id)
        if ticket["start_id"] is None:
            return None
        return self.get_start(ticket["start_id"])

    # Public "look up the start credential by ticket" name.
    start_credential = start_for_ticket

    def venue_report(self, venue_id: str) -> dict[str, Any]:
        """Everything the desk can truthfully tell one venue about itself."""

        venue = self._venue_view(venue_id)
        tickets = [self._ticket_view(tid) for tid, t in self._data["tickets"].items() if t["venue_id"] == venue_id]
        starts = [dict(s) for s in self._data["starts"].values() if s["venue_id"] == venue_id]
        return {"venue": venue, "tickets": tickets, "starts": starts}

    def entitlement_status(self, ticket_id: str) -> dict[str, Any]:
        """Report which venue (if any) occupies this show's one-shot demo."""

        ticket = self._require_ticket(ticket_id)
        ent = self._data["entitlements"][ticket["entitlement_id"]]
        return {
            "entitlement_id": ent["entitlement_id"],
            "program_id": ent["program_id"],
            "state": ent["state"],
            "occupant_venue_id": ent.get("occupant_venue_id"),
            "start_id": ent.get("start_id"),
            "ticket_id": ent.get("ticket_id"),
        }

    def list_tickets(self) -> list[dict[str, Any]]:
        return [self._ticket_view(tid) for tid in sorted(self._data["tickets"])]

    def list_starts(self) -> list[dict[str, Any]]:
        return [dict(s) for _, s in sorted(self._data["starts"].items())]


# Re-exported so integrators can construct a commission without another import.
__all__ = ["ScreeningDesk", "OFFLINE_HANDOFF", "ONLINE_RESERVE", "CONTRACTS", "Commission"]
