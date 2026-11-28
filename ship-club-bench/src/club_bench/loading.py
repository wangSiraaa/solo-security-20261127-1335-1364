"""Cargo and trim plans submitted by the independent loading desk."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from .rationals import frac


@dataclass(frozen=True)
class TrimBallast:
    """Optional trim ballast selected from the club's fixed loading kit."""

    kit_item: str
    x: Fraction
    z: Fraction
    mass: Fraction


@dataclass(frozen=True)
class LoadingPlan:
    plan_id: str
    cargo_mass: Fraction
    cargo_x: Fraction
    cargo_z: Fraction
    trim: TrimBallast | None = None

    @property
    def extra_mass(self) -> Fraction:
        return self.cargo_mass + (self.trim.mass if self.trim else Fraction(0))

    @property
    def extra_x_moment(self) -> Fraction:
        moment = self.cargo_mass * self.cargo_x
        if self.trim:
            moment += self.trim.mass * self.trim.x
        return moment

    @property
    def extra_z_moment(self) -> Fraction:
        moment = self.cargo_mass * self.cargo_z
        if self.trim:
            moment += self.trim.mass * self.trim.z
        return moment

    def as_json(self) -> dict:
        payload = {
            "plan_id": self.plan_id,
            "cargo_mass": str(Fraction(self.cargo_mass)),
            "cargo_x": str(Fraction(self.cargo_x)),
            "cargo_z": str(Fraction(self.cargo_z)),
            "trim": None,
        }
        if self.trim:
            payload["trim"] = {
                "kit_item": self.trim.kit_item,
                "x": str(Fraction(self.trim.x)),
                "z": str(Fraction(self.trim.z)),
                "mass": str(Fraction(self.trim.mass)),
            }
        return payload


def parse_plan(payload: dict) -> LoadingPlan:
    trim_payload = payload["trim"]
    trim = None
    if trim_payload:
        trim = TrimBallast(
            kit_item=trim_payload["kit_item"],
            x=frac(trim_payload["x"]),
            z=frac(trim_payload["z"]),
            mass=frac(trim_payload["mass"]),
        )
    return LoadingPlan(
        plan_id=payload["plan_id"],
        cargo_mass=frac(payload["cargo_mass"]),
        cargo_x=frac(payload["cargo_x"]),
        cargo_z=frac(payload["cargo_z"]),
        trim=trim,
    )
