"""Anonymous submission receipts and local re-evaluation (appeal).

This layer sits on top of the on-site room and adds the three seats the task
requires, kept structurally apart:

* the **exam room** (existing desk) mints *one* immutable formal submission per
  candidate session and returns an anonymous whole-session receipt (no name,
  no alias, no per-question pointer);
* the **custodian desk** (``CustodianDesk``) holds the formal answer as
  per-question sealed slots.  The candidate only carries the total receipt;
  after an appeal is admitted the custodian opens *one* slot.  The price is
  that review depends on the custodian, and the custodian sees the access time;
* the **grading desk** (``GradingDesk``) independently records a per-question
  score bound to the *exact answer version* it scored (a content-addressed id),
  and holds the effective score sheet ("成绩单");
* the **arbitration desk** (``ArbitrationDesk``) admits a single-question
  appeal, opens exactly that one sealed slot, and can correct the effective
  score once — never producing a second submission and never overwriting a
  later already-effective review.

Why content-addressed versions matter
-------------------------------------
A version id is a digest of the *normalised answer text*, so two answers are
the same version only when their text is equal.  Two drafts with identical
length and the same anonymous question number but different wording get
*different* ids.  That is what lets the arbiter tell "分数打在旧稿" from
"原分数确认无误" even in that adversarial case.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from . import signing
from .model import (
    AppealError,
    AppealOutcome,
    AppealRequest,
    ArbitrationPacket,
    AnswerView,
    DuplicateSubmission,
    FormalAnswer,
    GradeEntry,
    InvalidReceipt,
    Paper,
    Receipt,
    ScoreRecord,
    SealedSlot,
    Submission,
)

ScoreRule = Callable[[int, str], int]

# AppealOutcome.kind values.
SCORE_WAS_ON_OLD_DRAFT = "score_was_on_old_draft"
ORIGINAL_SCORE_CONFIRMED = "original_score_confirmed"
SUPERSEDED = "superseded"


def version_id(text: str) -> str:
    """Content-addressed id of an answer version.

    Whitespace is normalised so purely cosmetic edits do not fork a version;
    everything else (including a single character such as 南/北) does, so a
    stale draft can never be mistaken for the formal answer just because its
    length and question number match.
    """
    normalised = " ".join(text.split())
    digest = hashlib.sha256(normalised.encode("utf-8")).hexdigest()
    return digest[:16]


# --------------------------------------------------------------------------- #
# Candidate draft pad (several pages, one formal confirmation)
# --------------------------------------------------------------------------- #
@dataclass
class DraftBook:
    """Several draft pages per question, before the single formal confirmation.

    ``write`` appends a page.  The formal submission uses the *latest* page for
    every question; earlier pages stay as history (and are exactly the "旧稿"
    a sloppy grader may accidentally bind to).
    """

    pages: dict[int, list[str]] = field(default_factory=dict)

    def write(self, question: int, text: str) -> None:
        self.pages.setdefault(question, []).append(text)

    def versions(self, question: int) -> list[str]:
        return [version_id(t) for t in self.pages.get(question, [])]

    def latest(self, question: int) -> str:
        if not self.pages.get(question):
            raise AppealError(f"第 {question} 题还没有任何草稿")
        return self.pages[question][-1]

    def latest_all(self) -> dict[int, str]:
        return {q: pl[-1] for q, pl in self.pages.items() if pl}


# --------------------------------------------------------------------------- #
# Custodian desk — per-question sealed slots (the chosen option)
# --------------------------------------------------------------------------- #
class CustodianDesk:
    """Independently keeps one sealed slot per question of a formal submission.

    The candidate never holds a per-question key: only the total receipt.  On
    an admitted appeal the custodian opens exactly one slot; every opening is
    timestamped (the stated cost of this design).
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._slots: dict[tuple[str, int], SealedSlot] = {}
        self._openings: list[dict[str, Any]] = []
        self._clock = clock

    def seal(self, receipt_id: str, slot: SealedSlot) -> None:
        key = (receipt_id, slot.question)
        if key in self._slots:
            raise AppealError(f"第 {slot.question} 题已封存，拒绝覆盖")
        self._slots[key] = slot

    def has_slot(self, receipt_id: str, question: int) -> bool:
        return (receipt_id, question) in self._slots

    def sealed_questions(self, receipt_id: str) -> tuple[int, ...]:
        return tuple(sorted(q for (rid, q) in self._slots if rid == receipt_id))

    def open_slot(self, receipt_id: str, question: int) -> SealedSlot:
        """Open exactly the slot for this one question, recording access time."""
        key = (receipt_id, question)
        if key not in self._slots:
            raise AppealError(f"保管席没有第 {question} 题的封存件")
        self._openings.append(
            {
                "receipt_id": receipt_id,
                "question": question,
                "at": self._clock(),
            }
        )
        return self._slots[key]

    @property
    def openings(self) -> tuple[dict[str, Any], ...]:
        return tuple(self._openings)


# --------------------------------------------------------------------------- #
# Exam room — one immutable formal submission + anonymous receipt
# --------------------------------------------------------------------------- #
class ExamRoom:
    """The (existing) room gains a submission receipt boundary.

    It verifies本场 qualification elsewhere (via the ``Desk``); here it only
    needs to mint the *one* formal submission and the anonymous receipt, and to
    answer narrowly scoped questions for an admitted appeal.
    """

    def __init__(
        self,
        paper: Paper,
        room: str,
        custodian: CustodianDesk,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.paper = paper
        self.room = room
        self.custodian = custodian
        self._submissions: dict[str, Submission] = {}
        self._receipts: dict[str, Receipt] = {}
        self._clock = clock
        self.submission_count = 0
        # access log of the room's own disclosure (question text lookups)
        self._disclosures: list[dict[str, Any]] = []

    # -- receipt minting --------------------------------------------------- #
    def _receipt_id(self, alias: str) -> str:
        # Opaque, deterministic per (exam, room, alias): derives a token the
        # candidate carries, without storing the alias in the receipt.
        material = f"{self.paper.exam}\x00{self.room}\x00{alias}\x00formal"
        return hashlib.sha256(material.encode("utf-8")).hexdigest()[:12]

    def confirm_submission(self, *, alias: str, drafts: DraftBook) -> Receipt:
        """Take the one and only formal submission for this session.

        The latest draft page per question becomes the formal answer; all
        questions of the paper must have at least one draft page.  A second
        confirmation for the same session is refused — no second submission.
        """
        receipt_id = self._receipt_id(alias)
        if receipt_id in self._submissions:
            raise DuplicateSubmission("该场已正式交卷，不能制造第二份交卷")

        answers: list[FormalAnswer] = []
        for q in self.paper.questions:
            text = drafts.latest(q.id)
            answers.append(
                FormalAnswer(question=q.id, version=version_id(text), text=text)
            )

        receipt = Receipt(
            exam=self.paper.exam,
            room=self.room,
            receipt_id=receipt_id,
            signature=signing.sign(
                signing.receipt_payload(self.paper.exam, self.room, receipt_id)
            ),
        )
        submission = Submission(
            receipt=receipt, edition=self.paper.edition, answers=tuple(answers)
        )
        self._submissions[receipt_id] = submission
        self._receipts[receipt_id] = receipt
        self.submission_count += 1

        # Seal one slot per question into the custodian, *at submission time*.
        for a in answers:
            q = self.paper.question(a.question)
            self.custodian.seal(
                receipt_id,
                SealedSlot(
                    question=a.question,
                    version=a.version,
                    sealed_text=a.text,
                    question_text=q.text,
                    question_version=self.paper.edition,
                ),
            )
        return receipt

    # -- receipt verification / scoped disclosure ------------------------- #
    def verify_receipt(self, receipt: Receipt) -> Submission:
        if receipt.exam != self.paper.exam:
            raise InvalidReceipt(f"收据属于 {receipt.exam}，不是本场")
        if receipt.room != self.room:
            raise InvalidReceipt(f"收据属于考场 {receipt.room}，不是 {self.room}")
        if not signing.check(
            signing.receipt_payload(receipt.exam, receipt.room, receipt.receipt_id),
            receipt.signature,
        ):
            raise InvalidReceipt("收据签名不匹配（被篡改或非本场签发）")
        try:
            return self._submissions[receipt.receipt_id]
        except KeyError as exc:
            raise InvalidReceipt("本场没有该收据的交卷记录") from exc

    def submission_for(self, receipt_id: str) -> Submission:
        try:
            return self._submissions[receipt_id]
        except KeyError as exc:
            raise InvalidReceipt("本场没有该收据的交卷记录") from exc

    def question_meta(self, question: int) -> tuple[str, int]:
        """Original question text and its version for *this one* question.

        The room never volunteers other questions' text/answers for an appeal;
        the arbiter asks only for the appealed question.
        """
        q = self.paper.question(question)
        self._disclosures.append({"question": question, "at": self._clock()})
        return q.text, self.paper.edition

    @property
    def disclosures(self) -> tuple[dict[str, Any], ...]:
        return tuple(self._disclosures)


# --------------------------------------------------------------------------- #
# Grading desk — independent per-question scores bound to a version
# --------------------------------------------------------------------------- #
class GradingDesk:
    """Records scores bound to the exact answer version scored.

    The initial grade may (through error) be bound to a *draft* version.  Each
    accepted appeal appends one generation to the same original transcript;
    the transcript is keyed by the anonymous receipt id, so it is the *same*
    sheet before and after re-evaluation.
    """

    def __init__(self) -> None:
        self._entries: dict[tuple[str, int], GradeEntry] = {}
        self._effective: dict[tuple[str, int], ScoreRecord] = {}
        self._history: dict[tuple[str, int], list[ScoreRecord]] = {}

    def record(
        self,
        *,
        receipt_id: str,
        question: int,
        answer: AnswerView,
        score: int,
        graded_by: str = "阅卷席",
    ) -> GradeEntry:
        entry = GradeEntry(
            question=question,
            version=answer.version,
            score=score,
            graded_by=graded_by,
            scored_text=answer.text,
        )
        key = (receipt_id, question)
        self._entries[key] = entry
        rec = ScoreRecord(
            question=question,
            version=answer.version,
            score=score,
            generation=1,
            source="initial",
            scored_text=answer.text,
        )
        self._effective[key] = rec
        self._history[key] = [rec]
        return entry

    def entry_for(self, receipt_id: str, question: int) -> GradeEntry:
        try:
            return self._entries[(receipt_id, question)]
        except KeyError as exc:
            raise AppealError(f"阅卷席没有第 {question} 题的评分") from exc

    def effective_for(self, receipt_id: str, question: int) -> ScoreRecord:
        try:
            return self._effective[(receipt_id, question)]
        except KeyError as exc:
            raise AppealError(f"成绩单没有第 {question} 题的记录") from exc

    def history_for(self, receipt_id: str, question: int) -> tuple[ScoreRecord, ...]:
        return tuple(self._history[(receipt_id, question)])

    def apply_appeal(self, receipt_id: str, record: ScoreRecord) -> ScoreRecord:
        """Append one corrected generation; refuse to skip or overwrite.

        ``record.generation`` must be exactly the current generation + 1, so a
        stale appeal cannot clobber a review that already took effect.
        """
        key = (receipt_id, record.question)
        current = self._effective.get(key)
        if current is None:
            raise AppealError(f"成绩单没有第 {record.question} 题的记录")
        if record.generation != current.generation + 1:
            raise AppealError(
                f"第 {record.question} 题已有第 {current.generation} 代记录，"
                f"拒绝写入第 {record.generation} 代"
            )
        self._effective[key] = record
        self._history[key].append(record)
        return record

    # -- score sheet ("成绩单") entry ----------------------------------- #
    def transcript(self, receipt_id: str) -> dict[str, Any]:
        """The original transcript with before/after generations per question."""
        questions = sorted({q for (rid, q) in self._effective if rid == receipt_id})
        rows = []
        for q in questions:
            hist = self._history[(receipt_id, q)]
            current = self._effective[(receipt_id, q)]
            rows.append(
                {
                    "question": q,
                    "initial": hist[0].to_dict(),
                    "history": [r.to_dict() for r in hist],
                    "final": current.to_dict(),
                }
            )
        return {"receipt_id": receipt_id, "questions": rows}


# --------------------------------------------------------------------------- #
# Arbitration desk — single-question local re-evaluation
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Admission:
    """The staged result of accepting an appeal, before the score is changed.

    Applying later re-checks the effective generation so an earlier appeal
    cannot overwrite a review that has since taken effect.
    """

    packet: ArbitrationPacket
    receipt_id: str
    question: int
    base_generation: int
    stale: bool
    old_score: int
    old_version: str
    formal_version: str
    proposed_score: int
    note: str


class ArbitrationDesk:
    """Admits one-question appeals and can correct the effective score once."""

    def __init__(
        self,
        room: ExamRoom,
        custodian: CustodianDesk,
        grading: GradingDesk,
        rule: ScoreRule,
    ) -> None:
        self.room = room
        self.custodian = custodian
        self.grading = grading
        self.rule = rule

    # -- admission: scoped material + one slot ----------------------------- #
    def admit(self, request: AppealRequest) -> Admission:
        submission = self.room.verify_receipt(request.receipt)
        receipt_id = request.receipt.receipt_id
        q = request.question

        # The formal answer for this question, from the room's submission.
        formal = submission.answer(q)
        qtext, qversion = self.room.question_meta(q)
        rec = self.grading.effective_for(receipt_id, q)
        base_generation = rec.generation

        # Only now, after admission, open exactly the one sealed slot.
        slot = self.custodian.open_slot(receipt_id, q)
        if slot.version != formal.version:
            raise AppealError("保管席封存件版本与正式交卷记录不一致")
        if slot.question_text != qtext or slot.question_version != qversion:
            raise AppealError("保管席封存件的题目原文/版本与试题不符")

        scored = AnswerView(question=q, version=rec.version, text=rec.scored_text)
        formal_view = AnswerView(question=q, version=slot.version, text=slot.sealed_text)
        stale = rec.version != formal.version
        if stale:
            proposed = self.rule(q, slot.sealed_text)
            note = "评分绑定的版本与正式作答不一致：按正式作答改判"
        else:
            proposed = rec.score
            note = "评分已绑定正式作答：维持原分"

        packet = ArbitrationPacket(
            examination=submission.receipt.exam,
            room=submission.receipt.room,
            question=q,
            question_text=qtext,
            question_version=qversion,
            scored=scored,
            formal=formal_view,
            score_record=rec,
            admitted=True,
            reason=note,
        )
        return Admission(
            packet=packet,
            receipt_id=receipt_id,
            question=q,
            base_generation=base_generation,
            stale=stale,
            old_score=rec.score,
            old_version=rec.version,
            formal_version=formal.version,
            proposed_score=proposed,
            note=note,
        )

    # -- application: correct once, never overwrite a later review --------- #
    def apply(self, admission: Admission) -> AppealOutcome:
        q = admission.question
        current = self.grading.effective_for(admission.receipt_id, q)

        # Guard: if a later review already took effect since admission, do not
        # overwrite it with this (now older) appeal.
        if current.generation != admission.base_generation:
            return AppealOutcome(
                kind=SUPERSEDED,
                question=q,
                old_score=current.score,
                new_score=current.score,
                old_version=current.version,
                formal_version=admission.formal_version,
                admitted=True,
                changed=False,
                generation=current.generation,
                note="该题已有之后的复核生效，本次不覆盖",
            )

        if not admission.stale:
            return AppealOutcome(
                kind=ORIGINAL_SCORE_CONFIRMED,
                question=q,
                old_score=admission.old_score,
                new_score=admission.old_score,
                old_version=admission.old_version,
                formal_version=admission.formal_version,
                admitted=True,
                changed=False,
                generation=current.generation,
                note="原分数确认无误",
            )

        corrected = ScoreRecord(
            question=q,
            version=admission.formal_version,
            score=admission.proposed_score,
            generation=current.generation + 1,
            source="appeal",
            scored_text=admission.packet.formal.text,
            note="改判：旧稿分数→正式作答分数",
        )
        self.grading.apply_appeal(admission.receipt_id, corrected)
        return AppealOutcome(
            kind=SCORE_WAS_ON_OLD_DRAFT,
            question=q,
            old_score=admission.old_score,
            new_score=admission.proposed_score,
            old_version=admission.old_version,
            formal_version=admission.formal_version,
            admitted=True,
            changed=True,
            generation=corrected.generation,
            note="分数打在旧稿，已按正式作答改判一次",
        )

    def adjudicate(self, request: AppealRequest) -> tuple[ArbitrationPacket, AppealOutcome]:
        admission = self.admit(request)
        return admission.packet, self.apply(admission)


# --------------------------------------------------------------------------- #
# Ordinary entrance — what the candidate uses after leaving
# --------------------------------------------------------------------------- #
class OrdinaryEntrance:
    """The ordinary entrance: a receipt plus exactly one question.

    ``file`` can carry no name, no alias, no other questions and no draft text;
    the ``AppealRequest`` type simply has no place for them.
    """

    def file(self, receipt: Receipt, question: int, grounds: str = "") -> AppealRequest:
        return AppealRequest(receipt=receipt, question=question, grounds=grounds)


# --------------------------------------------------------------------------- #
# Venue — the existing room (qualification + terminal width) plus receipts
# --------------------------------------------------------------------------- #
class ExamVenue:
    """Wraps the existing ``Desk`` so the *same* qualification and terminal
    rendering path is used, then adds the one formal submission boundary.

    ``present`` re-renders on the *same* terminal at an independent page width
    (the terminal-width override now on ``Desk.rerender``), demonstrating that
    pagination and qualification are separate from the submission receipt.
    """

    def __init__(self, desk: Any, room: ExamRoom) -> None:
        self.desk = desk
        self.room = room

    def check_in(self, request: Any) -> Any:
        """Open a session through the existing room (verifies本场资格)."""
        return self.desk.start(request)

    def present(self, session: Any, presenter_id: str, width: int | None = None) -> Any:
        """Terminal display at a given page width (re-render, no re-verify)."""
        return self.desk.rerender(
            session=session, presenter_id=presenter_id, width=width
        )

    def confirm(
        self,
        session: Any,
        drafts: DraftBook,
        *,
        presenter_id: str,
        requested: Any,
        proofs: Any,
    ) -> Receipt:
        """Verify qualification through the desk, then mint the single formal
        submission receipt.

        Qualification is checked first (exactly as on-site); only a verified
        session may confirm.  The submission itself is width-independent: it
        snapshots the *latest* draft page per question.
        """
        result = self.desk.submit(
            session, presenter_id=presenter_id, requested=requested, proofs=proofs
        )
        if not result.accepted:
            raise AppealError(f"本场资格未通过，不能正式交卷：{result.reason}")
        if session.request.exam != self.room.paper.exam:
            raise AppealError("会话考试与交卷席考试不符")
        if session.request.room != self.room.room:
            raise AppealError("会话考场与交卷席考场不符")
        return self.room.confirm_submission(alias=session.request.alias, drafts=drafts)
