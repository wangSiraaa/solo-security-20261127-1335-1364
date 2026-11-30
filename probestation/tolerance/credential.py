"""The two verifiable attachment designs, issued with the integer paper card.

Both attachments are HMAC-signed tokens whose payload binds *this physical
piece* (``item_id``) to its probe, the raw integer the bench read, the integer
printed on paper, the exact rational result, its unit and the calibration
revision.  That binding is why two cards printing the same integer can never
borrow each other's software precision: the token is no good for any other
``item_id`` or any other raw reading.

Two payload shapes are offered; a window uses one of them and both must reach
the same physical verdict:

* ``"standard"`` (模式一): the bench compiles each approved curve itself and
  stores the *standardised exact value* plus the source revision.  The window
  only needs the approved-revision manifest and the authorised unit table --
  it never keeps every household's old interpolation rules.
* ``"raw"`` (模式二): only the raw confirmed evidence, the segment the reading
  lies on and the approved original unit are sealed.  The window's restricted
  verifier keeps the segment interpretation + rule version for every
  deliverable historical piece, re-walks the interpolation at authorisation
  time, converts the limit into the original unit, and compares exactly.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from .calibration import CalibratedValue
from .codec import key_fingerprint, payload_of, sign, verify
from .rational import nearest_integer

MODE_STANDARD = "standard"
MODE_RAW = "raw"
MODES = (MODE_STANDARD, MODE_RAW)


def _f(value: Fraction) -> dict:
    return {"num": value.numerator, "den": value.denominator}


@dataclass(frozen=True)
class PaperCard:
    """The old paper slip: it can carry only one integer."""

    card_serial: str
    item_id: str
    printed_integer: int


@dataclass(frozen=True)
class LedgerEntry:
    """What the legacy 'look the slip back up' flow returns (by card only)."""

    card_serial: str
    item_id: str
    probe_id: str
    raw: int
    paper_integer: int
    value: Fraction
    unit: str
    revision: str
    mode: str

    def as_dict(self) -> dict:
        d = dict(self.__dict__)
        d["value"] = _f(self.value)
        return d


class CredentialIssuer:
    """Signs attachments with the sampling station's issuing key."""

    def __init__(self, issuing_key: bytes, key_id: str = "issuing-key-1"):
        self._key = issuing_key
        self.key_id = key_id
        self.fingerprint = key_fingerprint(issuing_key)

    @property
    def verification_key(self) -> bytes:
        """The key a verifier uses to check HMACs (it cannot mint tokens).

        HMAC keys are symmetric in this fictional stand-in, so possession of
        this key outside the station is modelled as a verify-only trust
        relationship; the window never calls :meth:`issue`.
        """
        return self._key

    def issue(self, cv: CalibratedValue, item_id: str, card_serial: str, mode: str) -> dict:
        if mode not in MODES:
            raise ValueError(f"unknown attachment mode {mode!r}")
        paper = nearest_integer(cv.value)
        common = {
            "ver": 1,
            "mode": mode,
            "item_id": item_id,
            "card_serial": card_serial,
            "probe_id": cv.probe_id,
            "raw": cv.raw,
            "paper_integer": paper,
            "cal_revision": cv.revision,
            "source_unit": cv.unit,
            "issuer_key_fp": self.fingerprint,
        }
        if mode == MODE_STANDARD:
            # Mode A: standardised exact value + source version.  No curve
            # material leaves the sampling side.
            common["unit"] = cv.unit  # this bench already works in the standard unit
            common["standard_value"] = _f(cv.value)
        else:
            # Mode B: seal only the raw evidence, the containing segment and
            # the approved original unit; the window redoes the interpolation.
            common["unit"] = cv.unit
            common["segment"] = cv.segment.as_dict()
        return sign(self._key, common, self.key_id)

    def verify(self, token: dict) -> bool:
        return verify(self._key, token)

    @staticmethod
    def payload(token: dict) -> dict:
        return payload_of(token)
