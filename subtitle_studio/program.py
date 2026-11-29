from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .canonical import canonical_hash


@dataclass(frozen=True)
class Commission:
    """What a program must actually deliver, decided when the ticket is sold.

    ``must_be_whole`` positions must render as ``committed`` whole glyphs.
    A substitution is legal only at a position explicitly listed as permitted;
    otherwise the program cannot back a legal ticket.
    """

    must_be_whole_chars: frozenset[str] = frozenset()
    must_be_whole_positions: frozenset[int] = frozenset()
    allowed_substitution_chars: frozenset[str] = frozenset()
    allowed_substitution_positions: frozenset[int] = frozenset()

    def to_dict(self) -> dict[str, Any]:
        return {
            "must_be_whole_chars": sorted(self.must_be_whole_chars),
            "must_be_whole_positions": sorted(self.must_be_whole_positions),
            "allowed_substitution_chars": sorted(self.allowed_substitution_chars),
            "allowed_substitution_positions": sorted(self.allowed_substitution_positions),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "Commission":
        if raw is None:
            return cls()
        if not isinstance(raw, dict):
            raise TypeError("commission must be an object")
        return cls(
            must_be_whole_chars=frozenset(raw.get("must_be_whole_chars", ())),
            must_be_whole_positions=frozenset(int(p) for p in raw.get("must_be_whole_positions", ())),
            allowed_substitution_chars=frozenset(raw.get("allowed_substitution_chars", ())),
            allowed_substitution_positions=frozenset(
                int(p) for p in raw.get("allowed_substitution_positions", ())
            ),
        )


def _evaluate_legality(
    commission: Commission, glyphs: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Return one violation per position whose finished glyph breaks the deal."""

    violations: list[dict[str, Any]] = []
    for glyph in glyphs:
        index = int(glyph["index"])
        char = glyph["requested_char"]
        outcome = glyph["outcome"]
        if outcome == "committed":
            continue
        must_whole = char in commission.must_be_whole_chars or index in commission.must_be_whole_positions
        permitted = (
            char in commission.allowed_substitution_chars
            or index in commission.allowed_substitution_positions
        )
        if must_whole:
            violations.append(
                {
                    "index": index,
                    "char": char,
                    "rendered": glyph.get("rendered_char"),
                    "reason": "required_whole_substituted",
                }
            )
        elif not permitted:
            violations.append(
                {
                    "index": index,
                    "char": char,
                    "rendered": glyph.get("rendered_char"),
                    "reason": "substitution_not_permitted",
                }
            )
    return violations


@dataclass(frozen=True)
class ProgramProof:
    """The exact locked revision, profile, finished page, and glyph decisions.

    It is the only thing the issuing desk will certify to a venue.  Anything
    that is not in here cannot be promised at showtime.
    """

    program_id: str
    package_id: str
    package_hash: str
    admission_id: str
    lock_id: str
    profile: dict[str, Any]
    commission: dict[str, Any]
    playable: bool
    violations: list[dict[str, Any]]
    glyphs: list[dict[str, Any]]
    page: dict[str, Any]
    promise: str | None = None
    condition_decisions: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "program_id": self.program_id,
            "package_id": self.package_id,
            "package_hash": self.package_hash,
            "admission_id": self.admission_id,
            "lock_id": self.lock_id,
            "profile": self.profile,
            "commission": self.commission,
            "playable": self.playable,
            "violations": self.violations,
            "glyphs": self.glyphs,
            "page": self.page,
            "promise": self.promise,
            "condition_decisions": self.condition_decisions,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ProgramProof":
        """Re-derive legality from the recorded glyph decisions.

        An imported program is untrusted: we never take its ``playable`` flag
        at face value, we recompute it against the recorded commission.
        """

        if not isinstance(raw, dict):
            raise TypeError("program proof must be an object")
        for key in ("package_id", "package_hash", "admission_id", "lock_id", "profile", "glyphs", "page"):
            if key not in raw:
                raise ValueError(f"program proof is missing {key!r}")
        commission = Commission.from_dict(raw.get("commission"))
        glyphs = list(raw["glyphs"])
        violations = _evaluate_legality(commission, glyphs)
        program_id = raw.get("program_id") or program_id_for(raw["lock_id"], commission)
        return cls(
            program_id=program_id,
            package_id=raw["package_id"],
            package_hash=raw["package_hash"],
            admission_id=raw["admission_id"],
            lock_id=raw["lock_id"],
            profile=raw["profile"],
            commission=commission.to_dict(),
            playable=not violations,
            violations=violations,
            glyphs=glyphs,
            page=raw["page"],
            promise=raw.get("promise"),
            condition_decisions=list(raw.get("condition_decisions", [])),
        )


def program_id_for(lock_id: str, commission: Commission) -> str:
    return "prog_" + canonical_hash({"lock_id": lock_id, "commission": commission.to_dict()})[:20]


def build_program_proof(
    lock: dict[str, Any],
    commission: Commission | None = None,
) -> ProgramProof:
    """Certify one locked page as a portable program proof."""

    commission = commission or Commission()
    glyphs = [
        {
            "index": g["index"],
            "requested_char": g["requested_char"],
            "rendered_char": g["rendered_char"],
            "outcome": g["outcome"],
            "promised_whole": g["promised_whole"],
        }
        for g in lock["glyph_results"]
    ]
    violations = _evaluate_legality(commission, glyphs)
    canvas = lock["canvas"]
    page = {
        "width": canvas["width"],
        "height": canvas["height"],
        "matrix": canvas["matrix"],
        "ascii": canvas["ascii"],
        "unicode": canvas["unicode"],
        "filled_cells": canvas["filled_cells"],
    }
    return ProgramProof(
        program_id=program_id_for(lock["lock_id"], commission),
        package_id=lock["package_id"],
        package_hash=lock["package_hash"],
        admission_id=lock["admission_id"],
        lock_id=lock["lock_id"],
        profile={
            "text": lock["profile"]["text"],
            "font_size": lock["profile"]["font_size"],
            "line_width": lock["profile"]["line_width"],
            "mode": lock["profile"]["mode"],
        },
        commission=commission.to_dict(),
        playable=not violations,
        violations=violations,
        glyphs=glyphs,
        page=page,
        promise=lock.get("promise"),
        condition_decisions=list(lock.get("condition_decisions", [])),
    )
