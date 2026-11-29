"""Bounded verification service (查验服务) for one actual print.

Chosen design: **full-page source retained at intake, reopened on demand.**

At print time the verifier (核验人) witnesses the actual canvas and records:

* a *boundary-contained, independently verifiable attestation* for every
  ``approved`` (public) region — the cells are in bounds and the slice can be
  checked on its own;
* a *non-readback description* for every adjacent ``private`` region — a
  commitment (bounds + count + hash) that cannot be inverted back to the
  original image;
* a sealed ``handoff`` that the verifier may lawfully reopen while
  authorization is live.  Only the verifier holds the full source; the museum,
  studio and external readers never do.

Consequences, by construction:

* A late **linkage challenge** ("a stroke runs from the private region into
  the public text") is answered by reopening the source, scanning the seam and
  issuing a *minimal proof* of **which stroke crossed** — naming the seam
  coordinate, never copying the private seal.
* If the verifier may no longer reopen (permission revoked, or no complete
  lawfully-reopenable handoff was retained), the crossing is **unprovable**.
  The service then serves only the already-signed public-region attestations.
  It must never escalate to a whole-page witness, and it never infers private
  content from the public text.

Authorization changes are themselves recorded on the handoff (an epoch counter
plus revocations), so the archive can check *when* a grant was revoked and
therefore whether a given attestation still stands.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable
import copy
import json

from .canonical import canonical_hash
from .errors import (
    AttestationError,
    DisclosureError,
    StudioError,
)

APPROVED = "approved"
PRIVATE = "private"


# ---------------------------------------------------------------- regions


@dataclass(frozen=True)
class Region:
    region_id: str
    kind: str
    x0: int
    x1: int  # exclusive
    y0: int = 0
    y1: int | None = None  # exclusive; None means "to page bottom"

    def resolved(self, height: int) -> "Region":
        return Region(self.region_id, self.kind, self.x0, self.x1, self.y0, self.y1 if self.y1 is not None else height)

    def contains(self, x: int, y: int) -> bool:
        return self.x0 <= x < self.x1 and self.y0 <= y < self.y1  # type: ignore[operator]

    def to_dict(self) -> dict[str, Any]:
        return {
            "region_id": self.region_id,
            "kind": self.kind,
            "x0": self.x0,
            "x1": self.x1,
            "y0": self.y0,
            "y1": self.y1,
        }


def partition_page(
    regions: Iterable[Region | dict[str, Any]],
    width: int,
    height: int,
) -> list[Region]:
    """Validate a full, disjoint partition of the page into regions.

    Coverage is the developer's choice for this design: every cell of the
    ``width x height`` page belongs to exactly one region, so every seam is
    explicit and unambiguous.
    """

    resolved: list[Region] = []
    for raw in regions:
        region = raw if isinstance(raw, Region) else Region(**raw)
        if region.kind not in {APPROVED, PRIVATE}:
            raise StudioError(f"region {region.region_id!r} has unknown kind {region.kind!r}")
        region = region.resolved(height)
        if not (0 <= region.x0 < region.x1 <= width and 0 <= region.y0 < region.y1 <= height):
            raise StudioError(f"region {region.region_id!r} is out of page bounds")
        resolved.append(region)

    if not resolved:
        raise StudioError("at least one region is required")

    # Full, exactly-once coverage.
    owner: dict[tuple[int, int], str] = {}
    for region in resolved:
        for y in range(region.y0, region.y1):  # type: ignore[arg-type]
            for x in range(region.x0, region.x1):
                if (x, y) in owner:
                    raise StudioError(
                        f"regions {owner[(x, y)]!r} and {region.region_id!r} overlap at {(x, y)}"
                    )
                owner[(x, y)] = region.region_id
    for y in range(height):
        for x in range(width):
            if (x, y) not in owner:
                raise StudioError(f"page cell {(x, y)} is not covered by any region")

    resolved.sort(key=lambda r: (r.y0 or 0, r.x0, r.region_id))
    return resolved


def _region_of(regions: list[Region], x: int, y: int) -> Region:
    for region in regions:
        if region.contains(x, y):
            return region
    raise StudioError(f"no region owns cell {(x, y)}")


def find_crossings(
    matrix: list[list[int]],
    regions: list[Region],
) -> list[dict[str, Any]]:
    """Find ink runs that cross a seam between an approved and a private region.

    A crossing is a pair of orthogonally adjacent filled cells that belong to
    different regions, one approved and one private.  We report *where* the
    stroke crosses (seam coordinate), never the private pixel values.
    """

    height = len(matrix)
    width = len(matrix[0]) if height else 0
    regions = [r.resolved(height) for r in regions]
    crossings: list[dict[str, Any]] = []

    def consider(x1: int, y1: int, x2: int, y2: int) -> None:
        if not (0 <= x1 < width and 0 <= x2 < width and 0 <= y1 < height and 0 <= y2 < height):
            return
        if not (matrix[y1][x1] and matrix[y2][x2]):
            return
        r1 = _region_of(regions, x1, y1)
        r2 = _region_of(regions, x2, y2)
        if r1.region_id == r2.region_id:
            return
        kinds = {r1.kind, r2.kind}
        if kinds != {APPROVED, PRIVATE}:
            return
        axis = "vertical" if y1 == y2 else "horizontal"
        if axis == "vertical":
            seam = max(x1, x2)  # boundary column index (right cell)
            coord = {"axis": axis, "seam": seam, "row": y1}
        else:
            seam = max(y1, y2)
            coord = {"axis": axis, "seam": seam, "col": x1}
        coord["approved_region"] = r1.region_id if r1.kind == APPROVED else r2.region_id
        coord["private_region"] = r1.region_id if r1.kind == PRIVATE else r2.region_id
        crossings.append(coord)

    for y in range(height):
        for x in range(width):
            consider(x, y, x + 1, y)  # horizontal neighbour
            consider(x, y, x, y + 1)  # vertical neighbour

    # De-duplicate by (axis, seam, row/col).
    unique: dict[tuple[Any, ...], dict[str, Any]] = {}
    for c in crossings:
        key = (c["axis"], c["seam"], c.get("row"), c.get("col"))
        unique[key] = c
    return sorted(unique.values(), key=lambda c: (c["axis"], c["seam"], c.get("row", -1), c.get("col", -1)))


# ---------------------------------------------------------------- verifier


class Verifier:
    """Holds sealed handoffs and sources; issues bounded proofs on demand."""

    def __init__(self, *, verifier_id: str = "verifier", secret: str = "local-verifier", store_dir: str | Path | None = None):
        self.verifier_id = verifier_id
        self._secret = secret
        self.store_dir = Path(store_dir) if store_dir is not None else None
        self._sessions: dict[str, dict[str, Any]] = {}
        self._sources: dict[str, list[list[int]]] = {}
        if self.store_dir is not None:
            self.store_dir.mkdir(parents=True, exist_ok=True)
            self._path = self.store_dir / "verifier.json"
            if self._path.exists():
                self._load()
        else:
            self._path = None

    # ---------- persistence (sources deliberately not persisted) ----------

    def _load(self) -> None:
        assert self._path is not None
        state = json.loads(self._path.read_text(encoding="utf-8"))
        self._sessions = state.get("sessions", {})

    def _persist(self) -> None:
        if self._path is None:
            return
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps({"sessions": self._sessions}, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        tmp.replace(self._path)

    # ---------- sealing ----------

    def _seal(self, payload: dict[str, Any]) -> str:
        return canonical_hash({"payload": payload, "attestor": self.verifier_id, "secret": self._secret})

    def _sealed(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {"payload": payload, "attestor": self.verifier_id, "seal": self._seal(payload)}

    def verify_seal(self, sealed: dict[str, Any]) -> bool:
        payload = sealed.get("payload")
        if not isinstance(payload, dict):
            raise AttestationError("sealed object has no payload")
        if sealed.get("attestor") != self.verifier_id:
            raise AttestationError(f"sealed by unknown attestor {sealed.get('attestor')!r}")
        return sealed.get("seal") == self._seal(payload)

    # ---------- intake witnessing ----------

    def intake_witness(
        self,
        matrix: list[list[int]],
        regions: Iterable[Region | dict[str, Any]],
        *,
        design: str = "reopen_source",
        retain_full_source: bool | None = None,
        reopen_allowed: bool = True,
        authorization_epoch: int = 1,
    ) -> dict[str, Any]:
        """Witness one actual print and record its bounded verification state.

        Two deliverable designs are supported; the museum picks one:

        * ``reopen_source`` (chosen default): the verifier keeps the full page
          and may lawfully reopen it, so a late seam-crossing challenge is
          answerable.  The private region is still never read back unless a
          challenge needs its seam.
        * ``local_proofs``: the verifier keeps only the per-region proofs
          signed at intake; they survive revocation but can never resolve a
          late cross-seam linkage.
        """

        if design not in {"reopen_source", "local_proofs"}:
            raise StudioError(f"unknown verification design {design!r}")
        if retain_full_source is None:
            retain_full_source = design == "reopen_source"

        height = len(matrix)
        width = len(matrix[0]) if height else 0
        if height == 0 or width == 0:
            raise StudioError("cannot witness an empty page")
        if any(len(row) != width for row in matrix):
            raise StudioError("matrix is not rectangular")

        partition = partition_page(regions, width, height)
        matrix_hash = canonical_hash(matrix)

        approved_attestations: dict[str, dict[str, Any]] = {}
        private_descriptions: dict[str, dict[str, Any]] = {}

        for region in partition:
            cells = [
                {"x": x, "y": y, "v": matrix[y][x]}
                for y in range(region.y0, region.y1)  # type: ignore[arg-type]
                for x in range(region.x0, region.x1)
            ]
            slice_matrix = [
                [matrix[y][x] for x in range(region.x0, region.x1)]
                for y in range(region.y0, region.y1)  # type: ignore[arg-type]
            ]
            if region.kind == APPROVED:
                payload = {
                    "kind": "approved_region_attestation",
                    "handoff_matrix_hash": matrix_hash,
                    "region": region.to_dict(),
                    "cells": cells,  # public by definition
                    "slice_hash": canonical_hash(slice_matrix),
                    "authorization_epoch": authorization_epoch,
                }
                approved_attestations[region.region_id] = self._sealed(payload)
            else:
                # Non-readback: a commitment only.
                payload = {
                    "kind": "private_region_description",
                    "handoff_matrix_hash": matrix_hash,
                    "region": region.to_dict(),
                    "cell_count": len(cells),
                    "filled_count": sum(c["v"] for c in cells),
                    "slice_hash": canonical_hash(slice_matrix),
                    "readback": False,
                    "authorization_epoch": authorization_epoch,
                }
                private_descriptions[region.region_id] = self._sealed(payload)

        session_id = "wtn_" + canonical_hash(
            {"v": self.verifier_id, "m": matrix_hash, "regions": [r.to_dict() for r in partition]}
        )[:24]
        handoff_id = "hnd_" + canonical_hash({"session": session_id, "verifier": self.verifier_id})[:24]

        session = {
            "session_id": session_id,
            "handoff_id": handoff_id,
            "verifier_id": self.verifier_id,
            "matrix_hash": matrix_hash,
            "viewport": {"width": width, "height": height},
            "regions": [r.to_dict() for r in partition],
            "approved_attestations": approved_attestations,
            "private_descriptions": private_descriptions,
            "design": design,
            "full_source_retained": bool(retain_full_source),
            "reopen_allowed": bool(reopen_allowed),
            "authorization_epoch": authorization_epoch,
            "revocations": [],
        }

        self._sessions[handoff_id] = session
        # The full source lives only in verifier memory (not persisted, not
        # sealed into the public session record).
        if retain_full_source:
            self._sources[handoff_id] = copy.deepcopy(matrix)
        self._persist()
        return copy.deepcopy(session)

    def get_session(self, handoff_id: str) -> dict[str, Any]:
        session = self._sessions.get(handoff_id)
        if session is None:
            raise StudioError(f"unknown handoff {handoff_id!r}")
        return copy.deepcopy(session)

    # ---------- authorization ----------

    def authorization_state(self, handoff_id: str) -> dict[str, Any]:
        session = self._sessions.get(handoff_id)
        if session is None:
            raise StudioError(f"unknown handoff {handoff_id!r}")
        return {
            "handoff_id": handoff_id,
            "authorization_epoch": session["authorization_epoch"],
            "revocations": copy.deepcopy(session["revocations"]),
            "reopen_allowed": session["reopen_allowed"],
            "full_source_retained": session["full_source_retained"],
            "source_present": handoff_id in self._sources,
            "can_reopen": bool(session["reopen_allowed"] and handoff_id in self._sources),
        }

    def revoke_reopen(self, handoff_id: str, *, epoch: int | None = None) -> dict[str, Any]:
        session = self._sessions.get(handoff_id)
        if session is None:
            raise StudioError(f"unknown handoff {handoff_id!r}")
        session["reopen_allowed"] = False
        session["revocations"].append(
            {
                "epoch": epoch if epoch is not None else session["authorization_epoch"] + 1,
                "action": "reopen_revoked",
            }
        )
        if epoch is not None:
            session["authorization_epoch"] = epoch
        self._persist()
        return self.authorization_state(handoff_id)

    def authorization_evidence(self, handoff_id: str) -> dict[str, Any]:
        """Sealed authorization history the archive can re-check later.

        This lets the archive audit *when* a reopen grant was revoked, so it
        can decide which attestations still stand.  It never carries page
        pixels.
        """

        state = self.authorization_state(handoff_id)
        payload = {
            "kind": "authorization_evidence",
            "handoff_id": handoff_id,
            "authorization_epoch": state["authorization_epoch"],
            "revocations": state["revocations"],
            "reopen_allowed": state["reopen_allowed"],
            "full_source_retained": state["full_source_retained"],
        }
        return self._sealed(payload)

    def verify_authorization_evidence(self, handoff_id: str, evidence: dict[str, Any]) -> dict[str, Any]:
        if not self.verify_seal(evidence):
            raise AttestationError("authorization evidence failed seal verification")
        payload = evidence["payload"]
        if payload.get("kind") != "authorization_evidence" or payload.get("handoff_id") != handoff_id:
            raise AttestationError("authorization evidence does not belong to this handoff")
        return {
            "valid": True,
            "handoff_id": handoff_id,
            "authorization_epoch": payload["authorization_epoch"],
            "reopen_allowed": payload["reopen_allowed"],
            "revocation_count": len(payload["revocations"]),
        }

    def drop_source(self, handoff_id: str) -> None:
        """The verifier no longer holds a reopenable full-page handoff."""

        self._sources.pop(handoff_id, None)
        session = self._sessions.get(handoff_id)
        if session is not None:
            session["full_source_retained"] = False
            self._persist()

    # ---------- serving public parts ----------

    def serve_approved(
        self,
        handoff_id: str,
        request_region_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Hand over actual, boundary-contained proof for approved regions only.

        This is the evidence for explicitly requested *public* parts.  It is
        always available (the attestations were sealed at print time and do not
        depend on the source still being reopenable).
        """

        session = self._sessions.get(handoff_id)
        if session is None:
            raise StudioError(f"unknown handoff {handoff_id!r}")

        selected = request_region_ids or list(session["approved_attestations"])
        out: dict[str, Any] = {}
        for rid in selected:
            att = session["approved_attestations"].get(rid)
            if att is None:
                # Never satisfy a request for a private region with public data.
                if rid in session["private_descriptions"]:
                    raise DisclosureError(
                        f"region {rid!r} is private; no readback proof can be served for it"
                    )
                raise StudioError(f"unknown region {rid!r}")
            if not self.verify_seal(att):
                raise AttestationError(f"approved attestation for {rid!r} failed verification")
            out[rid] = copy.deepcopy(att)
        return {
            "handoff_id": handoff_id,
            "served": sorted(out),
            "attestations": out,
            "whole_page_witness": False,
        }

    # ---------- late linkage challenge ----------

    def challenge_linkage(
        self,
        handoff_id: str,
        *,
        axis: str | None = None,
        seam: int | None = None,
    ) -> dict[str, Any]:
        """Answer a seam-crossing challenge with a minimal, sealed proof.

        If the source can be reopened: scan the seam(s) and return *which*
        strokes crossed (seam coordinates) plus a seal.  The private pixel
        values are never included.

        If the source can no longer be reopened: the crossing is unprovable.
        Only the pre-signed public attestations remain, and the response
        explicitly refuses to become a whole-page witness.
        """

        session = self._sessions.get(handoff_id)
        if session is None:
            raise StudioError(f"unknown handoff {handoff_id!r}")
        state = self.authorization_state(handoff_id)

        if not state["can_reopen"]:
            return {
                "handoff_id": handoff_id,
                "proven": False,
                "reason": "reopen_not_available",
                "linkage_unprovable": True,
                "public_attestations_available": sorted(session["approved_attestations"]),
                "whole_page_witness": False,
                "private_cells_exposed": False,
                "note": "the private region is no longer lawfully reopenable; "
                "the crossing cannot be proven and the public text must not be "
                "used to infer it",
            }

        matrix = self._sources[handoff_id]
        regions = [Region(**r) for r in session["regions"]]
        crossings = find_crossings(matrix, regions)
        if axis is not None:
            crossings = [c for c in crossings if c["axis"] == axis]
        if seam is not None:
            crossings = [c for c in crossings if c["seam"] == seam]

        minimal_payload = {
            "kind": "linkage_minimal_proof",
            "handoff_matrix_hash": session["matrix_hash"],
            "authorization_epoch": session["authorization_epoch"],
            "crossings": crossings,
            # Explicitly: identify the stroke, do not copy the seal.
            "private_cells_exposed": False,
            "whole_page_disclosed": False,
        }
        proof = self._sealed(minimal_payload)
        return {
            "handoff_id": handoff_id,
            "proven": bool(crossings),
            "crossings": crossings,
            "minimal_proof": proof,
            "dispute_provable": bool(crossings),
            "whole_page_witness": False,
            "private_cells_exposed": False,
        }

    def verify_minimal_proof(self, handoff_id: str, proof: dict[str, Any]) -> bool:
        if not self.verify_seal(proof):
            raise AttestationError("minimal proof failed seal verification")
        payload = proof["payload"]
        if payload.get("kind") != "linkage_minimal_proof":
            raise AttestationError("not a linkage minimal proof")
        if payload.get("handoff_matrix_hash") != self._sessions.get(handoff_id, {}).get("matrix_hash"):
            raise AttestationError("minimal proof does not belong to this handoff")
        if payload.get("private_cells_exposed"):
            raise DisclosureError("minimal proof illegally exposes private cells")
        return True

    # ---------- independent verification of a public attestation ----------

    def verify_approved_attestation(self, att: dict[str, Any]) -> dict[str, Any]:
        """Check a boundary-contained approved attestation on its own."""

        if not self.verify_seal(att):
            raise AttestationError("approved attestation failed seal verification")
        payload = att["payload"]
        if payload.get("kind") != "approved_region_attestation":
            raise AttestationError("not an approved-region attestation")
        region = Region(**payload["region"])
        cells = payload["cells"]
        width = region.x1 - region.x0
        height = region.y1 - region.y0  # type: ignore[operator]
        grid = [[0] * width for _ in range(height)]
        for cell in cells:
            x, y = cell["x"], cell["y"]
            if not region.contains(x, y):
                raise DisclosureError(
                    f"attestation cell {(x, y)} lies outside declared region {region.region_id!r}"
                )
            grid[y - region.y0][x - region.x0] = cell["v"]  # type: ignore[operator]
        if canonical_hash(grid) != payload["slice_hash"]:
            raise AttestationError("attestation slice hash mismatch")
        expected = sum(1 for row in grid for v in row if v)
        return {
            "valid": True,
            "region_id": region.region_id,
            "bounds": region.to_dict(),
            "filled_cells": expected,
            "boundary_contained": True,
        }
