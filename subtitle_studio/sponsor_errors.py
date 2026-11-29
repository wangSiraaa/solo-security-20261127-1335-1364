"""Errors raised by the machine-time sponsorship and voucher desk."""

from __future__ import annotations

from .errors import StudioError


class SponsorshipError(StudioError):
    """Base class for expected sponsorship desk errors."""


class UnknownAccountError(SponsorshipError):
    """An account id does not exist in the house ledger."""


class UnknownOrderError(SponsorshipError):
    """A public order id does not exist."""


class UnknownVoucherError(SponsorshipError):
    """A bearer voucher id does not exist."""


class UnknownBillError(SponsorshipError):
    """A named settlement bill id does not exist."""


class InsufficientFundsError(SponsorshipError):
    """The paying account cannot cover the amount a contract demands up front."""


class PermissionDeniedError(SponsorshipError):
    """The caller lacks the contract scope needed for the requested record."""


class ContractTermError(SponsorshipError):
    """The request contradicts the terms signed when the instrument was bought."""


class DuplicatePaymentConflictError(SponsorshipError):
    """An idempotency key was reused with a different payment body."""


class RenderSeatClosedError(SponsorshipError):
    """The internal render seat is shut; no new lock can be produced."""


class RenderFailedError(SponsorshipError):
    """The engine could not seal a layout for the order.

    The private reason is kept in the internal journal; sponsor-facing callers
    only ever receive the generic public wording.
    """
