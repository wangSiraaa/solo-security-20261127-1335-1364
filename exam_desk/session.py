"""On-site verification desk.

The technician's desk ties the two halves together:

1. present a credential to an issuer for this exam / room / alias;
2. use only what the issuer verified to decide the presentation;
3. have the *separate* publisher render a packet from the original paper using
   the verified arrangement and the device's own width.

The desk never stores a roster, an id number or a reason.  It works from
pseudonymous aliases and local device ids only.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Mapping

from .issuers import _BaseIssuer
from .model import (
    ArrangementRequest,
    ExamError,
    InvalidProof,
    IssuerKind,
    Packet,
    Presenter,
    Right,
    SessionStatus,
    StepResult,
    canon,
    coerce_right,
)
from .publisher import Publisher


@dataclass
class Session:
    request: ArrangementRequest
    verified: set[Right] = field(default_factory=set)             # visible to room
    enabled: dict[str, set[Right]] = field(default_factory=dict)  # per device
    bound_reader: dict[Right, str] = field(default_factory=dict)
    status: SessionStatus = SessionStatus.PENDING
    steps: list[StepResult] = field(default_factory=list)

    def enabled_for(self, presenter_id: str) -> tuple[Right, ...]:
        return canon(self.enabled.get(presenter_id, set()))

    def cumulative_enabled(self) -> tuple[Right, ...]:
        out: set[Right] = set()
        for rights in self.enabled.values():
            out |= rights
        return canon(out)

    def latest(self) -> StepResult | None:
        return self.steps[-1] if self.steps else None


class Desk:
    """Holds a device registry and delegates rendering to the publisher."""

    def __init__(
        self,
        issuer: _BaseIssuer,
        publisher: Publisher,
        presenters: Mapping[str, Presenter],
    ) -> None:
        self.issuer = issuer
        self.publisher = publisher
        self.presenters = dict(presenters)

    # -- registries (support adding exams/devices) --------------------- #
    def add_presenter(self, presenter: Presenter) -> None:
        if presenter.id in self.presenters:
            raise ExamError(f"设备 {presenter.id} 已存在")
        self.presenters[presenter.id] = presenter

    @property
    def kind(self) -> IssuerKind:
        return self.issuer.kind

    def _presenter(self, pid: str) -> Presenter:
        try:
            return self.presenters[pid]
        except KeyError as exc:
            raise ExamError(f"未知设备 {pid}") from exc

    # ------------------------------------------------------------------ #
    def start(self, request: ArrangementRequest) -> Session:
        if request.exam not in self.publisher.exams:
            raise ExamError(f"没有考试 {request.exam} 的原卷")
        self._presenter(request.reader)  # fail early on unknown device
        return Session(request=request)

    # ------------------------------------------------------------------ #
    def submit(
        self,
        session: Session,
        *,
        presenter_id: str,
        requested: Iterable[Right],
        proofs: Iterable[Any],
        step: int | None = None,
    ) -> StepResult:
        """Verify credentials, then render a packet on ``presenter_id``.

        A failed verification yields ``accepted=False`` with status 待核 and
        renders nothing.  A success yields status 已核 and a packet.
        """
        req = session.request
        presenter = self._presenter(presenter_id)
        requested_t = canon(coerce_right(r) for r in requested)
        step_no = step if step is not None else len(session.steps) + 1
        proofs = list(proofs)

        try:
            if not requested_t:
                raise InvalidProof("没有选择任何辅助安排")
            new_rights, readers = self._verify_all(
                proofs, exam=req.exam, room=req.room, alias=req.alias,
                presenter=presenter,
            )
            for right in requested_t:
                if right not in new_rights and right not in session.verified:
                    raise InvalidProof(f"{right.label} 未获本场核验")
                if not presenter.supports(right):
                    raise InvalidProof(
                        f"设备 {presenter_id} 不提供 {right.label}"
                    )
        except InvalidProof as exc:
            return self._fail(session, step_no, requested_t, presenter, str(exc))

        # Credentials checked out; spend them (per-item chits are one-shot,
        # the whole-session anchor is a no-op).
        for proof in proofs:
            self.issuer.consume(proof)

        session.verified |= new_rights
        for right, reader in readers.items():
            if reader is not None:
                session.bound_reader[right] = reader

        already = session.enabled.setdefault(presenter_id, set())
        before = set(already)
        already |= set(requested_t)
        newly = canon(already - before)
        device_rights = canon(already)

        packet = self.publisher.generate(
            exam=req.exam,
            presenter=presenter,
            enabled=device_rights,
            room=req.room,
            alias=req.alias,
        )

        session.status = SessionStatus.VERIFIED
        result = StepResult(
            step=step_no,
            requested=requested_t,
            visible=canon(session.verified),
            enabled=session.cumulative_enabled(),
            newly_enabled=newly,
            presenter=presenter_id,
            width=presenter.width,
            bound_reader=readers.get(requested_t[0]),
            accepted=True,
            reason="核验通过",
            packet=packet,
            status=SessionStatus.VERIFIED,
        )
        session.steps.append(result)
        return result

    # ------------------------------------------------------------------ #
    def _fail(
        self,
        session: Session,
        step_no: int,
        requested: tuple[Right, ...],
        presenter: Presenter,
        reason: str,
    ) -> StepResult:
        session.status = SessionStatus.PENDING
        result = StepResult(
            step=step_no,
            requested=requested,
            visible=canon(session.verified),
            enabled=session.cumulative_enabled(),
            newly_enabled=(),
            presenter=presenter.id,
            width=presenter.width,
            bound_reader=None,
            accepted=False,
            reason=reason,
            packet=None,
            status=SessionStatus.PENDING,
        )
        session.steps.append(result)
        return result

    def _verify_all(
        self,
        proofs: list[Any],
        *,
        exam: str,
        room: str,
        alias: str,
        presenter: Presenter,
    ) -> tuple[set[Right], dict[Right, str | None]]:
        if not proofs:
            raise InvalidProof("没有提供本场核验凭据")

        rights: set[Right] = set()
        readers: dict[Right, str | None] = {}
        for proof in proofs:
            outcome = self.issuer.verify(proof, exam=exam, room=room, alias=alias)
            for right in outcome.rights:
                bound = outcome.readers.get(right)
                # A device-bound chit must be used on its bound device.
                if bound is not None and bound != presenter.id:
                    raise InvalidProof(
                        f"{right.label} 的领用件绑定设备 {bound}，不是 {presenter.id}"
                    )
                rights.add(right)
                readers[right] = bound
        return rights, readers

    # ------------------------------------------------------------------ #
    # Relocation / counterfactual rendering
    # ------------------------------------------------------------------ #
    def rerender(
        self,
        *,
        session: Session,
        presenter_id: str,
        requested: Iterable[Right] | None = None,
        width: int | None = None,
    ) -> Packet:
        """Re-render for a relocated device without re-verifying credentials.

        This honours the rule that the publisher derives the presentation from
        the *already-verified* arrangement, taking the device width as an
        independent value.  Changing only the machine (e.g. width) must not
        require re-presenting the credential.

        ``width`` optionally overrides the same terminal's own width, so the
        *original* device can be re-paginated at a different page width without
        becoming a different device (and without re-verifying).
        """
        req = session.request
        presenter = self._presenter(presenter_id)
        if width is not None:
            if width <= 0:
                raise ExamError("设备每页字符数必须为正")
            presenter = replace(presenter, width=width)
        if requested is None:
            # Relocating: present what this new machine can actually render
            # among the rights already verified this session.
            enabled = canon(
                r for r in session.verified if presenter.supports(r)
            )
        else:
            enabled = canon(coerce_right(r) for r in requested)
            for right in enabled:
                if right not in session.verified:
                    raise InvalidProof(f"{right.label} 未获本场核验")
                if not presenter.supports(right):
                    raise InvalidProof(f"设备 {presenter_id} 不提供 {right.label}")
        if not enabled:
            raise InvalidProof(
                f"设备 {presenter_id} 无法呈现本场已核验的任何辅助安排"
            )
        return self.publisher.generate(
            exam=req.exam,
            presenter=presenter,
            enabled=enabled,
            room=req.room,
            alias=req.alias,
        )
