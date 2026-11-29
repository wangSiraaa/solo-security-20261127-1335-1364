"""Channel controller (gate post) and the delivery handover journal.

The gate post is a *separate* trust domain: it is configured with the publishing
desk's key as the only accepted authority.  It opens an isolation channel only
when all of the following hold:

* the card's signature verifies against the trusted desk key,
* the card's schedule is bound to the package revision currently pinned for the
  shift (a supplier swapping the package or reusing an old serial fails here),
* the read time is inside the approved card window,
* the visual read resolves to exactly one approved command.

When a read is ambiguous the gate refuses and asks for a re-read, a continuation
card (single-slot mode) or a backup code-card cross-read (auxiliary mode).  It
never steers people down the "most likely" channel, and it never opens a channel
from a command name a supplier hands over.

Every interaction is appended to a delivery journal, so a human handover can
read back the cells actually seen and the guidance actually given.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import secrets
from typing import Any

from .canonical import canonical_hash
from .errors import CardError
from .signing import Signer

CHANNEL_COMMANDS = {"east": "east", "west": "west"}


@dataclass
class Channel:
    mode: str = "closed"
    history: list[dict[str, Any]] | None = None

    def __post_init__(self) -> None:
        if self.history is None:
            self.history = []


class ChannelController:
    """The fictional east/west isolation channel controlled by the gate post."""

    def __init__(
        self,
        desk,
        *,
        trusted_signer: Signer,
        store_dir: str | Path | None = None,
        current_shift: str | None = None,
    ):
        self.desk = desk
        self.trusted_signer = trusted_signer
        self.store_dir = Path(store_dir) if store_dir is not None else None
        self.current_shift = current_shift
        self.east = Channel()
        self.west = Channel()
        self.actions: list[dict[str, Any]] = []
        self._seen_serials: dict[str, str] = {}
        if self.store_dir is not None:
            (self.store_dir / "actions").mkdir(parents=True, exist_ok=True)
            self._load()

    # ---------- persistence ----------

    def _load(self) -> None:
        assert self.store_dir is not None
        for path in sorted((self.store_dir / "actions").glob("*.json")):
            action = json.loads(path.read_text(encoding="utf-8"))
            self.actions.append(action)
            self._apply(action)

    def _apply(self, action: dict[str, Any]) -> None:
        target = action.get("target")
        verb = action.get("verb")
        if target in {"east", "west"}:
            channel = getattr(self, target)
            if verb == "open":
                channel.mode = "open"
            elif verb == "close":
                channel.mode = "closed"
            channel.history.append(action)

    def _record(self, action: dict[str, Any]) -> dict[str, Any]:
        action = dict(action)
        action["action_id"] = "act_" + canonical_hash(
            {
                "nonce": secrets.token_hex(4),
                "verb": action.get("verb"),
                "target": action.get("target"),
                "card_id": action.get("card_id"),
                "command": action.get("command"),
                "observed": action.get("observed"),
                "at": action.get("at"),
            }
        )[:20]
        self.actions.append(action)
        self._apply(action)
        if self.store_dir is not None:
            path = self.store_dir / "actions" / f"{action['action_id']}.json"
            path.write_text(json.dumps(action, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        return action

    def status(self) -> dict[str, Any]:
        return {"east": self.east.mode, "west": self.west.mode}

    # ---------- verification independent of the desk object ----------

    def _trust_card(self, card, observed_at: int) -> dict[str, Any]:
        payload = card.payload
        reasons: list[str] = []
        if not self.trusted_signer.verify(payload, card.signature):
            reasons.append("signature_not_from_approved_desk")
        current = self.desk.current_revision(payload.get("package_id"))
        if payload.get("package_revision") != current:
            reasons.append("package_revision_not_approved_for_this_shift")
        # The card carries its own validity window (which may be narrower than
        # the shift schedule); the physical read time must fall inside it.
        if not (payload.get("valid_from", 0) <= observed_at <= payload.get("valid_until", 10**18)):
            reasons.append("outside_valid_window")
        if self.current_shift is not None and payload.get("shift") != self.current_shift:
            reasons.append("card_from_other_shift")
        return {"trusted": not reasons, "reasons": reasons}

    # ---------- single-card presentation ----------

    def present(
        self,
        card_id: str,
        *,
        observed_at: int = 0,
        reader: str = "gate_post",
        command_name_hint: str | None = None,
        observed_cells: list[list[int]] | None = None,
        observed_values: list[int | None] | str | None = None,
        broken_cells: list[list[int]] | None = None,
    ) -> dict[str, Any]:
        """Present one issued card at the gate.

        ``command_name_hint`` models a supplier handing the gate a command name:
        it is recorded for forensics but never used to open a channel.
        """

        card = self.desk.get_card(card_id)
        trust = self._trust_card(card, observed_at)
        read = self.desk.read_card(
            card,
            observed_cells=observed_cells,
            observed_values=observed_values,
            broken_cells=broken_cells,
            reader=reader,
            observed_at=observed_at,
        )

        target = CHANNEL_COMMANDS.get(read.command) if read.command else None
        can_open = (
            trust["trusted"]
            and read.status == "resolved"
            and read.permission.get("open_authorised", False)
            and target is not None
        )

        decision: dict[str, Any] = {
            "card_id": card.card_id,
            "card_kind": card.kind,
            "trust": trust,
            "read_id": read.read_id,
            "status": read.status,
            "command": read.command,
            "command_label": read.command_label,
            "candidates": read.candidates,
            "distinguishable": read.distinguishable,
            "reread_cells": read.reread_cells,
            "observed_cells": read.observed_cells,
            "observed_values": read.observed_values,
            "broken_cells": read.broken_cells,
            "permission": read.permission,
            "observed_at": observed_at,
            "supplier_command_name_hint": command_name_hint,
            "supplier_hint_used": False,
            # Two separate bases the receipt must state independently.
            "issuing_authority": {
                "approved": trust["trusted"] and read.permission.get("open_authorised", False),
                "signature_trusted": not ("signature_not_from_approved_desk" in trust["reasons"]),
                "package_revision_current": not (
                    "package_revision_not_approved_for_this_shift" in trust["reasons"]
                ),
                "shift_matches": not ("card_from_other_shift" in trust["reasons"]),
                "in_valid_window": not ("outside_valid_window" in trust["reasons"]),
                "reasons": trust["reasons"] + read.permission.get("reasons", []),
            },
            "onsite_distinguishability": {
                "readable_cells": read.observed_values,
                "candidates": read.candidates,
                "unique_candidate": len(read.candidates) == 1,
                "separable_with_more_cells": read.distinguishable,
                "reread_cells": read.reread_cells,
                "basis": (
                    "unique_pattern"
                    if read.status == "resolved"
                    else ("separable_but_not_read" if read.distinguishable else "identical_in_readable_window")
                ),
            },
        }

        if not trust["trusted"]:
            decision["status"] = "rejected"
            decision["reason"] = "untrusted_card"
            decision["request"] = "refuse"
            decision["opened"] = None
            self._record(self._action_from(read, "refuse", None, command_name_hint))
            return decision

        if read.status == "resolved" and read.permission.get("open_authorised"):
            if target is not None:
                action = self._record(self._action_from(read, "open", target, command_name_hint))
                decision["opened"] = target
                decision["action_id"] = action["action_id"]
                return decision
            # Resolved to a non-channel instruction (e.g. "return to post").
            action = self._record(self._action_from(read, "guide", None, command_name_hint))
            decision["opened"] = None
            decision["guided"] = read.command_label
            decision["action_id"] = action["action_id"]
            decision["request"] = "guided_only"
            return decision

        # Ambiguous or unreadable: never open, never guess.
        decision["opened"] = None
        if read.status in {"ambiguous", "needs_reread"}:
            decision["request"] = "reread_or_continuation"
        else:
            decision["request"] = "refuse"
        decision["reason"] = read.reason or read.status
        self._record(self._action_from(read, "refuse", None, command_name_hint))
        return decision

    def _action_from(self, read, verb: str, target: str | None, hint: str | None) -> dict[str, Any]:
        return {
            "verb": verb,
            "target": target,
            "card_id": read.card_id,
            "read_id": read.read_id,
            "command": read.command,
            "command_label": read.command_label,
            "candidates": read.candidates,
            "observed": read.observed_values,
            "observed_cells": read.observed_cells,
            "broken_cells": read.broken_cells,
            "status": read.status,
            "supplier_hint": hint,
            "at": read.observed_at,
        }

    # ---------- orchestrated open across the selected mode ----------

    def request_open(
        self,
        main_card_id: str,
        *,
        observed_at: int = 0,
        reader: str = "gate_post",
        command_name_hint: str | None = None,
        observed_cells: list[list[int]] | None = None,
        observed_values: list[int | None] | str | None = None,
        broken_cells: list[list[int]] | None = None,
        backup_observed_cells: list[list[int]] | None = None,
        backup_observed_values: list[int | None] | str | None = None,
        backup_broken_cells: list[list[int]] | None = None,
    ) -> dict[str, Any]:
        """Try to open a channel from a main card, using the approved mode.

        * single-slot mode: a unique main read opens; ambiguous/partial reads
          return a request for a re-read or a continuation (second attendance).
        * auxiliary mode: an ambiguous main read cross-reads the always-attached
          backup code card; if the backup itself cannot be read cleanly the gate
          refuses rather than guesses.
        """

        card = self.desk.get_card(main_card_id)
        sched = self.desk.get_schedule(card.schedule_id)
        first = self.present(
            main_card_id,
            observed_at=observed_at,
            reader=reader,
            command_name_hint=command_name_hint,
            observed_cells=observed_cells,
            observed_values=observed_values,
            broken_cells=broken_cells,
        )
        result: dict[str, Any] = {"main": first, "mode": sched.card_mode}

        if first.get("opened") is not None:
            result["opened"] = first["opened"]
            return result

        # An untrusted card (wrong shift, stale package revision, wrong signer)
        # is refused outright; cross-reading a backup cannot legitimise it.
        if not first["trust"]["trusted"]:
            result["opened"] = None
            result["request"] = "refuse"
            result["reason"] = "untrusted_card"
            return result

        if sched.card_mode == "single":
            if first["status"] in {"ambiguous", "needs_reread"}:
                try:
                    proposal = self.desk.propose_reread(
                        card.card_id,
                        observed_at=observed_at,
                        observed_cells=first["observed_cells"],
                    )
                    result["request"] = "reread"
                    result["proposal"] = proposal
                except CardError:
                    result["request"] = "continuation"
                    result["continuation_candidates"] = first["candidates"]
                result["opened"] = None
                return result
            result["request"] = "refuse"
            result["opened"] = None
            return result

        # auxiliary mode: cross-read the always-attached backup code card.
        backup = self.desk.backup_card(card.card_id)
        if backup is None:
            result["request"] = "refuse"
            result["opened"] = None
            result["reason"] = "no_backup_card"
            return result
        second = self.present(
            backup.card_id,
            observed_at=observed_at,
            reader=f"{reader}+backup",
            command_name_hint=command_name_hint,
            observed_cells=backup_observed_cells,
            observed_values=backup_observed_values,
            broken_cells=backup_broken_cells,
        )
        result["backup"] = second
        if second.get("opened") is not None:
            result["opened"] = second["opened"]
            # The backup must not contradict a main read that was already unique.
            result["cross_read_consistent"] = (
                first["status"] != "resolved" or first["command"] == second["command"]
            )
            return result
        # Backup itself ambiguous / unreadable: refuse, do not guess.
        result["opened"] = None
        result["request"] = "refuse"
        result["reason"] = "backup_not_cleanly_readable"
        return result

    # ---------- manual maintenance (fully journaled) ----------

    def open_channel(
        self,
        target: str,
        *,
        by: str,
        reason: str,
        observed: list[int | None] | None = None,
        observed_cells: list[list[int]] | None = None,
        card_id: str | None = None,
        command: str | None = None,
        at: int = 0,
    ) -> dict[str, Any]:
        if target not in {"east", "west"}:
            raise CardError("target must be 'east' or 'west'")
        return self._record(
            {
                "verb": "open",
                "target": target,
                "by": by,
                "reason": reason,
                "observed": observed,
                "observed_cells": observed_cells,
                "card_id": card_id,
                "command": command,
                "at": at,
            }
        )

    def close_channel(self, target: str, *, by: str, reason: str, at: int = 0) -> dict[str, Any]:
        if target not in {"east", "west"}:
            raise CardError("target must be 'east' or 'west'")
        return self._record(
            {"verb": "close", "target": target, "by": by, "reason": reason, "at": at}
        )

    # ---------- delivery handover ----------

    def deliver(self, card_id: str, *, note: str = "", by: str = "publishing_desk", at: int = 0) -> dict[str, Any]:
        card = self.desk.get_card(card_id)
        return self._record(
            {
                "verb": "deliver",
                "target": None,
                "card_id": card.card_id,
                "serial": card.serial,
                "kind": card.kind,
                "schedule_id": card.schedule_id,
                "shift": card.shift,
                "allowed_commands": card.allowed_commands,
                "note": note,
                "by": by,
                "at": at,
            }
        )

    def deliver_reread_request(
        self,
        card_id: str,
        *,
        proposal: dict[str, Any],
        note: str = "待补读单",
        by: str = "receiving_post",
        at: int = 0,
    ) -> dict[str, Any]:
        """Deliver a *pending re-read sheet* (not a signed command card) to the
        channel entry, recording the exact extra cells a second reading needs."""

        card = self.desk.get_card(card_id)
        return self._record(
            {
                "verb": "deliver_reread_request",
                "target": None,
                "card_id": card.card_id,
                "serial": card.serial,
                "kind": "reread_request",
                "schedule_id": card.schedule_id,
                "shift": card.shift,
                "allowed_commands": card.allowed_commands,
                "required_cells": proposal.get("required_cells"),
                "ambiguous_groups": proposal.get("ambiguous_groups"),
                "proposal_id": proposal.get("proposal_id"),
                "note": note,
                "by": by,
                "at": at,
            }
        )

    def journal(self, *, card_id: str | None = None) -> list[dict[str, Any]]:
        if card_id is None:
            return list(self.actions)
        return [a for a in self.actions if a.get("card_id") == card_id]

    def handover(self, card_id: str, *, by: str = "next_shift", note: str = "") -> dict[str, Any]:
        """Reopen the record: the cells actually seen and the guidance given."""

        card = self.desk.get_card(card_id)
        entries = self.journal(card_id=card.card_id)
        reads: list[dict[str, Any]] = []
        for action in entries:
            read_id = action.get("read_id")
            if read_id:
                try:
                    reads.append(self.desk.get_read(read_id).to_dict())
                except CardError:
                    pass
        seen = [
            {
                "at": a.get("at"),
                "verb": a.get("verb"),
                "target": a.get("target"),
                "command": a.get("command"),
                "observed_cells": a.get("observed_cells"),
                "observed_values": a.get("observed"),
            }
            for a in entries
        ]
        guidance = [
            {
                "at": a.get("at"),
                "verb": a.get("verb"),
                "target": a.get("target"),
                "command": a.get("command"),
                "command_label": a.get("command_label"),
                "status": a.get("status"),
                "candidates": a.get("candidates"),
            }
            for a in entries
            if a.get("verb") in {"open", "close", "guide", "refuse"}
        ]
        decision = {
            "card_id": card.card_id,
            "serial": card.serial,
            "kind": card.kind,
            "shift": card.shift,
            "delivered": any(a.get("verb") == "deliver" for a in entries),
            "seen": seen,
            "guidance": guidance,
            "actions": entries,
            "reads": reads,
            "final_state": self.status(),
            "handover_by": by,
            "note": note,
        }
        self._record({"verb": "handover", "target": None, "card_id": card.card_id, "by": by, "note": note, "at": 0})
        return decision
