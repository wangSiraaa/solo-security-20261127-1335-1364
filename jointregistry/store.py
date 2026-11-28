"""In-memory record store and JSON loaders.

The five fixed registry directories provide the base dataset.  Exercise
scenarios are *overlays*: they add extra profiles, receipts, logs and points
without rewriting the submitted base records, and every overlay receipt
carries an explicit ``batch`` so old evidence can never be recycled for a
later reissue.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .intervals import Interval
from .model import LogBook, LogPeriod, Point, Profile, Receipt


@dataclass
class RecordStore:
    profiles: dict[str, Profile]
    receipts: list[Receipt]
    receipt_batch: dict[str, str]
    books: dict[str, LogBook]
    points: dict[str, Point]
    """points: line-owner-submitted real identifiers."""

    # ---- lookups -------------------------------------------------------

    def profile_or_none(self, unit: str) -> Optional[Profile]:
        return self.profiles.get(unit)

    def receipts_for(self, point: str, batch: Optional[str] = None) -> list[Receipt]:
        out = [r for r in self.receipts if r.point == point]
        if batch is not None:
            out = [r for r in out if self.receipt_batch.get(r.receipt_id) == batch]
        return out

    def book_for(self, point: str) -> Optional[LogBook]:
        return self.books.get(point)

    def known_point(self, point: str) -> bool:
        return point in self.points

    def owner_of(self, point: str) -> Optional[str]:
        pt = self.points.get(point)
        return pt.owner if pt else None

    def by_source(self, receipts: list[Receipt]) -> dict[str, list[Receipt]]:
        """Group receipts by source receipt: one source = one witness."""
        groups: dict[str, list[Receipt]] = defaultdict(list)
        for r in receipts:
            groups[r.source].append(r)
        return dict(groups)

    # ---- mutation (exercises only) ------------------------------------

    def add_profile(self, profile: Profile) -> None:
        self.profiles[profile.unit] = profile

    def add_receipt(self, receipt: Receipt, batch: str) -> None:
        self.receipts = [r for r in self.receipts if r.receipt_id != receipt.receipt_id]
        self.receipts.append(receipt)
        self.receipt_batch[receipt.receipt_id] = batch

    def add_book(self, book: LogBook) -> None:
        self.books[book.point] = book

    def add_point(self, point: Point) -> None:
        self.points[point.point] = point


def _interval(pair: list[int]) -> Interval:
    return Interval(int(pair[0]), int(pair[1]))


def load_store(base_dir: str | Path) -> RecordStore:
    base = Path(base_dir)
    profiles: dict[str, Profile] = {}
    profile_raw = json.loads((base / "registry" / "approved_profiles.json").read_text())
    for unit, body in profile_raw.items():
        # The base registry file is field-slim; full validity/department data
        # arrive together with the witness submissions below.
        profiles[unit] = Profile(
            unit=unit,
            validity=Interval(0, 0),
            department="",
            accepted_kinds=tuple(body["accepted"]),
            lines=frozenset(body["long_access_points"]),
        )

    receipts: list[Receipt] = []
    receipt_batch: dict[str, str] = {}
    for body in json.loads((base / "audit" / "witnesses.json").read_text()):
        rid = body["original"]
        receipts.append(Receipt(
            receipt_id=rid,
            point=body["point"],
            profile=body["profile"],
            covers=_interval(body["covers"]),
            department=body["department"],
            original=rid,
        ))
        receipt_batch[rid] = "base"
        # Backfill the profile's concrete validity/department from the
        # witnessed submission (the receipt proves this exact configuration).
        prof = profiles[body["profile"]]
        if prof.validity.is_empty:
            profiles[body["profile"]] = Profile(
                unit=prof.unit,
                validity=_interval(body["covers"]),
                department=body["department"],
                accepted_kinds=prof.accepted_kinds,
                lines=prof.lines,
            )

    books: dict[str, LogBook] = {}
    for point, body in json.loads(
        (base / "audit" / "complete_logs.json").read_text()
    ).items():
        books[point] = LogBook(
            point=point,
            audit_id=body["audit_id"],
            periods=tuple(
                LogPeriod(profile=p["profile"], covers=_interval(p["covers"]))
                for p in body["periods"]
            ),
            released=True,
        )

    points: dict[str, Point] = {}
    for point, body in json.loads(
        (base / "dispatch" / "accessible_points.json").read_text()
    ).items():
        points[point] = Point(
            point=point,
            owner=body["owner"],
            capacity=int(body["capacity"]),
        )

    return RecordStore(
        profiles=profiles,
        receipts=receipts,
        receipt_batch=receipt_batch,
        books=books,
        points=points,
    )


def apply_overlay(store: RecordStore, overlay: dict) -> None:
    """Apply one exercise overlay (see exercises/README for the schema)."""
    for body in overlay.get("profiles", []):
        store.add_profile(Profile(
            unit=body["unit"],
            validity=_interval(body["validity"]),
            department=body["department"],
            accepted_kinds=tuple(body["accepted_kinds"]),
            lines=frozenset(body["lines"]),
        ))
    for body in overlay.get("receipts", []):
        store.add_receipt(
            Receipt(
                receipt_id=body["receipt_id"],
                point=body["point"],
                profile=body["profile"],
                covers=_interval(body["covers"]),
                department=body["department"],
                original=body["original"],
            ),
            batch=body.get("batch", "exercise"),
        )
    for body in overlay.get("logs", []):
        store.add_book(LogBook(
            point=body["point"],
            audit_id=body["audit_id"],
            periods=tuple(
                LogPeriod(profile=p["profile"], covers=_interval(p["covers"]))
                for p in body["periods"]
            ),
            released=bool(body.get("released", True)),
        ))
    for body in overlay.get("points", []):
        store.add_point(Point(
            point=body["point"],
            owner=body["owner"],
            capacity=int(body.get("capacity", 1)),
        ))
