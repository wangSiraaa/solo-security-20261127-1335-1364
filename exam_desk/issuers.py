"""The two interchangeable issuance products.

Both load the *same* synthetic customer inputs (``issuer/exam_proofs.json``)
and are expected to produce a normal positive result.  They differ only in how
much they hand to an on-site device:

* ``SessionAnchorIssuer`` — 整场匿名证.
  The exam room holds a ledger of (alias, room, verified rights, used?).  The
  candidate presents the anchor; the issuer looks the alias up and hands back
  the *whole* verified capability set for the whole session.  The combination
  is therefore visible to the room when the device is opened.

* ``SingleUseIssuer`` — 逐项领用件.
  Each capability is a separately pre-signed, independently verifiable claim
  chit that the issuing desk has bound to this exam *and this device*.  The
  issuer only ever returns the one capability named on the chit that was
  presented.  So enabling 逐题 display reveals nothing about a separate 计时
  entitlement; adding 计时 later requires a *different* chit bound to the
  timer device.
"""
from __future__ import annotations

from typing import Any, Mapping

from . import signing
from .model import (
    CapabilityNotOffered,
    ExamProof,
    InvalidProof,
    IssuerKind,
    ItemExhausted,
    ProofTypeMismatch,
    ReaderMismatch,
    RightProof,
    SessionIssuanceRequest,
    SingleUseIssuanceRequest,
    VerifyOutcome,
    WrongAlias,
    WrongExam,
    WrongRoom,
    coerce_right,
)


class _BaseIssuer:
    kind: IssuerKind

    def __init__(self, proofs: Mapping[str, Any]) -> None:
        self._proofs = proofs

    @property
    def label(self) -> str:
        return self.kind.label

    def verify(self, proof: Any, *, exam: str, room: str, alias: str) -> VerifyOutcome:
        raise NotImplementedError

    def consume(self, proof: Any) -> None:
        """Mark a credential as used (no-op for re-usable products)."""


# --------------------------------------------------------------------------- #
# Product A — whole-session anonymous credential
# --------------------------------------------------------------------------- #
class SessionAnchorIssuer(_BaseIssuer):
    kind = IssuerKind.SESSION_ANCHOR

    def __init__(self, proofs: Mapping[str, Any]) -> None:
        super().__init__(proofs)
        # Local ledger held by the exam room: alias -> verified state.  This is
        # derived from the issuer's session list; it never contains names.
        self._ledger: dict[tuple[str, str, str], dict[str, Any]] = {}
        for session in proofs.get("sessions", []):
            key = (session["exam"], session["room"], session["alias"])
            self._ledger[key] = {
                "rights": frozenset(coerce_right(r) for r in session["rights"]),
            }

    def issue(self, req: SessionIssuanceRequest, *, exam: str | None = None) -> ExamProof:
        """Produce the anchor itself (done at registration time)."""
        exam = exam or self._active_exam()
        key = (exam, req.room, req.alias)
        if key not in self._ledger:
            raise InvalidProof("该别名没有整场登记")
        if not req.rights:
            raise CapabilityNotOffered("整场匿名证需要至少一项已核能力")
        return ExamProof(
            exam=exam, room=req.room, alias=req.alias,
            signature=signing.sign(signing.anchor_payload(exam, req.room, req.alias)),
        )

    def _active_exam(self) -> str:
        return self._proofs["active"]

    def verify(self, proof: Any, *, exam: str, room: str, alias: str) -> VerifyOutcome:
        if not isinstance(proof, ExamProof):
            raise ProofTypeMismatch("整场核验只接受整场匿名证")
        if proof.exam != exam:
            raise WrongExam(f"匿名证属于 {proof.exam}，不是 {exam}")
        if proof.room != room:
            raise WrongRoom(f"匿名证属于考场 {proof.room}，不是 {room}")
        if proof.alias != alias:
            raise WrongAlias("匿名证别名不符")
        if not signing.check(
            signing.anchor_payload(proof.exam, proof.room, proof.alias),
            proof.signature,
        ):
            raise InvalidProof("匿名证签名不匹配（被篡改或非本席签发）")
        key = (exam, room, alias)
        entry = self._ledger.get(key)
        if entry is None:
            raise InvalidProof("考场账本没有该别名")
        # The anchor itself carries no capability detail; the *room ledger*
        # supplies the verified set that will be visible to the room.  The
        # whole combination is returned at once — this product is exactly the
        # one where the room sees the full combination.
        rights = frozenset(entry["rights"])
        return VerifyOutcome(
            kind=self.kind,
            rights=rights,
            readers={r: None for r in rights},
            detail="考场账本：整场已核能力组合对考场可见",
        )

    def consume(self, proof: Any) -> None:
        # A whole-session anchor stays valid for the entire session and is not
        # spent after a single use.
        return None


# --------------------------------------------------------------------------- #
# Product B — per-item pre-signed claim chits
# --------------------------------------------------------------------------- #
class SingleUseIssuer(_BaseIssuer):
    kind = IssuerKind.SINGLE_USE

    def __init__(self, proofs: Mapping[str, Any]) -> None:
        super().__init__(proofs)
        # item -> record, with a validity + used flag.  Signatures are
        # recomputed at load time from the canonical payloads.
        self._records: dict[str, dict[str, Any]] = {}
        for entry in proofs.get("single_use", []):
            rec = {
                "exam": entry["exam"],
                "room": self._room_for(entry),
                "alias": entry["alias"],
                "right": coerce_right(entry["right"]),
                "reader": entry["reader"],
                "item": entry["item"],
                "used": False,
            }
            rec["signature"] = signing.sign(
                signing.claim_payload(
                    rec["exam"], rec["room"], rec["alias"],
                    rec["right"].value, rec["reader"], rec["item"],
                )
            )
            self._records[entry["item"]] = rec

    def _room_for(self, entry: Mapping[str, Any]) -> str:
        # Rooms come from the per-exam session header; single-use entries in
        # the fixture are all for the 南一 room.
        for session in self._proofs.get("sessions", []):
            if session["exam"] == entry["exam"] and session["alias"] == entry["alias"]:
                return session["room"]
        return self._proofs.get("room", "南一")

    # -- issuance desk ----------------------------------------------------- #
    def issue(self, req: SingleUseIssuanceRequest) -> RightProof:
        rec = self._records.get(req.item)
        if rec is None:
            raise InvalidProof(f"没有领用件 {req.item}")
        if req.alias != rec["alias"] or req.room != rec["room"]:
            raise InvalidProof("领用件与别名/考场不匹配")
        if req.right != rec["right"]:
            raise CapabilityNotOffered(f"领用件 {req.item} 不是 {req.right.label}")
        if req.reader != rec["reader"]:
            raise ReaderMismatch(f"领用件 {req.item} 绑定设备 {rec['reader']}")
        return RightProof(
            exam=rec["exam"], room=rec["room"], alias=rec["alias"],
            right=rec["right"], reader=rec["reader"], item=rec["item"],
        )

    def signature_for(self, item: str) -> str:
        return self._records[item]["signature"]

    def _payload(self, rec: Mapping[str, Any]) -> dict[str, Any]:
        return signing.claim_payload(
            rec["exam"], rec["room"], rec["alias"],
            rec["right"].value, rec["reader"], rec["item"],
        )

    # -- verification (independently checkable) ---------------------------- #
    def verify(self, proof: Any, *, exam: str, room: str, alias: str) -> VerifyOutcome:
        if not isinstance(proof, RightProof):
            raise ProofTypeMismatch("逐项核验只接受领用件")
        rec = self._records.get(proof.item)
        if rec is None:
            raise InvalidProof("未知领用件")
        # Tamper check: the presented claim must match the signed record.
        presented = signing.claim_payload(
            proof.exam, proof.room, proof.alias,
            coerce_right(proof.right).value, proof.reader, proof.item,
        )
        if not signing.check(presented, rec["signature"]):
            raise InvalidProof("领用件签名不匹配（被篡改或非本席签发）")
        if proof.exam != exam or rec["exam"] != exam:
            raise WrongExam(f"领用件属于 {rec['exam']}，不是 {exam}")
        if proof.room != room or rec["room"] != room:
            raise WrongRoom(f"领用件属于考场 {rec['room']}，不是 {room}")
        if proof.alias != alias or rec["alias"] != alias:
            raise WrongAlias("领用件别名不符")
        if rec["used"]:
            raise ItemExhausted("该领用件已使用（一次性）")
        right = coerce_right(rec["right"])
        # Crucially: return ONLY this chit's capability.  Nothing is said
        # about any other capability the candidate may hold.
        return VerifyOutcome(
            kind=self.kind,
            rights=frozenset({right}),
            readers={right: rec["reader"]},
            detail=f"逐项领用件 {proof.item}：仅绑定 {right.label} / 设备 {rec['reader']}",
        )

    def consume(self, proof: Any) -> None:
        if not isinstance(proof, RightProof):
            return
        rec = self._records.get(proof.item)
        if rec is not None:
            rec["used"] = True


def build_issuer(kind: IssuerKind | str, proofs: Mapping[str, Any]) -> _BaseIssuer:
    kind = kind if isinstance(kind, IssuerKind) else IssuerKind(kind)
    if kind is IssuerKind.SESSION_ANCHOR:
        return SessionAnchorIssuer(proofs)
    return SingleUseIssuer(proofs)
