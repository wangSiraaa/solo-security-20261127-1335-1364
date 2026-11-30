"""Sampling bench / fabrication window: take a certified reading, emit card +
verifiable attachment.

Access rules (the ordinary teller's restricted view):

* only a *metrologist* may inspect calibration tables or ask arbitrary
  readings/probes;
* an ordinary *teller* may run the legacy paper flow (take a reading, look a
  slip back up by its own card serial) but is refused every calibration query
  and every query about someone else's reading;
* the signed attachment is handed over as a token; nobody can mint one
  without the issuing key held here.

The old paper flow is fully preserved: a card with its single integer is
still issued, and a card still drives the lookup -- the attachment is the
smaller electronic companion, never a replacement.
"""

from __future__ import annotations

import enum
import secrets
from dataclasses import dataclass
from typing import Dict, Optional

from .calibration import CalibrationRegistry, CalibratedValue
from .credential import (
    MODES,
    MODE_STANDARD,
    CredentialIssuer,
    LedgerEntry,
    PaperCard,
)
from .rational import nearest_integer


class Role(enum.Enum):
    METROLOGIST = "metrologist"  # 制件员/计量员：可看标定、可签附证
    TELLER = "teller"          # 普通柜员：只走旧纸卡流程
    WINDOW = "window"          # 装模窗口：只持有附证，不在采样端查询


class AccessDenied(PermissionError):
    """A role tried to do something outside its authorised view."""


@dataclass(frozen=True)
class CertifiedReading:
    """One freshly taken, calibrated reading with both paper and attachment."""

    card: PaperCard
    token: dict
    value: CalibratedValue
    mode: str

    @property
    def item_id(self) -> str:
        return self.card.item_id


class SamplingStation:
    def __init__(self, registry: CalibrationRegistry, issuing_key: Optional[bytes] = None):
        self.registry = registry
        self._issuer = CredentialIssuer(issuing_key or secrets.token_bytes(32))
        # card_serial -> ledger entry; the only legacy lookup path.
        self._ledger: Dict[str, LedgerEntry] = {}
        # item_id -> card_serial, so an attachment is bound to exactly one piece.
        self._item_cards: Dict[str, str] = {}

    @property
    def issuer(self) -> CredentialIssuer:
        return self._issuer

    # -- restricted calibration views --------------------------------------
    def inspect_curve(self, role: Role, probe_id: str, revision: str):
        if role is not Role.METROLOGIST:
            raise AccessDenied("ordinary tellers may not view calibration tables")
        return self.registry.curve(probe_id, revision)

    def arbitrary_reading(self, role: Role, probe_id: str, raw: int) -> CalibratedValue:
        """Ask the bench to convert any reading on any probe (metrologist only)."""
        if role is not Role.METROLOGIST:
            raise AccessDenied("ordinary tellers may not make arbitrary precision queries")
        return self.registry.calibrate(probe_id, raw)

    # -- the certified reading (the new flow) ------------------------------
    def take_reading(
        self,
        role: Role,
        probe_id: str,
        raw: int,
        item_id: str,
        mode: str = MODE_STANDARD,
    ) -> CertifiedReading:
        if role not in (Role.METROLOGIST, Role.TELLER):
            raise AccessDenied("only bench-side staff take readings")
        if mode not in MODES:
            raise ValueError(f"unknown attachment mode {mode!r}")
        if item_id in self._item_cards:
            raise ValueError("this physical piece already has a card/attachment")

        # The value always comes from the *current* registered curve.
        cv = self.registry.calibrate(probe_id, raw)
        card_serial = f"CARD-{secrets.token_hex(8)}"
        paper = nearest_integer(cv.value)
        card = PaperCard(card_serial, item_id, paper)
        token = self._issuer.issue(cv, item_id, card_serial, mode)

        self._ledger[card_serial] = LedgerEntry(
            card_serial=card_serial,
            item_id=item_id,
            probe_id=probe_id,
            raw=raw,
            paper_integer=paper,
            value=cv.value,
            unit=cv.unit,
            revision=cv.revision,
            mode=mode,
        )
        self._item_cards[item_id] = card_serial
        return CertifiedReading(card, token, cv, mode)

    # -- preserved legacy flow: look the paper slip back up, by its card ----
    def legacy_lookup(self, role: Role, card: PaperCard) -> LedgerEntry:
        if role not in (Role.METROLOGIST, Role.TELLER):
            raise AccessDenied("only bench-side staff use the paper lookup ledger")
        entry = self._ledger.get(card.card_serial)
        if entry is None:
            raise KeyError("no reading filed under this card")
        # The slip must be the physical piece it claims: same serial AND item.
        if entry.item_id != card.item_id or entry.paper_integer != card.printed_integer:
            raise AccessDenied("card does not match the filed physical piece")
        return entry

    def verify_attachment(self, role: Role, token: dict) -> bool:
        """Anyone may check a token's signature; it grants no calibration view."""
        if role not in (Role.METROLOGIST, Role.TELLER, Role.WINDOW):
            raise AccessDenied("unknown role")
        return self._issuer.verify(token)
