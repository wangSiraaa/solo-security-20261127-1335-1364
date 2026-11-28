"""Independent cargo-loading desk.

The desk receives the two fictional cargo positions and the permitted
waterline after the water-tank identification phase has produced an ambiguity
set.  It must not assume which remaining assembly is physical.  Candidate
plans are proposed without hydrostatics; the station evaluates every candidate
against every still-possible assembly and returns signed robust/failed
receipts.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from .fixture import Fixture
from .loading import LoadingPlan, TrimBallast
from .rationals import frac


@dataclass(frozen=True)
class CargoBrief:
    cargo_mass: Fraction
    cargo_x: Fraction
    cargo_z: Fraction
    allowed_waterline: Fraction


def parse_brief(payload: dict) -> CargoBrief:
    return CargoBrief(
        cargo_mass=frac(payload["cargo_mass"]),
        cargo_x=frac(payload["cargo_x"]),
        cargo_z=frac(payload["cargo_z"]),
        allowed_waterline=frac(payload["allowed_waterline"]),
    )


def candidate_plans(brief: CargoBrief) -> list[LoadingPlan]:
    """Enumerate a deliberately small, fully rational loading kit."""
    plans = [
        LoadingPlan(
            plan_id="no-trim",
            cargo_mass=brief.cargo_mass,
            cargo_x=brief.cargo_x,
            cargo_z=brief.cargo_z,
        )
    ]
    kit = (
        TrimBallast(
            kit_item="trim-1",
            x=Fraction(-1),
            z=Fraction(0),
            mass=Fraction(1),
        ),
        TrimBallast(
            kit_item="trim-2",
            x=Fraction(-1),
            z=Fraction(0),
            mass=Fraction(2),
        ),
    )
    for trim in kit:
        plans.append(
            LoadingPlan(
                plan_id=f"with-{trim.kit_item}",
                cargo_mass=brief.cargo_mass,
                cargo_x=brief.cargo_x,
                cargo_z=brief.cargo_z,
                trim=trim,
            )
        )
    return plans


def seek_robust_commitments(
    fixture: Fixture,
    session_id: str,
    ambiguity_set: tuple[str, ...],
    brief: CargoBrief,
) -> list[dict]:
    """Return only signed evaluations that pass for every possible assembly."""
    commitments: list[dict] = []
    for plan in candidate_plans(brief):
        receipt = fixture.evaluate_plan(
            session_id=session_id,
            plan=plan,
            candidate_ids=ambiguity_set,
            allowed_waterline=str(brief.allowed_waterline),
        )
        if receipt["robust"]:
            commitments.append(receipt)
    return commitments
