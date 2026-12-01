"""Motion delegation ("委托") registration and final tally ("结票").

This module is deliberately independent of the tape transport in
``receiver.py``.  It consumes *the* duty table that has already been pinned by
a motion (its ``duty`` dependency), the locker table that duty table pins, and a
per-motion branch registry (because a person may hold posts at several branches
and therefore needs a case-specific home branch).  Nothing here talks to the
network or to the mounted catalog directly; the caller hands in the exact rows
so that a tally can never silently mix a different generation.

The counting model
------------------
Each eligible clerk signs exactly one *direct* choice (approve / oppose /
abstain) or one *delegation* that hands their own opinion to another eligible
seat.  Delegations are followed transitively, but a delegation may only travel
through an intermediate seat when the motion explicitly allows retransfer.

Two independently-authorised records for the same person are contested and
count as neither choice.  Every ballot keeps the *home branch* of its original
seat; it is credited at the destination branch according to the destination
seat's direct option.  A shared destination therefore receives each original
ballot once — never twice.

Unrealised ballots (listed under ``unrealised``) are:

* no choice at all;
* a delegation to somebody who is not eligible;
* an intermediate seat receiving a proxy without retransfer being allowed;
* a contest (two unresolved records for one person);
* a cycle with no direct exit.
"""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


APPROVE = "approve"
OPPOSE = "oppose"
ABSTAIN = "abstain"
DIRECT_OPTIONS = (APPROVE, OPPOSE, ABSTAIN)

# Common alternative spellings tolerated at the CSV boundary.
_OPTION_ALIASES = {
    "approve": APPROVE,
    "for": APPROVE,
    "yes": APPROVE,
    "赞成": APPROVE,
    "oppose": OPPOSE,
    "against": OPPOSE,
    "no": OPPOSE,
    "反对": OPPOSE,
    "abstain": ABSTAIN,
    "弃权": ABSTAIN,
}

UNREALISED_NO_CHOICE = "no_choice"
UNREALISED_DELEGATE_INELIGIBLE = "delegate_ineligible"
UNREALISED_TRANSFER_FORBIDDEN = "transfer_forbidden"
UNREALISED_CONTESTED = "contested"
UNREALISED_CYCLE = "cycle_no_exit"


class BallotError(ValueError):
    """Raised for malformed motion/ballot input (not an integrality outcome)."""


# --------------------------------------------------------------------------- parsing


def parse_records_csv(text: str) -> List[Dict[str, str]]:
    """Parse a small CSV table into trimmed string rows; blank rows are dropped."""
    rows: List[Dict[str, str]] = []
    for raw in csv.DictReader(io.StringIO(text)):
        row = {
            (k or "").strip(): (v or "").strip()
            for k, v in raw.items()
            if k is not None
        }
        if any(row.values()):
            rows.append(row)
    return rows


def _truthy(value: Any) -> bool:
    return str(value).strip().casefold() in {"1", "true", "yes", "y", "t"}


def _normalise_option(value: str) -> str:
    key = (value or "").strip().casefold()
    if key in {"", "none", "-"}:
        return ""
    if key not in _OPTION_ALIASES:
        raise BallotError(f"unknown ballot option {value!r}")
    return _OPTION_ALIASES[key]


# --------------------------------------------------------------------------- branches


class BranchResolver:
    """Resolve a person's unique home branch for one motion.

    The same person may be registered at several branches but must have exactly
    one independent registry entry supplying *this motion's* home branch.  Duty
    rows serve as a fallback home branch.  A person holding two shifts still
    votes once (they are a single seat); but if those rows place them in two
    different branches and no case-specific ``branch_links`` entry pins a single
    home branch, the seat is ambiguous and the caller suspends tallying for the
    motion (``unresolved``).
    """

    def __init__(
        self,
        *,
        people: Iterable[str],
        links: Dict[str, set],
        duty_homes: Dict[str, set],
    ) -> None:
        self._people = set(people)
        self._links = links
        self._duty_homes = duty_homes

    @property
    def people(self) -> set:
        return set(self._people)

    def eligible(self, person: str) -> bool:
        return person in self._people

    def home_branch(self, person: str) -> Optional[str]:
        if person not in self._people:
            return None
        linked = self._links.get(person)
        if linked:
            # Independent registrations for this exact motion.
            if len(linked) == 1:
                return next(iter(linked))
            return None
        homes = self._duty_homes.get(person, set())
        if len(homes) == 1:
            return next(iter(homes))
        return None

    def unresolved(self) -> List[str]:
        return sorted(p for p in self._people if self.home_branch(p) is None)


def resolve_branches(
    *,
    duty_rows: Sequence[Dict[str, str]],
    locker_rows: Sequence[Dict[str, str]],
    branch_links: Sequence[Dict[str, str]],
    motion_id: str,
    motion_date: Optional[str] = None,
) -> BranchResolver:
    """Build a :class:`BranchResolver` for one motion.

    Eligible seats are the rows of the *pinned duty table* (optionally limited
    to ``motion_date``).  ``locker_rows`` are exactly that duty table's pinned
    locker table, used to map ``locker_id`` -> ``branch``.
    """
    locker_branch = {
        r.get("locker_id", ""): r.get("branch", "")
        for r in locker_rows
        if r.get("locker_id")
    }

    people = set()
    duty_homes: Dict[str, set] = defaultdict(set)

    for row in duty_rows:
        if motion_date is not None and row.get("date") not in (None, "", motion_date):
            continue
        modern = "seat_id" in row or "branch" in row
        if modern:
            person = row.get("person_id", "")
            if not person:
                continue
            people.add(person)
            branch = row.get("branch", "")
            if not branch:
                branch = locker_branch.get(row.get("locker_id", ""), "")
            if branch:
                duty_homes[person].add(branch)
        else:
            person = row.get("person_id", "")
            if not person:
                continue
            people.add(person)
            branch = locker_branch.get(row.get("locker_id", ""), "")
            if branch:
                duty_homes[person].add(branch)

    links: Dict[str, set] = defaultdict(set)
    for row in branch_links:
        row_motion = row.get("motion_id", "")
        if row_motion not in ("", "*", motion_id):
            continue
        person = row.get("person_id", "")
        branch = row.get("branch", "")
        if person and branch:
            links[person].add(branch)

    return BranchResolver(
        people=people,
        links=dict(links),
        duty_homes={k: set(v) for k, v in duty_homes.items()},
    )


# --------------------------------------------------------------------------- tally


@dataclass
class ElectionResult:
    motion_id: str
    motion_date: Optional[str]
    allow_retransfer: bool
    status: str  # "ok" | "suspended"
    suspended_reason: Optional[str]
    branch_totals: Dict[str, Dict[str, int]]
    ballots: List[Dict[str, Any]]
    unrealised: List[Dict[str, Any]]
    contest: List[str]
    unknown_people: List[str]
    unresolved_seats: List[str]

    def branch_counts(self, branch: str) -> Dict[str, int]:
        return self.branch_totals.get(
            branch, {"approve": 0, "oppose": 0, "abstain": 0, "unrealised": 0}
        )

    def approve(self, branch: str) -> int:
        return self.branch_counts(branch)["approve"]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "motion_id": self.motion_id,
            "motion_date": self.motion_date,
            "allow_retransfer": self.allow_retransfer,
            "status": self.status,
            "suspended_reason": self.suspended_reason,
            "branch_totals": self.branch_totals,
            "ballots": self.ballots,
            "unrealised": self.unrealised,
            "contest": self.contest,
            "unknown_people": self.unknown_people,
            "unresolved_seats": self.unresolved_seats,
        }


def _empty_totals() -> Dict[str, int]:
    return {"approve": 0, "oppose": 0, "abstain": 0, "unrealised": 0}


def tally_motion(
    *,
    motion: Dict[str, str],
    records: Sequence[Dict[str, str]],
    resolver: BranchResolver,
) -> ElectionResult:
    """Follow every delegation for one motion and credit final direct options.

    ``records`` are the rows of the motion's delegate/proxy registry.  Each row
    is a ``person_id`` plus exactly one of a direct ``option`` or a delegation
    ``delegate``.  Rows are deduplicated by content, so the intact and the
    "authorisation added later" copy of the same record never contest each
    other.
    """
    motion_id = motion.get("motion_id", "")
    motion_date = motion.get("date") or None
    allow_retransfer = _truthy(motion.get("allow_retransfer", ""))
    suspended_reason = None

    # Group records by originating seat.
    grouped: Dict[str, List[Dict[str, str]]] = defaultdict(list)
    seen: Dict[str, set] = defaultdict(set)
    unknown_people: set = set()
    for rec in records:
        person = rec.get("person_id", "")
        if not person:
            continue
        if not resolver.eligible(person):
            unknown_people.add(person)
            continue
        fingerprint = tuple(sorted(rec.items()))
        if fingerprint in seen[person]:
            continue  # superseding duplicate, not a dispute
        seen[person].add(fingerprint)
        grouped[person].append(rec)

    contested = sorted(p for p, recs in grouped.items() if len(recs) > 1)

    def direct_of(person: str) -> Optional[str]:
        """Return this seat's own direct option, or None if unknown."""
        recs = grouped.get(person)
        if not recs or len(recs) != 1:
            return None
        opt = _normalise_option(recs[0].get("option", ""))
        return opt or None

    def delegation_of(person: str) -> Optional[str]:
        recs = grouped.get(person)
        if not recs or len(recs) != 1:
            return None
        return recs[0].get("delegate", "") or None

    def try_follow(
        origin: str,
    ) -> Tuple[Optional[Tuple[str, str]], Optional[str], List[str]]:
        """Follow ``origin``'s chain.

        Returns ``((destination, option), None, path)`` on success or
        ``(None, reason, path)`` on failure, where ``path`` is the sequence of
        seats visited (origin first).
        """
        path: List[str] = [origin]
        current = origin
        visited = {origin}
        first_step = True
        while True:
            if current in contested:
                return None, UNREALISED_CONTESTED, path
            direct = direct_of(current)
            if direct is not None:
                return (current, direct), None, path
            delegate = delegation_of(current)
            if delegate is None:
                # No record at all, or a record that is neither direct nor a
                # delegation (an empty option/delegate).
                return None, UNREALISED_NO_CHOICE, path
            if not resolver.eligible(delegate):
                return None, UNREALISED_DELEGATE_INELIGIBLE, path
            if not first_step and not allow_retransfer:
                # The proxy reached an intermediate seat, but this motion does
                # not allow that seat's delegation to carry the proxy onward.
                return None, UNREALISED_TRANSFER_FORBIDDEN, path
            if delegate in visited:
                return None, UNREALISED_CYCLE, path
            visited.add(delegate)
            path.append(delegate)
            current = delegate
            first_step = False

    branch_totals: Dict[str, Dict[str, int]] = defaultdict(_empty_totals)
    ballots: List[Dict[str, Any]] = []
    unrealised: List[Dict[str, Any]] = []

    # Ensure every eligible branch shows up even with zero ballots.
    for person in sorted(resolver.people):
        home = resolver.home_branch(person)
        if home:
            branch_totals[home]  # touch

    for origin in sorted(resolver.people):
        home = resolver.home_branch(origin)
        outcome, reason, path = try_follow(origin)
        if home is None:
            # Suspension: cannot attribute this seat to a unique home branch.
            unrealised.append(
                {
                    "origin": origin,
                    "home_branch": None,
                    "reason": "unresolved_home_branch",
                    "path": path,
                }
            )
            continue
        if outcome is None:
            branch_totals[home]["unrealised"] += 1
            unrealised.append(
                {
                    "origin": origin,
                    "home_branch": home,
                    "reason": reason,
                    "path": path,
                }
            )
            continue
        destination, option = outcome
        branch_totals[home][option] += 1
        ballots.append(
            {
                "origin": origin,
                "home_branch": home,
                "destination": destination,
                "option": option,
                "path": path,
            }
        )

    unresolved = resolver.unresolved()
    if unresolved:
        status = "suspended"
        suspended_reason = (
            "eligible seat(s) lack a unique home branch for this motion: "
            + ", ".join(unresolved)
        )
    else:
        status = "ok"

    return ElectionResult(
        motion_id=motion_id,
        motion_date=motion_date,
        allow_retransfer=allow_retransfer,
        status=status,
        suspended_reason=suspended_reason,
        branch_totals={k: dict(v) for k, v in branch_totals.items()},
        ballots=ballots,
        unrealised=unrealised,
        contest=contested,
        unknown_people=sorted(unknown_people),
        unresolved_seats=unresolved,
    )


# --------------------------------------------------------------------------- thresholds


def book_readiness(
    election: ElectionResult,
    *,
    applicant: str,
    volume: str,
    branch_thresholds: Dict[str, int],
) -> Dict[str, Any]:
    """Return whether one volume may be issued under per-branch thresholds.

    Each branch named in ``branch_thresholds`` must independently reach its
    required number of *approve* ballots.  A suspended election blocks all
    branches.  A branch that appears in the registry but has no threshold is
    simply not constrained by that volume.
    """
    if election.status != "ok":
        return {
            "volume": volume,
            "applicant": applicant,
            "openable": False,
            "reason": election.suspended_reason,
            "branches": [],
        }

    threshold_keys = sorted(branch_thresholds, key=lambda b: (b == "", b))
    branches: List[Dict[str, Any]] = []
    openable = True
    for branch in threshold_keys:
        required = int(branch_thresholds[branch])
        have = election.approve(branch)
        ok = have >= required
        openable = openable and ok
        branches.append(
            {
                "branch": branch,
                "required_approve": required,
                "approve": have,
                "satisfied": ok,
            }
        )
    return {
        "volume": volume,
        "applicant": applicant,
        "openable": openable,
        "reason": None if openable else "a branch is below its approve threshold",
        "branches": branches,
    }


def open_volume(
    election: ElectionResult,
    *,
    applicant: str,
    volume: str,
    branch_thresholds: Dict[str, int],
) -> Dict[str, Any]:
    """Actually issue the reading once (idempotent ticket per applicant+volume).

    The caller persists the returned ticket; this function only computes the
    decision so that the same tally can drive several volumes independently.
    """
    readiness = book_readiness(
        election,
        applicant=applicant,
        volume=volume,
        branch_thresholds=branch_thresholds,
    )
    if not readiness["openable"]:
        return {"issued": False, **readiness}
    return {
        "issued": True,
        "ticket": {
            "volume": volume,
            "applicant": applicant,
            "motion_id": election.motion_id,
        },
        **readiness,
    }
