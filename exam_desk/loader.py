"""Load the synthetic customer inputs from an input root directory.

The loader is the input boundary.  It rejects anything resembling a real name,
a national id number, or a free-text reason so that such data can never enter
the pipeline in the first place.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from .issuers import _BaseIssuer, build_issuer
from .model import (
    ArrangementRequest,
    ExamError,
    IssuerKind,
    Paper,
    Presenter,
    Question,
    canon,
    coerce_right,
)
from .publisher import Publisher
from .session import Desk

DEFAULT_ROOT = Path(__file__).resolve().parent.parent

# Keys that would carry identifying or justification data.  Their presence in
# any request is a hard error: the pipeline is built so these are not needed.
FORBIDDEN_KEYS = frozenset(
    {
        "name", "full_name", "real_name", "identity", "id_number", "id_no",
        "national_id", "ssn", "student_id", "school_id", "reason",
        "justification", "diagnosis", "note", "email", "phone", "address",
    }
)

# A 15/18-digit id-number-like token.  Homogeneous filler is allowed through
# only in synthetic material; a mixed digit run is what we refuse.
_ID_LIKE = re.compile(r"\b\d{15}(\d{3})?[\dXx]?\b")


class PrivacyViolation(ExamError):
    """Input carried what looks like real identifying data or a reason."""


def assert_no_pii(obj: Any, path: str = "$") -> None:
    """Walk a loaded structure and reject identifying / justification fields."""
    if isinstance(obj, Mapping):
        for key, value in obj.items():
            if str(key).strip().lower() in FORBIDDEN_KEYS:
                raise PrivacyViolation(f"{path}: 不允许携带字段 {key!r}")
            assert_no_pii(value, f"{path}.{key}")
    elif isinstance(obj, (list, tuple)):
        for i, value in enumerate(obj):
            assert_no_pii(value, f"{path}[{i}]")
    elif isinstance(obj, str):
        if _ID_LIKE.search(obj):
            raise PrivacyViolation(f"{path}: 疑似身份证号被拒绝")


def _read(root: Path, rel: str) -> Any:
    with (root / rel).open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    assert_no_pii(data, rel)
    return data


def load_paper(root: Path = DEFAULT_ROOT) -> Paper:
    data = _read(root, "publisher/exam_paper.json")
    return Paper(
        exam=data["exam"],
        edition=data["edition"],
        questions=tuple(Question(q["id"], q["text"]) for q in data["questions"]),
    )


def load_presenters(root: Path = DEFAULT_ROOT) -> dict[str, Presenter]:
    data = _read(root, "desk/presenters.json")
    return {
        pid: Presenter(
            id=pid,
            width=entry["width"],
            capabilities=frozenset(coerce_right(c) for c in entry["capabilities"]),
            room=entry["test_room"],
        )
        for pid, entry in data.items()
    }


def load_proofs(root: Path = DEFAULT_ROOT) -> dict[str, Any]:
    return _read(root, "issuer/exam_proofs.json")


def load_requests(root: Path = DEFAULT_ROOT) -> list[dict[str, Any]]:
    return _read(root, "desk/requests.json")


def load_request(raw: Mapping[str, Any]) -> ArrangementRequest:
    assert_no_pii(raw, "request")
    initial = tuple(coerce_right(r) for r in raw.get("initial", []))
    second = raw.get("second_step") or {}
    return ArrangementRequest(
        exam=raw["exam"],
        room=raw["room"],
        alias=raw["alias"],
        reader=raw["reader"],
        initial=canon(initial),
        second_right=coerce_right(second["right"]) if second else None,
        second_reader=second.get("reader") if second else None,
    )


def build_publisher(root: Path = DEFAULT_ROOT) -> Publisher:
    return Publisher([load_paper(root)])


def build_desk(
    kind: IssuerKind | str,
    root: Path = DEFAULT_ROOT,
    *,
    publisher: Publisher | None = None,
    proofs: Mapping[str, Any] | None = None,
    presenters: Mapping[str, Presenter] | None = None,
) -> tuple[Desk, _BaseIssuer, Publisher, dict[str, Presenter]]:
    """Assemble a desk for one of the two issuance products."""
    if publisher is None:
        publisher = build_publisher(root)
    if proofs is None:
        proofs = load_proofs(root)
    if presenters is None:
        presenters = load_presenters(root)
    issuer = build_issuer(kind, proofs)
    desk = Desk(issuer=issuer, publisher=publisher, presenters=presenters)
    return desk, issuer, publisher, dict(presenters)
