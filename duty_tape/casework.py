"""Persisted motion casework: delegation registry, tally, and window delivery.

A *case* binds one motion to the exact duty table that was active when the
motion's deadline was registered ("截止时所依当日已启用的值班表"), together
with the locker table that duty table pins.  The bound digests are recorded in
the case so a later re-activation or a freshly hung roster cannot silently move
an already-opened case to a different roster (see Example 5).

Individual delegation routes stay inside the branch (``personal_routes``); the
reader window only receives the per-branch approve/oppose/abstain/unrealised
counts plus the motion and volume delivery (``window_view``).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from .ballots import (
    ElectionResult,
    book_readiness,
    open_volume,
    parse_records_csv,
    resolve_branches,
    tally_motion,
)
from .canonical import canonical_bytes, sha256_bytes
from .receiver import RecoveryTerminal


CASE_SCHEMA = "duty-tape.case/v1"


class CaseError(RuntimeError):
    pass


def _atomic_write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, sort_keys=True, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _parse_thresholds(spec: Any) -> Dict[str, int]:
    """Accept ``{"branch": n}`` or ``"E=2,W=1"`` or ``"E=2;W=1"``."""
    if spec is None:
        return {}
    if isinstance(spec, dict):
        return {str(b).strip(): int(n) for b, n in spec.items()}
    if isinstance(spec, (list, tuple)):
        items = spec
    else:
        text = str(spec).strip()
        if text.startswith("{"):
            return {str(b).strip(): int(n) for b, n in json.loads(text).items()}
        items = [part for part in text.replace(";", ",").split(",") if part.strip()]
    out: Dict[str, int] = {}
    for item in items:
        branch, sep, num = str(item).partition("=")
        if not sep or not branch.strip():
            raise CaseError(f"bad threshold entry {item!r}; expected BRANCH=N")
        out[branch.strip()] = int(num)
    return out


class CaseStore:
    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        terminal: RecoveryTerminal | None = None,
    ) -> None:
        self.terminal = terminal or RecoveryTerminal(root)
        self.root = self.terminal.root
        self.cases_dir = self.root / "motions"

    # ------------------------------------------------------------------ paths

    def _case_path(self, motion_id: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in motion_id)
        return self.cases_dir / safe / "case.json"

    def load_case(self, motion_id: str) -> Dict[str, Any]:
        path = self._case_path(motion_id)
        case = _load_json(path, None)
        if case is None:
            raise CaseError(f"no case registered for motion {motion_id!r}")
        return case

    def case_dir(self, motion_id: str) -> Path:
        return self._case_path(motion_id).parent

    def _save(self, case: Dict[str, Any]) -> None:
        _atomic_write_json(self._case_path(case["motion"]["motion_id"]), case)

    def list_cases(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        if self.cases_dir.exists():
            for p in sorted(self.cases_dir.glob("*/case.json")):
                out.append(_load_json(p, {}))
        return out

    # -------------------------------------------------------- roster binding

    def _resolve_roster(
        self,
        *,
        duty_digest: Optional[str],
        lockers_digest: Optional[str],
    ) -> tuple[Dict[str, Any], Dict[str, Any]]:
        if duty_digest is None:
            entry = self.terminal.current_manifest().get("artifacts", {}).get("duty")
            if entry is None:
                raise CaseError("no active duty table to bind the motion to")
            duty_digest = entry["digest"]
        duty_art = self.terminal.get_artifact(duty_digest)
        if duty_art is None:
            raise CaseError(f"duty artifact {duty_digest} is not in the verified store")
        if self.terminal.is_revoked(duty_art):
            raise CaseError(f"duty artifact {duty_digest} has been revoked")

        # The locker table is precisely the one this duty table pins.
        pinned_lockers = None
        for dep in duty_art["header"].get("dependencies", []):
            if dep.get("kind") == "lockers":
                pinned_lockers = dep["digest"]
                break
        if lockers_digest is None:
            if pinned_lockers is None:
                raise CaseError("duty table does not pin a locker table")
            lockers_digest = pinned_lockers
        elif pinned_lockers is not None and lockers_digest != pinned_lockers:
            raise CaseError(
                "requested locker table is not the one pinned by the bound duty table"
            )
        lockers_art = self.terminal.get_artifact(lockers_digest)
        if lockers_art is None:
            raise CaseError(f"locker artifact {lockers_digest} is not in the verified store")
        if self.terminal.is_revoked(lockers_art):
            raise CaseError(f"locker artifact {lockers_digest} has been revoked")
        return duty_art, lockers_art

    # ------------------------------------------------------------- register

    def register_case(
        self,
        *,
        motion_id: str,
        date: Optional[str],
        allow_retransfer: bool,
        records: Sequence[Dict[str, str]] | str,
        branch_links: Sequence[Dict[str, str]] | str = (),
        volume: Optional[str] = None,
        applicant: Optional[str] = None,
        thresholds: Any = None,
        duty_digest: Optional[str] = None,
        lockers_digest: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Register a motion's delegation registry and bind its duty table.

        Whichever duty table is active at this instant becomes the case's
        cutoff roster; the bound digest is stored in the case and never
        re-derived afterwards.
        """
        duty_art, lockers_art = self._resolve_roster(
            duty_digest=duty_digest, lockers_digest=lockers_digest
        )
        recs = parse_records_csv(records) if isinstance(records, str) else [
            {k: str(v).strip() for k, v in r.items()} for r in records
        ]
        links = parse_records_csv(branch_links) if isinstance(branch_links, str) else [
            {k: str(v).strip() for k, v in r.items()} for r in branch_links
        ]
        case: Dict[str, Any] = {
            "schema": CASE_SCHEMA,
            "motion": {
                "motion_id": motion_id,
                "date": date,
                "allow_retransfer": bool(allow_retransfer),
            },
            "duty_digest": duty_art["digest"],
            "duty_artifact_id": duty_art["artifact_id"],
            "duty_batch": duty_art["header"]["batch"],
            "duty_generation": duty_art["header"]["generation"],
            "lockers_digest": lockers_art["digest"],
            "records": recs,
            "branch_links": links,
            "volumes": {},
            "created_at": self.terminal.clock(),
        }
        if volume is not None:
            case["volumes"][volume] = {
                "thresholds": _parse_thresholds(thresholds),
                "applicant": applicant,
                "issued": False,
                "ticket": None,
            }
        self._save(case)
        self.terminal._event(
            "case_registered",
            motion_id=motion_id,
            duty_digest=duty_art["digest"],
            lockers_digest=lockers_art["digest"],
            allow_retransfer=bool(allow_retransfer),
            records=len(recs),
        )
        return case

    # ---------------------------------------------------------- amendments

    def add_records(
        self, motion_id: str, records: Sequence[Dict[str, str]] | str
    ) -> Dict[str, Any]:
        case = self.load_case(motion_id)
        recs = parse_records_csv(records) if isinstance(records, str) else [
            {k: str(v).strip() for k, v in r.items()} for r in records
        ]
        case["records"].extend(recs)
        self._save(case)
        self.terminal._event("case_records_added", motion_id=motion_id, added=len(recs))
        return case

    def add_branch_links(
        self, motion_id: str, links: Sequence[Dict[str, str]] | str
    ) -> Dict[str, Any]:
        case = self.load_case(motion_id)
        rows = parse_records_csv(links) if isinstance(links, str) else [
            {k: str(v).strip() for k, v in r.items()} for r in links
        ]
        case["branch_links"].extend(rows)
        self._save(case)
        self.terminal._event("case_branch_links_added", motion_id=motion_id, added=len(rows))
        return case

    # ------------------------------------------------------------- volumes

    def add_volume(
        self,
        motion_id: str,
        *,
        volume: str,
        thresholds: Any,
        applicant: Optional[str] = None,
    ) -> Dict[str, Any]:
        case = self.load_case(motion_id)
        case["volumes"][volume] = {
            "thresholds": _parse_thresholds(thresholds),
            "applicant": applicant,
            "issued": False,
            "ticket": None,
        }
        self._save(case)
        self.terminal._event("case_volume_added", motion_id=motion_id, volume=volume)
        return case

    # ---------------------------------------------------------- computation

    def _rows_for_case(self, case: Dict[str, Any]) -> tuple[List[Dict[str, str]], List[Dict[str, str]]]:
        duty_art = self.terminal.get_artifact(case["duty_digest"])
        lockers_art = self.terminal.get_artifact(case["lockers_digest"])
        if duty_art is None or lockers_art is None:
            raise CaseError("bound roster artifacts are no longer in the store")
        if self.terminal.is_revoked(duty_art) or self.terminal.is_revoked(lockers_art):
            raise CaseError("bound roster artifacts have been revoked")
        return (
            parse_records_csv(duty_art["body"]),
            parse_records_csv(lockers_art["body"]),
        )

    def tally(self, motion_id: str, *, frozen: bool = False) -> ElectionResult:
        """Compute the live tally, or replay the frozen settlement if one exists.

        Once ``settle`` stores a settlement number the case reports that frozen
        result on re-tally, so a later authorisation on the same motion cannot
        retroactively rewrite an opened case's counts.
        """
        case = self.load_case(motion_id)
        if frozen and case.get("settlement"):
            return self._election_from_settlement(case)
        duty_rows, locker_rows = self._rows_for_case(case)
        resolver = resolve_branches(
            duty_rows=duty_rows,
            locker_rows=locker_rows,
            branch_links=case.get("branch_links", []),
            motion_id=motion_id,
            motion_date=case["motion"].get("date"),
        )
        return tally_motion(
            motion=case["motion"],
            records=case.get("records", []),
            resolver=resolver,
        )

    def settle(self, motion_id: str) -> Dict[str, Any]:
        """Freeze the current tally under a settlement number ("结票号")."""
        case = self.load_case(motion_id)
        election = self.tally(motion_id)
        settlement = {
            "settlement_id": sha256_bytes(
                canonical_bytes(
                    {
                        "motion_id": motion_id,
                        "duty_digest": case["duty_digest"],
                        "branch_totals": election.branch_totals,
                        "ballots": election.ballots,
                        "unrealised": election.unrealised,
                    }
                )
            ),
            "book_batch": case.get("duty_batch"),
            "duty_digest": case["duty_digest"],
            "branch_totals": election.branch_totals,
            "ballots": election.ballots,
            "unrealised": election.unrealised,
            "contest": election.contest,
            "status": election.status,
            "settled_at": self.terminal.clock(),
        }
        case["settlement"] = settlement
        self._save(case)
        self.terminal._event(
            "case_settled",
            motion_id=motion_id,
            settlement_id=settlement["settlement_id"],
        )
        return settlement

    def _election_from_settlement(self, case: Dict[str, Any]) -> ElectionResult:
        settlement = case["settlement"]
        return ElectionResult(
            motion_id=case["motion"]["motion_id"],
            motion_date=case["motion"].get("date"),
            allow_retransfer=bool(case["motion"].get("allow_retransfer")),
            status=settlement.get("status", "ok"),
            suspended_reason=None,
            branch_totals=settlement.get("branch_totals", {}),
            ballots=settlement.get("ballots", []),
            unrealised=settlement.get("unrealised", []),
            contest=settlement.get("contest", []),
            unknown_people=[],
            unresolved_seats=[],
        )

    def personal_routes(self, motion_id: str) -> List[Dict[str, Any]]:
        """Per-origin delegation routes, kept inside the branch for challenge."""
        return self.tally(motion_id).ballots

    def window_view(self, motion_id: str) -> Dict[str, Any]:
        """Deliver tallies + volume/book information to the reader window.

        Deliberately excludes individual delegation routes.
        """
        case = self.load_case(motion_id)
        election = self.tally(motion_id, frozen=True)
        volumes: List[Dict[str, Any]] = []
        for name, spec in sorted(case.get("volumes", {}).items()):
            readiness = book_readiness(
                election,
                applicant=spec.get("applicant"),
                volume=name,
                branch_thresholds=spec.get("thresholds", {}),
            )
            volumes.append(
                {
                    "volume": name,
                    "applicant": spec.get("applicant"),
                    "thresholds": spec.get("thresholds", {}),
                    "issued": bool(spec.get("issued")),
                    "ticket": spec.get("ticket"),
                    "readiness": readiness,
                }
            )
        return {
            "motion_id": motion_id,
            "motion_date": case["motion"].get("date"),
            "book_batch": case.get("duty_batch"),
            "duty_artifact_id": case.get("duty_artifact_id"),
            "status": election.status,
            "suspended_reason": election.suspended_reason,
            "branch_totals": election.branch_totals,
            "volumes": volumes,
        }

    def open(self, motion_id: str, volume: str) -> Dict[str, Any]:
        """Open (issue) one volume once, if it meets its own thresholds.

        A different volume arriving in the same batch is judged by its own
        thresholds independently.  Re-opening an already-issued volume returns
        the same ticket without reopening it.
        """
        case = self.load_case(motion_id)
        spec = case.get("volumes", {}).get(volume)
        if spec is None:
            raise CaseError(f"no open agreement for volume {volume!r} on motion {motion_id!r}")
        thresholds = spec.get("thresholds") or {}
        if not thresholds:
            raise CaseError(
                f"volume {volume!r} has no branch approve thresholds; sign the open agreement first"
            )
        if spec.get("applicant") is None:
            raise CaseError(
                f"volume {volume!r} has no applicant; sign the open agreement first"
            )
        if spec.get("issued"):
            return {
                "issued": True,
                "already_issued": True,
                "ticket": spec.get("ticket"),
                "volume": volume,
                "applicant": spec.get("applicant"),
                "readiness": book_readiness(
                    self.tally(motion_id, frozen=True),
                    applicant=spec.get("applicant"),
                    volume=volume,
                    branch_thresholds=thresholds,
                ),
            }

        # The first opening freezes the settlement so later authorisations on
        # the same motion cannot retroactively rewrite this case's numbers.
        if not case.get("settlement"):
            self.settle(motion_id)
            case = self.load_case(motion_id)
            spec = case["volumes"][volume]

        election = self.tally(motion_id, frozen=True)
        decision = open_volume(
            election,
            applicant=spec.get("applicant"),
            volume=volume,
            branch_thresholds=thresholds,
        )
        if decision["issued"]:
            spec["issued"] = True
            spec["ticket"] = decision["ticket"]
            self._save(case)
            self.terminal._event(
                "volume_opened",
                motion_id=motion_id,
                volume=volume,
                applicant=spec.get("applicant"),
            )
        return decision
