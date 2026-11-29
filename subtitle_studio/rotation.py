"""Rotation issuance for two identical new machines sharing two supplements.

Both halls recognise the *same* two venue-issued supplement codes.  A badge's
base strip is identical across units, so the supplement is what tells them
apart.  This module models the decisions the story asks for:

  * which signed obligations to satisfy first   -> fixed posts before touring;
  * whether the same supplement may be issued
    once at each hall                           -> ``cross_hall_unique`` vs
                                                   ``per_hall_reuse``;
  * what confirmation recovers an old badge      -> station-confirmed return;
  * a customer-followable stop reason when the
    supplement supply runs short                 -> ``SupplementExhausted``
                                                   rendered into ``deferred``.

Under ``cross_hall_unique`` the touring order reserves a code the destination's
fixed post does not use, and the issuance is shared to the other hall, so the
*original* badge transfers halls.  Under ``per_hall_reuse`` each hall freely
reuses both codes for its own fixed post, fixed posts land first, and a genuine
hall change needs an independent station-confirmed reissue.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

from .badge import (
    SUPPLEMENTS,
    BadgeError,
    BadgeRegistry,
    FontBadgeRegistrar,
    SupplementExhausted,
    read_supplement,
)

FIXED = "fixed"
TOURING = "touring"

CROSS_HALL_UNIQUE = "cross_hall_unique"
PER_HALL_REUSE = "per_hall_reuse"

MODES = (CROSS_HALL_UNIQUE, PER_HALL_REUSE)

# Both halls accept exactly these supplement codes.
CATALOG: tuple[str, ...] = tuple(SUPPLEMENTS)


@dataclass
class Obligation:
    obligation_id: str
    unit: str
    holder: str
    venue: str
    post_type: str = FIXED
    signed: bool = True
    face: dict[str, Any] = field(default_factory=dict)

    @property
    def priority(self) -> int:
        # Fixed posts are guaranteed first; touring posts are best-effort.
        return 0 if self.post_type == FIXED else 1


class SupplementAllocator:
    """Tracks which catalog codes each hall has already spent."""

    def __init__(self, mode: str):
        if mode not in MODES:
            raise BadgeError(f"unknown allocation mode {mode!r}")
        self.mode = mode
        self._used: dict[str, list[str]] = {}

    def used(self, hall: str) -> list[str]:
        return list(self._used.get(hall, []))

    def available(self, hall: str) -> list[str]:
        used = set(self._used.get(hall, []))
        return [code for code in CATALOG if code not in used]

    def peek(self, hall: str, *, avoid: Sequence[str] = ()) -> str:
        """Pick a code without spending it."""

        blocked = set(self._used.get(hall, [])) | set(avoid)
        remaining = [code for code in CATALOG if code not in blocked]
        if not remaining:
            raise SupplementExhausted(f"{hall}-supplements", hall)
        return remaining[0]

    def commit(self, hall: str, code: str) -> None:
        if code not in CATALOG:
            raise BadgeError(f"unknown supplement code {code!r}")
        used = self._used.setdefault(hall, [])
        if code in used:
            raise SupplementExhausted(f"{hall}-supplements", hall)
        used.append(code)


@dataclass
class IssuedBadge:
    obligation_id: str
    holder: str
    unit: str
    venue: str
    supplement: tuple[int, int]
    code: str
    registration_id: str
    matrix: list[list[int]]


class StationIssuer:
    """Issues signed obligations at one station from the shared catalog."""

    def __init__(
        self,
        registrar: FontBadgeRegistrar,
        registry: BadgeRegistry,
        venue: str,
        allocator: SupplementAllocator,
    ):
        self.registrar = registrar
        self.registry = registry
        self.venue = venue
        self.allocator = allocator
        self.issued: dict[str, IssuedBadge] = {}
        self.deferred: dict[str, dict[str, Any]] = {}

    def _defer(self, obl: Obligation, reason: str, detail: Any) -> dict[str, Any]:
        reference = f"station:{self.venue}/obligation:{obl.obligation_id}"
        self.deferred[obl.obligation_id] = {
            "obligation_id": obl.obligation_id,
            "holder": obl.holder,
            "unit": obl.unit,
            "venue": self.venue,
            "post_type": obl.post_type,
            "reason": reason,
            "followup": obl.obligation_id,
            "reference": reference,
            "detail": detail,
        }
        return {
            "accepted": False,
            "reason": reason,
            "obligation_id": obl.obligation_id,
            "followup": obl.obligation_id,
            "reference": reference,
        }

    def issue(
        self,
        obligation: Obligation,
        *,
        code: str | None = None,
        avoid_codes: Sequence[str] = (),
        share_to: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        if not obligation.signed:
            return self._defer(obligation, "obligation_not_signed", None)

        try:
            if code is None:
                code = self.allocator.peek(self.venue, avoid=avoid_codes)
            elif code in self.allocator.used(self.venue):
                raise SupplementExhausted(f"{self.venue}-supplements", obligation.obligation_id)
        except SupplementExhausted as exc:
            return self._defer(obligation, "supplement_exhausted", str(exc))

        supplement = SUPPLEMENTS[code]
        result = self.registrar.submit(obligation.face, supplement=supplement, scope=self.venue)
        if not result.get("accepted"):
            # Registration was refused; the code was not spent on a face.
            return self._defer(obligation, result.get("reason", "registration_refused"), result)

        # Only now is the code actually spent for this hall.
        self.allocator.commit(self.venue, code)
        rid = result["record"]["registration_id"]
        self.issued[obligation.obligation_id] = IssuedBadge(
            obligation_id=obligation.obligation_id,
            holder=obligation.holder,
            unit=obligation.unit,
            venue=self.venue,
            supplement=supplement,
            code=code,
            registration_id=rid,
            matrix=result["face_matrix"],
        )
        for other in share_to or ():
            self.registry.share(rid, other)
        return result

    def issue_all(
        self,
        obligations: Sequence[Obligation],
        *,
        share_touring_to: str | None = None,
        avoid_codes: Sequence[str] = (),
        reserved: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Fixed posts first, then touring posts.

        ``reserved`` lets the caller pin a specific obligation to a specific
        code (used to pre-reserve a touring relation before issuing).
        """

        reserved = reserved or {}
        ordered = sorted(enumerate(obligations), key=lambda pair: (pair[1].priority, pair[0]))
        results = []
        for _, obl in ordered:
            share = [share_touring_to] if (obl.post_type == TOURING and share_touring_to) else None
            results.append(
                self.issue(
                    obl,
                    code=reserved.get(obl.obligation_id),
                    avoid_codes=avoid_codes,
                    share_to=share,
                )
            )
        return {
            "venue": self.venue,
            "results": results,
            "issued": {k: v.__dict__ for k, v in self.issued.items()},
            "deferred": dict(self.deferred),
            "used_codes": self.allocator.used(self.venue),
            "remaining_supplements": self.allocator.available(self.venue),
        }


def plan_rotation(
    *,
    east: StationIssuer,
    west: StationIssuer,
    east_obligations: Sequence[Obligation],
    west_obligations: Sequence[Obligation],
    mode: str,
) -> dict[str, Any]:
    """Issue both halls' obligations, guaranteeing fixed posts first.

    In ``cross_hall_unique`` mode the east touring badge is pinned to a code the
    west fixed post does not use, and is shared to west so the original badge
    transfers.  In ``per_hall_reuse`` mode nothing is pre-shared and the two
    halls may both spend the same codes.
    """

    if mode not in MODES:
        raise BadgeError(f"unknown allocation mode {mode!r}")

    # Predict what each hall's fixed posts will consume, in priority order, so a
    # cross-hall touring reservation can avoid the destination's codes.
    west_fixed_codes: list[str] = []
    if mode == CROSS_HALL_UNIQUE:
        preview = set()
        for obl in sorted(west_obligations, key=lambda o: o.priority):
            if obl.post_type != FIXED:
                continue
            remaining = [c for c in CATALOG if c not in preview]
            if not remaining:
                break
            west_fixed_codes.append(remaining[0])
            preview.add(remaining[0])

    reserved: dict[str, str] = {}
    touring = [o for o in east_obligations if o.post_type == TOURING]
    if mode == CROSS_HALL_UNIQUE and touring:
        # Pin the first touring order to a code the west fixed posts leave free.
        free = [c for c in CATALOG if c not in west_fixed_codes]
        if free:
            reserved[touring[0].obligation_id] = free[-1]

    share = west.venue if mode == CROSS_HALL_UNIQUE else None
    east_result = east.issue_all(
        east_obligations,
        share_touring_to=share,
        reserved=reserved,
    )
    west_result = west.issue_all(west_obligations)
    return {
        "mode": mode,
        "east": east_result,
        "west": west_result,
        "reserved": reserved,
        "west_fixed_preview": west_fixed_codes,
    }


def badge_supplement_code(badge: IssuedBadge) -> str:
    """Identify which catalog code a physical badge actually carries."""

    pixel = read_supplement(badge.matrix)
    for code, value in SUPPLEMENTS.items():
        if value == pixel:
            return code
    return "<unknown>"
