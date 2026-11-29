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


class AppealError(ExamError):
    """A re-evaluation / appeal request is invalid or out of order."""


class InvalidReceipt(InvalidProof):
    """The anonymous submission receipt does not verify for this exam / room."""


class DuplicateSubmission(AppealError):
    """A candidate already confirmed one formal submission for this session."""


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


# --------------------------------------------------------------------------- #
# Submission / grading / appeal
# --------------------------------------------------------------------------- #
# How an answer version is identified.  A version id is a content digest of the
# *normalised* answer text: two drafts with the same length and the same
# (anonymous) question number but different wording receive different ids, so
# a score can never silently land on the wrong draft.
AnswerVersionId = str


@dataclass(frozen=True)
class Receipt:
    """A candidate's anonymous whole-session submission receipt.

    It carries only an opaque per-session id and a tamper-evident signature:
    no name, no alias, no answer text, no per-question pointer.  The candidate
    keeps this to make one targeted appeal after leaving.
    """

    exam: str
    room: str
    receipt_id: str
    signature: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "exam": self.exam,
            "room": self.room,
            "receipt_id": self.receipt_id,
            "signature": self.signature,
        }


@dataclass(frozen=True)
class FormalAnswer:
    """One question's formally submitted answer, with a content-addressed
    version id and the number of the question it belongs to."""

    question: int
    version: AnswerVersionId
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "version": self.version,
            "text": self.text,
        }


@dataclass(frozen=True)
class Submission:
    """The single, immutable formal submission record for a session.

    Created once at 正式交卷; it is never re-created by a review.  Any later
    draft edits live elsewhere and cannot become a second submission.
    """

    receipt: Receipt
    edition: int
    answers: tuple[FormalAnswer, ...]       # formally submitted versions only

    def answer(self, qid: int) -> FormalAnswer:
        for a in self.answers:
            if a.question == qid:
                return a
        raise AppealError(f"正式交卷中没有第 {qid} 题")

    def to_dict(self, *, reveal_question: int | None = None) -> dict[str, Any]:
        """Serialise.  With ``reveal_question`` set, only that question's
        answer text is shown; all other questions expose just their number and
        version id (never their text)."""
        out_answers = []
        for a in self.answers:
            if reveal_question is None:
                out_answers.append({"question": a.question, "version": a.version})
            elif a.question == reveal_question:
                out_answers.append(a.to_dict())
            else:
                out_answers.append({"question": a.question, "version": a.version})
        return {
            "receipt_id": self.receipt.receipt_id,
            "exam": self.receipt.exam,
            "room": self.receipt.room,
            "edition": self.edition,
            "answers": out_answers,
        }


@dataclass(frozen=True)
class GradeEntry:
    """A grader's independent per-question score, bound to the exact answer
    *version* that was scored (not merely the question number).

    ``scored_text`` is the text the grader actually scored.  It is kept so the
    arbiter can show the exact answer a score was bound to when that version
    turns out to be a stale draft rather than the formal answer.
    """

    question: int
    version: AnswerVersionId
    score: int
    graded_by: str
    scored_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "version": self.version,
            "score": self.score,
            "graded_by": self.graded_by,
            "scored_text": self.scored_text,
        }


@dataclass(frozen=True)
class ScoreRecord:
    """The effective score for one question and the version it applies to.

    Each accepted appeal appends a new ``generation``; the transcript shows
    "before vs after" without inventing a second submission.  ``scored_text``
    holds the text of the version the score was bound to, so a stale-draft
    score can be displayed even after the effective record is corrected.
    """

    question: int
    version: AnswerVersionId
    score: int
    generation: int
    source: str                  # "initial" | "appeal"
    scored_text: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "version": self.version,
            "score": self.score,
            "generation": self.generation,
            "source": self.source,
            "scored_text": self.scored_text,
            "note": self.note,
        }


@dataclass(frozen=True)
class SealedSlot:
    """One question's sealed answer as held by the custodian desk.

    The exam room (and the candidate) never holds this; only the custodian can
    open one slot for one accepted appeal, and only after the review is
    admitted.  Opening reveals the exact sealed version plus the question text
    as it stood at seal time.
    """

    question: int
    version: AnswerVersionId
    sealed_text: str
    question_text: str
    question_version: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "version": self.version,
            "question_text": self.question_text,
            "question_version": self.question_version,
            # sealed answer text is only surfaced through the arbitrated packet
        }


@dataclass(frozen=True)
class AppealRequest:
    """What a candidate may submit from the ordinary entrance.

    Only the anonymous receipt plus the single question being appealed.  No
    name, no alias, no other questions, no draft text.
    """

    receipt: Receipt
    question: int
    grounds: str = ""


@dataclass(frozen=True)
class AnswerView:
    """A single answer version together with its text.

    Versions are content-addressed, so two answers are the *same* version only
    when their normalised text is identical — never merely because their
    lengths or question numbers match.
    """

    question: int
    version: AnswerVersionId
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "version": self.version,
            "text": self.text,
        }


@dataclass(frozen=True)
class ArbitrationPacket:
    """Exactly what the arbitration desk is allowed to see for one appeal.

    It contains, and only contains, the disputed question:

    * the question's original text and version as published;
    * ``scored`` — the exact answer version the effective score was bound to
      (this is what lets the arbiter tell "分数打在旧稿" from "原分数确认无误"
      even when the two drafts have equal length and the same anonymous
      question number: the content-addressed versions differ);
    * ``formal`` — the sealed formal answer version for that same question, as
      opened once from the custodian.

    It deliberately omits the candidate's name, the arrangement, every
    un-appealed question's answer, and any edit that is still a draft.
    """

    examination: str
    room: str
    question: int
    question_text: str
    question_version: int
    scored: AnswerView
    formal: AnswerView
    score_record: ScoreRecord
    admitted: bool
    reason: str = ""

    @property
    def scored_is_stale(self) -> bool:
        return self.scored.version != self.formal.version

    def to_dict(self) -> dict[str, Any]:
        return {
            "exam": self.examination,
            "room": self.room,
            "question": self.question,
            "question_text": self.question_text,
            "question_version": self.question_version,
            "scored": self.scored.to_dict(),
            "formal": self.formal.to_dict(),
            "score_record": self.score_record.to_dict(),
            "scored_is_stale": self.scored_is_stale,
            "admitted": self.admitted,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class AppealOutcome:
    """Result of processing an appeal, including whether the score moved.

    ``kind`` distinguishes the cases the task requires us to tell apart:

    * ``score_was_on_old_draft``  — the effective grade pointed at a *stale*
      version; the formal version exists and the rule gives a new score, so the
      transcript is corrected once.
    * ``original_score_confirmed`` — the grade already bound the correct formal
      version, or the rule yields the same score; nothing is added.

    Note that when the effective record has *already* been corrected onto the
    formal version, a repeat appeal is ``original_score_confirmed`` and never
    adds the increment a second time.
    """

    kind: str
    question: int
    old_score: int
    new_score: int
    old_version: AnswerVersionId
    formal_version: AnswerVersionId
    admitted: bool
    changed: bool
    generation: int
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "question": self.question,
            "old_score": self.old_score,
            "new_score": self.new_score,
            "old_version": self.old_version,
            "formal_version": self.formal_version,
            "admitted": self.admitted,
            "changed": self.changed,
            "generation": self.generation,
            "note": self.note,
        }
