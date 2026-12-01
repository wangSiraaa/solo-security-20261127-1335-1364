"""Quarterly archive-reading arrangement subsystem.

The engine treats the problem as an evidence-checked stable marriage with
same-day cabinet (one-sided placement) constraints; see ``engine.py`` for the
full rule statement.
"""
from .engine import (
    ArbitrationReport,
    Case,
    Objection,
    Plate,
    PrefDoc,
    arbitrate,
    enumerate_stable_matchings,
    find_objections,
    is_perfect_matching,
    resolve_effective_documents,
)
from .season import SeasonRegistry, review_bundle

__all__ = [
    "ArbitrationReport",
    "Case",
    "Objection",
    "Plate",
    "PrefDoc",
    "SeasonRegistry",
    "arbitrate",
    "enumerate_stable_matchings",
    "find_objections",
    "is_perfect_matching",
    "resolve_effective_documents",
    "review_bundle",
]
