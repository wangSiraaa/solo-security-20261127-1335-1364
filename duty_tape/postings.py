"""Position history (岗位沿革) reconstruction for review posts.

A ``postings`` table is an ordered, line-oriented event log.  Each row is one
of:

* a base assignment (``target`` empty): a person holds ``post_id`` over the
  half-open interval ``[start, end)``.  ``end`` may be empty for an
  open-ended assignment.
* an amendment (``target`` names an original ``record_id``):

  - ``supplement`` (补刊): a corrected re-issue that overrides the named
    fields (``start``/``end``/``person_id``/``post_id``/``name``) of the
    targeted record;
  - ``transfer`` (调岗): reassigns the targeted record to another person or
    post from the given time;
  - ``revoke`` (撤销): cancels the targeted record.

Amendments must state the original record they act on.  Rows whose target is
missing, already revoked, or whose action is unknown are recorded as
diagnostics and have no effect, so that only *valid* amendments change the
effective timeline.

Identity is the stable ``person_id`` -- the same person may appear under
different names over time (改名), and one post may change holder (换人).  The
handling interval of an assignment is ``[start, min(end, next_start))`` where
``next_start`` is the start of the next assignment to the same post, so that a
later holder automatically truncates the previous one.  Intervals are
left-closed and right-open (左闭右开).

``handlers_between`` returns everyone who actually touched the post during a
disputed period -- the previous holder of the post is included whenever their
interval overlaps the start of the dispute.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

AMEND_ACTIONS = ("supplement", "transfer", "revoke")
BASE_ACTIONS = ("", "assign")
REQUIRED_COLUMNS = ("record_id", "post_id", "person_id", "start")


class PostingsError(ValueError):
    pass


def parse_instant(value: str) -> datetime:
    """Parse an ISO-8601 instant into an aware ``datetime`` (UTC default)."""
    if value is None or not str(value).strip():
        raise PostingsError("empty instant")
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise PostingsError(f"bad instant {value!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def coerce_instant(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    return parse_instant(value)


@dataclass
class _Raw:
    record_id: str
    post_id: str
    person_id: str
    name: str
    locker_id: str
    start: str
    end: str
    action: str
    target: str
    note: str
    line: int


@dataclass
class _Effective:
    record_id: str
    post_id: str
    person_id: str
    name: str
    locker_id: str
    start: Optional[datetime]
    end: Optional[datetime]
    start_raw: str
    end_raw: str
    revoked: bool = False


@dataclass(frozen=True)
class Interval:
    post_id: str
    person_id: str
    name: str
    locker_id: str
    start: datetime
    end: Optional[datetime]  # None means open-ended
    record_id: str

    def contains(self, moment: datetime) -> bool:
        return self.start <= moment and (self.end is None or moment < self.end)

    def overlaps(self, start: datetime, end: datetime) -> bool:
        lower = max(self.start, start)
        upper = end if self.end is None else min(self.end, end)
        return lower < upper


@dataclass
class Handler:
    person_id: str
    name: str
    locker_ids: List[str] = field(default_factory=list)
    record_ids: List[str] = field(default_factory=list)
    names_seen: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, object]:
        return {
            "person_id": self.person_id,
            "name": self.name,
            "locker_ids": list(self.locker_ids),
            "record_ids": list(self.record_ids),
            "names_seen": list(self.names_seen),
        }


class PostingsTable:
    """Parsed and reconciled position history."""

    def __init__(self, body: str) -> None:
        self.diagnostics: List[str] = []
        self._raw = self._parse(body)
        self._intervals = self._reconcile()

    # -------------------------------------------------------------- parsing

    def _parse(self, body: str) -> List[_Raw]:
        reader = csv.DictReader(io.StringIO(body))
        if reader.fieldnames is None:
            raise PostingsError("postings table has no header")
        missing = [c for c in REQUIRED_COLUMNS if c not in reader.fieldnames]
        if missing:
            raise PostingsError(f"postings table missing column(s): {', '.join(missing)}")
        rows: List[_Raw] = []
        for line, raw in enumerate(reader, start=2):
            rid = (raw.get("record_id") or "").strip()
            if not rid and not any((v or "").strip() for v in raw.values()):
                continue  # tolerate fully blank line
            if not rid:
                self.diagnostics.append(f"line {line}: record without record_id skipped")
                continue
            rows.append(
                _Raw(
                    record_id=rid,
                    post_id=(raw.get("post_id") or "").strip(),
                    person_id=(raw.get("person_id") or "").strip(),
                    name=(raw.get("name") or "").strip(),
                    locker_id=(raw.get("locker_id") or "").strip(),
                    start=(raw.get("start") or "").strip(),
                    end=(raw.get("end") or "").strip(),
                    action=(raw.get("action") or "").strip().lower(),
                    target=(raw.get("target") or "").strip(),
                    note=(raw.get("note") or "").strip(),
                    line=line,
                )
            )
        return rows

    # ----------------------------------------------------------- reconcile

    def _reconcile(self) -> Dict[str, List[Interval]]:
        base: Dict[str, _Effective] = {}
        order: List[str] = []

        for row in self._raw:
            if row.target:
                continue  # amendment, handled below
            if row.record_id in base:
                self.diagnostics.append(
                    f"line {row.line}: duplicate record_id {row.record_id!r} ignored"
                )
                continue
            if row.action not in BASE_ACTIONS:
                self.diagnostics.append(
                    f"line {row.line}: base record {row.record_id!r} has "
                    f"amendment action {row.action!r}; treated as base assignment"
                )
            if not row.start:
                self.diagnostics.append(
                    f"line {row.line}: record {row.record_id!r} has no start; ignored"
                )
                continue
            try:
                start = parse_instant(row.start)
            except PostingsError as exc:
                self.diagnostics.append(f"line {row.line}: {exc}; ignored")
                continue
            try:
                end = parse_instant(row.end) if row.end else None
            except PostingsError as exc:
                self.diagnostics.append(f"line {row.line}: {exc}; end left open")
                end = None
            base[row.record_id] = _Effective(
                record_id=row.record_id,
                post_id=row.post_id,
                person_id=row.person_id,
                name=row.name,
                locker_id=row.locker_id,
                start=start,
                end=end,
                start_raw=row.start,
                end_raw=row.end,
            )
            order.append(row.record_id)

        for row in self._raw:
            if not row.target:
                continue
            if row.action not in AMEND_ACTIONS:
                self.diagnostics.append(
                    f"line {row.line}: amendment {row.record_id!r} has unknown "
                    f"action {row.action!r}; ignored"
                )
                continue
            target = base.get(row.target)
            if target is None:
                self.diagnostics.append(
                    f"line {row.line}: {row.action} targets unknown record "
                    f"{row.target!r}; ignored (original record required)"
                )
                continue
            if target.revoked:
                self.diagnostics.append(
                    f"line {row.line}: {row.action} targets already revoked record "
                    f"{row.target!r}; ignored"
                )
                continue
            if row.action == "revoke":
                target.revoked = True
                continue
            # supplement / transfer: override named fields
            if row.person_id:
                target.person_id = row.person_id
            if row.name:
                target.name = row.name
            if row.post_id:
                target.post_id = row.post_id
            if row.locker_id:
                target.locker_id = row.locker_id
            if row.start:
                try:
                    target.start = parse_instant(row.start)
                    target.start_raw = row.start
                except PostingsError as exc:
                    self.diagnostics.append(f"line {row.line}: {exc}; start unchanged")
            if row.end:
                try:
                    target.end = parse_instant(row.end)
                    target.end_raw = row.end
                except PostingsError as exc:
                    self.diagnostics.append(f"line {row.line}: {exc}; end unchanged")

        grouped: Dict[str, List[_Effective]] = {}
        for rid in order:
            rec = base[rid]
            if rec.revoked:
                continue
            if not rec.post_id or not rec.person_id:
                self.diagnostics.append(
                    f"record {rec.record_id!r}: missing post_id/person_id; ignored"
                )
                continue
            if rec.start is None:
                continue
            grouped.setdefault(rec.post_id, []).append(rec)

        intervals: Dict[str, List[Interval]] = {}
        for post_id, recs in grouped.items():
            recs.sort(key=lambda r: (r.start, r.record_id))  # type: ignore[arg-type]
            out: List[Interval] = []
            for i, rec in enumerate(recs):
                nxt = recs[i + 1] if i + 1 < len(recs) else None
                end = rec.end
                if nxt is not None and (end is None or nxt.start < end):
                    end = nxt.start
                if end is not None and end <= rec.start:  # type: ignore[operator]
                    # Fully truncated (equal/overlapping start); later record wins.
                    if end < rec.start:  # type: ignore[operator]
                        self.diagnostics.append(
                            f"record {rec.record_id!r}: non-positive interval skipped"
                        )
                    continue
                out.append(
                    Interval(
                        post_id=post_id,
                        person_id=rec.person_id,
                        name=rec.name,
                        locker_id=rec.locker_id,
                        start=rec.start,
                        end=end,
                        record_id=rec.record_id,
                    )
                )
            intervals[post_id] = out
        return intervals

    # --------------------------------------------------------------- query

    def posts(self) -> List[str]:
        return sorted(self._intervals)

    def has_post(self, post_id: str) -> bool:
        return post_id in self._intervals

    def timeline(self, post_id: str) -> List[Interval]:
        return list(self._intervals.get(post_id, []))

    def handlers_between(
        self,
        post_id: str,
        start: str | datetime,
        end: str | datetime | None = None,
    ) -> List[Handler]:
        """People who handled ``post_id`` during the disputed period.

        ``end`` omitted (or equal to ``start``) means a single instant.  The
        set includes any previous holder whose interval overlaps the start of
        the dispute.
        """
        s = coerce_instant(start)
        point = end is None or (isinstance(end, str) and not end.strip())
        e = None if point else coerce_instant(end)
        if e is not None and e == s:
            point = True

        found: Dict[str, Handler] = {}
        for iv in self._intervals.get(post_id, []):
            hit = iv.contains(s) if point else iv.overlaps(s, e)  # type: ignore[arg-type]
            if not hit:
                continue
            handler = found.get(iv.person_id)
            if handler is None:
                handler = Handler(person_id=iv.person_id, name=iv.name)
                found[iv.person_id] = handler
            if iv.record_id not in handler.record_ids:
                handler.record_ids.append(iv.record_id)
            if iv.locker_id and iv.locker_id not in handler.locker_ids:
                handler.locker_ids.append(iv.locker_id)
            if iv.name and iv.name not in handler.names_seen:
                handler.names_seen.append(iv.name)
            if iv.name:
                handler.name = iv.name
        return [found[k].to_dict() for k in sorted(found)]

    def to_dict(self) -> Dict[str, object]:
        return {
            "posts": {
                post: [
                    {
                        "person_id": iv.person_id,
                        "name": iv.name,
                        "locker_id": iv.locker_id,
                        "start": iv.start.isoformat(),
                        "end": iv.end.isoformat() if iv.end else None,
                        "record_id": iv.record_id,
                    }
                    for iv in intervals
                ]
                for post, intervals in self._intervals.items()
            },
            "diagnostics": list(self.diagnostics),
        }


def load_postings(body: str) -> PostingsTable:
    return PostingsTable(body)
