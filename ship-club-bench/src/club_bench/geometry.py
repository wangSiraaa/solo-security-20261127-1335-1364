"""External work-station hydrostatics.

This module is deliberately on the station side of the trust boundary.  It
holds the actual physical configuration and calculates exact readings from a
discrete grid.  The bench process is not given these functions; it receives
only the finite values placed in a signed fixture receipt.

Mass is in fictional tonnes, length in fictional decimetres.  Unit density
makes one fully immersed unit cell one tonne of buoyancy.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from .model import Assembly, Cell
from .rationals import frac


@dataclass(frozen=True)
class Hydrostatics:
    slope: tuple[Fraction, Fraction]
    waterline: Fraction
    immersed_count: Fraction
    left_draft: Fraction
    right_draft: Fraction
    torque: Fraction
    center_of_buoyancy: tuple[Fraction, Fraction]
    gm: Fraction | None


def _threshold(cell: Cell, rise: Fraction, run: Fraction) -> Fraction:
    """Local free-surface height at the cell centre when h0 is zero."""
    return cell.z - cell.x * rise / run


def _exact_equilibrium_waterline(
    cells: tuple[Cell, ...],
    displaced_mass: Fraction,
    rise: Fraction,
    run: Fraction,
) -> Fraction:
    """Find an exact centreline waterline for the actual free-surface slope.

    Cell buoyancy is either present or absent.  If the required mass lands in a
    gap between two possible grid values, add a deterministic rational extra
    waterline rather than silently inventing partial buoyancy: all cells below
    the surface remain wholly immersed.  A cell centre exactly on the surface
    is dry, which keeps tie handling rational and reproducible.
    """
    entries = sorted(
        ((_threshold(c, rise, run), c) for c in cells),
        key=lambda item: item[0],
    )
    thresholds: list[Fraction] = []
    for threshold, _ in entries:
        if not thresholds or threshold != thresholds[-1]:
            thresholds.append(threshold)
    possible = [thresholds[0] - 1, *thresholds]
    possible.append(thresholds[-1] + 1)

    cumulative = Fraction(0)
    for step, upper in enumerate(possible[1:], start=1):
        lower = possible[step - 1]
        previous_cumulative = cumulative
        cumulative = Fraction(
            sum(
                (c.area for _, c in entries if _threshold(c, rise, run) < upper),
                Fraction(0),
            )
        )
        if displaced_mass <= cumulative:
            span = upper - lower
            if cumulative == previous_cumulative:  # pragma: no cover - duplicates removed
                return upper
            fraction_in_step = (displaced_mass - previous_cumulative) / (
                cumulative - previous_cumulative
            )
            return lower + span * fraction_in_step
    raise ValueError("displaced mass exceeds hull capacity")


def immersed_cells(
    cells: tuple[Cell, ...], waterline: Fraction, rise: Fraction, run: Fraction
) -> tuple[Cell, ...]:
    return tuple(c for c in cells if _threshold(c, rise, run) < waterline)


def _gravity_torque(assembly: Assembly) -> Fraction:
    gx, _ = assembly.center_of_gravity
    return assembly.dry_mass * gx


def hydrostatics(
    assembly: Assembly,
    slope: tuple[Fraction, Fraction],
    extra_mass: Fraction | None = None,
    cargo_x: Fraction = Fraction(0),
    cargo_z: Fraction = Fraction(2),
) -> Hydrostatics:
    rise, run = frac(slope[0]), frac(slope[1])
    if run <= 0:
        raise ValueError("slope run must be positive")
    extra_mass = Fraction(0) if extra_mass is None else frac(extra_mass)
    total_mass = assembly.dry_mass + extra_mass
    h0 = _exact_equilibrium_waterline(
        assembly.hull_cells, total_mass, rise, run
    )
    wet = immersed_cells(assembly.hull_cells, h0, rise, run)

    displaced = Fraction(sum((c.area for c in wet), Fraction(0)))
    bx = sum((c.area * c.x for c in wet), Fraction(0)) / displaced
    bz = sum((c.area * c.z for c in wet), Fraction(0)) / displaced
    buoyancy_torque = displaced * bx

    gravity_torque = _gravity_torque(assembly) + extra_mass * frac(cargo_x)
    # A positive signed torque heels toward the right/starboard side.
    torque = gravity_torque - buoyancy_torque

    left_draft = h0 + rise / run * Fraction(3)
    right_draft = h0 - rise / run * Fraction(3)

    gm: Fraction | None = None
    if rise == 0:
        waterplane_i = sum((c.area * c.x * c.x for c in wet), Fraction(0))
        # For this fictional rectangular grid B0=0.  Keep the full formula.
        metacentric_radius = waterplane_i / displaced
        all_gz_num = (
            sum((b.mass * b.z for b in assembly.ballast), Fraction(0))
            + sum((p.dry_mass * p.z for p in assembly.pods), Fraction(0))
            + extra_mass * frac(cargo_z)
        )
        gz = all_gz_num / total_mass
        gm = bz + metacentric_radius - gz

    return Hydrostatics(
        slope=(rise, run),
        waterline=h0,
        immersed_count=displaced,
        left_draft=left_draft,
        right_draft=right_draft,
        torque=torque,
        center_of_buoyancy=(bx, bz),
        gm=gm,
    )
