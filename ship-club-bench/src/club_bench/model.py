"""Fictional ship assemblies and their discrete hull descriptions.

An *assembly* is one physical mounting: fixed sealed buoyancy pods, movable
ballast in particular cells, and a directional clamping hole.  Two assemblies
may share a hull name or even the same shell serial; that does not make their
observations interchangeable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction

from .rationals import frac


@dataclass(frozen=True)
class Cell:
    """One unit square of the discrete hull.

    ``x`` is the ship-fixed transverse coordinate, ``z`` is height above the
    lowest hull cell.  A pod cell only contributes buoyancy when its centre is
    below the local free surface; ordinary hull cells behave the same way.
    """

    x: Fraction
    z: Fraction
    area: Fraction = Fraction(1)
    is_pod: bool = False
    pod_id: str | None = None


@dataclass(frozen=True)
class Ballast:
    x: Fraction
    z: Fraction
    mass: Fraction


@dataclass(frozen=True)
class PodSpec:
    pod_id: str
    x: Fraction
    z: Fraction
    dry_mass: Fraction


@dataclass(frozen=True)
class Assembly:
    assembly_id: str
    model_name: str
    shell_serial: str
    hull_cells: tuple[Cell, ...]
    pods: tuple[PodSpec, ...]
    ballast: tuple[Ballast, ...]
    socket_direction: str = "forward-key"

    @property
    def dry_mass(self) -> Fraction:
        return Fraction(sum((b.mass for b in self.ballast), Fraction(0))) + Fraction(
            sum((p.dry_mass for p in self.pods), Fraction(0))
        )

    @property
    def center_of_gravity(self) -> tuple[Fraction, Fraction]:
        total = self.dry_mass
        gx = sum((b.mass * b.x for b in self.ballast), Fraction(0))
        gz = (
            sum((b.mass * b.z for b in self.ballast), Fraction(0))
            + sum((p.dry_mass * p.z for p in self.pods), Fraction(0))
        ) / total
        return gx / total, gz


def _base_hull() -> tuple[Cell, ...]:
    return tuple(
        Cell(x=Fraction(x), z=Fraction(z))
        for z in range(3)
        for x in range(-3, 4)
    )


def _pod_cells(pods: tuple[PodSpec, ...]) -> tuple[Cell, ...]:
    return tuple(
        Cell(x=p.x, z=p.z, is_pod=True, pod_id=p.pod_id) for p in pods
    )


def _b(seq: tuple[tuple[int, int, int], ...]) -> tuple[Ballast, ...]:
    return tuple(
        Ballast(Fraction(x), Fraction(z), Fraction(mass)) for x, z, mass in seq
    )


def build_catalog() -> dict[str, Assembly]:
    """Build the four fictional assemblies used by the club scenario.

    A1/A2 share one shell and have equal upright draft; transverse ballast is
    mirrored, so a tilted torque channel separates them.

    B1/B2 share another shell and are deliberately indistinguishable in the
    pre-arranged low-angle attitude suite.  Their ballast has the same
    transverse moment but a different vertical centre of gravity.  The mirrored
    sealed pods only enter the displaced-volume calculation on deeper loading.
    """
    base = _base_hull()
    b1_pods = (
        PodSpec("B1-port-outer", Fraction(-4), Fraction(2), Fraction(1, 2)),
        PodSpec("B1-starboard-outer", Fraction(4), Fraction(2), Fraction(1, 2)),
    )
    b2_pods = (
        PodSpec("B2-port-outer", Fraction(-4), Fraction(2), Fraction(1, 2)),
        PodSpec("B2-starboard-outer", Fraction(4), Fraction(2), Fraction(1, 2)),
    )

    assemblies = (
        Assembly(
            assembly_id="A1",
            model_name="twin-pond-runabout",
            shell_serial="S-A-007",
            hull_cells=base,
            pods=(),
            ballast=_b(((-2, 0, 7), (1, 0, 7))),
        ),
        Assembly(
            assembly_id="A2",
            model_name="twin-pond-runabout",
            shell_serial="S-A-007",
            hull_cells=base,
            pods=(),
            ballast=_b(((-1, 0, 7), (2, 0, 7))),
        ),
        Assembly(
            assembly_id="B1",
            model_name="sealed-pod-cabin",
            shell_serial="S-B-009",
            hull_cells=base + _pod_cells(b1_pods),
            pods=b1_pods,
            ballast=_b(((-1, 1, 6), (1, 1, 7))),
        ),
        Assembly(
            assembly_id="B2",
            model_name="sealed-pod-cabin",
            shell_serial="S-B-009",
            hull_cells=base + _pod_cells(b2_pods),
            pods=b2_pods,
            ballast=_b(((-1, 0, 6), (1, 0, 7))),
        ),
    )
    return {a.assembly_id: a for a in assemblies}


def attitude(value: tuple[int, int] | tuple[Fraction, Fraction]) -> tuple[Fraction, Fraction]:
    """Convert ``(rise, run)`` into an exact small-angle slope."""
    return frac(value[0]), frac(value[1])
