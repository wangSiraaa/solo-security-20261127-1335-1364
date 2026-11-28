"""Synthetic anonymous exam-arrangement pipeline.

Public surface:

* the two interchangeable issuer products (``SessionAnchorIssuer`` /
  ``SingleUseIssuer``) and ``build_issuer``;
* packet generation (``PacketGenerator``);
* the on-site ``Desk``;
* the loader helpers.
"""
from .issuers import (
    SessionAnchorIssuer,
    SingleUseIssuer,
    build_issuer,
)
from .loader import (
    DEFAULT_ROOT,
    PrivacyViolation,
    assert_no_pii,
    build_desk,
    build_publisher,
    load_paper,
    load_presenters,
    load_proofs,
    load_request,
    load_requests,
)
from .model import (
    ArrangementRequest,
    CapabilityNotOffered,
    CourseCard,
    ExamError,
    ExamProof,
    Fragment,
    InvalidProof,
    IssuerKind,
    ItemExhausted,
    Packet,
    Page,
    Paper,
    Presenter,
    ProofTypeMismatch,
    Question,
    ReaderMismatch,
    Right,
    RIGHT_ORDER,
    RightProof,
    SessionIssuanceRequest,
    SessionStatus,
    SingleUseIssuanceRequest,
    StepResult,
    VerifyOutcome,
    WrongAlias,
    WrongExam,
    WrongRoom,
    canon,
    coerce_right,
)
from .publisher import PacketGenerator, Publisher
from .session import Desk, Session

__all__ = [
    "SessionAnchorIssuer",
    "SingleUseIssuer",
    "build_issuer",
    "PacketGenerator",
    "Publisher",
    "Desk",
    "Session",
    "build_desk",
    "build_publisher",
    "load_paper",
    "load_presenters",
    "load_proofs",
    "load_request",
    "load_requests",
    "assert_no_pii",
    "PrivacyViolation",
    "DEFAULT_ROOT",
    # model
    "ArrangementRequest",
    "ExamProof",
    "RightProof",
    "CourseCard",
    "SessionIssuanceRequest",
    "SingleUseIssuanceRequest",
    "VerifyOutcome",
    "Presenter",
    "Question",
    "Paper",
    "Packet",
    "Page",
    "Fragment",
    "StepResult",
    "Right",
    "IssuerKind",
    "SessionStatus",
    "RIGHT_ORDER",
    "canon",
    "coerce_right",
    # errors
    "ExamError",
    "InvalidProof",
    "ProofTypeMismatch",
    "WrongExam",
    "WrongRoom",
    "WrongAlias",
    "CapabilityNotOffered",
    "ReaderMismatch",
    "ItemExhausted",
]
