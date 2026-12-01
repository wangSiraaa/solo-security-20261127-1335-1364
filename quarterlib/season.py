"""Quarterly registry: case intake, sealing, reopening and plate tracking.

The registry is deliberately persistence-friendly: every case, report and
plate can be exported to plain JSON and re-imported by a stranger library that
only has the standard library available, so an external reviewer reproduces the
same arbitration solely from the original sealed documents.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from .engine import (
    ArbitrationReport,
    Case,
    Plate,
    PrefDoc,
    arbitrate,
    exchange_plate,
    issue_plates,
    resolve_effective_documents,
)

SEALED = "sealed"
REJECTED = "rejected"
HELD = "held"
SIGNED_STATUS = "signed"
REOPENED = "reopened"


def _doc_from_dict(data: dict) -> PrefDoc:
    return PrefDoc(
        doc_id=data["doc_id"],
        season=data["season"],
        subject=data["subject"],
        subject_kind=data["subject_kind"],
        ranking=tuple(data["ranking"]),
        witnessed=data["witnessed"],
        signed=data["signed"],
        witnessed_at=data.get("witnessed_at"),
        deadline=data["deadline"],
        supersedes=data.get("supersedes"),
        supersedes_extra=tuple(data.get("supersedes_extra", ())),
    )


def _case_from_dict(data: dict) -> Case:
    return Case(
        case_id=data["case_id"],
        season=data["season"],
        owners=tuple(data["owners"]),
        seats=tuple(data["seats"]),
        deadline=data["deadline"],
        docs=[_doc_from_dict(d) for d in data["docs"]],
        proposed=data.get("proposed"),
        cabinet={k: tuple(v) for k, v in data.get("cabinet", {}).items()},
        plates={pid: Plate(**p) for pid, p in data.get("plates", {}).items()},
    )


def case_to_dict(case: Case) -> dict:
    return {
        "case_id": case.case_id,
        "season": case.season,
        "owners": list(case.owners),
        "seats": list(case.seats),
        "deadline": case.deadline,
        "docs": [d.__dict__ | {"ranking": list(d.ranking)} for d in case.docs],
        "proposed": case.proposed,
        "cabinet": {k: list(v) for k, v in case.cabinet.items()},
        "plates": {pid: p.__dict__ for pid, p in case.plates.items()},
    }


class SeasonRegistry:
    """In-memory registry with JSON export/import for cross-library review."""

    def __init__(self, root: Optional[Path] = None):
        self.root = Path(root) if root else None
        self.cases: dict[str, Case] = {}
        self.reports: dict[str, ArbitrationReport] = {}
        self.restriction_sheets: dict[str, list[dict]] = {}
        if self.root:
            self.root.mkdir(parents=True, exist_ok=True)

    # -- intake ------------------------------------------------------------ #
    def open_case(self, case: Case) -> None:
        if case.case_id in self.cases:
            raise ValueError(f"case already on file: {case.case_id}")
        self.cases[case.case_id] = case
        self.restriction_sheets[case.case_id] = []
        self._save_case(case)

    def seal_doc(self, case_id: str, doc: PrefDoc) -> None:
        """File a sealed preference envelope into an existing case."""
        case = self.cases[case_id]
        if any(d.doc_id == doc.doc_id for d in case.docs):
            raise ValueError(f"duplicate doc id: {doc.doc_id}")
        case.docs.append(doc)
        self._save_case(case)

    def replace_doc(self, case_id: str, new_doc: PrefDoc) -> None:
        """A replacement must explicitly name the old document it supersedes."""
        if new_doc.supersedes is None:
            raise ValueError("replacement must name the superseded document")
        self.seal_doc(case_id, new_doc)

    def add_restriction_sheet(self, case_id: str, day: str,
                              cabinet: dict[str, tuple[str, ...]]) -> dict:
        """Run one physical cabinet day; several restricted sheets per season
        may be tried, each preserving the original sealed evidence."""
        case = self.cases[case_id]
        case.cabinet = dict(cabinet)
        report = arbitrate(case)
        self.reports[case_id] = report
        entry = {"day": day, "cabinet": {k: list(v) for k, v in cabinet.items()},
                 "report": report.to_dict()}
        self.restriction_sheets[case_id].append(entry)
        self._save_case(case)
        self._save_report(case_id, report)
        # Only an unopposed, fully signable sheet mints key plates.
        from .engine import SIGNED as _SIGNED
        if report.status == _SIGNED:
            issue_plates(case, report.chosen, tag=f"day-{day}")
        self._save_case(case)
        return entry

    def reopen(self, case_id: str) -> Case:
        """Reopen a held/rejected case in-season for another restriction sheet.

        Plates never exist for held cases; previously issued plates on a
        re-signed case are reclaimed by ``issue_plates`` before new ones mint.
        """
        if case_id not in self.cases:
            raise KeyError(case_id)
        return self.cases[case_id]

    def exchange(self, case_id: str, old_plate_id: str, new_seat: str,
                 day: str) -> Plate:
        case = self.cases[case_id]
        plate = exchange_plate(case, old_plate_id, new_seat, tag=f"day-{day}")
        self._save_case(case)
        return plate

    # -- tracing ----------------------------------------------------------- #
    def trace(self, case_id: str) -> dict:
        """Trace every decision back to original sealed documents."""
        case = self.cases[case_id]
        effective, defects = resolve_effective_documents(case)
        return {
            "case_id": case_id,
            "sealed_docs": [
                {
                    "doc_id": d.doc_id,
                    "subject": d.subject,
                    "supersedes": d.supersedes,
                    "witnessed_at": d.witnessed_at,
                    "deadline": d.deadline,
                }
                for d in case.docs
            ],
            "effective_docs": {s: d.doc_id for s, d in effective.items()},
            "evidence_defects": defects,
            "restriction_sheets": self.restriction_sheets.get(case_id, []),
            "plates": {pid: p.__dict__ for pid, p in case.plates.items()},
        }

    # -- persistence ------------------------------------------------------- #
    def _save_case(self, case: Case) -> None:
        if not self.root:
            return
        path = self.root / case.case_id
        path.mkdir(parents=True, exist_ok=True)
        (path / "case.json").write_text(
            json.dumps(case_to_dict(case), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _save_report(self, case_id: str, report: ArbitrationReport) -> None:
        if not self.root:
            return
        path = self.root / case_id / "reports"
        path.mkdir(parents=True, exist_ok=True)
        (path / f"report-{len(self.restriction_sheets[case_id])}.json").write_text(
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def export_bundle(self, case_id: str, bundle_dir: Path) -> Path:
        """Self-contained bundle a stranger library can re-adjudicate offline."""
        case = self.cases[case_id]
        bundle_dir = Path(bundle_dir)
        bundle_dir.mkdir(parents=True, exist_ok=True)
        (bundle_dir / "case.json").write_text(
            json.dumps(case_to_dict(case), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        trace_data = self.trace(case_id)
        (bundle_dir / "registry-trace.json").write_text(
            json.dumps(trace_data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return bundle_dir


def review_bundle(bundle_dir: Path) -> ArbitrationReport:
    """Stranger-library review: rebuild the case and re-run arbitration."""
    data = json.loads(Path(bundle_dir, "case.json").read_text(encoding="utf-8"))
    case = _case_from_dict(data)
    return arbitrate(case)
