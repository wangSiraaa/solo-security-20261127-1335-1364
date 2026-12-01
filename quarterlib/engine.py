"""Core arbitration engine for the quarterly archive-reading arrangement.

Domain mapping
--------------
An 档主 (archive owner) entrusts exactly one 试阅稿 (manuscript) per quarter and
a 保管席 (custody seat) accepts at most one manuscript, so the quarterly problem
is a one-to-one matching between equal-sized sets of owners and seats.

Both sides seal strict, complete preference orderings over the other side.
A proposed pairing survives only if every preference document relied upon is
admissible evidence under the cooperative's long-standing evidence rules:

* witnessed before the quarterly deadline;
* signed/acknowledged by the subject itself;
* ranking every object of the other side exactly once (strict total order);
* belonging to this quarter (past-quarter single-manuscript reviews keep using
  their original intake channel and cannot enter a new quarterly case);
* replacements must name the document they supersede.  If one subject leaves
  two terminal documents with no way to decide which is effective, the case is
  suspended pending supplementary evidence.

An 异议 (objection) is exactly a blocking pair: owner ``o`` and seat ``s`` are
not paired together, yet each strictly prefers the other over its current
partner, judged solely from the sealed seasonal preferences.  A full matching
with no blocking pair is stable.

The receiving library adds same-day cabinet constraints (which seats may open
for which manuscripts).  Constraints restrict physical placement only: they can
never erase a party's right to object under the original sealed preferences.
Among all stable full matchings satisfying the cabinet constraints, the
library signs the lexicographically smallest one, where the key is the seat
sequence obtained by ordering the matched seats by owner number.

If no signable full matching exists, the case is held in isolation and no
partial set of key plates may ever be released.
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from itertools import permutations
from typing import Optional

# Report statuses (machine-readable constants).
SUSPENDED_EVIDENCE = "suspended-evidence"
REJECTED_NOT_PERFECT = "rejected-not-perfect"
REJECTED_OBJECTIONS = "rejected-objections"
HELD_NO_FEASIBLE = "held-no-feasible"
SIGNED = "signed"

# Plate lifecycle.
PLATE_HELD = "held"
PLATE_EXCHANGED = "exchanged"
PLATE_RECLAIMED = "reclaimed"


@dataclass(frozen=True)
class PrefDoc:
    """One sealed preference document (an envelope taken into the case file)."""

    doc_id: str
    season: str
    subject: str
    subject_kind: str  # "owner" or "seat"
    ranking: tuple[str, ...]
    witnessed: bool
    signed: bool
    witnessed_at: Optional[str]
    deadline: str
    supersedes: Optional[str] = None
    supersedes_extra: tuple[str, ...] = ()


@dataclass
class Objection:
    """A valid blocking-pair objection with the two documents it rests on."""

    owner: str
    seat: str
    owner_doc_id: str
    seat_doc_id: str
    owner_current: str
    seat_current: str
    basis: str = "sealed-seasonal-preferences"


@dataclass
class Plate:
    """A physical cabinet plate/key token issued for one signed pairing."""

    plate_id: str
    owner: str
    seat: str
    status: str = PLATE_HELD
    exchange_of: Optional[str] = None
    source_sheet: Optional[str] = None


@dataclass
class Case:
    """A quarterly arrangement case: parties, sealed docs, proposal, constraints."""

    case_id: str
    season: str
    owners: tuple[str, ...]
    seats: tuple[str, ...]
    deadline: str
    docs: list[PrefDoc] = field(default_factory=list)
    proposed: Optional[dict[str, str]] = None  # owner -> seat
    cabinet: dict[str, tuple[str, ...]] = field(default_factory=dict)  # seat -> allowed owners
    plates: dict[str, Plate] = field(default_factory=dict)


@dataclass
class ArbitrationReport:
    case_id: str
    season: str
    status: str
    is_perfect: Optional[bool] = None
    defects: dict[str, list[str]] = field(default_factory=dict)
    effective_docs: dict[str, str] = field(default_factory=dict)
    objections: list[Objection] = field(default_factory=list)
    stable_matchings: list[dict[str, str]] = field(default_factory=list)
    feasible_matchings: list[dict[str, str]] = field(default_factory=list)
    chosen: Optional[dict[str, str]] = None
    lex_key: Optional[list[int]] = None
    note: str = ""

    def to_dict(self) -> dict:
        data = asdict(self)
        data["objections"] = [asdict(o) for o in self.objections]
        return data


# --------------------------------------------------------------------------- #
# Evidence handling
# --------------------------------------------------------------------------- #
def _formal_defects(doc: PrefDoc, case: Case) -> list[str]:
    """Check the long-standing evidence requirements for one document."""
    reasons: list[str] = []
    if doc.season != case.season:
        reasons.append(
            f"foreign-season:{doc.season} (past-quarter manuscripts must use "
            "their original intake channel)"
        )
    if not doc.witnessed:
        reasons.append("not-witnessed")
    if not doc.signed:
        reasons.append("not-signed-by-subject")
    if doc.witnessed and doc.witnessed_at is not None and doc.witnessed_at > doc.deadline:
        reasons.append(f"witnessed-after-deadline:{doc.witnessed_at}>{doc.deadline}")
    expected = case.seats if doc.subject_kind == "owner" else case.owners
    if sorted(doc.ranking) != sorted(expected) or len(set(doc.ranking)) != len(doc.ranking):
        reasons.append("ranking-not-strict-complete-permutation")
    known = {d.doc_id: d for d in case.docs}
    targets = ([doc.supersedes] if doc.supersedes is not None else [])
    targets.extend(doc.supersedes_extra)
    for target in targets:
        if target not in known:
            reasons.append(f"dangling-supersession:{target}")
        elif known[target].subject != doc.subject:
            reasons.append(f"cross-subject-supersession:{target}")
    return reasons


def resolve_effective_documents(case: Case) -> tuple[dict[str, PrefDoc], dict[str, list[str]]]:
    """Return the one effective PrefDoc per subject, or defects causing suspension.

    Replacement rules: a valid document naming a predecessor supersedes it.
    Invalid documents cannot supersede anything.  Terminal documents are those
    not superseded by any *valid* document.  Two undecidable terminals for the
    same subject suspend the case; zero terminals (e.g. a replacement cycle) do
    the same.
    """
    defects: dict[str, list[str]] = {}
    subjects = [(o, "owner") for o in case.owners] + [(s, "seat") for s in case.seats]
    by_subject: dict[str, list[PrefDoc]] = {s: [] for s, _ in subjects}

    for doc in case.docs:
        if doc.subject not in by_subject:
            defects.setdefault(doc.subject, []).append("unknown-subject")
            continue
        problems = _formal_defects(doc, case)
        if problems:
            defects.setdefault(doc.subject, []).extend(
                f"{doc.doc_id}:{p}" for p in problems
            )
        else:
            by_subject[doc.subject].append(doc)

    effective: dict[str, PrefDoc] = {}
    for subject, _kind in subjects:
        valid = by_subject.get(subject, [])
        if not valid:
            defects.setdefault(subject, []).append("no-admissible-document")
            continue
        # A terminal document is one not superseded by another *valid* peer.
        def is_superseded(d: PrefDoc) -> bool:
            for x in valid:
                refs = ([x.supersedes] if x.supersedes is not None else [])
                refs.extend(x.supersedes_extra)
                if d.doc_id in refs:
                    return True
            return False

        terminals = [d for d in valid if not is_superseded(d)]
        if len(terminals) == 1:
            effective[subject] = terminals[0]
        elif len(terminals) == 0:
            defects.setdefault(subject, []).append(
                "no-terminal-document:replacement-cycle-or-chain"
            )
        else:
            defects.setdefault(subject, []).append(
                "ambiguous-terminal-documents:" + ",".join(
                    sorted(d.doc_id for d in terminals)
                )
            )
    return effective, defects


# --------------------------------------------------------------------------- #
# Matching primitives
# --------------------------------------------------------------------------- #
def is_perfect_matching(sheet: Optional[dict[str, str]], case: Case) -> bool:
    if not sheet:
        return False
    if set(sheet.keys()) != set(case.owners):
        return False
    if set(sheet.values()) != set(case.seats):
        return False
    return len(sheet) == len(case.owners) == len(case.seats)


def _rank_maps(effective: dict[str, PrefDoc]) -> tuple[dict, dict]:
    owner_pref: dict[str, dict[str, int]] = {}
    seat_pref: dict[str, dict[str, int]] = {}
    for subject, doc in effective.items():
        ranks = {item: idx for idx, item in enumerate(doc.ranking)}
        if doc.subject_kind == "owner":
            owner_pref[subject] = ranks
        else:
            seat_pref[subject] = ranks
    return owner_pref, seat_pref


def find_objections(sheet: dict[str, str], case: Case,
                    effective: dict[str, PrefDoc]) -> list[Objection]:
    """Enumerate every blocking pair, citing the two current-season documents."""
    owner_pref, seat_pref = _rank_maps(effective)
    out: list[Objection] = []
    for owner in case.owners:
        current_seat = sheet[owner]
        for seat in case.seats:
            if seat == current_seat:
                continue
            matched_owner = next(o for o, s in sheet.items() if s == seat)
            if (owner_pref[owner][seat] < owner_pref[owner][current_seat]
                    and seat_pref[seat][owner] < seat_pref[seat][matched_owner]):
                out.append(Objection(
                    owner=owner,
                    seat=seat,
                    owner_doc_id=effective[owner].doc_id,
                    seat_doc_id=effective[seat].doc_id,
                    owner_current=current_seat,
                    seat_current=matched_owner,
                ))
    return out


def _satisfies_cabinet(sheet: dict[str, str], case: Case) -> bool:
    for seat, allowed in case.cabinet.items():
        holder = next(o for o, s in sheet.items() if s == seat)
        if holder not in allowed:
            return False
    return True


def _lex_key(sheet: dict[str, str], case: Case) -> tuple[int, ...]:
    seat_index = {s: i for i, s in enumerate(case.seats)}
    return tuple(seat_index[sheet[o]] for o in case.owners)


def enumerate_stable_matchings(case: Case, effective: dict[str, PrefDoc]):
    """All stable full matchings (blocking-pair free), ordered lexicographically."""
    owner_pref, seat_pref = _rank_maps(effective)
    stable: list[tuple[tuple[int, ...], dict[str, str]]] = []
    for perm in permutations(case.seats):
        sheet = {owner: seat for owner, seat in zip(case.owners, perm)}
        blocked = False
        for owner in case.owners:
            current_seat = sheet[owner]
            for seat in case.seats:
                if seat == current_seat:
                    continue
                matched_owner = next(o for o, s in sheet.items() if s == seat)
                if (owner_pref[owner][seat] < owner_pref[owner][current_seat]
                        and seat_pref[seat][owner]
                        < seat_pref[seat][matched_owner]):
                    blocked = True
                    break
            if blocked:
                break
        if not blocked:
            stable.append((_lex_key(sheet, case), sheet))
    stable.sort(key=lambda pair: pair[0])
    return stable


# --------------------------------------------------------------------------- #
# Full arbitration
# --------------------------------------------------------------------------- #
def arbitrate(case: Case) -> ArbitrationReport:
    """Run the complete adjudication required by the problem statement."""
    report = ArbitrationReport(case_id=case.case_id, season=case.season,
                               status=SUSPENDED_EVIDENCE)
    effective, defects = resolve_effective_documents(case)
    report.effective_docs = {s: d.doc_id for s, d in effective.items()}
    report.defects = defects
    if defects:
        report.note = ("Evidence incomplete or ambiguous; case isolated pending "
                       "supplementary proof. No plates are issued.")
        return report

    perfect = is_perfect_matching(case.proposed, case)
    report.is_perfect = perfect
    if not perfect:
        report.status = REJECTED_NOT_PERFECT
        report.note = ("Proposed sheet is not a one-to-one full matching; "
                       "half-key release is forbidden.")
        # Still compute the season's stable matchings so the library knows the
        # full solution space even when the proposal itself is malformed.
        stable = enumerate_stable_matchings(case, effective)
        report.stable_matchings = [s for _, s in stable]
        report.feasible_matchings = [
            s for _, s in stable if _satisfies_cabinet(s, case)
        ]
        return report

    objections = find_objections(case.proposed, case, effective)
    report.objections = objections

    stable = enumerate_stable_matchings(case, effective)
    report.stable_matchings = [s for _, s in stable]
    feasible = [(key, s) for key, s in stable if _satisfies_cabinet(s, case)]
    report.feasible_matchings = [s for _, s in feasible]

    if not feasible:
        # No signable sheet exists at all: isolation wins over the proposal's
        # own rejection, while every objection remains recorded above.
        report.status = HELD_NO_FEASIBLE
        report.chosen = None
        report.lex_key = None
        suffix = (" The proposal also carries valid objections."
                  if objections else "")
        report.note = (
            "No stable full matching satisfies today's cabinet constraints; "
            "case held in isolation, no partial key plates released. Cabinet "
            "limits placement only and does not remove objection standing."
            + suffix
        )
        return report

    if objections:
        report.status = REJECTED_OBJECTIONS
        report.note = (
            "The proposed sheet is rejected on its blocking-pair objections; "
            "no plate is signed for it. feasible_matchings lists the "
            "objection-free stable full sheets the cabinet could sign instead."
        )
        return report

    key, chosen = feasible[0]
    report.chosen = chosen
    report.lex_key = list(key)
    report.status = SIGNED
    report.note = (
        "Lexicographically smallest stable full matching under cabinet "
        "constraints; all plates may be signed in one pass."
    )
    return report


# --------------------------------------------------------------------------- #
# Plate registry operations
# --------------------------------------------------------------------------- #
def issue_plates(case: Case, sheet: dict[str, str], tag: str) -> dict[str, Plate]:
    """Issue one plate per pairing; any previously held plates are reclaimed."""
    for plate in case.plates.values():
        if plate.status == PLATE_HELD:
            plate.status = PLATE_RECLAIMED
    new_plates: dict[str, Plate] = {}
    for idx, owner in enumerate(case.owners):
        plate_id = f"{case.case_id}-{tag}-P{idx + 1}"
        plate = Plate(plate_id=plate_id, owner=owner, seat=sheet[owner],
                      status=PLATE_HELD, source_sheet=tag)
        case.plates[plate_id] = plate
        new_plates[plate_id] = plate
    return new_plates


def exchange_plate(case: Case, old_plate_id: str, new_seat: str,
                   tag: str) -> Plate:
    """Record a cabinet-plate exchange, chaining it to the reclaimed token."""
    old = case.plates[old_plate_id]
    old.status = PLATE_EXCHANGED
    new_id = f"{case.case_id}-{tag}-X-{old.owner}"
    plate = Plate(plate_id=new_id, owner=old.owner, seat=new_seat,
                  status=PLATE_HELD, exchange_of=old_plate_id,
                  source_sheet=tag)
    case.plates[new_id] = plate
    return plate
