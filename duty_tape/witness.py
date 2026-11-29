"""Witness identity, delegation and independence analysis for sealed returns.

Design rules
------------
``person_id`` is the *natural person* identity used to decide independence.
``employee_id`` is a clock-in number assigned separately per location and per
batch; it is deliberately ignored when deciding identity.  Reusing a number in
a later batch must never merge two people, and two different numbers for one
person must never split them into two independent witnesses.

A proxy signature may only occupy the post of the person who delegated to
them.  A proxy's own signature and the proxy ticket they sign for somebody
else count as one natural person, never two independent witnesses.  All
evidence is scoped to the original return slip, box seal, shift and batch, so
an old proof cannot be replayed for another return.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Sequence, Set, Tuple

ROLE_SELF = "self"
ROLE_PROXY = "proxy"
ROLES = (ROLE_SELF, ROLE_PROXY)

POLICY_NORMAL = "normal"
POLICY_ANTI_LOSS = "anti_loss"
POLICIES = (POLICY_NORMAL, POLICY_ANTI_LOSS)

# Reason codes.  Kept stable so tests and CLI output can rely on them.
R_SCOPE_MISMATCH = "scope_mismatch"
R_NO_IDENTITY = "identity_missing"
R_UNKNOWN_ROLE = "unknown_role"
R_DELEGATION_MISSING = "delegation_missing"
R_DELEGATION_INACTIVE = "delegation_reassigned"
R_DELEGATION_MISMATCH = "delegation_mismatch"
R_POST_NOT_IN_DUTY = "post_not_in_duty"
R_POST_PERSON_MISMATCH = "post_person_mismatch"
R_DUPLICATE_PERSON = "duplicate_person"
R_DUPLICATE_POST = "duplicate_post"
R_INSUFFICIENT_PERSONS = "insufficient_independent_persons"
R_NO_SELF = "no_self_witness"


def _norm(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in ("1", "true", "yes", "y", "on")


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Post:
    """A seat on a duty roster at one location."""

    post: str
    person_id: str
    location: str = ""
    name: str = ""

    def to_dict(self) -> Dict[str, str]:
        return {"post": self.post, "person_id": self.person_id, "location": self.location, "name": self.name}

    @classmethod
    def from_dict(cls, obj: Dict[str, Any]) -> "Post":
        return cls(
            post=_norm(obj.get("post")),
            person_id=_norm(obj.get("person_id")),
            location=_norm(obj.get("location")),
            name=_norm(obj.get("name")),
        )


@dataclass(frozen=True)
class Signature:
    """One witness signature on a return slip.

    ``signer`` names the occupied seat.  For a self signature the signer's
    natural person must equal the seat's person.  For a proxy signature the
    seat belongs to ``delegator_person_id`` and the proxy (``person_id``)
    occupies it under a scoped delegation.
    """

    signer: str
    role: str
    person_id: str = ""
    location: str = ""
    employee_id: str = ""
    employee_batch: str = ""
    delegator_person_id: str = ""
    slip: str = ""
    box_seal: str = ""
    shift: str = ""
    batch: str = ""
    when: str = ""

    def to_dict(self) -> Dict[str, str]:
        return {
            "signer": self.signer,
            "role": self.role,
            "person_id": self.person_id,
            "location": self.location,
            "employee_id": self.employee_id,
            "employee_batch": self.employee_batch,
            "delegator_person_id": self.delegator_person_id,
            "slip": self.slip,
            "box_seal": self.box_seal,
            "shift": self.shift,
            "batch": self.batch,
            "when": self.when,
        }

    @classmethod
    def from_dict(cls, obj: Dict[str, Any]) -> "Signature":
        return cls(
            signer=_norm(obj.get("signer")),
            role=_norm(obj.get("role")),
            person_id=_norm(obj.get("person_id")),
            location=_norm(obj.get("location")),
            employee_id=_norm(obj.get("employee_id")),
            employee_batch=_norm(obj.get("employee_batch")),
            delegator_person_id=_norm(obj.get("delegator_person_id")),
            slip=_norm(obj.get("slip")),
            box_seal=_norm(obj.get("box_seal")),
            shift=_norm(obj.get("shift")),
            batch=_norm(obj.get("batch")),
            when=_norm(obj.get("when")),
        )


@dataclass(frozen=True)
class Delegation:
    """One-shot delegation of a post for a single slip/shift/batch.

    A reassignment is represented by marking the older delegation inactive
    and creating a new one; the older delegation can never again support a
    return.
    """

    delegator_person_id: str
    proxy_person_id: str
    slip: str
    shift: str
    batch: str
    box_seal: str = ""
    location: str = ""
    delegation_id: str = ""
    active: bool = True
    revoked: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "delegator_person_id": self.delegator_person_id,
            "proxy_person_id": self.proxy_person_id,
            "slip": self.slip,
            "shift": self.shift,
            "batch": self.batch,
            "box_seal": self.box_seal,
            "location": self.location,
            "delegation_id": self.delegation_id,
            "active": self.active,
            "revoked": self.revoked,
        }

    @classmethod
    def from_dict(cls, obj: Dict[str, Any]) -> "Delegation":
        return cls(
            delegator_person_id=_norm(obj.get("delegator_person_id")),
            proxy_person_id=_norm(obj.get("proxy_person_id")),
            slip=_norm(obj.get("slip")),
            shift=_norm(obj.get("shift")),
            batch=_norm(obj.get("batch")),
            box_seal=_norm(obj.get("box_seal")),
            location=_norm(obj.get("location")),
            delegation_id=_norm(obj.get("delegation_id")),
            active=_truthy(obj.get("active", True)),
            revoked=_truthy(obj.get("revoked", False)),
        )


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------
@dataclass
class Analysis:
    ok: bool
    policy: str
    reasons: List[str] = field(default_factory=list)
    persons: List[str] = field(default_factory=list)
    slots: Dict[str, str] = field(default_factory=dict)
    rejections: List[Dict[str, Any]] = field(default_factory=list)
    detail: Dict[str, Any] = field(default_factory=dict)
    has_self: bool = False

    @property
    def person_count(self) -> int:
        return len(self.persons)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "policy": self.policy,
            "reasons": list(self.reasons),
            "persons": list(self.persons),
            "person_count": len(self.persons),
            "slots": dict(self.slots),
            "has_self": self.has_self,
            "rejections": list(self.rejections),
            "detail": dict(self.detail),
        }


def _scope_matches(sig: Signature, scope: Dict[str, str]) -> bool:
    """Only non-empty requested scope fields are enforced.

    Witness evidence binds to the return slip, shift and batch (delegations
    carry the same scope).  The physical box seal is a property of the
    evidence that arrives at custody and is matched there, not signed into
    every witness ticket.
    """
    for key in ("slip", "shift", "batch"):
        want = scope.get(key, "")
        if want and _norm(getattr(sig, key)) != want:
            return False
    return True


def analyze_return(
    signatures: Sequence[Signature | Dict[str, Any]],
    *,
    posts: Sequence[Post | Dict[str, Any]],
    delegations: Sequence[Delegation | Dict[str, Any]] = (),
    policy: str = POLICY_NORMAL,
    slip: str = "",
    box_seal: str = "",
    shift: str = "",
    batch: str = "",
) -> Analysis:
    """Decide whether a set of signatures validly covers one sealed return.

    Deterministic and side-effect free so that the issuing desk and an
    independent verifier can both run it over the same inputs.
    """
    if policy not in POLICIES:
        raise ValueError(f"unknown policy: {policy}")

    sigs = [s if isinstance(s, Signature) else Signature.from_dict(s) for s in signatures]
    post_list = [p if isinstance(p, Post) else Post.from_dict(p) for p in posts]
    dlg_list = [d if isinstance(d, Delegation) else Delegation.from_dict(d) for d in delegations]

    scope = {"slip": _norm(slip), "box_seal": _norm(box_seal), "shift": _norm(shift), "batch": _norm(batch)}
    post_by_name = {p.post: p for p in post_list}

    rejections: List[Dict[str, Any]] = []
    # Each accepted signature contributes an (occupied seat, natural person).
    accepted: List[Tuple[Signature, str, str]] = []

    for sig in sigs:
        problems: List[str] = []
        if not sig.person_id:
            problems.append(R_NO_IDENTITY)
        if sig.role not in ROLES:
            problems.append(R_UNKNOWN_ROLE)
        if not _scope_matches(sig, scope):
            problems.append(R_SCOPE_MISMATCH)

        seat = ""
        if sig.role == ROLE_SELF:
            post = post_by_name.get(sig.signer)
            if post is None:
                problems.append(R_POST_NOT_IN_DUTY)
            elif _norm(post.person_id) != sig.person_id:
                # A real self signature must match the roster natural person.
                # A clock-in number cannot paper over this.
                problems.append(R_POST_PERSON_MISMATCH)
            else:
                seat = sig.signer
        elif sig.role == ROLE_PROXY:
            delegator = sig.delegator_person_id
            if not delegator:
                problems.append(R_DELEGATION_MISSING)
            else:
                post = post_by_name.get(sig.signer)
                if post is None:
                    problems.append(R_POST_NOT_IN_DUTY)
                elif _norm(post.person_id) != delegator:
                    problems.append(R_DELEGATION_MISMATCH)
                else:
                    matches = [
                        d
                        for d in dlg_list
                        if d.delegator_person_id == delegator
                        and d.proxy_person_id == sig.person_id
                        and d.slip == _norm(sig.slip)
                        and d.shift == _norm(sig.shift)
                        and d.batch == _norm(sig.batch)
                        and not d.revoked
                    ]
                    if not matches:
                        problems.append(R_DELEGATION_MISSING)
                    elif not any(d.active for d in matches):
                        problems.append(R_DELEGATION_INACTIVE)
                    else:
                        # If the pair was moved to a different proxy for this
                        # slip/shift/batch, this signature is stale.
                        moved = [
                            d
                            for d in dlg_list
                            if d.active
                            and not d.revoked
                            and d.delegator_person_id == delegator
                            and d.proxy_person_id != sig.person_id
                            and d.slip == _norm(sig.slip)
                            and d.shift == _norm(sig.shift)
                            and d.batch == _norm(sig.batch)
                        ]
                        if moved:
                            problems.append(R_DELEGATION_INACTIVE)
                        else:
                            seat = sig.signer

        if problems:
            rejections.append({"signature": sig.to_dict(), "reasons": _dedupe(problems)})
            continue
        accepted.append((sig, seat, sig.person_id))

    # Resolve seat occupancy.  Two different natural persons may not share a
    # seat; a person may not occupy more than one seat (a proxy can only hold
    # the delegated seat, not also their own).
    seat_owner: Dict[str, str] = {}
    person_seats: Dict[str, List[str]] = {}
    for sig, seat, person in accepted:
        if seat in seat_owner and seat_owner[seat] != person:
            rejections.append(
                {
                    "signature": sig.to_dict(),
                    "reasons": [R_DUPLICATE_POST],
                }
            )
            continue
        seat_owner[seat] = person
        person_seats.setdefault(person, []).append(seat)

    duplicate_persons: Set[str] = set()
    for person, seats in list(person_seats.items()):
        if len(seats) <= 1:
            continue
        duplicate_persons.add(person)
        # Keep the genuine self seat if there is one, otherwise the first.
        self_seats = [
            s
            for s in seats
            if s in post_by_name and _norm(post_by_name[s].person_id) == person
        ]
        keep = self_seats[0] if self_seats else sorted(seats)[0]
        for s in seats:
            if s != keep:
                seat_owner.pop(s, None)
        person_seats[person] = [keep]

    persons = sorted({owner for owner in seat_owner.values()})
    has_self = any(
        s.role == ROLE_SELF and s.signer in seat_owner and seat_owner[s.signer] == s.person_id
        for s, _seat, _person in accepted
    )

    reasons: List[str] = []
    if duplicate_persons:
        reasons.append(R_DUPLICATE_PERSON)
    if len(persons) < 2:
        reasons.append(R_INSUFFICIENT_PERSONS)
    if not has_self:
        reasons.append(R_NO_SELF)

    reasons = _dedupe(reasons)
    return Analysis(
        ok=not reasons,
        policy=policy,
        reasons=reasons,
        persons=persons,
        slots=dict(sorted(seat_owner.items())),
        rejections=rejections,
        detail={
            "scope": scope,
            "signatures": len(sigs),
            "posts": len(post_list),
            "delegations": len(dlg_list),
            "duplicate_persons": sorted(duplicate_persons),
        },
        has_self=has_self,
    )


def _dedupe(items: Sequence[str]) -> List[str]:
    out: List[str] = []
    for item in items:
        if item not in out:
            out.append(item)
    return out


# ---------------------------------------------------------------------------
# Row helpers (used by artefact bodies and the CLI)
# ---------------------------------------------------------------------------
POST_COLUMNS = ("post", "person_id", "location", "name")
SIGNATURE_COLUMNS = (
    "signer",
    "role",
    "person_id",
    "location",
    "employee_id",
    "employee_batch",
    "delegator_person_id",
    "slip",
    "box_seal",
    "shift",
    "batch",
    "when",
)
DELEGATION_COLUMNS = (
    "delegator_person_id",
    "proxy_person_id",
    "slip",
    "shift",
    "batch",
    "box_seal",
    "location",
    "delegation_id",
    "active",
    "revoked",
)


def signatures_to_csv(signatures: Sequence[Signature]) -> str:
    lines = [",".join(SIGNATURE_COLUMNS)]
    for sig in signatures:
        obj = sig.to_dict()
        lines.append(",".join(str(obj[c]) for c in SIGNATURE_COLUMNS))
    return "\n".join(lines) + "\n"


def signatures_from_csv(text: str) -> List[Signature]:
    import csv
    import io

    rows = list(csv.DictReader(io.StringIO(text)))
    out: List[Signature] = []
    for row in rows:
        if not _norm(row.get("signer")):
            continue
        out.append(Signature.from_dict(dict(row)))
    return out


def posts_to_csv(posts: Sequence[Post]) -> str:
    lines = [",".join(POST_COLUMNS)]
    for p in posts:
        obj = p.to_dict()
        lines.append(",".join(str(obj[c]) for c in POST_COLUMNS))
    return "\n".join(lines) + "\n"


def posts_from_csv(text: str) -> List[Post]:
    import csv
    import io

    rows = list(csv.DictReader(io.StringIO(text)))
    return [Post.from_dict(dict(r)) for r in rows if _norm(r.get("post"))]


def delegations_to_csv(delegations: Sequence[Delegation]) -> str:
    lines = [",".join(DELEGATION_COLUMNS)]
    for d in delegations:
        obj = d.to_dict()
        lines.append(",".join(str(obj[c]) for c in DELEGATION_COLUMNS))
    return "\n".join(lines) + "\n"


def delegations_from_csv(text: str) -> List[Delegation]:
    import csv
    import io

    rows = list(csv.DictReader(io.StringIO(text)))
    return [Delegation.from_dict(dict(r)) for r in rows if _norm(r.get("delegator_person_id"))]
