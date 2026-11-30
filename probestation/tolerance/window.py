"""Moulding window: hold the order and decide, from a real attachment only.

The window knows things the bench deliberately does not know at sampling
time:

* the unit the customer order actually uses;
* what to do when the measured value equals the limit (inclusive/exclusive);
* which customer agent scopes are currently authorised to receive pieces;
* which physical tools are currently checked out.

It never queries a calibration table as a precision service.  It runs one
authorised evaluation entry point per attachment and returns a
:class:`Verdict` with a definite reason -- admission, or a rejection slip.
Two windows implement the two attachment designs; on the same attachment's
physical facts they must return the same verdict.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Dict, Optional, Set

from .calibration import CalibrationRegistry, RationalCurve, Segment
from .codec import as_fraction, verify as verify_token
from .credential import MODE_RAW, MODE_STANDARD
from .rational import UnitTable, nearest_integer, within_upper
from .sampling import AccessDenied, Role


# --------------------------------------------------------------------------
# Orders and authorisation
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Order:
    """A customer order: its unit, its upper limit, and the equality policy."""

    order_id: str
    customer: str
    agent_scope: str
    unit: str
    upper_limit: Fraction
    inclusive: bool = True  # 限差等于实测时仍可交货
    tools: tuple = ()        # 当前所领器具（物理交付条件）


class AuthorizationPolicy:
    """Currently authorised customer agent scopes.

    Revocation is separate from measurement validity: a perfectly good
    attachment still cannot deliver once its scope is withdrawn.
    """

    def __init__(self, scopes: Optional[Set[str]] = None):
        self._active: Set[str] = set(scopes or ())

    def grant(self, scope: str) -> None:
        self._active.add(scope)

    def revoke(self, scope: str) -> None:
        self._active.discard(scope)

    def authorised(self, scope: str) -> bool:
        return scope in self._active

    @property
    def active_scopes(self) -> Set[str]:
        return set(self._active)


# --------------------------------------------------------------------------
# Verdicts
# --------------------------------------------------------------------------
class RejectReason:
    BAD_SIGNATURE = "attachment signature does not verify"
    UNKNOWN_REVISION = "calibration revision is not on the approved manifest"
    SUPERSEDED_REVISION = "revision was corrected; a current attachment is required"
    SCOPE_REVOKED = "customer agent scope is not authorised for this order"
    ITEM_MISMATCH = "attachment is bound to a different physical piece/card"
    PAPER_MISMATCH = "printed integer disagrees with the exact rational value"
    RAW_MISMATCH = "resealed evidence does not reproduce the stated value"
    UNIT_UNAUTHORISED = "order unit is not an authorised equivalent unit"
    OUT_OF_TOLERANCE = "measured value exceeds the customer limit"
    WRONG_MODE = "window cannot evaluate this attachment mode"
    TOOL_MISSING = "required tool for physical delivery is not checked out"


@dataclass(frozen=True)
class Verdict:
    admitted: bool
    reason: Optional[str]
    order_id: str
    item_id: str
    paper_integer: int
    measured_standard: Fraction
    limit_standard: Fraction
    compared_in_unit: str

    @property
    def delivery_or_slip(self) -> str:
        return "交货" if self.admitted else f"超差单/拒收（{self.reason}）"


# --------------------------------------------------------------------------
# Common window logic
# --------------------------------------------------------------------------
@dataclass
class _BaseWindow:
    unit_table: UnitTable
    policy: AuthorizationPolicy
    issuer_key: bytes          # used ONLY to verify attachment HMACs
    accepted_modes: tuple
    # Revisions that may appear on *new* admissions.  Historical pieces that
    # were already delivered keep being re-checkable via ``historical_revisions``.
    current_revisions: Dict[str, str] = field(default_factory=dict)
    historical_revisions: Set[tuple] = field(default_factory=set)

    def _check_signature(self, token: dict) -> bool:
        """Verify the HMAC itself; this grants no calibration-table access."""
        return verify_token(self.issuer_key, token)

    def _open(self, token: dict, order: Order, item_id: str):
        if "payload" not in token or "sig" not in token or not self._check_signature(token):
            p = token.get("payload", {}) if isinstance(token, dict) else {}
            return None, Verdict(False, RejectReason.BAD_SIGNATURE, order.order_id,
                                 p.get("item_id", item_id), int(p.get("paper_integer", 0)),
                                 Fraction(0), Fraction(0), order.unit)
        p = token["payload"]
        bound_item = p.get("item_id", item_id)
        paper = int(p.get("paper_integer", 0))
        zero = Fraction(0)
        if p.get("mode") not in self.accepted_modes:
            return p, Verdict(False, RejectReason.WRONG_MODE, order.order_id,
                              bound_item, paper, zero, zero, order.unit)
        if bound_item != item_id:
            return p, Verdict(False, RejectReason.ITEM_MISMATCH, order.order_id,
                              bound_item, paper, zero, zero, order.unit)
        if not self.unit_table.knows(order.unit):
            return p, Verdict(False, RejectReason.UNIT_UNAUTHORISED, order.order_id,
                              bound_item, paper, zero, zero, order.unit)
        if not self.policy.authorised(order.agent_scope):
            return p, Verdict(False, RejectReason.SCOPE_REVOKED, order.order_id,
                              bound_item, paper, zero, zero, order.unit)
        return p, None

    def _compare(self, order: Order, measured: Fraction, measured_unit: str,
                 item_id: str, paper: int, mode: str):
        # Exact conversion of *both* sides into the standard unit.
        measured_std = self.unit_table.to_standard(measured, measured_unit)
        limit_std = self.unit_table.to_standard(order.upper_limit, order.unit)
        # Compare in the order's own unit by an exact inverse conversion, so
        # the equality boundary cannot be moved by rounding.
        measured_in_order_unit = self.unit_table.from_standard(measured_std, order.unit)
        if paper != nearest_integer(measured):
            return Verdict(False, RejectReason.PAPER_MISMATCH, order.order_id, item_id,
                           paper, measured_std, limit_std, order.unit)
        ok = within_upper(measured_in_order_unit, order.upper_limit, order.inclusive)
        if not ok:
            return Verdict(False, RejectReason.OUT_OF_TOLERANCE, order.order_id, item_id,
                           paper, measured_std, limit_std, order.unit)
        if order.tools and not all(self._tools_held(t) for t in order.tools):
            return Verdict(False, RejectReason.TOOL_MISSING, order.order_id, item_id,
                           paper, measured_std, limit_std, order.unit)
        return Verdict(True, None, order.order_id, item_id, paper,
                       measured_std, limit_std, order.unit)

    def _tools_held(self, tool: str) -> bool:
        return getattr(self, "checked_out_tools", set()).__contains__(tool)


class ModeAWindow(_BaseWindow):
    """模式一窗口：只凭标准化有理值 + 批准版本清单判决。

    It holds no per-probe interpolation rules -- the sampling side compiled
    the curve.  It still must not accept a corrected-away revision as current.
    """

    def __init__(self, unit_table: UnitTable, policy: AuthorizationPolicy,
                 issuer_key: bytes, current_revisions: Dict[str, str],
                 checked_out_tools: Optional[Set[str]] = None):
        super().__init__(unit_table, policy, issuer_key,
                         (MODE_STANDARD,), dict(current_revisions), set())
        self.checked_out_tools: Set[str] = set(checked_out_tools or ())

    def evaluate(self, role: Role, token: dict, order: Order, item_id: str) -> Verdict:
        if role is not Role.WINDOW:
            raise AccessDenied("the admission interface is used by the moulding window")
        p, reject = self._open(token, order, item_id)
        if reject is not None:
            return reject
        probe, rev = p["probe_id"], p["cal_revision"]
        if self.current_revisions.get(probe) != rev:
            return Verdict(False, RejectReason.SUPERSEDED_REVISION, order.order_id,
                           item_id, p["paper_integer"], Fraction(0), Fraction(0), order.unit)
        value = as_fraction(p["standard_value"])
        return self._compare(order, value, p["unit"], item_id,
                             int(p["paper_integer"]), MODE_STANDARD)


class ModeBWindow(_BaseWindow):
    """模式二窗口：留存历史分段解释与规则版本，授权时重走插值。

    It keeps the full curve library indexed by (probe, revision) and redoes
    the piecewise interpolation from the sealed segment endpoints, then moves
    the limit into the original unit.  A revision that is no longer current is
    accepted only when explicitly kept as a deliverable historical piece.
    """

    def __init__(self, unit_table: UnitTable, policy: AuthorizationPolicy,
                 issuer_key: bytes, registry: CalibrationRegistry,
                 current_revisions: Dict[str, str],
                 historical_revisions: Optional[Set[tuple]] = None,
                 checked_out_tools: Optional[Set[str]] = None):
        super().__init__(unit_table, policy, issuer_key, (MODE_RAW,),
                         dict(current_revisions), set(historical_revisions or ()))
        self.registry = registry
        self.checked_out_tools: Set[str] = set(checked_out_tools or ())

    def evaluate(self, role: Role, token: dict, order: Order, item_id: str) -> Verdict:
        if role is not Role.WINDOW:
            raise AccessDenied("the admission interface is used by the moulding window")
        p, reject = self._open(token, order, item_id)
        if reject is not None:
            return reject
        probe, rev, raw = p["probe_id"], p["cal_revision"], int(p["raw"])
        is_current = self.current_revisions.get(probe) == rev
        is_historical = (probe, rev) in self.historical_revisions
        if not (is_current or is_historical):
            # On the approved manifest at all?  Distinguish an unknown version
            # from a corrected-away one that is no longer deliverable.
            if not self.registry.has_revision(probe, rev):
                return Verdict(False, RejectReason.UNKNOWN_REVISION, order.order_id,
                               item_id, p["paper_integer"], Fraction(0), Fraction(0), order.unit)
            return Verdict(False, RejectReason.SUPERSEDED_REVISION, order.order_id,
                           item_id, p["paper_integer"], Fraction(0), Fraction(0), order.unit)
        # A version listed as deliverable but whose rule the verifier did not
        # retain cannot be replayed: refuse rather than borrow another version.
        if not self.registry.has_revision(probe, rev):
            return Verdict(False, RejectReason.RAW_MISMATCH, order.order_id,
                           item_id, p["paper_integer"], Fraction(0), Fraction(0), order.unit)
        curve: RationalCurve = self.registry.curve(probe, rev)

        # Re-walk the interpolation from the sealed segment only.
        seg = p["segment"]
        segment = Segment(
            int(seg["index"]), int(seg["x0"]), as_fraction(seg["y0"]),
            int(seg["x1"]), as_fraction(seg["y1"]),
        )
        # The sealed segment must really be the curve's segment for this raw
        # reading -- a wrong historical version fails here, not at comparison.
        if curve.segment_for(raw) != segment:
            return Verdict(False, RejectReason.RAW_MISMATCH, order.order_id,
                           item_id, p["paper_integer"], Fraction(0), Fraction(0), order.unit)
        value = curve.interpolate_segment(segment, raw)
        return self._compare(order, value, p["unit"], item_id,
                             int(p["paper_integer"]), MODE_RAW)
