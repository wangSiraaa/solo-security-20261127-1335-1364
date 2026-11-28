"""Answer-packet generation and the publisher registry.

The publisher is a separate desk from the issuer.  It holds the original paper,
the device's display width and the user's on-site choice.  It never sees the
candidate's name or the private answers.

Pagination has two independent inputs:

* the *verified arrangement* — whether 逐题 display is enabled, which selects
  per-question pagination; and
* the *device width* — how many characters fit on a screen page.

Keeping them separate is what makes the counterfactual work: changing only the
device width re-paginates the same verified arrangement.
"""
from __future__ import annotations

from typing import Iterable

from .model import (
    ExamError,
    Fragment,
    Page,
    Packet,
    Paper,
    Presenter,
    Right,
    canon,
)


def _chunks(text: str, width: int) -> list[str]:
    if width <= 0:
        raise ValueError("设备每页字符数必须为正")
    return [text[i:i + width] for i in range(0, len(text), width)] or [""]


class PacketGenerator:
    """Renders packets for one paper."""

    def __init__(self, paper: Paper) -> None:
        self.paper = paper

    # ------------------------------------------------------------------ #
    def generate(
        self,
        *,
        presenter: Presenter,
        enabled: Iterable[Right],
        room: str,
        alias: str,
    ) -> Packet:
        enabled_t = canon(enabled)
        if presenter.room != room:
            raise ValueError(f"设备属于 {presenter.room}，不是 {room}")
        per_question = Right.QUESTION_VIEW in enabled_t

        # Build flat page descriptors first (question, index, text).
        flat: list[tuple[int, int, str]] = []
        if per_question:
            # 逐题：按当前题划分真正的屏幕页。
            for q in self.paper.questions:
                for idx, chunk in enumerate(_chunks(q.text, presenter.width)):
                    flat.append((q.id, idx, chunk))
        else:
            # 连续滚动：把各题正文拼成一条流，按设备宽度切页。
            owner: list[int] = []
            for q in self.paper.questions:
                owner.extend([q.id] * len(q.text))
            stream = "".join(q.text for q in self.paper.questions)
            last_q = self.paper.questions[-1].id
            for idx, chunk in enumerate(_chunks(stream, presenter.width)):
                start = idx * presenter.width
                qid = owner[start] if start < len(owner) else last_q
                flat.append((qid, idx, chunk))

        pages: list[Page] = []
        for i, (qid, idx, text) in enumerate(flat):
            has_next = i + 1 < len(flat)
            pages.append(
                Page(
                    id=i + 1,
                    question=qid,
                    index=idx,
                    text=text,
                    next_page=(i + 2) if has_next else None,
                    next_question=flat[i + 1][0] if has_next else None,
                )
            )

        return Packet(
            exam=self.paper.exam,
            room=room,
            alias=alias,
            edition=self.paper.edition,
            width=presenter.width,
            enabled=enabled_t,
            pages=tuple(pages),
        )

    # ------------------------------------------------------------------ #
    def expected_fragments(
        self, *, presenter: Presenter, enabled: Iterable[Right]
    ) -> list[Fragment]:
        packet = self.generate(
            presenter=presenter, enabled=enabled, room=presenter.room, alias="_"
        )
        return [p.fragment() for p in packet.pages]


class Publisher:
    """Registry of papers, one renderer per exam.

    ``add_paper`` lets additional examinations be served without touching the
    existing ones; the device registry equivalent lives on the ``Desk``.
    """

    def __init__(self, papers: Iterable[Paper] = ()) -> None:
        self._generators: dict[str, PacketGenerator] = {}
        for paper in papers:
            self.add_paper(paper)

    def add_paper(self, paper: Paper) -> None:
        if paper.exam in self._generators:
            raise ExamError(f"考试 {paper.exam} 的试卷已存在")
        self._generators[paper.exam] = PacketGenerator(paper)

    @property
    def exams(self) -> tuple[str, ...]:
        return tuple(self._generators)

    def _gen(self, exam: str) -> PacketGenerator:
        try:
            return self._generators[exam]
        except KeyError as exc:
            raise ExamError(f"没有考试 {exam} 的原卷") from exc

    def generate(
        self,
        *,
        exam: str,
        presenter: Presenter,
        enabled: Iterable[Right],
        room: str,
        alias: str,
    ) -> Packet:
        return self._gen(exam).generate(
            presenter=presenter, enabled=enabled, room=room, alias=alias
        )

    def candidate_pages(
        self,
        *,
        exam: str,
        presenter: Presenter,
        enabled: Iterable[Right],
        room: str,
        alias: str,
    ) -> list[dict[str, object]]:
        """All device-readable candidate pages for this arrangement."""
        packet = self.generate(
            exam=exam, presenter=presenter, enabled=enabled, room=room, alias=alias
        )
        return packet.candidates()

    def paper(self, exam: str) -> Paper:
        return self._gen(exam).paper
