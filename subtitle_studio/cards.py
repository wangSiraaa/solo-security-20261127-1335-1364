"""Duty notice cards: schedule, issue, read, clarify and deliver.

A duty notice card ("值班通知牌") is a small 3x5 lamp panel driven by a locked
layout of the *current* declarative font package.  A real wall indicator only
exposes a few cells; a receiving post sees only the lit cells it can actually
read, plus the cells known to be dead.  Reading a card therefore means deciding
which executable command the observed pattern could belong to.

Security model
--------------
* A **supplier** may update the drill *theme* font package at any time, but
  issuing a channel command requires an ``approval_id`` established for the
  shift.  Knowing a command name is not enough.
* The **gate post** trusts only an in-shift approval record bound to the current
  package revision, a signature from the trusted desk, and a live read.  It
  never opens a channel from a command name a supplier hands over.
* When several commands render the same *readable* pattern the read is
  ambiguous.  A re-read is only requested when it would actually expose cells
  that separate the candidates; otherwise the desk must issue a continuation
  card (single-slot mode) or the gate must cross-read a backup code card
  (auxiliary mode).  The gate never steers people down the "most likely" one.

Everything is deterministic and integer-only, matching the rest of the studio.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import secrets
from typing import Any

from .canonical import canonical_hash
from .conditions import ConditionContext
from .engine import (
    BUILTIN_FALLBACK_ID,
    BUILTIN_FALLBACK_OPS,
    execute_declaration,
)
from .errors import (
    AuthorityError,
    CardError,
    StaleCardScheduleError,
)
from .package import Package
from .profiles import LayoutProfile, MachinePolicy
from .signing import Signer

CARD_WIDTH = 3
CARD_HEIGHT = 5
DEFAULT_OBSERVATION_ROW = 0
CARD_SCHEMA = "duty-card-schedule/1"


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _cell(value: Any, path: str) -> list[int]:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 2
        or not all(_is_int(v) for v in value)
    ):
        raise CardError(f"{path}: cell must be a [x, y] integer pair")
    return [int(value[0]), int(value[1])]


def _cells(value: Any, path: str) -> list[list[int]]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise CardError(f"{path}: expected a list of cells")
    return [_cell(v, f"{path}[{i}]") for i, v in enumerate(value)]


def _normalize_profile(profile: dict[str, Any] | None, *, canvas_width: int, canvas_height: int) -> dict[str, int]:
    profile = dict(profile or {})
    allowed = {"font_size", "line_width", "line_height"}
    unknown = set(profile) - allowed
    if unknown:
        raise CardError(f"unknown profile fields: {sorted(unknown)}")
    for key, value in profile.items():
        if not _is_int(value) or value < 1:
            raise CardError(f"profile.{key} must be a positive integer")
    norm = {
        "font_size": profile.get("font_size", 5),
        "line_width": profile.get("line_width", canvas_width),
        "line_height": profile.get("line_height", canvas_height),
    }
    if norm["line_width"] > canvas_width:
        raise CardError("profile.line_width exceeds card canvas width")
    return norm


def _observation_cells(
    rows: list[int] | None, height: int = CARD_HEIGHT, width: int = CARD_WIDTH
) -> list[list[int]]:
    if rows is None:
        rows = [DEFAULT_OBSERVATION_ROW]
    cells: list[list[int]] = []
    for y in rows:
        if not _is_int(y) or y < 0 or y >= height:
            raise CardError(f"observation row {y!r} outside card height {height}")
        for x in range(width):
            cells.append([x, y])
    return cells


def _pattern(board: list[list[int]], cells: list[list[int]], broken: set[tuple[int, int]]) -> list[int | None]:
    return [None if (x, y) in broken else board[y][x] for x, y in cells]


def _compatible(a: list[int | None], b: list[int | None]) -> bool:
    for av, bv in zip(a, b):
        if av is None or bv is None:
            continue
        if av != bv:
            return False
    return True


def _pattern_key(pattern: list[int | None]) -> str:
    return "".join("?" if v is None else str(v) for v in pattern)


def _code_boards(
    candidate_ids: list[str],
    design_cells: list[list[int]],
    broken: set[tuple[int, int]],
    width: int,
    height: int,
) -> dict[str, list[list[int]]]:
    """Deterministically encode each candidate as distinct readable bits.

    Raises ``CardError`` when the working cells cannot carry enough distinct
    codes -- the code card itself would be unreadable for those candidates.
    """

    readable = [(x, y) for x, y in design_cells if (x, y) not in broken]
    ordered = sorted(candidate_ids)
    n = len(ordered)
    if n == 0:
        raise CardError("no candidates to encode")
    bits_needed = max(1, (n - 1).bit_length())
    if len(readable) < bits_needed:
        raise CardError(
            f"code card cannot separate {n} candidates: {len(readable)} readable "
            f"cell(s) carry fewer than {bits_needed} bit(s)"
        )
    boards: dict[str, list[list[int]]] = {}
    for index, cid in enumerate(ordered):
        matrix = [[0] * width for _ in range(height)]
        for bit in range(bits_needed):
            x, y = readable[bit]
            matrix[y][x] = (index >> bit) & 1
        boards[cid] = matrix
    return boards


# --------------------------------------------------------------------------- #
# records
# --------------------------------------------------------------------------- #


@dataclass
class CardSchedule:
    schedule_id: str
    shift: str
    package_id: str
    package_revision: str
    profile: dict[str, int]
    canvas_width: int
    canvas_height: int
    observation_cells: list[list[int]]
    broken_cells: list[list[int]]
    commands: dict[str, dict[str, Any]]
    approved_commands: list[str]
    card_mode: str
    prepared_by: str
    approved_by: str
    approval_id: str
    signer_fingerprint: str
    issued_at: int
    valid_from: int
    valid_until: int
    source: str

    def command_label(self, command_id: str) -> str:
        return self.commands[command_id]["label"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": CARD_SCHEMA,
            "schedule_id": self.schedule_id,
            "shift": self.shift,
            "package_id": self.package_id,
            "package_revision": self.package_revision,
            "profile": self.profile,
            "canvas_width": self.canvas_width,
            "canvas_height": self.canvas_height,
            "observation_cells": self.observation_cells,
            "broken_cells": self.broken_cells,
            "commands": self.commands,
            "approved_commands": self.approved_commands,
            "card_mode": self.card_mode,
            "prepared_by": self.prepared_by,
            "approved_by": self.approved_by,
            "approval_id": self.approval_id,
            "signer_fingerprint": self.signer_fingerprint,
            "issued_at": self.issued_at,
            "valid_from": self.valid_from,
            "valid_until": self.valid_until,
            "source": self.source,
        }


@dataclass
class IssuedCard:
    card_id: str
    serial: str
    kind: str  # main | backup | continuation
    schedule_id: str
    shift: str
    package_id: str
    package_revision: str
    allowed_commands: list[str]
    truth_command: str
    generation: int
    base_card_id: str | None
    observation_cells: list[list[int]]
    broken_cells: list[list[int]]
    boards: dict[str, list[list[int]]]  # override boards (code cards); empty => schedule glyphs
    candidate_region: list[str]
    payload: dict[str, Any]
    signature: str
    issued_by: str
    issued_at: int
    valid_from: int
    valid_until: int
    withheld: dict[str, str] = field(default_factory=dict)
    signer_fingerprint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "card_id": self.card_id,
            "serial": self.serial,
            "kind": self.kind,
            "schedule_id": self.schedule_id,
            "shift": self.shift,
            "package_id": self.package_id,
            "package_revision": self.package_revision,
            "allowed_commands": self.allowed_commands,
            "truth_command": self.truth_command,
            "generation": self.generation,
            "base_card_id": self.base_card_id,
            "observation_cells": self.observation_cells,
            "broken_cells": self.broken_cells,
            "boards": self.boards,
            "candidate_region": self.candidate_region,
            "issued_by": self.issued_by,
            "issued_at": self.issued_at,
            "valid_from": self.valid_from,
            "valid_until": self.valid_until,
            "withheld": self.withheld,
            "signer_fingerprint": self.signer_fingerprint,
            "payload": self.payload,
            "signature": self.signature,
        }


@dataclass
class ReadRecord:
    read_id: str
    card_id: str | None
    schedule_id: str | None
    shift: str | None
    reader: str
    kind: str
    observed_cells: list[list[int]]
    observed_values: list[int | None]
    broken_cells: list[list[int]]
    allowed_commands: list[str]
    candidates: list[str]
    distinguishable: bool
    status: str  # resolved | ambiguous | needs_reread | rejected
    command: str | None
    command_label: str | None
    reason: str | None
    reread_cells: list[list[int]]
    permission: dict[str, Any]
    observed_at: int
    verification: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "read_id": self.read_id,
            "card_id": self.card_id,
            "schedule_id": self.schedule_id,
            "shift": self.shift,
            "reader": self.reader,
            "kind": self.kind,
            "observed_cells": self.observed_cells,
            "observed_values": self.observed_values,
            "broken_cells": self.broken_cells,
            "allowed_commands": self.allowed_commands,
            "candidates": self.candidates,
            "distinguishable": self.distinguishable,
            "status": self.status,
            "command": self.command,
            "command_label": self.command_label,
            "reason": self.reason,
            "reread_cells": self.reread_cells,
            "permission": self.permission,
            "observed_at": self.observed_at,
            "verification": self.verification,
        }


# --------------------------------------------------------------------------- #
# the desk
# --------------------------------------------------------------------------- #


class CardDesk:
    """Schedule, issue and read duty notice cards for one or more shifts."""

    def __init__(
        self,
        studio,
        *,
        store_dir: str | Path | None = None,
        signer: Signer | None = None,
    ):
        self.studio = studio
        self.store_dir = Path(store_dir) if store_dir is not None else None
        self._signer = signer or self._load_or_make_signer()
        self._schedules: dict[str, CardSchedule] = {}
        self._issues: dict[str, IssuedCard] = {}
        self._reads: dict[str, ReadRecord] = {}
        self._serials: dict[str, str] = {}
        self._backups: dict[str, str] = {}

        if self.store_dir is not None:
            for sub in ("schedules", "cards", "reads"):
                (self.store_dir / sub).mkdir(parents=True, exist_ok=True)
            self._load_state()

    # ---------- signing key persistence ----------

    def _key_path(self) -> Path | None:
        if self.store_dir is None:
            return None
        return self.store_dir / "desk.key"

    def _load_or_make_signer(self) -> Signer:
        path = self._key_path()
        if path is not None and path.exists():
            return Signer("publishing_desk", bytes.fromhex(path.read_text(encoding="utf-8").strip()))
        signer = Signer("publishing_desk", secrets.token_bytes(32))
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(signer.key.hex(), encoding="utf-8")
        return signer

    # ---------- persistence ----------

    def _save(self, kind: str, ident: str, data: dict[str, Any]) -> None:
        if self.store_dir is None:
            return
        path = self.store_dir / kind / f"{ident}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(path)

    def _load_state(self) -> None:
        assert self.store_dir is not None
        for path in sorted((self.store_dir / "schedules").glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            data.pop("schema", None)
            sched = CardSchedule(**data)
            self._schedules[sched.schedule_id] = sched
        for path in sorted((self.store_dir / "cards").glob("*.json")):
            card = _card_from_dict(json.loads(path.read_text(encoding="utf-8")))
            self._issues[card.card_id] = card
            self._serials[card.serial] = card.card_id
            if card.kind == "backup" and card.base_card_id:
                self._backups[card.base_card_id] = card.card_id
        # Rebuild always-attached backup bindings (base_card_id is None on the
        # card, but the backup belongs to every main card of its schedule).
        for card in self._issues.values():
            if card.kind == "backup" and card.base_card_id is None:
                for other in self._issues.values():
                    if other.kind == "main" and other.schedule_id == card.schedule_id:
                        self._backups.setdefault(other.card_id, card.card_id)
        for path in sorted((self.store_dir / "reads").glob("*.json")):
            rec = ReadRecord(**json.loads(path.read_text(encoding="utf-8")))
            self._reads[rec.read_id] = rec

    # ---------- authority / freshness ----------

    @property
    def signer(self) -> Signer:
        return self._signer

    def trust(self, key: bytes) -> "CardDesk":
        """Re-point the desk's signing key (used by the controller in tests)."""

        self._signer = Signer("publishing_desk", key)
        return self

    def current_revision(self, package_id: str) -> str | None:
        for row in self.studio.list_packages():
            if row["package_id"] == package_id:
                return row["content_hash"]
        return None

    def verify_schedule(self, schedule_id: str) -> dict[str, Any]:
        sched = self._schedules.get(schedule_id)
        if sched is None:
            raise CardError(f"unknown schedule {schedule_id!r}")
        current = self.current_revision(sched.package_id)
        if current != sched.package_revision:
            raise StaleCardScheduleError(
                f"schedule {schedule_id} was rendered from {sched.package_id}@"
                f"{sched.package_revision[:12]} but the current revision is {(current or 'none')[:12]}"
            )
        return sched.to_dict()

    # ---------- rendering the real lit cells ----------

    def _board_matrix(
        self,
        primitive_ops: list[dict[str, Any]],
        package: Package,
        profile: dict[str, int],
        canvas_width: int,
        canvas_height: int,
    ) -> tuple[list[list[int]], bool, str]:
        machine = MachinePolicy(
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            line_height=canvas_height,
            work_budget=max(32, self.studio.default_machine_policy.work_budget),
            cell_budget=max(12, self.studio.default_machine_policy.cell_budget),
        )
        context = ConditionContext(
            LayoutProfile(
                text="",
                font_size=profile["font_size"],
                line_width=profile["line_width"],
                line_height=profile["line_height"],
                mode="live",
            )
        )

        def resolver(pid: str):
            if pid == BUILTIN_FALLBACK_ID:
                return BUILTIN_FALLBACK_OPS
            return package.primitives[pid]

        result = execute_declaration("root", primitive_ops, resolver, context, machine, 0, 0)
        matrix = [[0] * canvas_width for _ in range(canvas_height)]
        if not result.ok:
            return matrix, False, result.failure_reason or "render_failed"
        for (x, y), value in result.stage.items():
            if 0 <= x < canvas_width and 0 <= y < canvas_height:
                matrix[y][x] = value
        return matrix, True, "ok"

    def _render_command_board(
        self,
        package: Package,
        glyph_char: str,
        profile: dict[str, int],
        canvas_width: int,
        canvas_height: int,
    ) -> dict[str, Any]:
        spec = package.glyphs.get(glyph_char)
        if spec is not None:
            board, ok, how = self._board_matrix(
                package.primitives[spec.root], package, profile, canvas_width, canvas_height
            )
            if ok:
                return {"glyph_char": glyph_char, "rendered_char": glyph_char,
                        "primitive": spec.root, "board": board, "render_status": "ok"}
            # Requested glyph cannot be drawn whole: the real board shows the
            # approved fallback for its rendered character instead.
            fb_char = package.fallback_char
            if fb_char is not None and fb_char in package.glyphs:
                fb_spec = package.glyphs[fb_char]
                fb_board, fb_ok, fb_how = self._board_matrix(
                    package.primitives[fb_spec.root], package, profile, canvas_width, canvas_height
                )
                if fb_ok:
                    return {"glyph_char": glyph_char, "rendered_char": fb_char,
                            "primitive": fb_spec.root, "board": fb_board,
                            "render_status": f"substituted:{how}"}
            board, ok2, how2 = self._board_matrix(
                BUILTIN_FALLBACK_OPS, package, profile, canvas_width, canvas_height
            )
            return {"glyph_char": glyph_char, "rendered_char": "?", "primitive": BUILTIN_FALLBACK_ID,
                    "board": board, "render_status": f"substituted_builtin:{how}"}
        # Unknown glyph: the panel shows the approved builtin fallback.
        board, ok, how = self._board_matrix(
            BUILTIN_FALLBACK_OPS, package, profile, canvas_width, canvas_height
        )
        return {"glyph_char": glyph_char, "rendered_char": "?", "primitive": BUILTIN_FALLBACK_ID,
                "board": board, "render_status": "missing_glyph_fallback"}

    # ---------- scheduling ----------

    def make_schedule(
        self,
        *,
        shift: str,
        package_id: str | None = None,
        commands: list[dict[str, Any]],
        profile: dict[str, Any] | None = None,
        observation_rows: list[int] | None = None,
        broken_cells: list[list[int]] | None = None,
        approved_commands: list[str] | None = None,
        card_mode: str = "single",
        prepared_by: str = "layout_supplier",
        approval_id: str | None = None,
        issued_at: int = 0,
        valid_from: int = 0,
        valid_until: int = 10**9,
        canvas_width: int | None = None,
        canvas_height: int = CARD_HEIGHT,
    ) -> CardSchedule:
        """Approved scheduling of the card run.

        Layout data (command shape, profile, observation window) may come from
        the supplier, but without the shift desk's ``approval_id`` this method
        refuses to produce an issuable schedule.
        """

        if not approval_id:
            raise AuthorityError(
                "a schedule must cite an in-shift approval; the layout supplier "
                "cannot authorise a channel command"
            )
        if card_mode not in {"single", "auxiliary"}:
            raise CardError("card_mode must be 'single' or 'auxiliary'")
        if not isinstance(shift, str) or not shift:
            raise CardError("shift must be a non-empty string")
        if not isinstance(commands, list) or not commands:
            raise CardError("commands must be a non-empty list")

        if package_id is None:
            packages = self.studio.list_packages()
            if not packages:
                raise CardError("no package imported for the card run")
            package_id = packages[0]["package_id"]
        package, _ = self.studio.get_package(package_id)
        revision = package.content_hash

        if canvas_width is None:
            canvas_width = CARD_WIDTH
        if not _is_int(canvas_width) or canvas_width < CARD_WIDTH:
            raise CardError("canvas_width must be an integer >= 3")
        if not _is_int(canvas_height) or canvas_height < CARD_HEIGHT:
            raise CardError("canvas_height must be an integer >= 5")

        norm_profile = _normalize_profile(profile, canvas_width=canvas_width, canvas_height=canvas_height)
        obs_cells = _observation_cells(observation_rows, canvas_height, canvas_width)
        broken = set(map(tuple, _cells(broken_cells, "broken_cells")))

        parsed_commands: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for i, raw in enumerate(commands):
            if not isinstance(raw, dict):
                raise CardError(f"commands[{i}] must be an object")
            cid = raw.get("command_id")
            label = raw.get("label")
            glyph = raw.get("glyph_char")
            if not isinstance(cid, str) or not cid:
                raise CardError(f"commands[{i}].command_id must be a non-empty string")
            if cid in parsed_commands:
                raise CardError(f"duplicate command_id {cid!r}")
            if not isinstance(label, str) or not label:
                raise CardError(f"commands[{cid}].label must be a non-empty string")
            if not isinstance(glyph, str) or not glyph:
                raise CardError(f"commands[{cid}].glyph_char must be a non-empty string")
            parsed_commands[cid] = {
                "label": label,
                **self._render_command_board(
                    package, glyph, norm_profile, canvas_width, canvas_height
                ),
            }
            order.append(cid)

        approved = list(approved_commands) if approved_commands is not None else order
        for cid in approved:
            if cid not in parsed_commands:
                raise CardError(f"approved command {cid!r} is not part of the schedule")

        payload = {
            "schema": CARD_SCHEMA,
            "shift": shift,
            "package_id": package_id,
            "package_revision": revision,
            "commands": {cid: {"glyph_char": c["glyph_char"]} for cid, c in parsed_commands.items()},
            "approved_commands": approved,
            "observation_cells": obs_cells,
            "broken_cells": sorted([list(c) for c in broken]),
            "card_mode": card_mode,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "approval_id": approval_id,
        }
        schedule_id = "sched_" + canonical_hash(payload)[:20]
        sched = CardSchedule(
            schedule_id=schedule_id,
            shift=shift,
            package_id=package_id,
            package_revision=revision,
            profile=norm_profile,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            observation_cells=obs_cells,
            broken_cells=sorted([list(c) for c in broken]),
            commands=parsed_commands,
            approved_commands=list(approved),
            card_mode=card_mode,
            prepared_by=prepared_by,
            approved_by="shift_desk",
            approval_id=approval_id,
            signer_fingerprint=self._signer.fingerprint,
            issued_at=issued_at,
            valid_from=valid_from,
            valid_until=valid_until,
            source="actual_layout_from_current_package",
        )
        self._schedules[schedule_id] = sched
        self._save("schedules", schedule_id, sched.to_dict())
        return sched

    # ---------- issuing ----------

    def _board_for(self, card: IssuedCard, sched: CardSchedule, cid: str) -> list[list[int]]:
        if card.boards and cid in card.boards:
            return card.boards[cid]
        return sched.commands[cid]["board"]

    def _card_payload(
        self,
        *,
        kind: str,
        serial: str,
        sched: CardSchedule,
        allowed: list[str],
        truth_command: str,
        observation_cells: list[list[int]],
        broken_cells: list[list[int]],
        boards: dict[str, list[list[int]]],
        generation: int,
        base_card_id: str | None,
        candidate_region: list[str],
        issued_by: str,
        issued_at: int,
        valid_from: int,
        valid_until: int,
        withheld: dict[str, str],
    ) -> dict[str, Any]:
        return {
            "kind": kind,
            "serial": serial,
            "schedule_id": sched.schedule_id,
            "shift": sched.shift,
            "package_id": sched.package_id,
            "package_revision": sched.package_revision,
            "allowed_commands": sorted(allowed),
            "truth_command": truth_command,
            "generation": generation,
            "base_card_id": base_card_id,
            "observation_cells": observation_cells,
            "broken_cells": broken_cells,
            "boards": boards,
            "candidate_region": candidate_region,
            "issued_by": issued_by,
            "issued_at": issued_at,
            "valid_from": valid_from,
            "valid_until": valid_until,
            "withheld": withheld,
        }

    def _issue_card(
        self,
        *,
        kind: str,
        sched: CardSchedule,
        allowed: list[str],
        truth_command: str,
        observation_cells: list[list[int]],
        broken_cells: list[list[int]],
        boards: dict[str, list[list[int]]],
        generation: int,
        base_card_id: str | None,
        candidate_region: list[str],
        issued_by: str,
        issued_at: int,
        valid_from: int,
        valid_until: int,
        withheld: dict[str, str],
    ) -> IssuedCard:
        serial = f"DCS-{kind[:3].upper()}-{sched.schedule_id[-6:]}-{generation:02d}-{secrets.token_hex(3)}"
        payload = self._card_payload(
            kind=kind, serial=serial, sched=sched, allowed=allowed,
            truth_command=truth_command, observation_cells=observation_cells,
            broken_cells=broken_cells, boards=boards, generation=generation,
            base_card_id=base_card_id, candidate_region=candidate_region,
            issued_by=issued_by, issued_at=issued_at, valid_from=valid_from,
            valid_until=valid_until, withheld=withheld,
        )
        signature = self._signer.sign(payload)
        card_id = "card_" + canonical_hash(payload)[:20]
        card = IssuedCard(
            card_id=card_id, serial=serial, kind=kind, schedule_id=sched.schedule_id,
            shift=sched.shift, package_id=sched.package_id,
            package_revision=sched.package_revision, allowed_commands=sorted(allowed),
            truth_command=truth_command, generation=generation, base_card_id=base_card_id,
            observation_cells=observation_cells, broken_cells=broken_cells, boards=boards,
            candidate_region=candidate_region, payload=payload, signature=signature,
            issued_by=issued_by, issued_at=issued_at, valid_from=valid_from,
            valid_until=valid_until, withheld=withheld,
            signer_fingerprint=self._signer.fingerprint,
        )
        self._issues[card_id] = card
        self._serials[serial] = card_id
        self._save("cards", card_id, card.to_dict())
        return card

    def _require_approved(self, sched: CardSchedule, approval_id: str) -> None:
        if not approval_id:
            raise AuthorityError("issuing a command card requires an in-shift approval")
        if approval_id != sched.approval_id:
            raise AuthorityError(f"approval {approval_id!r} does not authorise schedule {sched.schedule_id}")

    def issue_main(
        self,
        schedule_id: str,
        *,
        approval_id: str,
        command_ids: list[str] | None = None,
        truth_command: str | None = None,
        issued_at: int = 0,
        valid_from: int | None = None,
        valid_until: int | None = None,
    ) -> IssuedCard:
        sched = self.get_schedule(schedule_id)
        self._require_approved(sched, approval_id)
        self.verify_schedule(schedule_id)  # refuses stale package revisions

        allowed = list(command_ids) if command_ids is not None else list(sched.approved_commands)
        for cid in allowed:
            if cid not in sched.approved_commands:
                raise AuthorityError(f"command {cid!r} is not approved for this shift")
        truth = truth_command if truth_command is not None else allowed[0]
        if truth not in allowed:
            raise CardError("truth_command must be one of the card's allowed commands")

        return self._issue_card(
            kind="main", sched=sched, allowed=allowed, truth_command=truth,
            observation_cells=sched.observation_cells, broken_cells=sched.broken_cells,
            boards={}, generation=0, base_card_id=None, candidate_region=list(allowed),
            issued_by="shift_desk", issued_at=issued_at,
            valid_from=sched.valid_from if valid_from is None else valid_from,
            valid_until=sched.valid_until if valid_until is None else valid_until,
            withheld={},
        )

    def issue_backup(
        self,
        schedule_id: str,
        *,
        approval_id: str,
        candidate_region: list[str] | None = None,
        base_card_id: str | None = None,
        truth_command: str | None = None,
        issued_at: int = 0,
        valid_from: int | None = None,
        valid_until: int | None = None,
    ) -> IssuedCard:
        """Always-attached auxiliary code card for a candidate region.

        The card re-encodes the candidates into distinct readable bits so the
        gate can cross-read it directly when the main panel is ambiguous.  If
        the working cells cannot carry distinct codes, issuing fails loudly
        (rather than handing out an unreadable card).
        """

        sched = self.get_schedule(schedule_id)
        self._require_approved(sched, approval_id)
        if sched.card_mode != "auxiliary":
            raise CardError("schedule was not approved for an auxiliary card")
        self.verify_schedule(schedule_id)

        region = list(candidate_region) if candidate_region is not None else list(sched.approved_commands)
        for cid in region:
            if cid not in sched.approved_commands:
                raise AuthorityError(f"command {cid!r} is not approved for this shift")
        if base_card_id is not None:
            base = self.get_card(base_card_id)
            region = list(base.candidate_region)

        broken = {(x, y) for x, y in sched.broken_cells}
        boards = _code_boards(region, sched.observation_cells, broken, sched.canvas_width, sched.canvas_height)
        truth = truth_command if truth_command is not None else region[0]

        card = self._issue_card(
            kind="backup", sched=sched, allowed=list(region), truth_command=truth,
            observation_cells=sched.observation_cells, broken_cells=sched.broken_cells,
            boards=boards, generation=0, base_card_id=base_card_id,
            candidate_region=list(region), issued_by="shift_desk", issued_at=issued_at,
            valid_from=sched.valid_from if valid_from is None else valid_from,
            valid_until=sched.valid_until if valid_until is None else valid_until,
            withheld={},
        )
        if base_card_id is not None:
            self._backups[base_card_id] = card.card_id
        else:
            # Always-attached backup: bind to every main card of this schedule
            # that does not already have one.
            for other in self._issues.values():
                if (
                    other.kind == "main"
                    and other.schedule_id == sched.schedule_id
                    and other.card_id not in self._backups
                ):
                    self._backups[other.card_id] = card.card_id
        return card

    def backup_card(self, base_card_id: str) -> IssuedCard | None:
        cid = self._backups.get(base_card_id)
        return self._issues.get(cid) if cid else None

    # ---------- reading ----------

    def _resolve_card(self, card: IssuedCard | str) -> IssuedCard:
        if isinstance(card, IssuedCard):
            return card
        if card in self._issues:
            return self._issues[card]
        if card in self._serials:
            return self._issues[self._serials[card]]
        raise CardError(f"unknown card {card!r}")

    def _design_readable(self, card: IssuedCard, broken: set[tuple[int, int]]) -> list[list[int]]:
        return [[x, y] for x, y in card.observation_cells if (x, y) not in broken]

    def _separable(self, card: IssuedCard, sched: CardSchedule, candidates: list[str],
                   cells: list[list[int]], broken: set[tuple[int, int]]) -> bool:
        for i in range(len(candidates)):
            for j in range(i + 1, len(candidates)):
                pa = _pattern(self._board_for(card, sched, candidates[i]), cells, broken)
                pb = _pattern(self._board_for(card, sched, candidates[j]), cells, broken)
                if _compatible(pa, pb):
                    return False
        return True

    def _evaluate(
        self,
        card: IssuedCard,
        sched: CardSchedule,
        observed_cells: list[list[int]],
        observed_values: list[int | None],
        broken: set[tuple[int, int]],
        allowed: list[str],
    ) -> tuple[list[str], bool, str, list[list[int]]]:
        """Return (candidates, distinguishable, status, reread_cells)."""

        def pat(cid: str) -> list[int | None]:
            return _pattern(self._board_for(card, sched, cid), observed_cells, broken)

        candidates = [cid for cid in allowed if _compatible(pat(cid), observed_values)]
        if len(candidates) == 1:
            return candidates, True, "resolved", []
        if not candidates:
            return [], True, "needs_reread", []

        # Would the card's full readable design separate these candidates?
        readable = self._design_readable(card, broken)
        full_separable = self._separable(card, sched, candidates, readable, broken)
        observed_set = {(x, y) for x, y in observed_cells}
        missing = [[x, y] for x, y in readable if (x, y) not in observed_set]
        if full_separable and missing:
            # A re-read that exposes the missing readable cells can separate them.
            helpful = self._separating_cells(card, sched, candidates, missing, broken)
            return candidates, True, "needs_reread", helpful
        # Even the full readable design cannot tell them apart.
        return candidates, False, "ambiguous", []

    def _separating_cells(
        self,
        card: IssuedCard,
        sched: CardSchedule,
        candidates: list[str],
        cells: list[list[int]],
        broken: set[tuple[int, int]],
    ) -> list[list[int]]:
        """Minimal (greedy) subset of ``cells`` that distinguishes candidates."""

        remaining = list(cells)
        chosen: list[list[int]] = []
        pool = list(candidates)
        while len(pool) > 1 and remaining:
            best_cell = None
            best_split = None
            for cell in remaining:
                groups: dict[Any, list[str]] = {}
                for cid in pool:
                    val = None if (cell[0], cell[1]) in broken else self._board_for(card, sched, cid)[cell[1]][cell[0]]
                    groups.setdefault(val, []).append(cid)
                largest = max(len(g) for g in groups.values())
                score = len(groups)
                if best_split is None or score > best_split:
                    best_split = score
                    best_cell = cell
                    best_groups = groups
            if best_cell is None or best_split <= 1:
                break
            chosen.append(best_cell)
            remaining = [c for c in remaining if c != best_cell]
            # keep the largest remaining group
            pool = max(best_groups.values(), key=len)
            if len(pool) == 1:
                break
        # Validate the chosen cells really separate *all* candidates.
        if len(candidates) > 1:
            trial = [[x, y] for x, y in card.observation_cells
                     if (x, y) in {(c[0], c[1]) for c in chosen}]
            if not self._separable(card, sched, candidates, trial, broken):
                return []
        return chosen

    def _verification(self, sched: CardSchedule, observed_at: int) -> dict[str, Any]:
        checks: dict[str, Any] = {}
        try:
            self.verify_schedule(sched.schedule_id)
            checks["package_current"] = True
        except StaleCardScheduleError as exc:
            checks["package_current"] = False
            checks["package_message"] = str(exc)
        checks["in_valid_window"] = sched.valid_from <= observed_at <= sched.valid_until
        checks["approval_present"] = bool(sched.approval_id)
        return checks

    def _permission(
        self,
        card: IssuedCard | None,
        sched: CardSchedule | None,
        *,
        signature_ok: bool,
        observed_at: int,
        package_current: bool,
        shift: str | None,
        command: str | None,
        candidates: list[str],
    ) -> dict[str, Any]:
        reasons: list[str] = []
        if card is None:
            reasons.append("no_approved_card")
        if not signature_ok:
            reasons.append("signature_not_from_approved_desk")
        if sched is None:
            reasons.append("no_shift_schedule")
        if not package_current:
            reasons.append("package_revision_not_approved_for_this_shift")
        if shift is not None and sched is not None and shift != sched.shift:
            reasons.append("shift_mismatch")
        # Both the shift schedule window and the card's own (possibly narrower)
        # window must contain the read time.
        if sched is not None and not (sched.valid_from <= observed_at <= sched.valid_until):
            reasons.append("outside_valid_window")
        if card is not None and not (card.valid_from <= observed_at <= card.valid_until):
            if "outside_valid_window" not in reasons:
                reasons.append("outside_valid_window")
        if command is not None and sched is not None and command not in sched.approved_commands:
            reasons.append("command_not_approved_for_shift")
        return {
            "open_authorised": not reasons,
            "reasons": reasons,
            "signed_by": card.signer_fingerprint if card else None,
            "trusted_by": self._signer.fingerprint,
            "candidates": candidates,
        }

    def read_card(
        self,
        card: IssuedCard | str,
        *,
        observed_cells: list[list[int]] | None = None,
        broken_cells: list[list[int]] | None = None,
        observed_values: list[int | None] | str | None = None,
        truth_command: str | None = None,
        reader: str = "receiving_post",
        shift: str | None = None,
        observed_at: int = 0,
    ) -> ReadRecord:
        """Read one card through its observation window.

        By default the whole design window is observed.  Pass a narrower
        ``observed_cells`` to model a partially readable indicator, and
        ``broken_cells`` to model cells known to be dead.  If ``observed_values``
        is omitted the physical panel is assumed to show ``truth_command`` (or
        the card's truth), letting callers simulate a live read.
        """

        card_obj = self._resolve_card(card)
        sched = self._schedules.get(card_obj.schedule_id)

        obs_cells = _cells(observed_cells, "observed_cells") if observed_cells is not None else list(card_obj.observation_cells)
        broken_list = _cells(broken_cells, "broken_cells") if broken_cells is not None else list(card_obj.broken_cells)
        broken = {(x, y) for x, y in broken_list}
        allowed = list(card_obj.allowed_commands)

        if observed_values is None:
            if sched is None:
                raise CardError("cannot derive observed values without a schedule")
            truth = truth_command or card_obj.truth_command
            if truth not in allowed:
                truth = allowed[0]
            values = _pattern(self._board_for(card_obj, sched, truth), obs_cells, broken)
        elif isinstance(observed_values, str):
            values = [None if ch in "?x" else int(ch) for ch in observed_values]
        else:
            values = [None if v is None else int(v) for v in observed_values]
        if len(values) != len(obs_cells):
            raise CardError(
                f"observed_values has {len(values)} entries but there are {len(obs_cells)} observed cells"
            )

        signature_ok = self._signer.verify(card_obj.payload, card_obj.signature)
        package_current = self.current_revision(card_obj.package_id) == card_obj.package_revision

        if sched is not None:
            candidates, distinguishable, status, reread_cells = self._evaluate(
                card_obj, sched, obs_cells, values, broken, allowed
            )
        else:
            candidates, distinguishable, status, reread_cells = [], True, "needs_reread", []

        command = candidates[0] if status == "resolved" and candidates else None
        permission = self._permission(
            card_obj, sched, signature_ok=signature_ok, observed_at=observed_at,
            package_current=package_current, shift=shift, command=command,
            candidates=candidates,
        )
        if status == "resolved" and not permission["open_authorised"]:
            status = "rejected"
            command = None

        verification = self._verification(sched, observed_at) if sched is not None else {}
        label = sched.command_label(command) if (sched is not None and command) else None

        rec = ReadRecord(
            read_id="read_" + canonical_hash(
                {
                    "card": card_obj.card_id,
                    "observer": reader,
                    "observed": values,
                    "cells": obs_cells,
                    "at": observed_at,
                    "nonce": secrets.token_hex(4),
                }
            )[:20],
            card_id=card_obj.card_id,
            schedule_id=sched.schedule_id if sched else None,
            shift=shift if shift is not None else card_obj.shift,
            reader=reader,
            kind=card_obj.kind,
            observed_cells=obs_cells,
            observed_values=values,
            broken_cells=broken_list,
            allowed_commands=sorted(allowed),
            candidates=candidates,
            distinguishable=distinguishable,
            status=status,
            command=command,
            command_label=label,
            reason=None if status == "resolved" else status,
            reread_cells=reread_cells,
            permission=permission,
            observed_at=observed_at,
            verification=verification,
        )
        self._reads[rec.read_id] = rec
        self._save("reads", rec.read_id, rec.to_dict())
        return rec

    def read_by_serial(self, serial: str, **kwargs: Any) -> ReadRecord:
        return self.read_card(serial, **kwargs)

    # ---------- re-read request ----------

    def propose_reread(
        self,
        card_id: str,
        *,
        observed_at: int = 0,
        observed_cells: list[list[int]] | None = None,
    ) -> dict[str, Any]:
        """Ask for a re-read only if it can actually expose separating cells."""

        card = self._resolve_card(card_id)
        sched = self.get_schedule(card.schedule_id)
        broken = {(x, y) for x, y in card.broken_cells}
        if observed_cells is None:
            # Simulate the last partial read that produced ambiguity.
            last = self._last_read(card.card_id)
            observed_cells = last.observed_cells if last else card.observation_cells
        cells = _cells(observed_cells, "observed_cells")
        readable = self._design_readable(card, broken)
        observed_set = {(x, y) for x, y in cells}
        missing = [[x, y] for x, y in readable if (x, y) not in observed_set]

        def pat(cid: str, use: list[list[int]]) -> list[int | None]:
            return _pattern(self._board_for(card, sched, cid), use, broken)

        groups: dict[str, list[str]] = {}
        for cid in card.allowed_commands:
            groups.setdefault(_pattern_key(pat(cid, cells)), []).append(cid)
        ambiguous = [g for g in groups.values() if len(g) > 1]

        helpful = False
        required: list[list[int]] = []
        for group in ambiguous:
            selected = self._separating_cells(card, sched, group, missing, broken)
            if selected:
                helpful = True
                for c in selected:
                    if c not in required:
                        required.append(c)
        if not helpful:
            raise CardError(
                "a re-read of this card cannot separate the candidates; issue a "
                "continuation card (single mode) or read the backup code card (auxiliary mode)"
            )
        return {
            "card_id": card.card_id,
            "status": "awaiting_reread",
            "currently_observed": cells,
            "required_cells": required,
            "ambiguous_groups": ambiguous,
            "observed_at": observed_at,
            "reason": "candidates_share_current_readable_window",
        }

    def _last_read(self, card_id: str) -> ReadRecord | None:
        reads = [r for r in self._reads.values() if r.card_id == card_id]
        if not reads:
            return None
        return max(reads, key=lambda r: r.observed_at)

    def card_distinguishable(self, card_id: str) -> bool:
        """Whether this card's full readable window can tell its commands apart."""

        card = self._resolve_card(card_id)
        sched = self.get_schedule(card.schedule_id)
        broken = {(x, y) for x, y in card.broken_cells}
        readable = self._design_readable(card, broken)
        return self._separable(card, sched, card.allowed_commands, readable, broken)

    # ---------- continuation (single-slot mode) ----------

    def issue_continuation(
        self,
        base_card_id: str,
        *,
        approval_id: str,
        candidates: list[str] | None = None,
        truth_command: str | None = None,
        issued_at: int = 0,
        valid_from: int | None = None,
        valid_until: int | None = None,
    ) -> IssuedCard:
        """Issue a continuation card encoding only the current candidates."""

        base = self._resolve_card(base_card_id)
        if base.kind != "main":
            raise CardError("continuations extend a main card")
        sched = self.get_schedule(base.schedule_id)
        self._require_approved(sched, approval_id)
        if sched.card_mode != "single":
            raise CardError("continuations are for single-slot (single) schedules")
        self.verify_schedule(base.schedule_id)

        pool = list(candidates) if candidates is not None else list(base.allowed_commands)
        for cid in pool:
            if cid not in sched.approved_commands:
                raise AuthorityError(f"command {cid!r} is not approved for this shift")
        if len(pool) < 2:
            raise CardError("no ambiguity to resolve; a plain re-read suffices")

        broken = {(x, y) for x, y in base.broken_cells}
        boards = _code_boards(pool, base.observation_cells, broken, sched.canvas_width, sched.canvas_height)
        truth = truth_command or base.truth_command
        if truth not in pool:
            truth = pool[0]

        return self._issue_card(
            kind="continuation", sched=sched, allowed=pool, truth_command=truth,
            observation_cells=list(base.observation_cells), broken_cells=list(base.broken_cells),
            boards=boards, generation=base.generation + 1, base_card_id=base.card_id,
            candidate_region=list(pool), issued_by="publishing_desk", issued_at=issued_at,
            valid_from=base.valid_from if valid_from is None else valid_from,
            valid_until=base.valid_until if valid_until is None else valid_until,
            withheld={},
        )

    # ---------- backup read ----------

    def read_backup(self, base_card_id: str, **kwargs: Any) -> ReadRecord:
        backup = self.backup_card(base_card_id)
        if backup is None:
            raise CardError(f"no backup card issued for {base_card_id}")
        return self.read_card(backup, **kwargs)

    # ---------- getters ----------

    def get_card(self, card_id: str) -> IssuedCard:
        return self._resolve_card(card_id)

    def get_read(self, read_id: str) -> ReadRecord:
        rec = self._reads.get(read_id)
        if rec is None:
            raise CardError(f"unknown read {read_id!r}")
        return rec

    def get_schedule(self, schedule_id: str) -> CardSchedule:
        sched = self._schedules.get(schedule_id)
        if sched is None:
            raise CardError(f"unknown schedule {schedule_id!r}")
        return sched


def _card_from_dict(data: dict[str, Any]) -> IssuedCard:
    fields = {
        "card_id", "serial", "kind", "schedule_id", "shift", "package_id",
        "package_revision", "allowed_commands", "truth_command", "generation",
        "base_card_id", "observation_cells", "broken_cells", "boards",
        "candidate_region", "payload", "signature", "issued_by", "issued_at",
        "valid_from", "valid_until", "withheld", "signer_fingerprint",
    }
    return IssuedCard(**{k: data[k] for k in fields if k in data})
