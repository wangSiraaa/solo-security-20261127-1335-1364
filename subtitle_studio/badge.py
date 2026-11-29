"""Badge face registry and gate verification built on top of FontStudio.

Vocabulary map (the story's terms -> this module):

    巡馆徽 / 徽面        badge face, composited by FontStudio as a grid canvas
    方格徽 / 图元        a font primitive; only the *drawn* grid matters here
    验章机视图           ReadView: which canvas columns a device samples
    设备合同             DeviceContract: the read views registered for one sale
    馆方补记             venue supplement: venue-issued ink stamped into the
                         two supplement columns, read back from the face
    单位值守授权         VenueAuthority: who may stand watch at which venue
    门厅验章服务         GateService: independent authority + machine setting
    发牌台               FontBadgeRegistrar: issues faces from the real read-back

Nothing here trusts a primitive name or a designer's expectation.  A face is
registered from the *actual* read-back matrix produced by FontStudio, including
substituted fallback glyphs and space advances.  A venue supplement is read from
the actual pixels of its two columns, never from metadata.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from .canonical import canonical_hash

Matrix = list[list[int]]
Strip = tuple[tuple[int, ...], ...]

ACTIVE = "active"
RETURNED = "returned"
VOID = "void"

# The two venue-issued supplements both halls recognise, encoded as two 5-bit
# column masks (left column mask, right column mask).  They are painted into
# supplement columns 4 and 5 and read back from the face itself.
SUPPLEMENTS: dict[str, tuple[int, int]] = {
    "S-A": (0b11111, 0b00000),
    "S-B": (0b00000, 0b11111),
}


class BadgeError(Exception):
    """Base class for expected badge-registry / gate errors."""


class RegistrationRejected(BadgeError):
    def __init__(self, reason: str, detail: dict[str, Any] | None = None):
        self.reason = reason
        self.detail = detail or {}
        super().__init__(f"registration rejected: {reason}")


class SupplementExhausted(BadgeError):
    def __init__(self, pool_name: str, reference: str):
        self.pool_name = pool_name
        self.reference = reference
        super().__init__(
            f"supplement pool {pool_name!r} exhausted; follow up with {reference!r}"
        )


# --------------------------------------------------------------------------- #
# Device contract: the read regions agreed at registration time.
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ReadView:
    """One way a verification machine samples a badge face.

    ``columns`` is ``None`` for the whole face.  ``supplement_columns`` are the
    extra venue columns a *new* machine reads in addition to the base; they
    matter only for branch-issued badges that carry a supplement.
    """

    name: str
    columns: tuple[int, ...] | None
    supplement_columns: tuple[int, ...] = ()

    @property
    def uses_supplement(self) -> bool:
        return bool(self.supplement_columns)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "columns": list(self.columns) if self.columns is not None else None,
            "supplement_columns": list(self.supplement_columns),
            "uses_supplement": self.uses_supplement,
        }


@dataclass(frozen=True)
class DeviceContract:
    kind: str  # "full_hall" | "branch"
    views: dict[str, ReadView] = field(default_factory=dict)

    def view(self, name: str) -> ReadView:
        try:
            return self.views[name]
        except KeyError as exc:
            raise BadgeError(
                f"contract {self.kind!r} has no view {name!r}; have {sorted(self.views)}"
            ) from exc

    def supplement_view(self) -> ReadView | None:
        for view in self.views.values():
            if view.uses_supplement:
                return view
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "views": {name: v.to_dict() for name, v in self.views.items()},
        }


# Old machine: four consecutive base columns, no supplement.
OLD_MACHINE = ReadView("old_machine", columns=(0, 1, 2, 3))
# New machine: four base columns plus two venue supplement columns.
VENUE_MACHINE = ReadView("venue_machine", columns=(0, 1, 2, 3), supplement_columns=(4, 5))
# Whole face, used to prove pixels outside the read region are ignored.
FULL_FACE = ReadView("full_face", columns=None)

_VIEWS = {v.name: v for v in (OLD_MACHINE, VENUE_MACHINE, FULL_FACE)}


def build_contract(kind: str, *, views: Sequence[str] | None = None) -> DeviceContract:
    if kind not in {"full_hall", "branch"}:
        raise BadgeError("contract kind must be 'full_hall' or 'branch'")
    if views is None:
        names = ["old_machine", "venue_machine"] if kind == "full_hall" else ["venue_machine"]
    else:
        names = list(views)
    selected: dict[str, ReadView] = {}
    for name in names:
        if name not in _VIEWS:
            raise BadgeError(f"unknown read view {name!r}")
        selected[name] = _VIEWS[name]
    contract = DeviceContract(kind=kind, views=selected)
    if kind == "branch" and contract.supplement_view() is None:
        raise BadgeError("a branch contract needs a view with supplement columns")
    return contract


def sample_base(matrix: Matrix, view: ReadView) -> Strip:
    if view.columns is None:
        return sample_full(matrix)
    return tuple(tuple(int(row[c]) for c in view.columns) for row in matrix)


def sample_full(matrix: Matrix) -> Strip:
    return tuple(tuple(int(v) for v in row) for row in matrix)


def _strip_to_json(strip: Strip) -> list[list[int]]:
    return [list(row) for row in strip]


# --------------------------------------------------------------------------- #
# Venue supplement pixels.
# --------------------------------------------------------------------------- #


def paint_supplement(matrix: Matrix, code: tuple[int, int]) -> Matrix:
    """Stamp a supplement code into columns 4 and 5 of a copy of the matrix."""

    out = [row[:] for row in matrix]
    if len(out[0]) < 6:
        raise BadgeError("badge face needs at least 6 columns for a supplement")
    left_mask, right_mask = code
    for y in range(min(5, len(out))):
        if (left_mask >> y) & 1:
            out[y][4] = 1
        if (right_mask >> y) & 1:
            out[y][5] = 1
    return out


def read_supplement(matrix: Matrix) -> tuple[int, int]:
    """Read the supplement exactly as stamped into columns 4 and 5."""

    left = right = 0
    for y in range(min(5, len(matrix))):
        left |= (int(matrix[y][4]) & 1) << y
        right |= (int(matrix[y][5]) & 1) << y
    return (left, right)


# --------------------------------------------------------------------------- #
# Registry records and the registry itself.
# --------------------------------------------------------------------------- #


@dataclass
class BadgeRecord:
    registration_id: str
    contract_kind: str
    unit: str
    holder: str
    package_id: str
    lock_id: str
    text: str
    view_bases: dict[str, Strip]
    full_face: Strip
    supplement: tuple[int, int] | None
    scope: str | None
    requested_views: list[str]
    actual_glyphs: list[dict[str, Any]]
    application_id: str | None = None
    status: str = ACTIVE
    shared_to: set[str] = field(default_factory=set)

    def visible_at(self, station: str | None) -> bool:
        if station is None:
            return True
        return self.scope in (None, station) or station in self.shared_to

    def to_dict(self) -> dict[str, Any]:
        return {
            "registration_id": self.registration_id,
            "contract_kind": self.contract_kind,
            "unit": self.unit,
            "holder": self.holder,
            "package_id": self.package_id,
            "lock_id": self.lock_id,
            "text": self.text,
            "view_bases": {n: _strip_to_json(s) for n, s in self.view_bases.items()},
            "full_face": _strip_to_json(self.full_face),
            "supplement": list(self.supplement) if self.supplement is not None else None,
            "scope": self.scope,
            "requested_views": list(self.requested_views),
            "actual_glyphs": list(self.actual_glyphs),
            "application_id": self.application_id,
            "status": self.status,
            "shared_to": sorted(self.shared_to),
        }


class BadgeRegistry:
    """Registers faces from their actual sampled strips and answers lookups."""

    def __init__(self, contract: DeviceContract):
        self.contract = contract
        self._records: dict[str, BadgeRecord] = {}
        self._sequence = 0

    def records(self) -> list[BadgeRecord]:
        return list(self._records.values())

    def get(self, registration_id: str) -> BadgeRecord:
        try:
            return self._records[registration_id]
        except KeyError as exc:
            raise BadgeError(f"unknown registration {registration_id!r}") from exc

    def _candidates(self, contract_kind: str | None) -> Iterable[BadgeRecord]:
        for rec in self._records.values():
            if contract_kind is None or rec.contract_kind == contract_kind:
                yield rec

    # -- registration --
    def register(
        self,
        matrix: Matrix,
        *,
        holder: str,
        unit: str,
        package_id: str,
        text: str,
        lock_id: str,
        requested_views: Sequence[str] | None = None,
        supplement: tuple[int, int] | None = None,
        scope: str | None = None,
        actual_glyphs: Sequence[dict[str, Any]] | None = None,
        application_id: str | None = None,
    ) -> dict[str, Any]:
        """Register the matrix exactly as it will read back on the device.

        ``matrix`` must already carry any supplement ink in columns 4/5; the
        registry reads the supplement from those pixels, not from the argument.
        The stored ``supplement`` is the read-back value, so a mis-stamped face
        can never be registered as something it is not.
        """

        requested = list(requested_views) if requested_views is not None else list(self.contract.views)
        # An application may only name views that exist in the device contract;
        # the contract (fixed at registration) is what the gate will actually
        # read, so an application cannot widen the read region by request.
        unknown = [name for name in requested if name not in self.contract.views]
        if unknown:
            raise BadgeError(
                f"application requests view(s) {unknown} absent from contract "
                f"{self.contract.kind!r}; contract views are {sorted(self.contract.views)}"
            )

        supp: tuple[int, int] | None = None
        if self.contract.kind == "branch" and self.contract.supplement_view():
            supp = read_supplement(matrix)
            if supplement is not None and tuple(supplement) != supp:
                raise BadgeError(
                    f"supplement argument {tuple(supplement)} disagrees with the ink "
                    f"read from columns 4/5 ({supp})"
                )
        view_bases = {name: sample_base(matrix, view) for name, view in self.contract.views.items()}
        full_face = sample_full(matrix)

        collisions = self._collisions(view_bases, supp, scope)
        rejection = self._apply_policy(collisions, supp)
        if rejection is not None:
            reason, blocking_view = rejection
            return {
                "accepted": False,
                "reason": reason,
                "blocking_view": blocking_view,
                "collisions": collisions,
                "candidate": {
                    "unit": unit,
                    "holder": holder,
                    "package_id": package_id,
                    "text": text,
                    "supplement": list(supp) if supp is not None else None,
                    "scope": scope,
                },
                "remedy": self._remedy(reason),
            }

        self._sequence += 1
        registration_id = "reg_" + canonical_hash(
            {
                "contract": self.contract.kind,
                "package_id": package_id,
                "text": text,
                "holder": holder,
                "unit": unit,
                "supplement": list(supp) if supp is not None else None,
                "scope": scope,
                "views": sorted(requested),
                "sequence": self._sequence,
            }
        )[:20]

        record = BadgeRecord(
            registration_id=registration_id,
            contract_kind=self.contract.kind,
            unit=unit,
            holder=holder,
            package_id=package_id,
            lock_id=lock_id,
            text=text,
            view_bases=view_bases,
            full_face=full_face,
            supplement=supp,
            scope=scope,
            requested_views=requested,
            actual_glyphs=list(actual_glyphs or []),
            application_id=application_id,
        )
        self._records[registration_id] = record

        uniqueness = _view_uniqueness(view_bases, collisions)
        return {
            "accepted": True,
            "record": record.to_dict(),
            "view_uniqueness": uniqueness,
            "unique_in_requested_views": all(uniqueness.get(n, False) for n in requested),
        }

    def _collisions(
        self,
        view_bases: dict[str, Strip],
        supplement: tuple[int, int] | None,
        scope: str | None,
    ) -> dict[str, list[str]]:
        collisions: dict[str, list[str]] = {}
        for name, base in view_bases.items():
            hits: list[str] = []
            for rec in self._candidates(self.contract.kind):
                if rec.status != ACTIVE or rec.view_bases.get(name) != base:
                    continue
                if self.contract.kind == "full_hall":
                    # The old machine samples only the base columns, so any
                    # same-strip badge in the sale is a collision.
                    hits.append(rec.registration_id)
                elif rec.scope == scope and rec.supplement == supplement:
                    # A branch badge needs the full (base + supplement) read to
                    # be identical to collide; a distinct supplement separates.
                    hits.append(rec.registration_id)
            collisions[name] = hits
        return collisions

    def _apply_policy(
        self, collisions: dict[str, list[str]], supplement: tuple[int, int] | None
    ) -> tuple[str, str] | None:
        if self.contract.kind == "full_hall":
            for name, hits in collisions.items():
                if hits:
                    return "ambiguous_in_view", name
            return None

        # Branch: a real venue supplement must be stamped and read back; an
        # empty (all-clear) supplement columns pair is not a valid branch mark.
        if supplement is None or supplement == (0, 0):
            return "supplement_required", self.contract.supplement_view().name
        for name, hits in collisions.items():
            if self.contract.view(name).uses_supplement and hits:
                return "ambiguous_in_view", name
        return None

    @staticmethod
    def _remedy(reason: str) -> str:
        if reason == "supplement_required":
            return "issue from a branch station that assigns a venue supplement"
        return (
            "reissue the face, or register under a branch station with a distinct "
            "venue supplement; the existing badge must stay unambiguous"
        )

    # -- lifecycle --
    def return_badge(self, registration_id: str, *, confirmation: str) -> dict[str, Any]:
        """Recover an old badge.  A station confirmation is mandatory."""

        if confirmation != "station_confirmed_return":
            raise BadgeError(
                "recovering a badge needs confirmation 'station_confirmed_return'"
            )
        rec = self.get(registration_id)
        rec.status = RETURNED
        return {"registration_id": registration_id, "status": rec.status}

    def share(self, registration_id: str, station: str) -> None:
        self.get(registration_id).shared_to.add(station)

    # -- lookup --
    def lookup(
        self,
        view_name: str,
        base: Strip,
        *,
        contract_kind: str | None = None,
        supplement: Sequence[int] | None = None,
        station: str | None = None,
    ) -> list[BadgeRecord]:
        """All records matching a read strip, regardless of lifecycle status."""

        supp = tuple(int(x) for x in supplement) if supplement is not None else None
        matches: list[BadgeRecord] = []
        for rec in self._candidates(contract_kind):
            if rec.view_bases.get(view_name) != base:
                continue
            if not rec.visible_at(station):
                continue
            if rec.supplement is not None and rec.supplement != supp:
                continue
            matches.append(rec)
        return matches

    def ambiguities(self) -> dict[str, list[list[str]]]:
        """Group active registrations sharing a strip in each supplement-free view."""

        out: dict[str, list[list[str]]] = {}
        for name, view in self.contract.views.items():
            if view.uses_supplement:
                continue
            groups: dict[Strip, list[str]] = {}
            for rec in self._records.values():
                if rec.status != ACTIVE:
                    continue
                groups.setdefault(rec.view_bases[name], []).append(rec.registration_id)
            out[name] = [ids for ids in groups.values() if len(ids) > 1]
        return out


def _view_uniqueness(view_bases: dict[str, Strip], collisions: dict[str, list[str]]) -> dict[str, bool]:
    return {name: not collisions.get(name) for name in view_bases}


# --------------------------------------------------------------------------- #
# Venue authorization (independent from the registry).
# --------------------------------------------------------------------------- #


class VenueAuthority:
    """A venue's own roster of who may stand watch there."""

    def __init__(self) -> None:
        self._grants: dict[tuple[str, str], bool] = {}

    def authorize(self, holder: str, venue: str) -> None:
        self._grants[(holder, venue)] = True

    def revoke(self, holder: str, venue: str) -> None:
        self._grants[(holder, venue)] = False

    def is_authorized(self, holder: str, venue: str) -> bool:
        return self._grants.get((holder, venue), False)

    def grants(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for (holder, venue), ok in self._grants.items():
            if ok:
                out.setdefault(venue, []).append(holder)
        return out


# --------------------------------------------------------------------------- #
# Gate service (holds its own authority + machine setting).
# --------------------------------------------------------------------------- #


@dataclass
class MachineConfig:
    venue: str
    view: str = "venue_machine"
    contract_kind: str = "branch"

    def to_dict(self) -> dict[str, Any]:
        return {"venue": self.venue, "view": self.view, "contract_kind": self.contract_kind}


@dataclass
class Shift:
    shift_id: str
    holder: str
    venue: str
    active: bool = True


class ShiftRoster:
    def __init__(self) -> None:
        self._shifts: dict[str, Shift] = {}

    def add(self, shift: Shift) -> None:
        self._shifts[shift.shift_id] = shift

    def get(self, shift_id: str) -> Shift | None:
        return self._shifts.get(shift_id)


class GateService:
    """Verifies one real badge face plus a shift against this venue's roster."""

    def __init__(
        self,
        registry: BadgeRegistry,
        authority: VenueAuthority,
        config: MachineConfig,
        shifts: ShiftRoster | None = None,
    ):
        self.registry = registry
        self.authority = authority
        self.config = config
        self.shifts = shifts or ShiftRoster()

    def verify(
        self,
        matrix: Matrix,
        *,
        shift_id: str | None = None,
        presenter: str | None = None,
    ) -> dict[str, Any]:
        view = self.registry.contract.view(self.config.view)
        base = sample_base(matrix, view)
        supp = read_supplement(matrix) if view.uses_supplement else None

        matches = self.registry.lookup(
            self.config.view,
            base,
            contract_kind=self.config.contract_kind,
            supplement=supp,
            station=self.config.venue if self.config.contract_kind == "branch" else None,
        )

        if not matches:
            return self._refuse("unknown_badge_or_out_of_scope", None, supplement=supp)

        active = [rec for rec in matches if rec.status == ACTIVE]
        if not active:
            statuses = sorted({rec.status for rec in matches})
            return self._refuse(
                "badge_not_active",
                [rec.registration_id for rec in matches],
                supplement=supp,
                statuses=statuses,
            )
        if len(active) > 1:
            return self._refuse(
                "ambiguous_badge", [rec.registration_id for rec in active], supplement=supp
            )

        record = active[0]
        holder = record.holder

        if presenter is not None and presenter != holder:
            # A badge belonging to another unit must not become someone's pass.
            return self._refuse(
                "holder_mismatch",
                record.registration_id,
                supplement=supp,
                holder=holder,
                recognised_unit=record.unit,
            )

        if not self.authority.is_authorized(holder, self.config.venue):
            return self._refuse(
                "not_authorized_at_venue",
                record.registration_id,
                supplement=supp,
                holder=holder,
            )

        if shift_id is not None:
            shift = self.shifts.get(shift_id)
            if shift is None:
                return self._refuse(
                    "unknown_shift", record.registration_id, supplement=supp, holder=holder
                )
            if not shift.active:
                return self._refuse(
                    "shift_closed", record.registration_id, supplement=supp, holder=holder
                )
            if shift.holder != holder or shift.venue != self.config.venue:
                return self._refuse(
                    "shift_not_for_holder_at_venue",
                    record.registration_id,
                    supplement=supp,
                    holder=holder,
                )

        return {
            "decision": "accept",
            "venue": self.config.venue,
            "view": self.config.view,
            "holder": holder,
            "unit": record.unit,
            "registration_id": record.registration_id,
            "supplement": list(supp) if supp is not None else None,
            "scope": record.scope,
        }

    def _refuse(
        self,
        reason: str,
        registration_id: Any,
        *,
        supplement: Any = None,
        holder: str | None = None,
        recognised_unit: str | None = None,
        statuses: list[str] | None = None,
    ) -> dict[str, Any]:
        out: dict[str, Any] = {
            "decision": "refuse",
            "reason": reason,
            "venue": self.config.venue,
            "view": self.config.view,
            "registration_id": registration_id,
            "supplement": list(supplement) if supplement is not None else None,
        }
        if holder is not None:
            out["holder"] = holder
        if recognised_unit is not None:
            out["recognised_unit"] = recognised_unit
        if statuses is not None:
            out["statuses"] = statuses
        return out


# --------------------------------------------------------------------------- #
# Issuance endpoint: submit a package + requested size, register the real face.
# --------------------------------------------------------------------------- #


class FontBadgeRegistrar:
    """Receives a unit's package + requested size, and registers the face.

    The registrar uses the existing FontStudio import / lock / read-back path:
    it never registers from the package's primitive names or the designer's
    expected design, only from the actual read-back grid.
    """

    def __init__(self, studio: Any, registry: BadgeRegistry):
        self.studio = studio
        self.registry = registry

    def _resolve_package(self, application: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        package = application.get("package")
        receipt: dict[str, Any] | None = None
        if isinstance(package, dict):
            receipt = self.studio.import_dict(package)
        elif isinstance(package, str) and package.lstrip().startswith("{"):
            receipt = self.studio.import_json_text(package)
        elif isinstance(package, str):
            receipt = self.studio.import_path(package)
        package_id = application.get("package_id") or (receipt["package_id"] if receipt else None)
        if package_id is None:
            raise BadgeError("application needs a package path/dict or package_id")
        return package_id, (receipt or {})

    def compose(self, application: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]]:
        """Import + lock + read back a real face; return (package_id, receipt, lock)."""

        package_id, receipt = self._resolve_package(application)
        size = application.get("size", {})
        lock = self.studio.lock_layout(
            application["text"],
            package_id=package_id,
            font_size=int(size.get("font_size", 5)),
            line_width=int(size.get("line_width", 16)),
        )
        return package_id, receipt, lock

    def submit(
        self,
        application: dict[str, Any],
        *,
        supplement: tuple[int, int] | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        package_id, receipt, lock = self.compose(application)
        canvas = self.studio.read_canvas(lock["lock_id"])
        matrix = canvas.matrix
        if supplement is not None:
            if self.registry.contract.kind != "branch":
                raise BadgeError("a full-hall badge is a fixed face and takes no supplement")
            matrix = paint_supplement(matrix, supplement)
        glyphs = [
            {
                "requested_char": g["requested_char"],
                "rendered_char": g["rendered_char"],
                "outcome": g["outcome"],
                "promised_whole": g["promised_whole"],
            }
            for g in lock["glyph_results"]
        ]
        result = self.registry.register(
            matrix,
            holder=application["holder"],
            unit=application.get("unit", package_id),
            package_id=package_id,
            text=application["text"],
            lock_id=lock["lock_id"],
            requested_views=application.get("views"),
            supplement=supplement,
            scope=scope,
            actual_glyphs=glyphs,
            application_id=application.get("application_id"),
        )
        result["face_matrix"] = matrix
        result["font"] = {
            "package_id": package_id,
            "lock_id": lock["lock_id"],
            "promise": lock["promise"],
            "import_receipt": (
                {
                    "admission_id": receipt.get("admission_id"),
                    "content_hash": receipt.get("content_hash"),
                }
                if receipt
                else None
            ),
            "actual_glyphs": glyphs,
        }
        return result
