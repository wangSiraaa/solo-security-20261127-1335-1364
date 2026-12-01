"""Whole-loan scheduling for one batch.

Opening the cabinet locks both stations for the entire loan until the negatives
come back, so a batch of loan slips contends for *time*: at most one loan can
hold the cabinet at any instant.  We therefore want the largest set of
whole, non-overlapping loans.  Ties on the count go to the borrower whose slip
was registered earlier (smaller ``seq``).
"""
from __future__ import annotations

from typing import Any, Dict, List, Sequence


def _max_count(loans: Sequence[Dict[str, Any]]) -> int:
    """Classic earliest-finish greedy count of non-overlapping intervals."""
    end = None
    count = 0
    for loan in sorted(loans, key=lambda r: (r["end"], r["seq"])):
        if end is None or loan["start"] >= end:
            count += 1
            end = loan["end"]
    return count


def _compatible(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    return a["start"] >= b["end"] or b["start"] >= a["end"]


def select_loans(loans: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Return the maximum number of whole, non-overlapping loans.

    Among all maximum-count solutions, prefer the one that accommodates the
    earliest-registered borrower: walk slips in registration order and keep one
    whenever the remaining slips can still reach the global maximum count.
    """
    if not loans:
        return []

    ordered = sorted(loans, key=lambda r: r["seq"])
    target = _max_count(loans)
    chosen: List[Dict[str, Any]] = []
    excluded: set = set()

    def remaining(extra: Dict[str, Any] | None) -> List[Dict[str, Any]]:
        fixed = chosen + ([extra] if extra is not None else [])
        free = []
        for loan in ordered:
            if loan["id"] in excluded or any(loan["id"] == f["id"] for f in fixed):
                continue
            if any(not _compatible(loan, f) for f in fixed):
                continue
            free.append(loan)
        return free

    for loan in ordered:
        if loan["id"] in excluded:
            continue
        if any(not _compatible(loan, c) for c in chosen):
            # Overlaps a fixed earlier borrower; cannot join without evicting it.
            excluded.add(loan["id"])
            continue
        if len(chosen) + 1 + _max_count(remaining(loan)) >= target:
            chosen.append(loan)
        else:
            excluded.add(loan["id"])
    return chosen
