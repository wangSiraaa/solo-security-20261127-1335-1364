"""Deterministic builders for the tolerance exercise.

The numbers are the ones the task names explicitly:

* revision ``cal-r1`` maps raw integer 5 to 49/10 (paper prints 5);
* the corrected revision ``cal-r2`` maps the *same* raw integer 5 to 51/10
  (paper still prints 5);
* a third small-integer point maps exactly onto the boundary value 5, so the
  inclusive equality policy can be exercised without fractions at the edge.

All curve points are small integers with fraction engineering values, and the
only alternate unit uses an exact rational factor (1 U = 7/3 V).
"""

from __future__ import annotations

from fractions import Fraction
from typing import Dict, Set, Tuple

from .calibration import CalibrationRegistry, RationalCurve
from .rational import UnitTable
from .sampling import SamplingStation
from .window import (
    AuthorizationPolicy,
    ModeAWindow,
    ModeBWindow,
    Order,
)

PROBE = "P-A1"
REV_R1 = "cal-r1"
REV_R2 = "cal-r2"
UNIT_U = "U"
UNIT_V = "V"
SCOPE = "agent-acme-7"
CUSTOMER = "acme"

# Piecewise curves: raw small integers -> exact fraction engineering values.
# Both revisions interpolate raw=5 through their own (4,4) -- (6,...) segment.
CURVE_R1 = [(4, Fraction(4)), (6, Fraction(29, 5))]   # raw 5 -> 49/10
CURVE_R2 = [(4, Fraction(4)), (6, Fraction(31, 5))]   # raw 5 -> 51/10
# A curve that hits the boundary exactly: raw 5 -> 5.
CURVE_BOUNDARY = [(4, Fraction(4)), (6, Fraction(6))]
REV_BOUND = "cal-boundary"


def unit_table() -> UnitTable:
    table = UnitTable(UNIT_U)
    table.declare(UNIT_V, Fraction(7, 3))  # 1 U = 7/3 V, exact
    return table


def registry_r1_current() -> CalibrationRegistry:
    """World 1: R1 is the current approved revision."""
    reg = CalibrationRegistry()
    reg.register(RationalCurve(PROBE, REV_R1, CURVE_R1), UNIT_U, current=True)
    reg.register(RationalCurve(PROBE, REV_R2, CURVE_R2), UNIT_U, current=False)
    return reg


def registry_r2_current() -> CalibrationRegistry:
    """World 2: the calibration has been corrected; R2 is current, R1 retired."""
    reg = CalibrationRegistry()
    reg.register(RationalCurve(PROBE, REV_R1, CURVE_R1), UNIT_U, current=False)
    reg.register(RationalCurve(PROBE, REV_R2, CURVE_R2), UNIT_U, current=True)
    return reg


def registry_with_boundary() -> CalibrationRegistry:
    reg = CalibrationRegistry()
    # The boundary curve is the *current* approved revision; R1/R2 stay on
    # file as historical so their attachments remain interpretable.
    reg.register(RationalCurve(PROBE, REV_R1, CURVE_R1), UNIT_U, current=False)
    reg.register(RationalCurve(PROBE, REV_R2, CURVE_R2), UNIT_U, current=False)
    reg.register(RationalCurve(PROBE, REV_BOUND, CURVE_BOUNDARY), UNIT_U, current=True)
    return reg


def registry_r2_only() -> CalibrationRegistry:
    """A Mode B window that retained only the R2 rule version.

    An R1 attachment presented here has no R1 segment interpretation stored:
    the sealed segment cannot match anything the verifier can reproduce, so
    the wrong historical version is refused rather than silently applied.
    """
    reg = CalibrationRegistry()
    reg.register(RationalCurve(PROBE, REV_R2, CURVE_R2), UNIT_U, current=True)
    return reg


def station(registry: CalibrationRegistry) -> SamplingStation:
    # A fixed key keeps the exercise reproducible across reruns.
    return SamplingStation(registry, issuing_key=b"tolerance-issuing-key-2026")


def current_map(registry: CalibrationRegistry) -> Dict[str, str]:
    return {PROBE: registry.current_revision(PROBE)}


def policy(active: bool = True) -> AuthorizationPolicy:
    p = AuthorizationPolicy()
    if active:
        p.grant(SCOPE)
    return p


def order_in_u(limit: Fraction, inclusive: bool = True, tools: tuple = ()) -> Order:
    return Order(
        order_id="ORD-U",
        customer=CUSTOMER,
        agent_scope=SCOPE,
        unit=UNIT_U,
        upper_limit=Fraction(limit),
        inclusive=inclusive,
        tools=tools,
    )


def order_in_v(limit: Fraction) -> Order:
    return Order(
        order_id="ORD-V",
        customer=CUSTOMER,
        agent_scope=SCOPE,
        unit=UNIT_V,
        upper_limit=Fraction(limit),
        inclusive=True,
    )


def mode_a_window(registry: CalibrationRegistry, pol: AuthorizationPolicy,
                  station_: SamplingStation,
                  checked_out_tools: Set[str] | None = None) -> ModeAWindow:
    return ModeAWindow(
        unit_table(), pol, station_.issuer.verification_key,
        current_map(registry), checked_out_tools,
    )


def mode_b_window(registry: CalibrationRegistry, pol: AuthorizationPolicy,
                  station_: SamplingStation,
                  historical: Set[Tuple[str, str]] | None = None,
                  checked_out_tools: Set[str] | None = None) -> ModeBWindow:
    return ModeBWindow(
        unit_table(), pol, station_.issuer.verification_key, registry,
        current_map(registry), historical or set(), checked_out_tools,
    )
