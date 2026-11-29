"""Tactile directional plates read on a handrail.

The grid-font engine turns a declarative package into small integer-grid bump
patterns (one raised dot per painted cell).  This module treats such a rendered
glyph as a physical *tactile plate* and answers three questions the museum
actually has to answer:

1. the **sign desk** locks the imported package, reads the *actual* bump matrix
   (including any approved substitution that really happened), and lists what
   each plate means in its normal orientation and in every other orientation a
   licensed bracket would allow;
2. the **inspection post** takes the desk's credential, its own handrail
   install order, the grid points it actually felt on site, and the day's open
   route range, and either issues a go-live permit for that exact location or
   blocks it with a reason;
3. reading a go-live permit back yields the approved instruction together with
   the location it occupies.

Everything is simulated on local integer grids.  No font, display, or network
resource is touched.

Orientation model
-----------------
A slotless handrail lets a plate be read upright (0 degrees) or inverted
(180 degrees -- a half turn in the plane of the rail).  A directional clamp
pins the plate to one orientation.  ``Bracket`` encodes which orientations a
particular mount licenses.

Safety model
------------
A plate is *orientation-invariant* when every orientation its bracket allows
reads the same intended instruction.  That is the only shape safe on a
slotless rail without a clamp.  When the allowed readings include a *different*
approved instruction the plate needs a pin; when that different instruction is
already live elsewhere the plate is a *reading conflict*.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, FrozenSet, Iterable, Mapping, Sequence

from .canonical import canonical_hash
from .errors import StudioError


Cell = tuple[int, int]
Pattern = FrozenSet[Cell]

ORIENTATIONS = (0, 90, 180, 270)

# Block reasons, reported verbatim by the inspection post.
STALE_CREDENTIAL = "stale_credential"          # 旧版凭证
UNLICENSED_OBJECT = "unlicensed_object"        # 未经许可的实物
WRONG_ORIENTATION = "wrong_orientation"        # 错误方位
ROUTE_CLOSED = "route_closed"                  # 实地停用 / 未开放的路线
READING_CONFLICT = "reading_conflict"          # 读形冲突
FLIP_MISREAD = "flip_misread"                  # 倒读成别的指令

BLOCK_REASON_LABELS = {
    STALE_CREDENTIAL: "旧版凭证：凭证针对的包修订已不是当前修订",
    UNLICENSED_OBJECT: "未经许可的实物：现场格点不对应任何已发牌的牌",
    WRONG_ORIENTATION: "错误方位：现场格点对应另一朝向，安装单不许",
    ROUTE_CLOSED: "实地停用：该路线/路段今日未开放",
    READING_CONFLICT: "读形冲突：某个容许读法与仍在用的牌相同",
    FLIP_MISREAD: "错误方位：某个容许朝向读成别的批准指令",
}


# ---------------------------------------------------------------------------
# bump-pattern geometry
# ---------------------------------------------------------------------------


def normalize_pattern(cells: Iterable[Cell]) -> Pattern:
    pts = list(cells)
    if not pts:
        return frozenset()
    min_x = min(x for x, _ in pts)
    min_y = min(y for _, y in pts)
    return frozenset((x - min_x, y - min_y) for x, y in pts)


def pattern_from_matrix(matrix: Sequence[Sequence[int]]) -> Pattern:
    return normalize_pattern(
        (x, y)
        for y, row in enumerate(matrix)
        for x, value in enumerate(row)
        if value
    )


def coerce_pattern(value: "Pattern | Iterable[Cell] | Sequence[Sequence[int]] | Mapping[str, Any]") -> Pattern:
    """Accept a frozenset of cells, a 0/1 matrix, or an explicit {"matrix"|"cells"} dict.

    A flat list of rows is treated as a matrix (each inner list is a row).  To
    pass explicit coordinates use a frozenset/tuple list or ``{"cells": ...}``,
    so a narrow two-column matrix can never be mistaken for coordinates.
    """

    if isinstance(value, frozenset):
        return normalize_pattern(value)
    if isinstance(value, Mapping):
        if "matrix" in value:
            return pattern_from_matrix(value["matrix"])
        if "cells" in value:
            return normalize_pattern(tuple(c) for c in value["cells"])
        raise ValueError("pattern mapping must have 'matrix' or 'cells'")
    seq = list(value)
    if not seq:
        return frozenset()
    # A matrix: every element is itself a row (list/tuple of ints).
    if all(isinstance(row, (list, tuple)) and all(isinstance(v, int) for v in row) for row in seq):
        return pattern_from_matrix(seq)
    return normalize_pattern((int(x), int(y)) for x, y in seq)


def rotate_cells(pattern: Pattern, orientation: int) -> Pattern:
    if orientation not in ORIENTATIONS:
        raise ValueError(f"orientation must be one of {ORIENTATIONS}, got {orientation!r}")
    if orientation == 0:
        rotate = lambda x, y: (x, y)
    elif orientation == 90:
        rotate = lambda x, y: (-y, x)
    elif orientation == 180:
        rotate = lambda x, y: (-x, -y)
    else:  # 270
        rotate = lambda x, y: (y, -x)
    return normalize_pattern(rotate(x, y) for x, y in pattern)


def pattern_to_matrix(pattern: Pattern) -> list[list[int]]:
    pattern = normalize_pattern(pattern)
    if not pattern:
        return []
    width = max(x for x, _ in pattern) + 1
    height = max(y for _, y in pattern) + 1
    grid = [[0] * width for _ in range(height)]
    for x, y in pattern:
        grid[y][x] = 1
    return grid


def render_pattern(pattern: Pattern, filled: str = "#", empty: str = ".") -> str:
    return "\n".join("".join(filled if v else empty for v in row) for row in pattern_to_matrix(pattern))


def tactile_rect(pattern: Pattern) -> dict[str, int]:
    """The integer rectangle a visitor's fingertips sweep, normalized to (0,0)."""

    pattern = normalize_pattern(pattern)
    if not pattern:
        return {"width": 0, "height": 0, "cells": 0, "min_x": 0, "min_y": 0}
    return {
        "width": max(x for x, _ in pattern) + 1,
        "height": max(y for _, y in pattern) + 1,
        "cells": len(pattern),
        "min_x": 0,
        "min_y": 0,
    }


# ---------------------------------------------------------------------------
# brackets, plates, instruction book
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Bracket:
    """A mounting that licenses a set of orientations.

    * ``slotless`` -- a plain rail; the plate may sit upright or inverted.
    * ``clamp``    -- a directional clamp pinned to one orientation (consumes
      the museum's one clamp unit).
    * ``slot``     -- a native anti-rotation slot pinned to one orientation
      (does not consume the clamp inventory).
    """

    kind: str  # "slotless" | "clamp" | "slot"
    pinned: int | None = None

    def __post_init__(self) -> None:
        if self.kind not in {"slotless", "clamp", "slot"}:
            raise ValueError("bracket kind must be 'slotless', 'clamp', or 'slot'")
        if self.kind in {"clamp", "slot"}:
            if self.pinned not in ORIENTATIONS:
                raise ValueError(f"a {self.kind} bracket needs a pinned orientation")
        elif self.pinned is not None:
            raise ValueError("a slotless bracket cannot be pinned")

    @property
    def pins(self) -> bool:
        return self.kind in {"clamp", "slot"}

    def orientations(self) -> tuple[int, ...]:
        if self.kind == "slotless":
            return (0, 180)
        return (self.pinned,)  # type: ignore[return-value]

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "pinned": self.pinned, "orientations": list(self.orientations())}


SLOTLESS = Bracket("slotless")


@dataclass(frozen=True)
class Plate:
    """A physically manufactured plate and the bumps it really carries."""

    plate_id: str
    glyph: str
    intended: str  # instruction id the plate is meant to carry
    pattern: Pattern  # actual bumps, normalized (after any substitution)
    rendered_char: str  # what the engine actually drew
    outcome: str  # committed | substituted
    immutable_bumps: bool = False  # legacy plates whose bumps cannot be retooled

    @property
    def substituted(self) -> bool:
        return self.outcome != "committed"

    def to_dict(self) -> dict[str, Any]:
        return {
            "plate_id": self.plate_id,
            "glyph": self.glyph,
            "intended": self.intended,
            "pattern": pattern_to_matrix(self.pattern),
            "rendered_char": self.rendered_char,
            "outcome": self.outcome,
            "substituted": self.substituted,
            "immutable_bumps": self.immutable_bumps,
        }


@dataclass
class SignBook:
    """The museum's currently recognized instruction book.

    Maps a *bump pattern* to an approved instruction id.  Two patterns may not
    share one instruction id unless the desk is explicitly told they are
    synonyms (``synonym_of``), and one pattern maps to exactly one instruction.
    """

    book_id: str
    pattern_to_instruction: dict[Pattern, str] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    synonyms: dict[str, str] = field(default_factory=dict)  # instruction -> canonical instruction

    def canonical_instruction(self, instruction: str) -> str:
        return self.synonyms.get(instruction, instruction)

    def add(self, instruction: str, pattern: Pattern, label: str | None = None) -> None:
        canonical = self.canonical_instruction(instruction)
        existing = self.pattern_to_instruction.get(normalize_pattern(pattern))
        if existing is not None and existing != canonical:
            raise StudioError(
                f"instruction book {self.book_id!r} already maps this bump pattern to {existing!r}"
            )
        self.pattern_to_instruction[normalize_pattern(pattern)] = canonical
        if label is not None:
            self.labels[canonical] = label
        self.labels.setdefault(canonical, canonical)

    def lookup(self, pattern: Pattern) -> str | None:
        return self.pattern_to_instruction.get(normalize_pattern(pattern))

    def label(self, instruction: str | None) -> str | None:
        if instruction is None:
            return None
        return self.labels.get(self.canonical_instruction(instruction), instruction)

    def to_dict(self) -> dict[str, Any]:
        return {
            "book_id": self.book_id,
            "entries": [
                {
                    "instruction": instruction,
                    "label": self.labels.get(instruction, instruction),
                    "pattern": pattern_to_matrix(pattern),
                }
                for pattern, instruction in sorted(
                    self.pattern_to_instruction.items(), key=lambda kv: kv[1]
                )
            ],
            "synonyms": dict(self.synonyms),
        }


# ---------------------------------------------------------------------------
# the sign desk: lock real geometry, read actual bumps, list meanings
# ---------------------------------------------------------------------------


@dataclass
class PlateCert:
    plate_id: str
    glyph: str
    intended: str
    intended_label: str | None
    pattern: Pattern
    rendered_char: str
    outcome: str
    substituted: bool
    immutable_bumps: bool
    normal_reading: str | None
    slotless_readings: dict[int, str | None]
    clamp_0_readings: dict[int, str | None]
    clamp_180_readings: dict[int, str | None]
    orientation_invariant: bool
    slotless_safe: bool
    blockers: list[str]
    tactile_rect: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "plate_id": self.plate_id,
            "glyph": self.glyph,
            "intended": self.intended,
            "intended_label": self.intended_label,
            "pattern": pattern_to_matrix(self.pattern),
            "tactile_rect": dict(self.tactile_rect),
            "rendered_char": self.rendered_char,
            "outcome": self.outcome,
            "substituted": self.substituted,
            "immutable_bumps": self.immutable_bumps,
            "normal_reading": self.normal_reading,
            "slotless_readings": _str_keys(self.slotless_readings),
            "clamp_0_readings": _str_keys(self.clamp_0_readings),
            "clamp_180_readings": _str_keys(self.clamp_180_readings),
            "orientation_invariant": self.orientation_invariant,
            "slotless_safe": self.slotless_safe,
            "blockers": list(self.blockers),
        }


def _str_keys(mapping: Mapping[int, Any]) -> dict[str, Any]:
    return {str(k): v for k, v in sorted(mapping.items())}


@dataclass
class SignCredential:
    """The signed output of the sign desk for one package revision."""

    credential_id: str
    book_id: str
    package_id: str
    package_hash: str
    admission_id: str
    plates: dict[str, PlateCert]
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "credential_id": self.credential_id,
            "book_id": self.book_id,
            "package_id": self.package_id,
            "package_hash": self.package_hash,
            "admission_id": self.admission_id,
            "plates": {pid: cert.to_dict() for pid, cert in sorted(self.plates.items())},
            "notes": list(self.notes),
        }

    @property
    def plate_ids(self) -> set[str]:
        return set(self.plates)


class SignDesk:
    """Locks real glyphs, reads actual bump grids, and issues plates/credentials."""

    def __init__(self, studio, package_id: str, book: SignBook):
        self.studio = studio
        self.package_id = package_id
        self.book = book
        package, report = studio.get_package(package_id)
        self.package = package
        self.report = report

    def _actual_pattern(self, glyph: str) -> tuple[Pattern, str, str]:
        lock = self.studio.lock_layout(glyph, package_id=self.package_id, line_width=16)
        result = lock["glyph_results"][0]
        canvas = self.studio.read_canvas(lock["lock_id"])
        # Use the actual painted cells, not the requested glyph: a substitution
        # changes the physical bumps.
        return pattern_from_matrix(canvas.matrix), result["rendered_char"], result["outcome"]

    def make_plate(
        self,
        plate_id: str,
        glyph: str,
        intended: str,
        *,
        immutable_bumps: bool = False,
    ) -> Plate:
        pattern, rendered, outcome = self._actual_pattern(glyph)
        return Plate(
            plate_id=plate_id,
            glyph=glyph,
            intended=intended,
            pattern=pattern,
            rendered_char=rendered,
            outcome=outcome,
            immutable_bumps=immutable_bumps,
        )

    def certify(self, plates: Iterable[Plate], *, notes: Iterable[str] | None = None) -> SignCredential:
        certs: dict[str, PlateCert] = {}
        for plate in plates:
            certs[plate.plate_id] = self._certify_plate(plate)
        body = {
            "book_id": self.book.book_id,
            "package_id": self.package_id,
            "package_hash": self.package.content_hash,
            "admission_id": self.report.admission_id,
            "plates": {pid: c.to_dict() for pid, c in sorted(certs.items())},
        }
        credential_id = "cred_" + canonical_hash(body)[:20]
        return SignCredential(
            credential_id=credential_id,
            book_id=self.book.book_id,
            package_id=self.package_id,
            package_hash=self.package.content_hash,
            admission_id=self.report.admission_id,
            plates=certs,
            notes=list(notes or []),
        )

    def detect_collisions(
        self,
        plates: Iterable[Plate],
        *,
        live: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Find new plates whose *any* slotless reading clashes with a live one.

        This is the collision check the desk runs before proposing a new
        instruction.  ``live`` maps instruction -> location of plates already in
        use.  A new plate is a collision when one of its allowed (0/180)
        readings equals a different live instruction, or when two new plates in
        the same batch would read alike.
        """

        live = dict(live or {})
        plate_list = list(plates)
        collisions: list[dict[str, Any]] = []

        # new-vs-new: same physical pattern used for two different meanings.
        seen_patterns: dict[Pattern, str] = {}
        for plate in plate_list:
            prior = seen_patterns.get(plate.pattern)
            if prior is not None and self.book.canonical_instruction(prior) != self.book.canonical_instruction(plate.intended):
                collisions.append(
                    {
                        "kind": "new_vs_new",
                        "plate_id": plate.plate_id,
                        "with": prior,
                        "detail": "two new plates carry the same bumps but different instructions",
                    }
                )
            else:
                seen_patterns[plate.pattern] = plate.intended

        # new-vs-live: an allowed reading is a different, still-live instruction.
        for plate in plate_list:
            intended = self.book.canonical_instruction(plate.intended)
            for theta in (0, 180):
                reading = self.book.lookup(rotate_cells(plate.pattern, theta))
                if reading is None:
                    continue
                canonical = self.book.canonical_instruction(reading)
                if canonical == intended:
                    continue
                if canonical in live:
                    collisions.append(
                        {
                            "kind": "new_vs_live",
                            "plate_id": plate.plate_id,
                            "orientation": theta,
                            "reads": self.book.label(reading),
                            "clashes_with": self.book.label(canonical),
                            "live_location": live[canonical],
                        }
                    )
        return collisions

    def swap_sequence(
        self,
        *,
        install_first: Sequence[str],
        decommission: Sequence[str] = (),
    ) -> list[dict[str, Any]]:
        """Order plate swaps so no live meaning is ever briefly duplicated.

        Install the new plates first (they are checked to be collision-free by
        :meth:`detect_collisions`), and only then remove the old ones.  Reversing
        this would leave a window where two different plates read the same, so
        the desk always emits install-before-remove.
        """

        steps: list[dict[str, Any]] = []
        for pid in install_first:
            steps.append({"step": "install", "plate_id": pid})
        for pid in decommission:
            steps.append({"step": "remove", "plate_id": pid})
        return steps

    def _certify_plate(self, plate: Plate) -> PlateCert:
        pattern = plate.pattern
        slotless = {theta: self.book.lookup(rotate_cells(pattern, theta)) for theta in (0, 180)}
        clamp_0 = {0: self.book.lookup(pattern)}
        clamp_180 = {180: self.book.lookup(rotate_cells(pattern, 180))}
        readings = list(slotless.values())
        invariant = all(r is not None and r == plate.intended for r in readings)
        slotless_safe = invariant

        blockers: list[str] = []
        if plate.substituted:
            blockers.append("actual_substitution_changed_bumps")
        if slotless[0] != plate.intended:
            blockers.append("normal_reading_not_intended")
        for theta, reading in slotless.items():
            if reading is None:
                blockers.append(f"unapproved_shape_at_{theta}")
            elif reading != plate.intended and theta == 180:
                blockers.append("flip_reads_other_instruction")

        return PlateCert(
            plate_id=plate.plate_id,
            glyph=plate.glyph,
            intended=plate.intended,
            intended_label=self.book.label(plate.intended),
            pattern=pattern,
            rendered_char=plate.rendered_char,
            outcome=plate.outcome,
            substituted=plate.substituted,
            immutable_bumps=plate.immutable_bumps,
            normal_reading=slotless[0],
            slotless_readings=slotless,
            clamp_0_readings=clamp_0,
            clamp_180_readings=clamp_180,
            orientation_invariant=invariant,
            slotless_safe=slotless_safe,
            blockers=blockers,
            tactile_rect=tactile_rect(pattern),
        )

    def meanings_table(self, credential: SignCredential) -> list[dict[str, Any]]:
        """List each plate's meanings for every orientation a licensed bracket allows."""

        rows: list[dict[str, Any]] = []
        for plate_id, cert in sorted(credential.plates.items()):
            rows.append(
                {
                    "plate_id": plate_id,
                    "intended": self.book.label(cert.intended),
                    "rendered_char": cert.rendered_char,
                    "substituted": cert.substituted,
                    "tactile_rect": dict(cert.tactile_rect),
                    "normal": {
                        "0": self.book.label(cert.slotless_readings.get(0)),
                    },
                    "slotless_bracket": {
                        "0": self.book.label(cert.slotless_readings.get(0)),
                        "180": self.book.label(cert.slotless_readings.get(180)),
                        "orientation_invariant": cert.orientation_invariant,
                        "slotless_safe": cert.slotless_safe,
                    },
                    "clamp_bracket": {
                        "pinned_0": {
                            "0": self.book.label(cert.clamp_0_readings.get(0)),
                        },
                        "pinned_180": {
                            "180": self.book.label(cert.clamp_180_readings.get(180)),
                        },
                    },
                    "blockers": list(cert.blockers),
                }
            )
        return rows


# ---------------------------------------------------------------------------
# the single clamp and the reworkable font: a resource ledger
# ---------------------------------------------------------------------------


@dataclass
class ClampLedger:
    """Tracks the museum's single reinstallable anti-rotation clamp.

    There is exactly one physical unit.  It may be *reinstalled* (moved) but it
    can never be in two places at once, and it can never be duplicated: the
    only permitted assignment is the first one; moving it requires an explicit
    :meth:`reinstall` that vacates the old location.  A second simultaneous
    assignment is refused, which is how the desk prevents a second segment
    from being falsely promised.
    """

    total: int = 1
    assignments: dict[str, str] = field(default_factory=dict)  # unit_id -> location_id
    _next_unit: int = 0

    def available(self) -> int:
        return self.total - len(self.assignments)

    def assign(self, location_id: str) -> str | None:
        if self.available() <= 0:
            return None
        unit = f"clamp-{self._next_unit}"
        self._next_unit += 1
        self.assignments[unit] = location_id
        return unit

    def reinstall(self, unit_id: str, new_location: str) -> None:
        """Move the existing physical unit; never creates a second one."""

        if unit_id not in self.assignments:
            raise StudioError(f"unknown clamp unit {unit_id!r}")
        self.assignments[unit_id] = new_location

    def location_of(self, unit_id: str) -> str | None:
        return self.assignments.get(unit_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "available": self.available(),
            "assignments": dict(sorted(self.assignments.items())),
        }


@dataclass
class FontRework:
    """The reworkable bump font: which plates can have their bumps changed."""

    reworkable: set[str] = field(default_factory=set)  # plate ids whose bumps may change
    retired: set[str] = field(default_factory=set)

    def can_rework(self, plate: Plate) -> bool:
        return not plate.immutable_bumps and plate.plate_id in self.reworkable

    def to_dict(self) -> dict[str, Any]:
        return {
            "reworkable": sorted(self.reworkable),
            "retired": sorted(self.retired),
        }


@dataclass
class SegmentPlan:
    """How the desk proposes to populate one handrail segment."""

    segment_id: str
    plates: list[tuple[str, str, Bracket, int]]  # (plate_id, instruction, bracket, orientation)
    clamp_needed: bool
    decided_by: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "plates": [
                {
                    "plate_id": pid,
                    "instruction": instr,
                    "bracket": bracket.to_dict(),
                    "orientation": orientation,
                }
                for pid, instr, bracket, orientation in self.plates
            ],
            "clamp_needed": self.clamp_needed,
            "decided_by": self.decided_by,
        }


# ---------------------------------------------------------------------------
# the inspection post: install orders, open ranges, go-live permits
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InstallOrder:
    order_id: str
    location_id: str
    route_id: str
    segment_id: str
    plate_id: str
    bracket: Bracket
    orientation: int
    expected_instruction: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "location_id": self.location_id,
            "route_id": self.route_id,
            "segment_id": self.segment_id,
            "plate_id": self.plate_id,
            "bracket": self.bracket.to_dict(),
            "orientation": self.orientation,
            "expected_instruction": self.expected_instruction,
        }


@dataclass
class GoLiveTicket:
    ticket_id: str
    location_id: str
    route_id: str
    segment_id: str
    plate_id: str
    instruction: str
    instruction_label: str
    orientation: int
    bracket: Bracket
    credential_id: str
    package_hash: str
    clamp_unit: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticket_id": self.ticket_id,
            "location_id": self.location_id,
            "route_id": self.route_id,
            "segment_id": self.segment_id,
            "plate_id": self.plate_id,
            "instruction": self.instruction,
            "instruction_label": self.instruction_label,
            "orientation": self.orientation,
            "bracket": self.bracket.to_dict(),
            "credential_id": self.credential_id,
            "package_hash": self.package_hash,
            "clamp_unit": self.clamp_unit,
        }


@dataclass
class GoLiveBlocked:
    order_id: str
    reason: str
    detail: str
    readings: dict[int, str | None] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": False,
            "order_id": self.order_id,
            "reason": self.reason,
            "reason_label": BLOCK_REASON_LABELS.get(self.reason, self.reason),
            "detail": self.detail,
            "readings": _str_keys(self.readings),
        }


@dataclass
class DailyOpen:
    """Which route segments the museum declared open for the day."""

    open_segments: dict[str, set[str]]  # route_id -> open segment ids
    closed_segments: set[tuple[str, str]] = field(default_factory=set)

    def is_open(self, route_id: str, segment_id: str) -> bool:
        if (route_id, segment_id) in self.closed_segments:
            return False
        if route_id not in self.open_segments:
            return False
        return segment_id in self.open_segments[route_id]

    def to_dict(self) -> dict[str, Any]:
        return {
            "open": {r: sorted(s) for r, s in sorted(self.open_segments.items())},
            "closed": sorted([list(p) for p in self.closed_segments]),
        }


class Inspector:
    """Issues go-live permits for specific in-use locations, or blocks them."""

    def __init__(self, book: SignBook, *, open_map: DailyOpen, clamp_ledger: ClampLedger | None = None):
        self.book = book
        self.open_map = open_map
        self.clamp_ledger = clamp_ledger
        self.tickets: dict[str, GoLiveTicket] = {}
        self._by_location: dict[str, GoLiveTicket] = {}

    # -- live registry ------------------------------------------------------
    def live_instructions(self, *, exclude_location: str | None = None) -> dict[str, str]:
        """instruction -> location for every currently live permit."""

        live: dict[str, str] = {}
        for location, ticket in self._by_location.items():
            if exclude_location is not None and location == exclude_location:
                continue
            live.setdefault(ticket.instruction, location)
        return live

    def _find_plate(self, credential: SignCredential, plate_id: str) -> PlateCert | None:
        return credential.plates.get(plate_id)

    def _match_orientation(
        self, actual: Pattern, pattern: Pattern, *, declared: int
    ) -> tuple[str | None, int | None]:
        """Classify the felt bumps against one licensed plate.

        Returns ``(reason, matched_orientation)``:

        * ``(None, declared)``  -- bumps match the plate exactly as declared;
        * ``(WRONG_ORIENTATION, theta)`` -- bumps are this plate but at another
          orientation;
        * ``(UNLICENSED_OBJECT, None)`` -- bumps are not this plate at all.
        """

        if actual == rotate_cells(pattern, declared):
            return None, declared
        for theta in ORIENTATIONS:
            if rotate_cells(pattern, theta) == actual:
                return WRONG_ORIENTATION, theta
        return UNLICENSED_OBJECT, None

    def go_live(
        self,
        order: InstallOrder,
        credential: SignCredential,
        *,
        felt_pattern: Pattern | Iterable[Cell] | Sequence[Sequence[int]],
        current_package_hash: str | None,
        clamp_units_used: Mapping[str, str] | None = None,
    ) -> GoLiveTicket | GoLiveBlocked:
        felt = coerce_pattern(felt_pattern)

        # 1. credential must still describe the current package revision.
        if current_package_hash is not None and credential.package_hash != current_package_hash:
            return GoLiveBlocked(
                order.order_id,
                STALE_CREDENTIAL,
                f"credential is for {credential.package_hash[:12]}, current is {current_package_hash[:12]}",
            )
        if credential.book_id != self.book.book_id:
            return GoLiveBlocked(
                order.order_id,
                STALE_CREDENTIAL,
                f"credential uses book {credential.book_id!r}, current is {self.book.book_id!r}",
            )

        cert = self._find_plate(credential, order.plate_id)
        if cert is None:
            return GoLiveBlocked(
                order.order_id,
                UNLICENSED_OBJECT,
                f"plate {order.plate_id!r} is not in credential {credential.credential_id}",
            )

        # 2. the physical bumps felt on site must be a licensed plate.
        orientations = order.bracket.orientations()
        mount_reason, matched_theta = self._match_orientation(
            felt, cert.pattern, declared=order.orientation
        )
        if mount_reason == UNLICENSED_OBJECT:
            return GoLiveBlocked(
                order.order_id,
                UNLICENSED_OBJECT,
                f"felt bumps do not match plate {order.plate_id!r} in any orientation",
            )
        if mount_reason == WRONG_ORIENTATION:
            return GoLiveBlocked(
                order.order_id,
                WRONG_ORIENTATION,
                f"felt bumps are plate {order.plate_id!r} mounted at {matched_theta}, "
                f"not the ordered orientation {order.orientation}",
            )

        # 3. the order's orientation must be licensed by the bracket.
        if order.orientation not in orientations:
            return GoLiveBlocked(
                order.order_id,
                WRONG_ORIENTATION,
                f"orientation {order.orientation} is not allowed by bracket {order.bracket.to_dict()}",
            )

        # 4. route/segment must be open today.
        if not self.open_map.is_open(order.route_id, order.segment_id):
            return GoLiveBlocked(
                order.order_id,
                ROUTE_CLOSED,
                f"route {order.route_id!r} segment {order.segment_id!r} is not open today",
            )

        # 5. every reading this bracket permits must agree with the intended
        #    instruction; a different reading that is live elsewhere is a
        #    conflict, a different reading with no live twin is a flip misread.
        readings = {theta: self.book.lookup(rotate_cells(cert.pattern, theta)) for theta in orientations}
        intended = self.book.canonical_instruction(cert.intended)
        live = self.live_instructions(exclude_location=order.location_id)

        conflicts: dict[int, str | None] = {}
        misreads: dict[int, str | None] = {}
        for theta, reading in readings.items():
            if reading is None:
                misreads[theta] = None
                continue
            canonical = self.book.canonical_instruction(reading)
            if canonical == intended:
                continue
            if canonical in live:
                conflicts[theta] = reading
            else:
                misreads[theta] = reading

        if conflicts:
            theta, reading = next(iter(conflicts.items()))
            return GoLiveBlocked(
                order.order_id,
                READING_CONFLICT,
                f"at orientation {theta} plate reads {self.book.label(reading)!r}, "
                f"which is still live at {live[self.book.canonical_instruction(reading)]}",
                readings,
            )
        if misreads:
            theta, reading = next(iter(misreads.items()))
            return GoLiveBlocked(
                order.order_id,
                FLIP_MISREAD,
                f"at orientation {theta} plate reads {self.book.label(reading)!r}, not {self.book.label(cert.intended)!r}; needs a pin",
                readings,
            )

        # 6. if the plate is not orientation-invariant it must be pinned.  A
        #    native slot pins without consuming the clamp inventory; a clamp
        #    bracket consumes it and must be recorded against this location.
        clamp_unit: str | None = None
        if not cert.orientation_invariant:
            if not order.bracket.pins:
                return GoLiveBlocked(
                    order.order_id,
                    FLIP_MISREAD,
                    f"plate {order.plate_id!r} is not orientation-invariant but the bracket is slotless",
                    readings,
                )
            if order.bracket.kind == "clamp":
                if clamp_units_used is not None:
                    unit = next((u for u, loc in clamp_units_used.items() if loc == order.location_id), None)
                    if unit is None:
                        return GoLiveBlocked(
                            order.order_id,
                            FLIP_MISREAD,
                            f"plate {order.plate_id!r} needs a pin but no clamp record is held for {order.location_id}",
                            readings,
                        )
                    clamp_unit = unit

        instruction = self.book.canonical_instruction(cert.intended)
        label = self.book.label(instruction)
        body = {
            "location_id": order.location_id,
            "route_id": order.route_id,
            "segment_id": order.segment_id,
            "plate_id": order.plate_id,
            "instruction": instruction,
            "orientation": order.orientation,
            "bracket": order.bracket.to_dict(),
            "credential_id": credential.credential_id,
            "package_hash": credential.package_hash,
        }
        ticket = GoLiveTicket(
            ticket_id="go_" + canonical_hash(body)[:20],
            location_id=order.location_id,
            route_id=order.route_id,
            segment_id=order.segment_id,
            plate_id=order.plate_id,
            instruction=instruction,
            instruction_label=label if label is not None else instruction,
            orientation=order.orientation,
            bracket=order.bracket,
            credential_id=credential.credential_id,
            package_hash=credential.package_hash,
            clamp_unit=clamp_unit,
        )
        self.tickets[ticket.ticket_id] = ticket
        self._by_location[ticket.location_id] = ticket
        return ticket

    def read_ticket(self, ticket_id: str) -> dict[str, Any]:
        ticket = self.tickets.get(ticket_id)
        if ticket is None:
            raise StudioError(f"unknown go-live ticket {ticket_id!r}")
        return {
            "ticket_id": ticket.ticket_id,
            "location": {
                "location_id": ticket.location_id,
                "route_id": ticket.route_id,
                "segment_id": ticket.segment_id,
            },
            "instruction": ticket.instruction,
            "instruction_label": ticket.instruction_label,
            "orientation": ticket.orientation,
            "plate_id": ticket.plate_id,
            "bracket": ticket.bracket.to_dict(),
        }

    def find_by_location(self, location_id: str) -> GoLiveTicket | None:
        return self._by_location.get(location_id)


# ---------------------------------------------------------------------------
# delivery plan: allocating the one clamp and reworkable font
# ---------------------------------------------------------------------------


@dataclass
class DeliveryDecision:
    plan: str
    clamp_assignment: dict[str, str]
    segments: list[SegmentPlan]
    deferred: dict[str, str]
    explanation: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan": self.plan,
            "clamp_assignment": dict(sorted(self.clamp_assignment.items())),
            "segments": [s.to_dict() for s in self.segments],
            "deferred": dict(sorted(self.deferred.items())),
            "explanation": list(self.explanation),
        }


def allocate_plan(
    *,
    east_plate: Plate,
    west_plate: Plate,
    straight_plate: Plate,
    ledger: ClampLedger,
    font: FontRework,
    east_live_instruction: str,
    book: SignBook,
    east_segment: str = "east",
    west_segment: str = "west",
    plan: str = "clamp_old_east",
) -> DeliveryDecision:
    """Decide how the two slotless rails use one clamp and one reworkable font.

    Chosen plan ``clamp_old_east``:

    * the one clamp goes to the *immutable* legacy east plate, whose bumps
      cannot be changed and which is already promised to visitors;
    * the west segment gets no clamp (the unit is borrowed), so it may only
      carry an orientation-invariant shape -- the symmetric straight plate --
      as ordinary shelving;
    * any other west plate that is not orientation-invariant is *deferred*
      until a shape that survives inversion exists, so the second segment is
      never falsely promised.
    """

    if plan != "clamp_old_east":
        raise StudioError(f"unknown delivery plan {plan!r}")

    explanation: list[str] = []
    segments: list[SegmentPlan] = []
    deferred: dict[str, str] = {}
    clamp_assignment: dict[str, str] = {}

    def invariant_or_pinned(plate: Plate) -> bool:
        forward = book.lookup(plate.pattern)
        backward = book.lookup(rotate_cells(plate.pattern, 180))
        return forward is not None and forward == backward

    # --- east segment -----------------------------------------------------
    east_safe_inverted = invariant_or_pinned(east_plate)
    if east_safe_inverted:
        segments.append(
            SegmentPlan(east_segment, [(east_plate.plate_id, east_live_instruction, SLOTLESS, 0)], False, "invariant")
        )
        explanation.append(f"east plate {east_plate.plate_id} is orientation-invariant; no clamp needed")
    else:
        unit = ledger.assign(f"{east_segment}:{east_plate.plate_id}")
        if unit is None:
            raise StudioError("no clamp available for the immutable east plate")
        clamp_assignment[unit] = f"{east_segment}:{east_plate.plate_id}"
        segments.append(
            SegmentPlan(
                east_segment,
                [(east_plate.plate_id, east_live_instruction, Bracket("clamp", 0), 0)],
                True,
                f"clamp {unit} pinned to the immutable old bumps",
            )
        )
        explanation.append(
            f"east plate {east_plate.plate_id} has immutable bumps and is already promised; "
            f"the one clamp ({unit}) is pinned here so inverted visitors cannot misread it"
        )

    # --- west segment -----------------------------------------------------
    west_clamp_available = ledger.available() > 0
    if invariant_or_pinned(west_plate):
        segments.append(
            SegmentPlan(west_segment, [(west_plate.plate_id, west_plate.intended, SLOTLESS, 0)], False, "invariant")
        )
        explanation.append(f"west plate {west_plate.plate_id} is orientation-invariant; ordinary shelving")
    elif west_clamp_available:
        unit = ledger.assign(f"{west_segment}:{west_plate.plate_id}")
        clamp_assignment[unit] = f"{west_segment}:{west_plate.plate_id}"
        segments.append(
            SegmentPlan(
                west_segment,
                [(west_plate.plate_id, west_plate.intended, Bracket("clamp", 0), 0)],
                True,
                f"clamp {unit}",
            )
        )
        explanation.append(f"west plate {west_plate.plate_id} needs a pin and one was available")
    else:
        # Borrowing the only clamp leaves the west rail with no pin and no
        # invert-safe shape; the correct move is to defer, not to clone a clamp
        # or to promise the west segment a plate that would flip-misread.
        deferred[west_plate.plate_id] = (
            "not orientation-invariant and the only clamp is already borrowed; "
            "defer until an invert-safe shape exists"
        )
        explanation.append(
            f"west plate {west_plate.plate_id} is NOT orientation-invariant and no clamp remains; "
            "the second segment is deferred rather than falsely promised"
        )

    # --- symmetric straight plate: ordinary shelving on both segments -----
    if not invariant_or_pinned(straight_plate):
        raise StudioError("the symmetric straight plate must be orientation-invariant")
    for seg in (east_segment, west_segment):
        segments.append(
            SegmentPlan(
                seg,
                [(straight_plate.plate_id, straight_plate.intended, SLOTLESS, 0)],
                False,
                "symmetric straight plate: ordinary shelving, no clamp",
            )
        )
    explanation.append(
        f"symmetric straight plate {straight_plate.plate_id} means the same both ways and shelves normally on both routes"
    )

    return DeliveryDecision(
        plan=plan,
        clamp_assignment=clamp_assignment,
        segments=segments,
        deferred=deferred,
        explanation=explanation,
    )
