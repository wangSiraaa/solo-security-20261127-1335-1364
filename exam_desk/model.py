"""Core data model for the anonymous exam-arrangement pipeline.

Only pseudonymous aliases, exam names, room codes, device ids and capability
names appear in this model.  A real name, a national id number, or a reason
for needing an arrangement is *not representable* here by construction — the
value objects simply have no field for them.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable, Mapping


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #
class ExamError(Exception):
    """Base class for every pipeline error."""


class InvalidProof(ExamError):
    """A claimed credential does not verify for this exam / room / device."""


class ProofTypeMismatch(InvalidProof):
    """Wrong kind of token for the product in use (e.g. a course card)."""


class WrongExam(InvalidProof):
    pass


class WrongRoom(InvalidProof):
    pass


class WrongAlias(InvalidProof):
    pass


class CapabilityNotOffered(InvalidProof):
    pass


class ReaderMismatch(InvalidProof):
    pass


class ItemExhausted(InvalidProof):
    pass


# --------------------------------------------------------------------------- #
# Enumerations
# --------------------------------------------------------------------------- #
class Right(str, Enum):
    QUESTION_VIEW = "question_view"
    TIMER = "timer"

    @property
    def label(self) -> str:
        return {
            Right.QUESTION_VIEW: "逐题显示",
            Right.TIMER: "计时提示",
        }[self]


class IssuerKind(str, Enum):
    """The two interchangeable issuance products."""

    SESSION_ANCHOR = "session_anchor"   # 整场匿名证
    SINGLE_USE = "single_use"           # 逐项领用件

    @property
    def label(self) -> str:
        return {
            IssuerKind.SESSION_ANCHOR: "整场匿名证",
            IssuerKind.SINGLE_USE: "逐项领用件",
        }[self]


class SessionStatus(str, Enum):
    PENDING = "pending"
    VERIFIED = "verified"

    @property
    def label(self) -> str:
        return {
            SessionStatus.PENDING: "待核",
            SessionStatus.VERIFIED: "已核",
        }[self]


RIGHT_ORDER = {Right.QUESTION_VIEW: 0, Right.TIMER: 1}


def coerce_right(value: Any) -> Right:
    if isinstance(value, Right):
        return value
    try:
        return Right(str(value))
    except ValueError as exc:
        raise ExamError(f"未知的辅助安排：{value!r}") from exc


def canon(rights: Iterable[Right]) -> tuple[Right, ...]:
    """Deduplicate and order capability names deterministically."""
    return tuple(sorted(set(rights), key=lambda r: RIGHT_ORDER[r]))


# --------------------------------------------------------------------------- #
# Credentials (the two products)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ExamProof:
    """A whole-session anonymous credential issued by the trusted stand-in.

    It carries *no* per-capability detail: the exam room keeps the alias and
    the verified capability set on its own ledger.  ``signature`` makes the
    card tamper-evident and lets the issuer reject hand-made copies.
    """

    exam: str
    room: str
    alias: str
    signature: str = ""


@dataclass(frozen=True)
class RightProof:
    """A pre-signed, independently-verifiable single-use claim.

    One claim exists per capability and is bound by the issuing desk to one
    exam room *and one device* (``reader``).
    """

    exam: str
    room: str
    alias: str
    right: Right
    reader: str
    item: str


@dataclass(frozen=True)
class CourseCard:
    """A school's ordinary course card.

    It denotes a normal course membership, *not* an arrangement credential for
    this examination.  No issuer will accept it as an ``ExamProof`` or a
    ``RightProof``; it exists only so the desk can refuse it explicitly rather
    than silently mis-handle an opaque object.
    """

    school: str
    course: str
    alias: str = ""


@dataclass(frozen=True)
class SessionIssuanceRequest:
    alias: str
    room: str
    rights: frozenset[Right] = frozenset()


@dataclass(frozen=True)
class SingleUseIssuanceRequest:
    alias: str
    room: str
    right: Right
    reader: str
    item: str = ""


@dataclass(frozen=True)
class VerifyOutcome:
    """What an issuer is willing to vouch for after inspecting a credential.

    ``readers`` maps each visible capability to the device it is bound to, or
    ``None`` when the product does not bind a device (session anchor).
    """

    kind: IssuerKind
    rights: frozenset[Right]
    readers: Mapping[Right, str | None]
    detail: str = ""


# --------------------------------------------------------------------------- #
# Presenters / paper
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Presenter:
    """An on-site reading device, identified only by a local device id."""

    id: str
    width: int
    capabilities: frozenset[Right]
    room: str

    def supports(self, right: Right) -> bool:
        return right in self.capabilities


@dataclass(frozen=True)
class Question:
    id: int
    text: str


@dataclass(frozen=True)
class Paper:
    exam: str
    edition: int
    questions: tuple[Question, ...]

    def question(self, qid: int) -> Question:
        for q in self.questions:
            if q.id == qid:
                return q
        raise ExamError(f"试卷没有题号 {qid}")


# --------------------------------------------------------------------------- #
# Generated packet
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Fragment:
    """Exactly what a device may read: a body fragment plus the question number
    it will be on after pressing *next page*.
    """

    page: int
    question: int
    index: int
    text: str
    next_question: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "page": self.page,
            "question": self.question,
            "index": self.index,
            "text": self.text,
            "next_question": self.next_question,
        }


@dataclass(frozen=True)
class Page:
    id: int
    question: int
    index: int
    text: str
    next_page: int | None
    next_question: int | None

    def fragment(self) -> Fragment:
        return Fragment(
            page=self.id,
            question=self.question,
            index=self.index,
            text=self.text,
            next_question=self.next_question,
        )


@dataclass(frozen=True)
class Packet:
    """A generated answer packet for one device.

    It contains only public question text, never ``answer_private``.  The
    publisher chooses pagination from the verified arrangement plus the
    device's own width; those two inputs are kept separate.
    """

    exam: str
    room: str
    alias: str
    edition: int
    width: int
    enabled: tuple[Right, ...]
    pages: tuple[Page, ...]

    @property
    def per_question(self) -> bool:
        return Right.QUESTION_VIEW in self.enabled

    def page(self, page_id: int) -> Page:
        for p in self.pages:
            if p.id == page_id:
                return p
        raise ExamError(f"答题包没有页 {page_id}")

    def initial(self) -> Fragment:
        if not self.pages:
            raise ExamError("答题包为空")
        return self.pages[0].fragment()

    def after_next(self, page_id: int) -> Fragment | None:
        p = self.page(page_id)
        if p.next_page is None:
            return None
        return self.page(p.next_page).fragment()

    def device_view(self, page_id: int) -> dict[str, Any]:
        return self.page(page_id).fragment().to_dict()

    def pages_for_question(self, qid: int) -> tuple[Page, ...]:
        return tuple(p for p in self.pages if p.question == qid)

    def candidates(self) -> list[dict[str, Any]]:
        """All pages as device-readable fragments (candidate pages)."""
        return [p.fragment().to_dict() for p in self.pages]

    def to_dict(self) -> dict[str, Any]:
        return {
            "exam": self.exam,
            "room": self.room,
            "alias": self.alias,
            "edition": self.edition,
            "width": self.width,
            "enabled": [r.value for r in self.enabled],
            "per_question": self.per_question,
            "pages": [
                {
                    "page": p.id,
                    "question": p.question,
                    "index": p.index,
                    "text": p.text,
                    "next_question": p.next_question,
                    "next_page": p.next_page,
                }
                for p in self.pages
            ],
        }


# --------------------------------------------------------------------------- #
# Request contract
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ArrangementRequest:
    """What a candidate (via the technician) may submit.

    There is no name, no id number and no justification.  ``alias`` is a
    per-session pseudonym only.
    """

    exam: str
    room: str
    alias: str
    reader: str
    initial: tuple[Right, ...]
    second_right: Right | None = None
    second_reader: str | None = None


@dataclass(frozen=True)
class StepResult:
    step: int
    requested: tuple[Right, ...]
    visible: tuple[Right, ...]
    enabled: tuple[Right, ...]          # cumulative for the session
    newly_enabled: tuple[Right, ...]
    presenter: str
    width: int
    bound_reader: str | None
    accepted: bool
    reason: str
    packet: Packet | None
    status: SessionStatus

    def to_dict(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "requested": [r.value for r in self.requested],
            "visible": [r.value for r in self.visible],
            "enabled": [r.value for r in self.enabled],
            "newly_enabled": [r.value for r in self.newly_enabled],
            "presenter": self.presenter,
            "width": self.width,
            "bound_reader": self.bound_reader,
            "accepted": self.accepted,
            "reason": self.reason,
            "status": self.status.value,
            "packet": self.packet.to_dict() if self.packet else None,
        }
