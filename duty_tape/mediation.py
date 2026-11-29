"""Mediation desk: independent intake and adjudication of excerpt pages.

The mediation desk receives a dispute over a concrete shift.  It keeps the
requested shift, the intake time, and the exact columns it is authorized to
view.  It then plugs the arriving excerpt/package into the *current*
verification contract and returns one of three dispositions:

* ``verified_source``  -- the page is proved to come from the named position of
  the real sealed volume ("已核为本案来源"), and a formal certified ruling can
  be issued when the evidence is complete;
* ``readable_unproven`` -- the page can be read but its source is not yet proved
  ("摘页可阅但尚不能证明来源"); this is also what a disconnected countersign
  request leaves behind;
* ``mismatch`` -- the content or the delegation does not match the case
  ("内容或委托不符").

A decision reader may open only the case's approved columns; other rows and
columns are never exposed.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Sequence

from .canonical import canonical_bytes
from .excerpt import (
    VERDICT_MISMATCH,
    VERDICT_UNPROVEN,
    VERDICT_VERIFIED,
    ExcerptError,
    build_excerpt_package,
    excerpt_text,
    parse_table,
    verify_excerpt_package,
)
from .receiver import utc_now
from .sealer import TestSealer

DISPOSITION_VERIFIED = "已核为本案来源"
DISPOSITION_UNPROVEN = "摘页可阅但尚不能证明来源"
DISPOSITION_MISMATCH = "内容或委托不符"

CASES_SCHEMA = "duty-tape.mediation-cases/v1"


@dataclass
class MediationRequest:
    case_id: str
    batch: str
    shift: Dict[str, str]
    approved_columns: List[str]
    intake_at: str
    source_artifact_id: str | None = None
    source_digest: str | None = None
    expected_positions: List[int] | None = None
    dependency_digests: Dict[str, str] = field(default_factory=dict)
    checked_columns: List[str] | None = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "case_id": self.case_id,
            "batch": self.batch,
            "shift": dict(self.shift),
            "approved_columns": list(self.approved_columns),
            "intake_at": self.intake_at,
            "source_artifact_id": self.source_artifact_id,
            "source_digest": self.source_digest,
            "expected_positions": list(self.expected_positions)
            if self.expected_positions is not None
            else None,
            "dependency_digests": dict(self.dependency_digests),
            "checked_columns": list(self.checked_columns)
            if self.checked_columns is not None
            else None,
        }

    @classmethod
    def from_dict(cls, obj: Dict[str, Any]) -> "MediationRequest":
        return cls(
            case_id=obj["case_id"],
            batch=obj["batch"],
            shift=dict(obj.get("shift", {})),
            approved_columns=list(obj.get("approved_columns", [])),
            intake_at=obj["intake_at"],
            source_artifact_id=obj.get("source_artifact_id"),
            source_digest=obj.get("source_digest"),
            expected_positions=obj.get("expected_positions"),
            dependency_digests=dict(obj.get("dependency_digests", {})),
            checked_columns=obj.get("checked_columns"),
        )


class MediationDesk:
    """Durable mediation desk.  ``root`` is optional; without it, in-memory."""

    def __init__(
        self,
        sealer: TestSealer,
        *,
        root: str | os.PathLike[str] | None = None,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self.sealer = sealer
        self.clock = clock
        self.root = Path(root) if root is not None else None
        self.requests: Dict[str, MediationRequest] = {}
        self.results: Dict[str, Dict[str, Any]] = {}
        if self.root is not None:
            self.root.mkdir(parents=True, exist_ok=True)
            self._load()

    # --------------------------------------------------------------- storage

    def _cases_path(self) -> Path | None:
        return (self.root / "cases.json") if self.root is not None else None

    def _load(self) -> None:
        path = self._cases_path()
        if path is None or not path.exists():
            return
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        for req in data.get("requests", []):
            request = MediationRequest.from_dict(req)
            self.requests[request.case_id] = request
        self.results = dict(data.get("results", {}))

    def _persist(self) -> None:
        path = self._cases_path()
        if path is None:
            return
        tmp = path.with_name(path.name + ".tmp")
        payload = {
            "schema": CASES_SCHEMA,
            "requests": [r.to_dict() for r in self.requests.values()],
            "results": self.results,
        }
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, sort_keys=True, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    # --------------------------------------------------------------- intake

    def accept(
        self,
        *,
        case_id: str,
        batch: str,
        shift: Mapping[str, str],
        approved_columns: Sequence[str],
        intake_at: str | None = None,
        source_artifact_id: str | None = None,
        source_digest: str | None = None,
        expected_positions: Sequence[int] | None = None,
        dependency_digests: Mapping[str, str] | None = None,
        checked_columns: Sequence[str] | None = None,
    ) -> Dict[str, Any]:
        if case_id in self.requests:
            raise ExcerptError(f"case {case_id!r} was already accepted")
        if not approved_columns:
            raise ExcerptError("a case must authorize at least one column")
        request = MediationRequest(
            case_id=case_id,
            batch=batch,
            shift=dict(shift),
            approved_columns=list(approved_columns),
            intake_at=intake_at or self.clock(),
            source_artifact_id=source_artifact_id,
            source_digest=source_digest,
            expected_positions=list(expected_positions) if expected_positions is not None else None,
            dependency_digests=dict(dependency_digests or {}),
            checked_columns=list(checked_columns) if checked_columns is not None else None,
        )
        self.requests[case_id] = request
        self._persist()
        return request.to_dict()

    def request(self, case_id: str) -> MediationRequest:
        try:
            return self.requests[case_id]
        except KeyError as exc:
            raise ExcerptError(f"no such case: {case_id!r}") from exc

    def shrink_scope(
        self,
        case_id: str,
        *,
        approved_columns: Sequence[str],
        checked_columns: Sequence[str] | None = None,
    ) -> Dict[str, Any]:
        """Narrow the columns this case may view (e.g. to the shift only)."""
        request = self.request(case_id)
        if not set(approved_columns).issubset(set(request.approved_columns)):
            raise ExcerptError("a narrowed scope must be a subset of the original approval")
        request.approved_columns = list(approved_columns)
        request.checked_columns = list(checked_columns) if checked_columns is not None else None
        self._persist()
        return request.to_dict()

    # ----------------------------------------------------------- adjudicate

    def adjudicate(
        self,
        case_id: str,
        package: Any,
        *,
        request_columns: Sequence[str] | None = None,
        expected_dependency_digests: Mapping[str, str] | None = None,
        require_ruling: bool = True,
    ) -> Dict[str, Any]:
        """Plug a real excerpt into the current contract and decide the case."""
        request = self.request(case_id)
        deps = dict(request.dependency_digests)
        if expected_dependency_digests:
            deps.update({k: v for k, v in expected_dependency_digests.items()})

        if request_columns is not None:
            req_cols = list(request_columns)
        elif request.checked_columns is not None:
            req_cols = list(request.checked_columns)
        else:
            req_cols = list(request.approved_columns)

        # A bare page with no position witness is readable but proves nothing.
        if _is_raw_page(package):
            raw_rows = _raw_page_rows(package)
            clipped = [
                {c: row.get(c, "") for c in request.approved_columns} for row in raw_rows
            ]
            return self._record(
                request,
                req_cols,
                verification_verdict=VERDICT_UNPROVEN,
                rows=clipped,
                columns=list(request.approved_columns),
                positions=[],
                reasons=["page was supplied without a position witness; its source is unproved"],
            )

        verification = verify_excerpt_package(
            package,
            self.sealer,
            request_columns=req_cols,
            approved_columns=request.approved_columns,
            expected_case_id=case_id,
            expected_batch=request.batch,
            expected_source_digest=request.source_digest,
            expected_positions=request.expected_positions,
            dependency_digests=deps or None,
        )

        disposition = {
            VERDICT_VERIFIED: DISPOSITION_VERIFIED,
            VERDICT_UNPROVEN: DISPOSITION_UNPROVEN,
            VERDICT_MISMATCH: DISPOSITION_MISMATCH,
        }[verification.verdict]

        certificate = None
        if verification.verdict == VERDICT_VERIFIED and require_ruling:
            certificate = self._seal_ruling(request, verification, req_cols)

        return self._record(
            request,
            req_cols,
            verification_verdict=verification.verdict,
            rows=verification.rows,
            columns=verification.columns,
            positions=verification.positions,
            reasons=verification.reasons,
            certificate=certificate,
            witness_payload=verification.payload,
        )

    def _record(
        self,
        request: MediationRequest,
        req_cols: Sequence[str],
        *,
        verification_verdict: str,
        rows: Sequence[Mapping[str, str]],
        columns: Sequence[str],
        positions: Sequence[int],
        reasons: Sequence[str],
        certificate: Dict[str, Any] | None = None,
        witness_payload: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        disposition = {
            VERDICT_VERIFIED: DISPOSITION_VERIFIED,
            VERDICT_UNPROVEN: DISPOSITION_UNPROVEN,
            VERDICT_MISMATCH: DISPOSITION_MISMATCH,
        }[verification_verdict]
        result: Dict[str, Any] = {
            "case_id": request.case_id,
            "verdict": verification_verdict,
            "disposition": disposition,
            "requested_columns": list(req_cols),
            "view_columns": list(columns),
            "rows": [dict(r) for r in rows],
            "positions": list(positions),
            "reasons": list(reasons),
            "shift": dict(request.shift),
            "original_order": request.to_dict(),
            "certificate": certificate,
            "adjudicated_at": self.clock(),
        }

        previous = self.results.get(request.case_id) or {}
        if verification_verdict == VERDICT_VERIFIED:
            # A successful ruling becomes the reader-facing outcome and is
            # remembered even if a later bad presentation is attempted.  Store a
            # copy so persisting never sees a self-reference.
            snapshot = {k: v for k, v in result.items() if k != "last_verified"}
            result["last_verified"] = snapshot
            self.results[request.case_id] = result
        else:
            # Do not let a failed attempt erase an already-issued ruling.  Keep
            # the latest attempt for audit, but preserve the verified view.
            result["last_verified"] = previous.get("last_verified")
            self.results[request.case_id] = result
        self._persist()
        return result


    def _seal_ruling(self, request: MediationRequest, verification, req_cols: Sequence[str]) -> Dict[str, Any]:
        payload = {
            "schema": "duty-tape.mediation-ruling/v1",
            "case_id": request.case_id,
            "batch": request.batch,
            "shift": dict(request.shift),
            "source_artifact_id": request.source_artifact_id
            or (verification.payload or {}).get("source_artifact_id"),
            "source_digest": request.source_digest
            or (verification.payload or {}).get("source_digest"),
            "volume_root": (verification.payload or {}).get("volume_root"),
            "positions": verification.positions,
            "columns": list(req_cols),
            "verdict": verification.verdict,
            "disposition": DISPOSITION_VERIFIED,
            "ruled_at": self.clock(),
        }
        return self.sealer.seal(payload)

    # ------------------------------------------------------------ reader view

    def open_for_reader(self, case_id: str, columns: Sequence[str] | None = None) -> Dict[str, Any]:
        """Open the case for the deciding party, limited to approved columns."""
        request = self.request(case_id)
        result = self.results.get(case_id)
        if result is None:
            raise ExcerptError(f"case {case_id!r} has not been adjudicated")
        approved = list(request.approved_columns)
        wanted = list(columns) if columns is not None else approved
        if not set(wanted).issubset(set(approved)):
            raise ExcerptError("decision reader may only open approved columns")
        verified = result.get("last_verified") if result.get("verdict") != VERDICT_VERIFIED else result
        view_rows = [
            {c: row.get(c, "") for c in wanted} for row in (verified or {}).get("rows", [])
        ]
        return {
            "case_id": case_id,
            "disposition": result["disposition"],
            "verdict": result["verdict"],
            "last_verified_disposition": (verified or {}).get("disposition"),
            "last_verified_certificate": (verified or {}).get("certificate"),
            "shift": dict(request.shift),
            "reader_columns": wanted,
            "rows": view_rows,
            "excerpt": excerpt_text(view_rows, wanted) if wanted else "",
            "certificate": result.get("certificate") or (verified or {}).get("certificate"),
            "original_order": request.to_dict(),
        }


# ------------------------------------------------------------------- helpers


def _is_raw_page(package: Any) -> bool:
    """A bare page: raw CSV text or a dict of just rows, with no sealed witness."""
    if isinstance(package, str):
        return True
    if isinstance(package, dict) and "witness" not in package:
        return "csv" in package or "rows" in package or "body" in package
    return False


def _raw_page_rows(package: Any) -> List[Dict[str, str]]:
    text = ""
    if isinstance(package, str):
        text = package
    elif isinstance(package, dict):
        if isinstance(package.get("csv"), str):
            text = package["csv"]
        elif isinstance(package.get("body"), str):
            text = package["body"]
        elif isinstance(package.get("rows"), list):
            combined: List[str] = []
            for row in package["rows"]:
                if isinstance(row, dict):
                    combined.append(";".join(f"{k}={v}" for k, v in row.items()))
            return [dict(r) for r in package["rows"] if isinstance(r, dict)]
    if not text.strip():
        return []
    _, rows = parse_table(text)
    return rows


# ------------------------------------------------------------------- issuer


def countersign(
    artifact: Dict[str, Any],
    sealer: TestSealer,
    *,
    case_id: str,
    positions: Sequence[int],
    columns: Sequence[str],
    issued_at: str,
    batch: str | None = None,
    mediator: str | None = None,
    signer: str = "issuing-desk",
    registry: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Minimal live countersign by a still-authorized issuing desk.

    The issuing desk checks the original volume at the actual positions and
    signs back only the columns permitted for this presentation.  Callers that
    cannot reach the desk simply never get this package and must leave the case
    as ``readable_unproven``.

    ``registry`` (optional) enforces the sealing boundary: after the volume is
    closed and before the desk leaves, it may sign **one** position-bound proof
    per (case, volume, signer).  A second attempt for the same tuple is refused
    so a narrowed authorization cannot be bypassed by re-signing a broader set.
    """
    if artifact["header"].get("kind") != "duty":
        raise ExcerptError("countersign must reference the duty volume")
    if batch is not None and artifact["header"].get("batch") != batch:
        raise ExcerptError("countersign request names a different batch")

    key = f"{case_id}|{artifact.get('digest')}|{signer}"
    if registry is not None:
        if key in registry:
            raise ExcerptError(
                "this volume was already countersigned once for this case; a "
                "narrowed scope must be answered from the existing proof"
            )
        registry[key] = {
            "case_id": case_id,
            "source_digest": artifact.get("digest"),
            "positions": list(positions),
            "columns": list(columns),
            "issued_at": issued_at,
        }

    return build_excerpt_package(
        artifact,
        sealer,
        case_id=case_id,
        positions=positions,
        columns=columns,
        approved_columns=columns,
        issued_at=issued_at,
        mode="countersign",
        mediator=mediator,
        signer=signer,
    )
