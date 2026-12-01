"""Proof-sheet tracing: identify which recipients an edge-cropped scan proves.

The studio sends trial proof sheets to reviewers.  When a layout is locked the
printer sets the reviewer's assigned dot-matrix mark in the page margin.  The
*actually delivered* page is authoritative: if a narrow line, a substituted
glyph or pre-existing ink dots knock a mark cell off the paper grid, the mark
must not be registered from the ideal template.  A signed item therefore binds
the real delivered page (a lock) with the licence batch (an admission) and the
dots that really landed on paper.

A checker receives a crop of unknown origin together with a reading direction
and the set of possible horizontal start cells.  ``?`` marks an unmeasurable
cell.  Every cell in one scan must share a single translation: you may not pick
a different offset per cell.  The checker lists every recipient whose real
delivered page is consistent with the scan, plus the compatible positions.

Custody is independently tracked in a lending/transfer ledger.  A recipient may
legally hand the signed item to another workshop; same-day hand-offs have an
order.  An inquiry may be sent to a person only when the last custodian at the
disputed moment is the same on *every still-compatible proof-sheet path*.
Otherwise the trace is stored as pending and no name list is made public.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Iterable

from .errors import ProofError

_DIRECTIONS = {
    "ltr": "ltr",
    "left-to-right": "ltr",
    "left_to_right": "ltr",
    "forward": "ltr",
    "rtl": "rtl",
    "right-to-left": "rtl",
    "right_to_left": "rtl",
    "reverse": "rtl",
}


def normalize_direction(value: str | None) -> str:
    if value is None:
        return "ltr"
    key = value.strip().lower()
    if key not in _DIRECTIONS:
        raise ProofError(f"unknown reading direction {value!r}; use 'ltr' or 'rtl'")
    return _DIRECTIONS[key]


def _as_rows(value: Any, *, allow_unknown: bool, what: str) -> tuple[str, ...]:
    """Normalize a string or list-of-strings into a rectangular row tuple."""

    if isinstance(value, str):
        rows = [value]
    elif isinstance(value, (list, tuple)):
        rows = list(value)
    else:
        raise ProofError(f"{what} must be a string or a list of strings")
    if not rows:
        raise ProofError(f"{what} must not be empty")
    if not all(isinstance(row, str) for row in rows):
        raise ProofError(f"{what} rows must be strings")
    widths = {len(row) for row in rows}
    if len(widths) != 1:
        raise ProofError(f"{what} rows must all have the same width")
    width = next(iter(widths))
    if width == 0:
        raise ProofError(f"{what} rows must not be empty")
    allowed = {"0", "1"} | ({"?"} if allow_unknown else set())
    for row in rows:
        for ch in row:
            if ch not in allowed:
                raise ProofError(
                    f"{what} may only contain 0/1" + (" and ?" if allow_unknown else "")
                    + f"; found {ch!r}"
                )
    return tuple(rows)


def _parse_dt(occurred: str) -> datetime:
    if not isinstance(occurred, str):
        raise ProofError("transfer time must be an ISO-8601 string")
    try:
        dt = datetime.fromisoformat(occurred)
    except ValueError as exc:
        raise ProofError(f"invalid ISO-8601 time {occurred!r}") from exc
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _time_key(occurred: str, seq: int) -> tuple[datetime, int]:
    if not isinstance(seq, int) or isinstance(seq, bool):
        raise ProofError("same-day order must be an integer")
    return (_parse_dt(occurred), seq)


@dataclass(frozen=True)
class SignedItem:
    """One signed-off proof sheet: real delivered page + licence batch."""

    item_id: str
    recipient: str
    lock_id: str
    admission_id: str
    pattern: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "recipient": self.recipient,
            "lock_id": self.lock_id,
            "admission_id": self.admission_id,
            "pattern": list(self.pattern),
        }

    @staticmethod
    def from_dict(raw: dict[str, Any]) -> "SignedItem":
        return SignedItem(
            item_id=raw["item_id"],
            recipient=raw["recipient"],
            lock_id=raw["lock_id"],
            admission_id=raw["admission_id"],
            pattern=_as_rows(raw["pattern"], allow_unknown=False, what="delivered pattern"),
        )


@dataclass(frozen=True)
class Transfer:
    """One legal hand-off of a signed item to another holder."""

    item_id: str
    to_person: str
    occurred: str
    seq: int = 0
    from_person: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "to_person": self.to_person,
            "occurred": self.occurred,
            "seq": self.seq,
            "from_person": self.from_person,
        }

    @staticmethod
    def from_dict(raw: dict[str, Any]) -> "Transfer":
        return Transfer(
            item_id=raw["item_id"],
            to_person=raw["to_person"],
            occurred=raw["occurred"],
            seq=int(raw.get("seq", 0)),
            from_person=raw.get("from_person"),
        )


def _int_set(value: Any, what: str) -> set[int] | None:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return {value}
    try:
        return {int(v) for v in value}
    except (TypeError, ValueError) as exc:
        raise ProofError(f"{what} must be an integer or an iterable of integers") from exc


def match_positions(
    page: Iterable[str],
    scan: Iterable[str],
    *,
    direction: str = "ltr",
    starts: Iterable[int] | None = None,
    row_starts: Iterable[int] | None = None,
) -> list[dict[str, Any]]:
    """Return every single-translation placement of ``scan`` on ``page``.

    Each returned position is one translation ``(x, y)`` shared by *all* scan
    cells.  ``?`` cells are unmeasurable and never constrain a match.
    """

    page = _as_rows(page, allow_unknown=False, what="page pattern")
    scan = _as_rows(scan, allow_unknown=True, what="scan")
    direction = normalize_direction(direction)

    ph, pw = len(page), len(page[0])
    sh, sw = len(scan), len(scan[0])
    if sh > ph or sw > pw:
        return []

    if row_starts is None:
        row_candidates = range(0, ph - sh + 1)
    else:
        row_candidates = sorted(_int_set(row_starts, "row_starts") or set())

    if starts is None:
        if direction == "ltr":
            leading_candidates = range(0, pw - sw + 1)
        else:
            leading_candidates = range(sw - 1, pw)
    else:
        leading_candidates = sorted(_int_set(starts, "starts") or set())

    positions: list[dict[str, Any]] = []
    for dy in row_candidates:
        if dy < 0 or dy + sh > ph:
            continue
        for leading in leading_candidates:
            ok = True
            for r in range(sh):
                for c in range(sw):
                    cell = scan[r][c]
                    if cell == "?":
                        continue
                    col = leading + c if direction == "ltr" else leading - c
                    if col < 0 or col >= pw or page[dy + r][col] != cell:
                        ok = False
                        break
                if not ok:
                    break
            if ok:
                positions.append({"x": leading, "y": dy, "direction": direction})
    return positions


def normalize_pattern(value: Any, *, allow_unknown: bool = False, what: str = "pattern") -> tuple[str, ...]:
    """Public helper to normalize a dot pattern into a rectangular row tuple."""

    return _as_rows(value, allow_unknown=allow_unknown, what=what)


class ProofRegistry:
    """Signed proof items, transfer ledger, traces and attributed claims."""

    normalize_pattern = staticmethod(normalize_pattern)

    def __init__(self, store_dir: str | Path | None = None):
        self.store_dir = Path(store_dir) if store_dir is not None else None
        self._items: dict[str, SignedItem] = {}
        self._transfers: dict[str, list[Transfer]] = {}
        self._traces: list[dict[str, Any]] = []
        self._claims: dict[str, dict[str, Any]] = {}
        if self.store_dir is not None:
            (self.store_dir / "proofs").mkdir(parents=True, exist_ok=True)
            self._load()

    # ---------- persistence ----------

    def _state_path(self) -> Path:
        assert self.store_dir is not None
        return self.store_dir / "proofs" / "state.json"

    def _load(self) -> None:
        path = self._state_path()
        if not path.exists():
            return
        raw = json.loads(path.read_text(encoding="utf-8"))
        for item in raw.get("items", []):
            signed = SignedItem.from_dict(item)
            self._items[signed.item_id] = signed
        for transfer in raw.get("transfers", []):
            t = Transfer.from_dict(transfer)
            self._transfers.setdefault(t.item_id, []).append(t)
        self._traces = list(raw.get("traces", []))
        self._claims = dict(raw.get("claims", {}))

    def _save(self) -> None:
        if self.store_dir is None:
            return
        path = self._state_path()
        tmp = path.with_suffix(".json.tmp")
        payload = {
            "items": [i.to_dict() for i in self._items.values()],
            "transfers": [t.to_dict() for ts in self._transfers.values() for t in ts],
            "traces": self._traces,
            "claims": self._claims,
        }
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        tmp.replace(path)

    # ---------- signed items ----------

    def add_item(
        self,
        item_id: str,
        recipient: str,
        lock_id: str,
        admission_id: str,
        pattern: Any,
    ) -> SignedItem:
        if not item_id or not recipient or not lock_id or not admission_id:
            raise ProofError("item id, recipient, delivered page and licence batch are all required")
        if item_id in self._items:
            raise ProofError(f"proof item {item_id!r} is already registered")
        rows = _as_rows(pattern, allow_unknown=False, what="delivered pattern")
        item = SignedItem(
            item_id=item_id,
            recipient=recipient,
            lock_id=lock_id,
            admission_id=admission_id,
            pattern=rows,
        )
        self._items[item_id] = item
        self._save()
        return item

    def item(self, item_id: str) -> SignedItem:
        if item_id not in self._items:
            raise ProofError(f"unknown proof item {item_id!r}")
        return self._items[item_id]

    def list_items(self) -> list[dict[str, Any]]:
        return [self._items[k].to_dict() for k in sorted(self._items)]

    # ---------- transfer ledger ----------

    def add_transfer(
        self,
        item_id: str,
        to_person: str,
        occurred: str,
        *,
        seq: int = 0,
        from_person: str | None = None,
    ) -> Transfer:
        if item_id not in self._items:
            raise ProofError(f"cannot transfer unknown proof item {item_id!r}")
        if not to_person:
            raise ProofError("transfer target is required")
        _time_key(occurred, seq)  # validate early
        transfer = Transfer(
            item_id=item_id,
            to_person=to_person,
            occurred=occurred,
            seq=seq,
            from_person=from_person,
        )
        self._transfers.setdefault(item_id, []).append(transfer)
        self._save()
        return transfer

    def transfers(self, item_id: str) -> list[Transfer]:
        return sorted(
            self._transfers.get(item_id, []),
            key=lambda t: _time_key(t.occurred, t.seq),
        )

    def custodian_at(self, item_id: str, at_key: tuple[datetime, int]) -> str | None:
        """Last lawful holder at the disputed moment, or None if inconsistent."""

        item = self.item(item_id)
        holder = item.recipient
        ambiguous = False
        for transfer in self.transfers(item_id):
            if _time_key(transfer.occurred, transfer.seq) <= at_key:
                if transfer.from_person is not None and transfer.from_person != holder:
                    # A hand-off whose sender did not hold the item then is not
                    # a coherent path; refuse to attribute a single custodian.
                    ambiguous = True
                holder = transfer.to_person
        return None if ambiguous else holder

    # ---------- tracing a scan ----------

    def trace(
        self,
        scan: Any,
        *,
        direction: str = "ltr",
        starts: Iterable[int] | None = None,
        row_starts: Iterable[int] | None = None,
        at: str | None = None,
        at_seq: int = 0,
        note: str | None = None,
    ) -> dict[str, Any]:
        scan_rows = _as_rows(scan, allow_unknown=True, what="scan")
        direction = normalize_direction(direction)
        at_key = (_parse_dt(at) if at is not None else datetime.max, at_seq)

        matches: list[tuple[SignedItem, list[dict[str, Any]]]] = []
        for item in self._items.values():
            positions = match_positions(
                item.pattern,
                scan_rows,
                direction=direction,
                starts=starts,
                row_starts=row_starts,
            )
            if positions:
                matches.append((item, positions))

        compatible = [
            {
                "item_id": item.item_id,
                "recipient": item.recipient,
                "lock_id": item.lock_id,
                "admission_id": item.admission_id,
                "positions": positions,
            }
            for item, positions in matches
        ]
        recipients = sorted({c["recipient"] for c in compatible})

        custody = {item.item_id: self.custodian_at(item.item_id, at_key) for item, _ in matches}
        targets = {value for value in custody.values() if value is not None}

        if not matches:
            status = "none"
        elif any(value is None for value in custody.values()):
            status = "pending"
        elif len(targets) == 1:
            status = "named"
        else:
            status = "pending"

        target = next(iter(targets)) if status == "named" else None
        inquiry = {
            "status": status,
            "target": target,
            # Never publish a name list while the paths disagree or are empty.
            # When named, the published list is the sole custody target, not the
            # item owners whose pages happened to match the scan.
            "public_recipients": [target] if status == "named" else None,
        }

        trace_record = {
            "trace_id": self._next_trace_id(),
            "scan": list(scan_rows),
            "direction": direction,
            "starts": None if starts is None else sorted(_int_set(starts, "starts") or set()),
            "row_starts": None if row_starts is None else sorted(_int_set(row_starts, "row_starts") or set()),
            "at": at,
            "at_seq": at_seq,
            "note": note,
            "compatible": compatible,
            "compatible_recipients": recipients,
            "custody": custody,
            "inquiry": inquiry,
        }

        claim_id: str | None = None
        if status == "named":
            claim_id = f"claim_{trace_record['trace_id']}"
            self._claims[claim_id] = {
                "claim_id": claim_id,
                "trace_id": trace_record["trace_id"],
                "target": target,
                "recipients": recipients,
                "at": at,
                "at_seq": at_seq,
                "pages": [
                    {
                        "item_id": c["item_id"],
                        "lock_id": c["lock_id"],
                        "admission_id": c["admission_id"],
                        "recipient": c["recipient"],
                        "positions": c["positions"],
                    }
                    for c in compatible
                ],
                "note": note,
            }
        trace_record["claim_id"] = claim_id
        self._traces.append(trace_record)
        self._save()
        return trace_record

    # ---------- review / recall ----------

    def _next_trace_id(self) -> str:
        return f"trace_{len(self._traces) + 1:04d}"

    def pending_traces(self) -> list[dict[str, Any]]:
        return [t for t in self._traces if t["inquiry"]["status"] == "pending"]

    def traces(self) -> list[dict[str, Any]]:
        return list(self._traces)

    def recall_claim(self, claim_id: str) -> dict[str, Any]:
        if claim_id not in self._claims:
            raise ProofError(f"unknown claim {claim_id!r}")
        return self._claims[claim_id]

    def claims(self) -> list[dict[str, Any]]:
        return [self._claims[k] for k in sorted(self._claims)]
