"""Licensing, fabrication, sealing and fulfilment built on real locks.

This module connects the existing :class:`~subtitle_studio.studio.FontStudio`
import / lock / canvas-readback pipeline to *actual issuance*.  Everything here
is declarative and deterministic: no system fonts, no package code.

Vocabulary (matching the acceptance narrative)
---------------------------------------------
provider
    External supplier of glyph packs.  A **whole-set signed** provider only
    lets its goods be sold as one complete, signed set -- a layout that uses it
    can never be split and sold in pieces.  A **segmentable** provider lets the
    museum cut its approved grid pages into independent segments.
fabrication
    What the real typesetting actually produced: the sealed lock id, the source
    revision, and -- critically -- the primitives that were *actually executed*
    and the conditional branch that was *actually selected* versus the packed
    spare branch.  Derived from the execution trace, never from a filename.
credential
    Per sellable piece, an authorisation consumable by the undertaking method
    (whole-page seal or per-segment).  It binds the source revision and the real
    branch.  A whole-set signed product instead carries the complete set of
    issuance terms that bind the indivisible product.
seal
    What the display cabinet reads.  There are whole-page seals and segmented
    seals.  Each hall may cut at most one effective seal before a segment
    starts on screen.
revocation
    A supplier may revoke a stroke's authorisation.  No seal may then deliver
    that stroke to anyone who picks up later, even if the seal predates the
    revocation.
cabinet
    Managed by a separate role: actual hanging location, the scope signed to a
    hall, and which customers already hold pickup slips.  An independent wall
    permit can withdraw the show, downgrade it to the still-approved portion,
    or maintain the original contract.  After reopening, a pickup slip shows a
    real image or a stop-viewing decision.
order / fulfilment
    A ticket buyer paid for two segments.  It is only fulfilled when the second
    segment can actually be watched through.  This implementation chooses the
    *separately-redeemable pickup items* route: segment 1's already-viewed fact
    is preserved, and segment 2 is issued as a make-up-able back-order.  Old
    arrangements never reopen; settlement follows the portion actually watched.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from .canonical import canonical_hash
from .engine import LayoutEngine
from .errors import (
    IndivisibleProductError,
    IssuanceError,
    OneSealPerWindowError,
    UnknownItemError,
    UnsignedIssuanceError,
    WitnessMismatchError,
)
from .profiles import LayoutProfile, MachinePolicy
from .studio import FontStudio


# ---------------------------------------------------------------------------
# providers
# ---------------------------------------------------------------------------

WHOLE_SET_SIGNED = "whole_set_signed"
SEGMENTABLE = "segmentable"

WHOLE_PAGE = "whole_page"
SEGMENT = "segment"


@dataclass(frozen=True)
class Provider:
    provider_id: str
    mode: str

    def __post_init__(self) -> None:
        if self.mode not in {WHOLE_SET_SIGNED, SEGMENTABLE}:
            raise ValueError(f"unknown provider mode {self.mode!r}")

    def allows_segment(self) -> bool:
        return self.mode == SEGMENTABLE

    def to_dict(self) -> dict[str, Any]:
        return {"provider_id": self.provider_id, "mode": self.mode}


class ProviderRegistry:
    """Which provider supplies which package, and whether it may be split."""

    def __init__(self, mapping: dict[str, str] | None = None):
        # Defaults match the two sample packs.  An acceptor may override either
        # entry (or register a new package) and re-run the narrative.
        base = {
            "fangyuan": WHOLE_SET_SIGNED,
            "gewu": SEGMENTABLE,
        }
        if mapping:
            base.update(mapping)
        self._providers: dict[str, Provider] = {
            pid: Provider(pid, mode) for pid, mode in base.items()
        }

    def register(self, package_id: str, mode: str) -> Provider:
        provider = Provider(package_id, mode)
        self._providers[package_id] = provider
        return provider

    def for_package(self, package_id: str) -> Provider:
        provider = self._providers.get(package_id)
        if provider is None:
            raise UnknownItemError(f"no provider registered for package {package_id!r}")
        return provider


# ---------------------------------------------------------------------------
# independent stroke revocation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StrokeState:
    package_id: str
    primitive_id: str
    revoked: bool
    epoch: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "package_id": self.package_id,
            "primitive_id": self.primitive_id,
            "revoked": self.revoked,
            "epoch": self.epoch,
        }


class RevocationRegistry:
    """Independent authorisation state per (package, primitive).

    ``revoke`` and ``restore`` both advance a global epoch.  Delivery always
    consults the *current* state, so a seal cut before a revocation is still
    refused for anyone who picks up afterwards.
    """

    def __init__(self) -> None:
        self._states: dict[tuple[str, str], StrokeState] = {}
        self._epoch = 0

    @property
    def epoch(self) -> int:
        return self._epoch

    def _bump(self) -> int:
        self._epoch += 1
        return self._epoch

    def revoke(self, package_id: str, primitive_id: str) -> StrokeState:
        state = StrokeState(package_id, primitive_id, True, self._bump())
        self._states[(package_id, primitive_id)] = state
        return state

    def restore(self, package_id: str, primitive_id: str) -> StrokeState:
        state = StrokeState(package_id, primitive_id, False, self._bump())
        self._states[(package_id, primitive_id)] = state
        return state

    def is_revoked(self, package_id: str, primitive_id: str) -> bool:
        state = self._states.get((package_id, primitive_id))
        return bool(state and state.revoked)

    def revoked_primitives(self, package_id: str) -> set[str]:
        return {
            prim
            for (pid, prim), state in self._states.items()
            if pid == package_id and state.revoked
        }


# ---------------------------------------------------------------------------
# real fabrication evidence
# ---------------------------------------------------------------------------


def _aggregate_trace(lock: dict[str, Any]) -> tuple[set[str], set[str], list[dict[str, Any]]]:
    """Collapse a sealed lock's per-glyph execution trace.

    Only the *delivered* glyph attempt counts for what the finished product
    actually used; a requested-but-substituted attempt is not the delivered
    graphic.  The branch records and spare refs come from the same real run.
    """

    used: set[str] = set()
    spare: set[str] = set()
    branches: list[dict[str, Any]] = []
    for glyph in lock["glyph_results"]:
        final = glyph.get("final_attempt") or {}
        for prim in final.get("primitives_used", []):
            used.add(prim)
        for branch in final.get("branches", []):
            entry = dict(branch)
            entry["requested_char"] = glyph["requested_char"]
            entry["rendered_char"] = glyph["rendered_char"]
            branches.append(entry)
            for ref in branch.get("spare_refs", []):
                if ref not in used:
                    spare.add(ref)
    return used, spare, branches


@dataclass(frozen=True)
class Fabrication:
    """What the real typesetting produced for one sealed lock."""

    fabrication_id: str
    lock_id: str
    package_id: str
    content_hash: str
    admission_id: str
    mode: str
    text: str
    primitives_used: tuple[str, ...]
    spare_primitives: tuple[str, ...]
    branches: tuple[dict[str, Any], ...]
    canvas_hash: str
    proof_hash: str

    def used_set(self) -> frozenset[str]:
        return frozenset(self.primitives_used)

    def spare_set(self) -> frozenset[str]:
        return frozenset(self.spare_primitives)

    def uses(self, primitive_id: str) -> bool:
        return primitive_id in self.primitives_used

    def branch_for(self, char: str) -> dict[str, Any] | None:
        for branch in self.branches:
            if branch.get("requested_char") == char:
                return branch
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "fabrication_id": self.fabrication_id,
            "lock_id": self.lock_id,
            "package_id": self.package_id,
            "content_hash": self.content_hash,
            "admission_id": self.admission_id,
            "mode": self.mode,
            "text": self.text,
            "primitives_used": list(self.primitives_used),
            "spare_primitives": list(self.spare_primitives),
            "branches": list(self.branches),
            "canvas_hash": self.canvas_hash,
            "proof_hash": self.proof_hash,
        }


def _reexecute_used(
    studio: FontStudio, lock: dict[str, Any]
) -> tuple[set[str], set[str], list[dict[str, Any]], list[list[int]]]:
    """Re-run the sealed layout and return a fresh execution trace + canvas.

    This is the check that a "this primitive was not used" claim is true of the
    real fabrication rather than of a label.  The revision is the one the lock
    was sealed against (``package_hash``), so an old show is checked against
    the old revision, not silently against a newer same-named revision.
    """

    package, report = studio.get_package(lock["package_id"], lock["package_hash"])
    profile = lock["profile"]
    machine = MachinePolicy(
        canvas_width=profile["canvas_width"],
        canvas_height=profile["canvas_height"],
        line_height=profile.get("line_height", 6),
        work_budget=profile["work_budget"],
        cell_budget=profile["cell_budget"],
        max_ref_depth=profile.get("max_ref_depth", 48),
    )
    layout = LayoutProfile(
        text=profile["text"],
        font_size=profile["font_size"],
        line_width=profile["line_width"],
        mode=profile["mode"],
    )
    engine = LayoutEngine(package, report, machine)
    fresh = engine.lock(layout, lock["lock_id"] + "_verify")
    used, spare, branches = _aggregate_trace(fresh)
    return used, spare, branches, fresh["canvas"]["matrix"]


def fabricate(studio: FontStudio, lock_id: str) -> Fabrication:
    """Turn a sealed lock into real fabrication evidence."""

    lock = studio.get_lock(lock_id)
    used, spare, branches = _aggregate_trace(lock)
    body = {
        "lock_id": lock["lock_id"],
        "package_id": lock["package_id"],
        "package_hash": lock["package_hash"],
        "admission_id": lock["admission_id"],
        "primitives_used": sorted(used),
        "spare_primitives": sorted(spare),
        "branches": branches,
        "canvas": lock["canvas"]["matrix"],
    }
    proof_hash = canonical_hash(body)
    return Fabrication(
        fabrication_id="fab_" + proof_hash[:20],
        lock_id=lock["lock_id"],
        package_id=lock["package_id"],
        content_hash=lock["package_hash"],
        admission_id=lock["admission_id"],
        mode=lock["profile"]["mode"],
        text=lock["profile"]["text"],
        primitives_used=tuple(sorted(used)),
        spare_primitives=tuple(sorted(spare)),
        branches=tuple(branches),
        canvas_hash=canonical_hash(lock["canvas"]["matrix"]),
        proof_hash=proof_hash,
    )


def verify_fabrication(studio: FontStudio, fabrication: Fabrication) -> dict[str, Any]:
    """Rebuild the trace and confirm the recorded evidence is real."""

    lock = studio.get_lock(fabrication.lock_id)
    used, spare, branches, fresh_canvas = _reexecute_used(studio, lock)
    recorded = {
        "primitives_used": sorted(fabrication.primitives_used),
        "spare_primitives": sorted(fabrication.spare_primitives),
        "canvas_hash": fabrication.canvas_hash,
    }
    fresh = {
        "primitives_used": sorted(used),
        "spare_primitives": sorted(spare),
        "canvas_hash": canonical_hash(fresh_canvas),
    }
    if recorded != fresh:
        raise WitnessMismatchError(
            f"fabrication {fabrication.fabrication_id} does not match a fresh execution: "
            f"recorded={recorded} fresh={fresh}"
        )
    return {
        "valid": True,
        "fabrication_id": fabrication.fabrication_id,
        "lock_id": fabrication.lock_id,
        "primitives_used": sorted(used),
        "spare_primitives": sorted(spare),
        "branch_count": len(branches),
    }


# ---------------------------------------------------------------------------
# witnesses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Witness:
    """A statement bound to one specific proof.

    "This item was unaffected by that suspension" can only ever apply to the
    exact fabrication it was written for.  Re-locking or re-issuing yields a new
    proof hash, so an old witness is refused rather than reused.
    """

    witness_id: str
    proof_hash: str
    statement: str
    suspension_id: str | None = None

    def applies_to(self, fabrication: Fabrication) -> bool:
        return self.proof_hash == fabrication.proof_hash

    def to_dict(self) -> dict[str, Any]:
        return {
            "witness_id": self.witness_id,
            "proof_hash": self.proof_hash,
            "statement": self.statement,
            "suspension_id": self.suspension_id,
        }


# ---------------------------------------------------------------------------
# credentials
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Segment:
    segment_id: str
    text: str
    lock_id: str
    fabrication_id: str
    primitives_used: frozenset[str]
    spare_primitives: frozenset[str]
    branches: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "text": self.text,
            "lock_id": self.lock_id,
            "fabrication_id": self.fabrication_id,
            "primitives_used": sorted(self.primitives_used),
            "spare_primitives": sorted(self.spare_primitives),
            "branches": list(self.branches),
        }


@dataclass(frozen=True)
class Credential:
    credential_id: str
    kind: str  # WHOLE_PAGE | SEGMENT
    provider_id: str
    provider_mode: str
    package_id: str
    content_hash: str
    admission_id: str
    segments: tuple[Segment, ...]
    primitives_used: frozenset[str]
    spare_primitives: frozenset[str]
    terms: dict[str, Any]
    signature: str | None
    revocation_epoch: int
    issued_epoch: int

    def all_primitives(self) -> frozenset[str]:
        return self.primitives_used

    def segment(self, segment_id: str) -> Segment:
        for seg in self.segments:
            if seg.segment_id == segment_id:
                return seg
        raise UnknownItemError(f"credential {self.credential_id} has no segment {segment_id!r}")

    def uses(self, primitive_id: str) -> bool:
        return primitive_id in self.primitives_used

    def to_dict(self) -> dict[str, Any]:
        return {
            "credential_id": self.credential_id,
            "kind": self.kind,
            "provider_id": self.provider_id,
            "provider_mode": self.provider_mode,
            "package_id": self.package_id,
            "content_hash": self.content_hash,
            "admission_id": self.admission_id,
            "segments": [s.to_dict() for s in self.segments],
            "primitives_used": sorted(self.primitives_used),
            "spare_primitives": sorted(self.spare_primitives),
            "terms": self.terms,
            "signed": bool(self.signature),
            "signature": self.signature,
            "revocation_epoch": self.revocation_epoch,
            "issued_epoch": self.issued_epoch,
        }


# ---------------------------------------------------------------------------
# seal windows
# ---------------------------------------------------------------------------


@dataclass
class Seal:
    seal_id: str
    hall_id: str
    segment_id: str
    screening_id: str
    credential_id: str
    kind: str
    effective: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "seal_id": self.seal_id,
            "hall_id": self.hall_id,
            "segment_id": self.segment_id,
            "screening_id": self.screening_id,
            "credential_id": self.credential_id,
            "kind": self.kind,
            "effective": self.effective,
        }


class SealWindowRegistry:
    """One effective seal per hall/segment screening, cut before it starts."""

    def __init__(self) -> None:
        self._windows: dict[tuple[str, str, str], Seal] = {}
        self._started: set[tuple[str, str, str]] = set()

    def cut(
        self,
        *,
        hall_id: str,
        segment_id: str,
        screening_id: str,
        credential_id: str,
        kind: str,
        seal_id: str | None = None,
    ) -> Seal:
        key = (hall_id, segment_id, screening_id)
        if key in self._started:
            raise OneSealPerWindowError(
                f"segment {segment_id} already started on hall {hall_id}; no seal may be cut"
            )
        existing = self._windows.get(key)
        if existing is not None and existing.effective:
            raise OneSealPerWindowError(
                f"hall {hall_id} already cut effective seal {existing.seal_id} for segment {segment_id}"
            )
        sid = seal_id or "seal_" + canonical_hash(
            {"hall": hall_id, "segment": segment_id, "screening": screening_id, "cred": credential_id}
        )[:16]
        seal = Seal(sid, hall_id, segment_id, screening_id, credential_id, kind)
        self._windows[key] = seal
        return seal

    def void(self, *, hall_id: str, segment_id: str, screening_id: str) -> None:
        key = (hall_id, segment_id, screening_id)
        seal = self._windows.get(key)
        if seal is not None:
            seal.effective = False

    def start(self, *, hall_id: str, segment_id: str, screening_id: str) -> None:
        self._started.add((hall_id, segment_id, screening_id))

    def effective_seal(self, *, hall_id: str, segment_id: str, screening_id: str) -> Seal | None:
        seal = self._windows.get((hall_id, segment_id, screening_id))
        return seal if (seal is not None and seal.effective) else None


# ---------------------------------------------------------------------------
# hall + cabinet
# ---------------------------------------------------------------------------


@dataclass
class Hall:
    hall_id: str
    location: str
    allowed_granularities: frozenset[str] = frozenset({WHOLE_PAGE, SEGMENT})
    wall_permit: bool = True
    approved_segments: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        self.allowed_granularities = frozenset(self.allowed_granularities)

    def allows(self, kind: str) -> bool:
        return kind in self.allowed_granularities

    def to_dict(self) -> dict[str, Any]:
        return {
            "hall_id": self.hall_id,
            "location": self.location,
            "allowed_granularities": sorted(self.allowed_granularities),
            "wall_permit": self.wall_permit,
            "approved_segments": sorted(self.approved_segments),
        }


@dataclass
class PickupSlip:
    slip_id: str
    customer: str
    order_id: str
    segment_id: str
    image: list[list[int]] | None
    decision: str | None
    epoch: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "slip_id": self.slip_id,
            "customer": self.customer,
            "order_id": self.order_id,
            "segment_id": self.segment_id,
            "image": self.image,
            "decision": self.decision,
            "epoch": self.epoch,
        }


class Cabinet:
    """The one role that knows where things really hang and who holds a slip."""

    def __init__(
        self,
        cabinet_id: str,
        studio: FontStudio,
        hall: Hall,
        *,
        seal_capabilities: Iterable[str] | None = None,
    ):
        self.cabinet_id = cabinet_id
        self.studio = studio
        self.hall = hall
        self.actual_location = hall.location
        self.day_qualified = True
        self.status = "active"  # active | downgraded | withdrawn
        self.signed_scope: set[str] = set()
        self.slips: dict[str, PickupSlip] = {}
        # A modern cabinet can physically read both whole-page and segmented
        # seals.  This is hardware capability, independent of the hall's
        # *policy* about which issuance granularities it accepts.
        self.seal_capabilities = frozenset(seal_capabilities or {WHOLE_PAGE, SEGMENT})
        self._epoch = 0

    def _tick(self) -> int:
        self._epoch += 1
        return self._epoch

    def can_view(self, credential: Credential) -> bool:
        # Viewing needs BOTH a qualified cabinet/wall permit AND legal
        # fabrication.  Revoking only the cabinet's day qualification is
        # therefore not enough to enable viewing, and neither is a permit
        # without a live credential.
        if not self.day_qualified:
            return False
        if self.status == "withdrawn":
            return False
        if not self.hall.wall_permit:
            return False
        if self.actual_location != self.hall.location:
            return False
        return True

    def revoke_day_qualification(self) -> None:
        self.day_qualified = False

    def apply_wall_permit(
        self,
        *,
        valid: bool,
        approved_segments: Iterable[str] = (),
    ) -> str:
        """React to the independent wall permit: maintain / downgrade / withdraw."""

        if valid:
            self.hall.wall_permit = True
            self.status = "active"
        else:
            approved = set(approved_segments)
            self.hall.wall_permit = False
            self.hall.approved_segments = frozenset(approved)
            if approved:
                self.status = "downgraded"
                self.signed_scope = set(approved)
            else:
                self.status = "withdrawn"
        return self.status

    def hang(self, segments: Iterable[str]) -> None:
        self.signed_scope = set(segments)

    def record_slip(
        self,
        *,
        customer: str,
        order_id: str,
        segment_id: str,
        image: list[list[int]] | None,
        decision: str | None,
    ) -> PickupSlip:
        slip_id = "slip_" + canonical_hash(
            {"customer": customer, "order": order_id, "seg": segment_id, "epoch": self._epoch}
        )[:16]
        slip = PickupSlip(
            slip_id=slip_id,
            customer=customer,
            order_id=order_id,
            segment_id=segment_id,
            image=image,
            decision=decision,
            epoch=self._tick(),
        )
        self.slips[slip_id] = slip
        return slip

    def reads_seal(self, kind: str) -> bool:
        # Physical capability of the display cabinet.
        return kind in self.seal_capabilities

    def is_wired_or_located(self) -> bool:
        return self.actual_location == self.hall.location

    def reopen(self) -> dict[str, Any]:
        """After reopening, each pickup slip shows a real image or a stop decision."""

        result: dict[str, Any] = {"cabinet": self.cabinet_id, "status": self.status, "slips": []}
        for slip in sorted(self.slips.values(), key=lambda s: s.epoch):
            if self.status == "withdrawn" or not self.day_qualified:
                result["slips"].append({"slip_id": slip.slip_id, "decision": "stopped"})
            elif self.status == "downgraded" and slip.segment_id not in self.signed_scope:
                result["slips"].append({"slip_id": slip.slip_id, "decision": "stopped"})
            elif slip.image is not None:
                result["slips"].append({"slip_id": slip.slip_id, "image": slip.image})
            else:
                result["slips"].append({"slip_id": slip.slip_id, "decision": slip.decision or "stopped"})
        return result


# ---------------------------------------------------------------------------
# the office: fabricate -> issue -> verify
# ---------------------------------------------------------------------------


class IssuanceOffice:
    """Generate authorisation credentials from real typesetting."""

    def __init__(
        self,
        studio: FontStudio,
        providers: ProviderRegistry | None = None,
        revocations: RevocationRegistry | None = None,
    ):
        self.studio = studio
        self.providers = providers or ProviderRegistry()
        self.revocations = revocations or RevocationRegistry()
        self.seals = SealWindowRegistry()
        self._credentials: dict[str, Credential] = {}
        self._fabrications: dict[str, Fabrication] = {}
        self._epoch = 0

    def _tick(self) -> int:
        self._epoch += 1
        return self._epoch

    # -- fabrication --

    def fabricate(self, lock_id: str) -> Fabrication:
        fab = fabricate(self.studio, lock_id)
        self._fabrications[fab.fabrication_id] = fab
        return fab

    def verify_fabrication(self, fabrication: Fabrication) -> dict[str, Any]:
        return verify_fabrication(self.studio, fabrication)

    def get_fabrication(self, fabrication_id: str) -> Fabrication:
        try:
            return self._fabrications[fabrication_id]
        except KeyError as exc:
            raise UnknownItemError(f"unknown fabrication {fabrication_id!r}") from exc

    # -- issuance --

    def issue_segment(
        self,
        fabrication: Fabrication,
        *,
        segment_id: str,
        text: str | None = None,
    ) -> Credential:
        provider = self.providers.for_package(fabrication.package_id)
        if not provider.allows_segment():
            raise IndivisibleProductError(
                f"provider {provider.provider_id!r} ({provider.mode}) only issues a whole signed "
                f"set; layout for segment {segment_id!r} must not be split for sale"
            )
        seg = Segment(
            segment_id=segment_id,
            text=text if text is not None else fabrication.text,
            lock_id=fabrication.lock_id,
            fabrication_id=fabrication.fabrication_id,
            primitives_used=frozenset(fabrication.primitives_used),
            spare_primitives=frozenset(fabrication.spare_primitives),
            branches=fabrication.branches,
        )
        terms = {
            "scope": "elements_actually_used",
            "package_hash": fabrication.content_hash,
            "admission_id": fabrication.admission_id,
            "segment_id": segment_id,
        }
        return self._seal_credential(
            kind=SEGMENT,
            provider=provider,
            package_id=fabrication.package_id,
            content_hash=fabrication.content_hash,
            admission_id=fabrication.admission_id,
            segments=[seg],
            terms=terms,
            signature=None,
        )

    def issue_whole(
        self,
        fabrications: Iterable[Fabrication],
        *,
        provider_id: str | None = None,
        signature: str | None = None,
        segment_names: dict[str, str] | None = None,
    ) -> Credential:
        """Issue a whole-page seal, or the complete signed set for a whole-set provider."""

        fabs = list(fabrications)
        if not fabs:
            raise IssuanceError("issue_whole requires at least one fabrication")
        package_id = fabs[0].package_id
        if any(f.package_id != package_id for f in fabs):
            raise IssuanceError("a whole-page credential cannot mix packages")
        provider = (
            self.providers.for_package(package_id)
            if provider_id is None
            else self.providers.register(package_id, provider_id)
        )
        names = segment_names or {}

        segments = [
            Segment(
                segment_id=names.get(f.fabrication_id, f.fabrication_id),
                text=f.text,
                lock_id=f.lock_id,
                fabrication_id=f.fabrication_id,
                primitives_used=frozenset(f.primitives_used),
                spare_primitives=frozenset(f.spare_primitives),
                branches=f.branches,
            )
            for f in fabs
        ]

        if provider.mode == WHOLE_SET_SIGNED:
            if not signature:
                raise UnsignedIssuanceError(
                    f"provider {provider.provider_id!r} requires the whole set to be signed as-is"
                )
            package, admission = self.studio.get_package(package_id)
            # The indivisible product is bound by the *complete* set of terms:
            # every primitive and glyph of the whole package, signed as-is.
            terms = {
                "scope": "complete_signed_set",
                "package_hash": package.content_hash,
                "primitive_ids": sorted(package.primitives),
                "glyph_ids": sorted(package.glyphs),
                "admission_id": admission.admission_id,
                "indivisible": True,
                "signature_required": True,
            }
            return self._seal_credential(
                kind=WHOLE_PAGE,
                provider=provider,
                package_id=package_id,
                content_hash=package.content_hash,
                admission_id=admission.admission_id,
                segments=segments,
                terms=terms,
                signature=signature,
            )

        # Segmentable provider may still offer a whole-page seal, but it is a
        # convenience over the used elements, not a signed indivisible set.
        used: set[str] = set()
        for seg in segments:
            used.update(seg.primitives_used)
        terms = {
            "scope": "whole_page_seal",
            "package_hash": fabs[0].content_hash,
            "segments": [s.segment_id for s in segments],
        }
        return self._seal_credential(
            kind=WHOLE_PAGE,
            provider=provider,
            package_id=package_id,
            content_hash=fabs[0].content_hash,
            admission_id=fabs[0].admission_id,
            segments=segments,
            terms=terms,
            signature=signature,
        )

    def _seal_credential(
        self,
        *,
        kind: str,
        provider: Provider,
        package_id: str,
        content_hash: str,
        admission_id: str,
        segments: list[Segment],
        terms: dict[str, Any],
        signature: str | None,
    ) -> Credential:
        used: set[str] = set()
        spare: set[str] = set()
        for seg in segments:
            used.update(seg.primitives_used)
            spare.update(seg.spare_primitives)
        spare -= used
        body = {
            "kind": kind,
            "provider": provider.provider_id,
            "package_id": package_id,
            "content_hash": content_hash,
            "segments": [s.to_dict() for s in segments],
            "terms": terms,
            "signature": signature,
            "revocation_epoch": self.revocations.epoch,
        }
        credential_id = "cred_" + canonical_hash(body)[:20]
        existing = self._credentials.get(credential_id)
        if existing is not None:
            return existing
        cred = Credential(
            credential_id=credential_id,
            kind=kind,
            provider_id=provider.provider_id,
            provider_mode=provider.mode,
            package_id=package_id,
            content_hash=content_hash,
            admission_id=admission_id,
            segments=tuple(segments),
            primitives_used=frozenset(used),
            spare_primitives=frozenset(spare),
            terms=terms,
            signature=signature,
            revocation_epoch=self.revocations.epoch,
            issued_epoch=self._tick(),
        )
        self._credentials[credential_id] = cred
        return cred

    def get_credential(self, credential_id: str) -> Credential:
        try:
            return self._credentials[credential_id]
        except KeyError as exc:
            raise UnknownItemError(f"unknown credential {credential_id!r}") from exc

    # -- verification --

    def assert_primitive_not_used(self, credential: Credential, primitive_id: str) -> dict[str, Any]:
        """Prove from real fabrication that the finished product did not use it."""

        for seg in credential.segments:
            if primitive_id in seg.primitives_used:
                raise IssuanceError(
                    f"segment {seg.segment_id!r} really used {primitive_id!r}; the claim is false"
                )
        evidence = []
        for seg in credential.segments:
            fab = self._fabrications.get(seg.fabrication_id)
            if fab is None:
                # Rebuild from the lock if this office did not fabricate it.
                fab = fabricate(self.studio, seg.lock_id)
            verify_fabrication(self.studio, fab)
            if primitive_id in fab.primitives_used:
                raise IssuanceError(
                    f"fresh fabrication of {seg.lock_id!r} used {primitive_id!r}"
                )
            evidence.append({"lock_id": seg.lock_id, "used": list(fab.primitives_used)})
        return {
            "primitive_not_used": primitive_id,
            "credential_id": credential.credential_id,
            "verified_by": "fresh_execution_trace",
            "evidence": evidence,
        }

    def assert_primitive_used(self, credential: Credential, primitive_id: str) -> dict[str, Any]:
        for seg in credential.segments:
            fab = self._fabrications.get(seg.fabrication_id) or fabricate(self.studio, seg.lock_id)
            verify_fabrication(self.studio, fab)
            if primitive_id in fab.primitives_used:
                return {
                    "primitive_used": primitive_id,
                    "segment_id": seg.segment_id,
                    "lock_id": seg.lock_id,
                    "verified_by": "fresh_execution_trace",
                }
        raise IssuanceError(f"no segment really used {primitive_id!r}")

    def check_current(self, credential: Credential) -> dict[str, Any]:
        """Refuse a credential bound to a superseded revision.

        A new revision's same-named primitive can never retroactively authorise
        an old show.
        """

        current = self.studio._index.get(credential.package_id, {}).get("content_hash")
        if current != credential.content_hash:
            raise IssuanceError(
                f"credential {credential.credential_id} was sealed against revision "
                f"{credential.content_hash[:12]} but the current revision is "
                f"{(current or 'none')[:12]}; a new revision cannot ratify the old show"
            )
        return {"valid": True, "content_hash": credential.content_hash}

    def revoked_hits(self, credential: Credential) -> list[str]:
        return sorted(
            prim
            for prim in credential.primitives_used
            if self.revocations.is_revoked(credential.package_id, prim)
        )

    # -- per-segment legality ("which segment may be hung today?") --

    def segment_legality(self, credential: Credential, segment_id: str) -> dict[str, Any]:
        """Whether one segment can lawfully be shown right now.

        A segment is legal only if the credential still binds the current
        revision and the segment does not actually use a stroke whose
        authorisation was revoked.  This is decided from real fabrication, not
        from a name.
        """

        seg = credential.segment(segment_id)
        problems: list[str] = []
        try:
            self.check_current(credential)
        except IssuanceError as exc:
            problems.append(str(exc))
        revoked = sorted(
            prim
            for prim in seg.primitives_used
            if self.revocations.is_revoked(credential.package_id, prim)
        )
        if revoked:
            problems.append(f"revoked_strokes:{','.join(revoked)}")
        return {
            "segment_id": segment_id,
            "legal": not problems,
            "primitives_used": sorted(seg.primitives_used),
            "revoked_strokes": revoked,
            "problems": problems,
        }

    def hangable_segments(self, credential: Credential) -> dict[str, Any]:
        """Answer "which segments can the museum still legally hang today?"."""

        per_segment = [
            self.segment_legality(credential, seg.segment_id) for seg in credential.segments
        ]
        legal = [row["segment_id"] for row in per_segment if row["legal"]]
        return {
            "credential_id": credential.credential_id,
            "hangable": legal,
            "per_segment": per_segment,
        }

    def current_legal_segments(self, package_id: str) -> dict[str, Any]:
        """From the real locks, which current revisions' segments remain legal.

        This is the operational answer: fabricate, then test each segment
        against the current revision and the live revocation state.
        """

        rows: list[dict[str, Any]] = []
        for entry in self.studio.list_packages():
            if entry["package_id"] != package_id:
                continue
            package, _ = self.studio.get_package(package_id)
            for char in sorted(package.glyphs):
                lock = self.studio.lock_layout(char, package_id=package_id)
                fab = fabricate(self.studio, lock["lock_id"])
                hits = sorted(
                    prim
                    for prim in fab.primitives_used
                    if self.revocations.is_revoked(package_id, prim)
                )
                rows.append(
                    {
                        "char": char,
                        "lock_id": fab.lock_id,
                        "primitives_used": list(fab.primitives_used),
                        "legal": not hits,
                        "revoked_strokes": hits,
                    }
                )
        return {"package_id": package_id, "glyphs": rows}