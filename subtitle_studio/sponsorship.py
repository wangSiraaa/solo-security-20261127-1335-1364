"""Machine-time sponsorship and voucher-deduction desk.

Two contracts are sold, and each public order is settled under exactly one of
them for its whole life:

1. ``bearer_package`` — a transferable fixed-face voucher pack.  The sponsor
   pays the full pack up front.  Redemption against a public order always
   deducts that order's *public* price, never the private per-glyph cost.  The
   sponsor-readable ticket, balance, change, error and ticket-number relations
   are identical no matter which private manuscript the order actually drew.
   No per-job disclosure is ever made, and unused value is only refundable as
   the remaining anonymous balance, never per manuscript.

2. ``metered_settlement`` — a named, non-transferable exact bill.  Only an
   account holding the ``per_job_disclosure`` scope may open one.  The real
   engine locks every submission, failed trial draws and substitution draws
   are metered, and the bill charges exactly the measured units — a wrong
   upfront estimate can never overcharge.  The payer may audit which branch the
   engine actually took; an anonymous-sponsor third party may not.

Money movement is idempotent: every payment request carries a client-chosen
request id, and re-sending the same request returns the original receipt
without moving funds a second time.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
import json

from .canonical import canonical_hash
from .errors import StudioError
from .ratecard import RateCard, WORK_POINT_CARD, rate_card_fingerprint
from .sponsor_errors import (
    ContractTermError,
    DuplicatePaymentConflictError,
    InsufficientFundsError,
    PermissionDeniedError,
    RenderFailedError,
    RenderSeatClosedError,
    UnknownAccountError,
    UnknownBillError,
    UnknownOrderError,
    UnknownVoucherError,
)
from .studio import FontStudio

# Contract scope flags signed at purchase time.
SCOPE_ANONYMOUS_SPONSOR = "anonymous_sponsor"
SCOPE_PER_JOB_DISCLOSURE = "per_job_disclosure"

CONTRACT_BEARER = "bearer_package"
CONTRACT_METERED = "metered_settlement"
_VALID_CONTRACTS = {CONTRACT_BEARER, CONTRACT_METERED}

# Internal house revenue sink.  Every unit paid in lands here, so total funds
# (customer balances + vouchers outstanding + house revenue) are conserved.
HOUSE_ACCOUNT = "house"


def _new_id(prefix: str, body: dict[str, Any]) -> str:
    return prefix + canonical_hash(body)[:18]


@dataclass(frozen=True)
class Account:
    account_id: str
    title: str
    scopes: frozenset[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "account_id": self.account_id,
            "title": self.title,
            "scopes": sorted(self.scopes),
        }


class SponsorshipService:
    """Ledger, voucher desk and metered-billing desk for one studio store."""

    def __init__(
        self,
        studio: FontStudio,
        *,
        rate_card: RateCard | None = None,
        store_path: str | Path | None = None,
    ):
        self.studio = studio
        self.rate_card = rate_card or WORK_POINT_CARD
        self.store_path = Path(store_path) if store_path is not None else None

        self.accounts: dict[str, dict[str, Any]] = {}
        self.orders: dict[str, dict[str, Any]] = {}
        self.vouchers: dict[str, dict[str, Any]] = {}
        self.bills: dict[str, dict[str, Any]] = {}
        # Internal house render journal: distinguishes every call, failed trial and
        # separately delivered success.  Never exposed through sponsor views.
        self.journal: list[dict[str, Any]] = []
        # request_id -> stored receipt, making every payment idempotent.
        self.idempotency: dict[str, dict[str, Any]] = {}
        # Third money pool: value of sold-but-not-yet-redeemed bearer packs.
        self.outstanding_voucher_units = 0
        self.render_seat_open = True
        self._journal_seq = 0

        self._ensure_house_account()
        if self.store_path is not None:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            self._load()

    # ------------------------------------------------------------------ state

    def _ensure_house_account(self) -> None:
        if HOUSE_ACCOUNT not in self.accounts:
            self.accounts[HOUSE_ACCOUNT] = {
                "account_id": HOUSE_ACCOUNT,
                "title": "馆方机时收入总账",
                "scopes": [SCOPE_PER_JOB_DISCLOSURE],
                "balance": 0,
            }

    def _snapshot(self) -> dict[str, Any]:
        return {
            "rate_card": self.rate_card.to_dict(),
            "render_seat_open": self.render_seat_open,
            "journal_seq": self._journal_seq,
            "outstanding_voucher_units": self.outstanding_voucher_units,
            "accounts": self.accounts,
            "orders": self.orders,
            "vouchers": self.vouchers,
            "bills": self.bills,
            "journal": self.journal,
            "idempotency": self.idempotency,
        }

    def _persist(self) -> None:
        if self.store_path is None:
            return
        tmp = self.store_path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(self._snapshot(), ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        tmp.replace(self.store_path)

    def _load(self) -> None:
        assert self.store_path is not None
        if not self.store_path.exists():
            return
        data = json.loads(self.store_path.read_text(encoding="utf-8"))
        self.render_seat_open = data.get("render_seat_open", True)
        self._journal_seq = data.get("journal_seq", 0)
        self.outstanding_voucher_units = data.get("outstanding_voucher_units", 0)
        self.accounts = data.get("accounts", {})
        self.orders = data.get("orders", {})
        self.vouchers = data.get("vouchers", {})
        self.bills = data.get("bills", {})
        self.journal = data.get("journal", [])
        self.idempotency = data.get("idempotency", {})
        self._ensure_house_account()

    # ------------------------------------------------------------- primitives

    def _require_account(self, account_id: str) -> dict[str, Any]:
        account = self.accounts.get(account_id)
        if account is None:
            raise UnknownAccountError(f"unknown account {account_id!r}")
        return account

    def _require_scope(self, account_id: str, scope: str) -> dict[str, Any]:
        account = self._require_account(account_id)
        if scope not in account["scopes"]:
            raise PermissionDeniedError(
                f"account {account_id!r} lacks scope {scope!r}; "
                f"holds {sorted(account['scopes'])}"
            )
        return account

    def _replay_if_seen(self, request_id: str, body: dict[str, Any]) -> dict[str, Any] | None:
        seen = self.idempotency.get(request_id)
        if seen is None:
            return None
        if canonical_hash(seen["request_body"]) != canonical_hash(body):
            raise DuplicatePaymentConflictError(
                f"payment request {request_id!r} was already used with a different body"
            )
        # Same request re-sent: hand back the original receipt, move nothing.
        return seen["receipt"]

    def _remember(self, request_id: str, body: dict[str, Any], receipt: dict[str, Any]) -> None:
        self.idempotency[request_id] = {
            "request_id": request_id,
            "request_body": body,
            "receipt": receipt,
        }

    def _debit(self, account_id: str, amount: int) -> None:
        """Move customer money into house revenue (a payment for services)."""

        account = self._require_account(account_id)
        if amount < 0:
            raise ValueError("debit amount must be non-negative")
        if account["balance"] < amount:
            raise InsufficientFundsError(
                f"account {account_id!r} has {account['balance']} units, needs {amount}"
            )
        account["balance"] -= amount
        self.accounts[HOUSE_ACCOUNT]["balance"] += amount

    def _hold_voucher_value(self, amount: int) -> None:
        """Park freshly sold pack value as outstanding, not-yet-earned income."""

        self.accounts[HOUSE_ACCOUNT]["balance"] -= amount
        self.outstanding_voucher_units += amount

    def _earn_voucher_value(self, amount: int) -> None:
        """Move redeemed voucher value from the outstanding pool into revenue."""

        if amount > self.outstanding_voucher_units:  # pragma: no cover - defensive
            raise RuntimeError("voucher pool cannot cover redemption")
        self.outstanding_voucher_units -= amount
        self.accounts[HOUSE_ACCOUNT]["balance"] += amount

    def _credit(self, account_id: str, amount: int) -> None:
        """Return outstanding, unspent voucher value to the bearer's balance.

        Sold pack value lives in the outstanding pool (it was moved out of
        house revenue at sale time), so a refund only moves P -> customer.
        House revenue is untouched and the invariant C + P + H = deposits holds.
        """

        account = self._require_account(account_id)
        if amount < 0:
            raise ValueError("credit amount must be non-negative")
        if amount > self.outstanding_voucher_units:  # pragma: no cover - defensive
            raise RuntimeError("outstanding voucher pool cannot cover refund")
        self.outstanding_voucher_units -= amount
        account["balance"] += amount

    # ------------------------------------------------------------ house admin

    def open_account(
        self,
        account_id: str,
        title: str,
        *,
        scopes: list[str] | set[str] | frozenset[str] | None = None,
        opening_balance: int = 0,
    ) -> dict[str, Any]:
        if not isinstance(account_id, str) or not account_id:
            raise ValueError("account_id must be a non-empty string")
        if opening_balance < 0:
            raise ValueError("opening_balance must be non-negative")
        scope_set = frozenset(scopes or ())
        unknown = scope_set - {SCOPE_ANONYMOUS_SPONSOR, SCOPE_PER_JOB_DISCLOSURE}
        if unknown:
            raise ValueError(f"unknown scope(s): {sorted(unknown)}")
        self.accounts[account_id] = {
            "account_id": account_id,
            "title": title,
            "scopes": sorted(scope_set),
            "balance": int(opening_balance),
        }
        self._persist()
        return self.public_ledger_entry(account_id)

    def deposit(self, account_id: str, amount: int, *, request_id: str) -> dict[str, Any]:
        """Top up a customer balance.  Idempotent per ``request_id``."""

        if amount <= 0:
            raise ValueError("deposit amount must be positive")
        body = {"op": "deposit", "account_id": account_id, "amount": amount}
        replay = self._replay_if_seen(request_id, body)
        if replay is not None:
            return replay
        account = self._require_account(account_id)
        account["balance"] += amount
        receipt = {
            "kind": "deposit_receipt",
            "request_id": request_id,
            "account_id": account_id,
            "amount": amount,
            "balance_after": account["balance"],
            "idempotent": True,
        }
        self._remember(request_id, body, receipt)
        self._persist()
        return receipt

    def public_ledger_entry(self, account_id: str) -> dict[str, Any]:
        """The only money record an account may observe about itself."""

        account = self._require_account(account_id)
        return {
            "account_id": account["account_id"],
            "title": account["title"],
            "scopes": list(account["scopes"]),
            "balance": account["balance"],
        }

    def house_revenue(self) -> int:
        return self.accounts[HOUSE_ACCOUNT]["balance"]

    def set_render_seat(self, open_: bool) -> dict[str, Any]:
        self.render_seat_open = bool(open_)
        self._persist()
        return {"render_seat_open": self.render_seat_open}

    # ----------------------------------------------------------- public orders

    def open_public_order(
        self,
        order_id: str,
        *,
        package_id: str,
        line_width: int,
        font_size: int = 5,
        public_price: int,
        work_budget: int | None = None,
        cell_budget: int | None = None,
    ) -> dict[str, Any]:
        if public_price < 0:
            raise ValueError("public_price must be non-negative")
        # Fail fast if the package is not imported; the order stays public-only.
        self.studio.get_package(package_id)
        self.orders[order_id] = {
            "order_id": order_id,
            "package_id": package_id,
            "line_width": line_width,
            "font_size": font_size,
            "public_price": public_price,
            "work_budget": work_budget,
            "cell_budget": cell_budget,
            "rate_card_fingerprint": rate_card_fingerprint(self.rate_card),
        }
        self._persist()
        return self.public_order(order_id)

    def public_order(self, order_id: str) -> dict[str, Any]:
        order = self.orders.get(order_id)
        if order is None:
            raise UnknownOrderError(f"unknown public order {order_id!r}")
        # Deliberately carries no manuscript text: the order face is public.
        return {
            "order_id": order["order_id"],
            "package_id": order["package_id"],
            "line_width": order["line_width"],
            "font_size": order["font_size"],
            "public_price": order["public_price"],
            "rate_card_fingerprint": order["rate_card_fingerprint"],
        }

    # ------------------------------------------------------ bearer voucher pack

    def buy_bearer_pack(
        self,
        *,
        buyer_id: str,
        face_units: int,
        request_id: str,
    ) -> dict[str, Any]:
        """Sell one transferable fixed-face pack at its full face value."""

        if face_units <= 0:
            raise ValueError("face_units must be positive")
        body = {
            "op": "buy_bearer_pack",
            "buyer_id": buyer_id,
            "face_units": face_units,
            "rate_card": rate_card_fingerprint(self.rate_card),
        }
        replay = self._replay_if_seen(request_id, body)
        if replay is not None:
            return replay

        buyer = self._require_scope(buyer_id, SCOPE_ANONYMOUS_SPONSOR)
        # Full pack paid up front before any instrument exists; the proceeds are
        # held in the outstanding voucher pool, not booked as revenue yet.
        self._debit(buyer_id, face_units)
        self._hold_voucher_value(face_units)

        voucher_id = _new_id(
            "vch_",
            {"face": face_units, "buyer": buyer_id, "request": request_id, "rc": body["rate_card"]},
        )
        self.vouchers[voucher_id] = {
            "voucher_id": voucher_id,
            "contract": CONTRACT_BEARER,
            "transferable": True,
            "per_job_disclosure": False,
            "face_units": face_units,
            "remaining_units": face_units,
            "rate_card_fingerprint": body["rate_card"],
            "original_buyer": buyer_id,
            "bearer": buyer_id,
            "active": True,
            "redemptions": [],
        }
        receipt = {
            "kind": "bearer_pack_receipt",
            "request_id": request_id,
            "voucher_id": voucher_id,
            "contract": CONTRACT_BEARER,
            "transferable": True,
            "per_job_disclosure": False,
            "face_units": face_units,
            "remaining_units": face_units,
            "paid_units": face_units,
            "buyer_id": buyer_id,
            "rate_card_fingerprint": body["rate_card"],
            "idempotent": True,
        }
        self._remember(request_id, body, receipt)
        self._persist()
        return receipt

    def transfer_voucher(self, *, voucher_id: str, from_id: str, to_id: str) -> dict[str, Any]:
        """Hand the bearer instrument to another account."""

        voucher = self._require_voucher(voucher_id)
        if not voucher["transferable"]:
            raise ContractTermError(f"voucher {voucher_id!r} is not transferable")
        if voucher["bearer"] != from_id:
            raise PermissionDeniedError(
                f"account {from_id!r} is not the current bearer of {voucher_id!r}"
            )
        self._require_account(to_id)  # recipient must be a known desk account
        voucher["bearer"] = to_id
        self._persist()
        return self.sponsor_voucher_view(voucher_id, viewer_id=to_id)

    def _require_voucher(self, voucher_id: str) -> dict[str, Any]:
        voucher = self.vouchers.get(voucher_id)
        if voucher is None:
            raise UnknownVoucherError(f"unknown voucher {voucher_id!r}")
        return voucher

    def sponsor_voucher_view(self, voucher_id: str, *, viewer_id: str) -> dict[str, Any]:
        """Sponsor-readable voucher record.

        It exposes purchase, balance and redemption *counts and public prices*
        but never manuscript text, lock ids or measured per-job consumption.
        """

        voucher = self._require_voucher(voucher_id)
        # A bearer instrument is visible only to its current bearer.  After a
        # transfer the previous holder (even the original buyer) no longer has
        # any read, so ticket-number relations cannot leak across a handoff.
        if voucher["bearer"] != viewer_id:
            raise PermissionDeniedError(
                f"account {viewer_id!r} is not the current bearer of {voucher_id!r}"
            )
        return {
            "voucher_id": voucher["voucher_id"],
            "contract": CONTRACT_BEARER,
            "transferable": True,
            "per_job_disclosure": False,
            "face_units": voucher["face_units"],
            "remaining_units": voucher["remaining_units"],
            "active": voucher["active"],
            "bearer": voucher["bearer"],
            "redemptions": [
                {
                    "ticket_id": item["ticket_id"],
                    "order_id": item["order_id"],
                    "public_price": item["public_price"],
                    "change_units": item["change_units"],
                    "status": item["status"],
                }
                for item in voucher["redemptions"]
            ],
        }

    def redeem_voucher(
        self,
        *,
        voucher_id: str,
        order_id: str,
        manuscript_text: str,
        bearer_id: str,
        request_id: str,
    ) -> dict[str, Any]:
        """Settle one public order with a bearer voucher.

        The engine really locks the private manuscript and the internal journal
        keeps the measured truth.  The sponsor ticket only ever shows the
        order's fixed public price, so two different manuscripts under one
        public order produce indistinguishable sponsor records.
        """

        body = {
            "op": "redeem_voucher",
            "voucher_id": voucher_id,
            "order_id": order_id,
            "bearer_id": bearer_id,
            "request": request_id,
        }
        replay = self._replay_if_seen(request_id, body)
        if replay is not None:
            return replay

        voucher = self._require_voucher(voucher_id)
        order = self.orders.get(order_id)
        if order is None:
            raise UnknownOrderError(f"unknown public order {order_id!r}")
        if voucher["bearer"] != bearer_id:
            raise PermissionDeniedError(
                f"account {bearer_id!r} is not the bearer of {voucher_id!r}"
            )
        if not self.render_seat_open:
            raise RenderSeatClosedError("internal render seat is closed; no new lock can be sealed")

        price = order["public_price"]
        if voucher["remaining_units"] < price:
            # Contract-visible refusal: no ticket, no engine call, no deduction.
            raise InsufficientFundsError(
                f"voucher {voucher_id!r} has {voucher['remaining_units']} units; "
                f"order {order_id!r} public price is {price}"
            )

        # Real lock on the shared engine; internal meter is recorded even though
        # the sponsor never sees it.
        journal_entry = self._render(order_id, order, manuscript_text, contract=CONTRACT_BEARER)

        voucher["remaining_units"] -= price
        # The public price is now earned: move it out of the outstanding pool.
        self._earn_voucher_value(price)
        # Ticket id is derived from public faces only, so it cannot encode which
        # private manuscript was drawn.
        ticket_id = _new_id(
            "tkt_",
            {
                "voucher": voucher_id,
                "order": order_id,
                "price": price,
                "seq": len(voucher["redemptions"]),
            },
        )
        redemption = {
            "ticket_id": ticket_id,
            "order_id": order_id,
            "public_price": price,
            "change_units": voucher["remaining_units"],
            "status": "settled_at_public_price",
            "journal_entry_id": journal_entry["journal_entry_id"],  # internal link only
        }
        voucher["redemptions"].append(redemption)
        journal_entry["settlement"] = {
            "contract": CONTRACT_BEARER,
            "ticket_id": ticket_id,
            "voucher_id": voucher_id,
            "charged_units": price,
            "measured_units": journal_entry["measured_units"],
        }

        receipt = {
            "kind": "voucher_redemption_ticket",
            "request_id": request_id,
            "ticket_id": ticket_id,
            "voucher_id": voucher_id,
            "order_id": order_id,
            "contract": CONTRACT_BEARER,
            "public_price": price,
            "charged_units": price,
            "change_units": voucher["remaining_units"],
            "remaining_units": voucher["remaining_units"],
            "status": "settled_at_public_price",
            "per_job_disclosure": False,
            "idempotent": True,
        }
        self._remember(request_id, body, receipt)
        self._persist()
        return receipt

    def refund_voucher_remainder(
        self, *, voucher_id: str, bearer_id: str, request_id: str
    ) -> dict[str, Any]:
        """Refund only the anonymous remaining balance — never per manuscript."""

        body = {"op": "refund_voucher", "voucher_id": voucher_id, "bearer_id": bearer_id}
        replay = self._replay_if_seen(request_id, body)
        if replay is not None:
            return replay

        voucher = self._require_voucher(voucher_id)
        if voucher["bearer"] != bearer_id:
            raise PermissionDeniedError(
                f"account {bearer_id!r} is not the bearer of {voucher_id!r}"
            )
        amount = voucher["remaining_units"]
        if amount > 0:
            self._credit(bearer_id, amount)
        voucher["remaining_units"] = 0
        voucher["active"] = False
        receipt = {
            "kind": "voucher_refund_receipt",
            "request_id": request_id,
            "voucher_id": voucher_id,
            "refunded_units": amount,
            "bearer_id": bearer_id,
            "balance_after": self.accounts[bearer_id]["balance"],
            "idempotent": True,
        }
        self._remember(request_id, body, receipt)
        self._persist()
        return receipt

    # ----------------------------------------------------- named exact billing

    def submit_metered(
        self,
        *,
        payer_id: str,
        order_id: str,
        manuscript_text: str,
        request_id: str,
        estimated_units: int | None = None,
    ) -> dict[str, Any]:
        """Lock one submission and settle its exact measured consumption.

        ``estimated_units`` is an upfront guess used only for a pre-flight funds
        check.  The settled amount is always the real measured total, so an
        over-estimate can never overcharge; an under-estimate that the balance
        cannot cover is refused before any ticket is issued.
        """

        body = {
            "op": "submit_metered",
            "payer_id": payer_id,
            "order_id": order_id,
            "request": request_id,
        }
        replay = self._replay_if_seen(request_id, body)
        if replay is not None:
            return replay

        payer = self._require_scope(payer_id, SCOPE_PER_JOB_DISCLOSURE)
        order = self.orders.get(order_id)
        if order is None:
            raise UnknownOrderError(f"unknown public order {order_id!r}")
        if not self.render_seat_open:
            raise RenderSeatClosedError("internal render seat is closed; no new lock can be sealed")

        estimate = int(estimated_units) if estimated_units is not None else None
        if estimate is not None and estimate < 0:
            raise ValueError("estimated_units must be non-negative")
        # Pre-flight against the estimate; the exact measured check repeats
        # after the engine reports the truth.
        if estimate is not None and payer["balance"] < estimate:
            raise InsufficientFundsError(
                f"account {payer_id!r} has {payer['balance']} units, estimate was {estimate}"
            )

        journal_entry = self._render(order_id, order, manuscript_text, contract=CONTRACT_METERED)
        measured = journal_entry["measured_units"]

        if payer["balance"] < measured:
            # No ticket may be issued while claiming sufficiency.  Record the
            # unpaid refusal internally; the engine work is still truthfully
            # journaled as consumables spent.
            journal_entry["settlement"] = {
                "contract": CONTRACT_METERED,
                "status": "refused_unpaid",
                "measured_units": measured,
                "balance_was": payer["balance"],
            }
            self._persist()
            raise InsufficientFundsError(
                f"measured consumption is {measured} units but account {payer_id!r} "
                f"holds only {payer['balance']}; no bill issued"
            )

        self._debit(payer_id, measured)
        bill_id = _new_id(
            "bill_",
            {"payer": payer_id, "order": order_id, "journal": journal_entry["journal_entry_id"]},
        )
        bill = {
            "kind": "metered_bill",
            "bill_id": bill_id,
            "request_id": request_id,
            "contract": CONTRACT_METERED,
            "transferable": False,
            "payer_id": payer_id,
            "order_id": order_id,
            "estimated_units": estimate,
            "charged_units": measured,
            "rate_card_fingerprint": rate_card_fingerprint(self.rate_card),
            "journal_entry_id": journal_entry["journal_entry_id"],
            "status": "settled_exact_measured",
            "balance_after": payer["balance"],
        }
        self.bills[bill_id] = bill
        journal_entry["settlement"] = {
            "contract": CONTRACT_METERED,
            "bill_id": bill_id,
            "charged_units": measured,
        }

        receipt = self._bill_view(bill, viewer_id=payer_id)
        receipt["request_id"] = request_id
        receipt["idempotent"] = True
        self._remember(request_id, body, receipt)
        self._persist()
        return receipt

    def _bill_view(self, bill: dict[str, Any], *, viewer_id: str) -> dict[str, Any]:
        """Payer-facing bill, including the per-job measured breakdown."""

        if bill["payer_id"] != viewer_id:
            raise PermissionDeniedError(
                f"account {viewer_id!r} is not the named payer of bill {bill['bill_id']!r}"
            )
        entry = next(
            item for item in self.journal if item["journal_entry_id"] == bill["journal_entry_id"]
        )
        return {
            "kind": "metered_bill",
            "bill_id": bill["bill_id"],
            "contract": CONTRACT_METERED,
            "transferable": False,
            "payer_id": bill["payer_id"],
            "order_id": bill["order_id"],
            "estimated_units": bill["estimated_units"],
            "charged_units": bill["charged_units"],
            "overcharged": False,
            "status": bill["status"],
            "rate_card_fingerprint": bill["rate_card_fingerprint"],
            "balance_after": bill["balance_after"],
            "disclosure": self._disclosure(entry),
        }

    def get_bill(self, bill_id: str, *, viewer_id: str) -> dict[str, Any]:
        bill = self.bills.get(bill_id)
        if bill is None:
            raise UnknownBillError(f"unknown bill {bill_id!r}")
        return self._bill_view(bill, viewer_id=viewer_id)

    def reconcile_bill(self, bill_id: str, *, viewer_id: str) -> dict[str, Any]:
        """Recompute the bill from the stored engine meters and the signed card.

        A wrong estimate cannot change the answer: the recomputed measured total
        must equal the charged amount.  The response also names the branch each
        glyph actually took, so the payer can verify what really triggered.
        """

        bill = self.bills.get(bill_id)
        if bill is None:
            raise UnknownBillError(f"unknown bill {bill_id!r}")
        if bill["payer_id"] != viewer_id:
            raise PermissionDeniedError(
                f"account {viewer_id!r} is not the named payer of bill {bill_id!r}"
            )
        entry = next(
            item for item in self.journal if item["journal_entry_id"] == bill["journal_entry_id"]
        )
        recomputed = sum(
            self.rate_card.units_per_attempt(
                work_used=attempt["work_used"], cell_writes=attempt["cell_writes"]
            )
            for attempt in entry["attempts"]
        )
        return {
            "bill_id": bill_id,
            "payer_id": viewer_id,
            "charged_units": bill["charged_units"],
            "recomputed_units": recomputed,
            "matches": recomputed == bill["charged_units"],
            "attempt_count": len(entry["attempts"]),
            "branches_taken": [
                {
                    "glyph_index": glyph["index"],
                    "requested_char": glyph["requested_char"],
                    "outcome": glyph["outcome"],
                    "rendered_char": glyph["rendered_char"],
                    "condition_decisions": glyph["condition_decisions"],
                }
                for glyph in entry["glyph_results"]
            ],
            "rate_card": self.rate_card.to_dict(),
        }

    def _disclosure(self, entry: dict[str, Any]) -> dict[str, Any]:
        return {
            "journal_entry_id": entry["journal_entry_id"],
            "lock_id": entry["lock_id"],
            "measured_units": entry["measured_units"],
            "attempt_count": len(entry["attempts"]),
            "attempts": [
                {
                    "glyph_index": attempt["glyph_index"],
                    "role": attempt["role"],
                    "ok": attempt["ok"],
                    "failure_reason": attempt["failure_reason"],
                    "work_used": attempt["work_used"],
                    "cell_writes": attempt["cell_writes"],
                    "billed_units": attempt["billed_units"],
                }
                for attempt in entry["attempts"]
            ],
            "glyph_results": [
                {
                    "index": glyph["index"],
                    "requested_char": glyph["requested_char"],
                    "rendered_char": glyph["rendered_char"],
                    "outcome": glyph["outcome"],
                    "condition_decisions": glyph["condition_decisions"],
                }
                for glyph in entry["glyph_results"]
            ],
        }

    # ------------------------------------------------------------- the engine

    def _render(
        self, order_id: str, order: dict[str, Any], manuscript_text: str, *, contract: str
    ) -> dict[str, Any]:
        """Run the one real engine lock and journal every attempt's meter."""

        if not self.render_seat_open:
            raise RenderSeatClosedError("internal render seat is closed")

        self._journal_seq += 1
        entry_id = f"jrn_{self._journal_seq:06d}_{canonical_hash({'order': order_id, 'text': manuscript_text, 'seq': self._journal_seq})[:10]}"
        try:
            lock = self.studio.lock_layout(
                manuscript_text,
                package_id=order["package_id"],
                font_size=order["font_size"],
                line_width=order["line_width"],
                work_budget=order.get("work_budget"),
                cell_budget=order.get("cell_budget"),
            )
        except StudioError as exc:
            # Keep the private failure reason internally; sponsor wording stays
            # generic so the error itself cannot identify the manuscript.
            entry = {
                "journal_entry_id": entry_id,
                "order_id": order_id,
                "contract": contract,
                "manuscript_text": manuscript_text,
                "lock_id": None,
                "ok": False,
                "failure_reason": type(exc).__name__,
                "failure_message": str(exc),
                "attempts": [],
                "glyph_results": [],
                "measured_units": 0,
            }
            self.journal.append(entry)
            self._persist()
            raise RenderFailedError(f"order {order_id!r} could not be sealed") from exc

        attempts: list[dict[str, Any]] = []
        measured = 0
        for glyph in lock["glyph_results"]:
            # The requested trial draw, even when it failed and was discarded.
            requested = glyph["requested_attempt"]
            if requested is not None and "work_used" in requested:
                units = self.rate_card.units_per_attempt(
                    work_used=requested["work_used"],
                    cell_writes=requested["cell_writes"],
                )
                measured += units
                attempts.append(
                    {
                        "glyph_index": glyph["index"],
                        "role": "requested_trial",
                        "ok": requested["ok"],
                        "failure_reason": requested.get("failure_reason"),
                        "work_used": requested["work_used"],
                        "cell_writes": requested["cell_writes"],
                        "billed_units": units,
                    }
                )
            final = glyph["final_attempt"]
            final_units = self.rate_card.units_per_attempt(
                work_used=final["work_used"], cell_writes=final["cell_writes"]
            )
            # A committed glyph's final attempt is the same draw as its
            # requested trial; count it once.  A substitution drew a second
            # time and must be counted as a separate consumable draw.
            if glyph["outcome"] == "committed":
                continue
            measured += final_units
            attempts.append(
                {
                    "glyph_index": glyph["index"],
                    "role": "substitution_draw",
                    "ok": final["ok"],
                    "failure_reason": final.get("failure_reason"),
                    "work_used": final["work_used"],
                    "cell_writes": final["cell_writes"],
                    "billed_units": final_units,
                }
            )

        entry = {
            "journal_entry_id": entry_id,
            "order_id": order_id,
            "contract": contract,
            "manuscript_text": manuscript_text,
            "lock_id": lock["lock_id"],
            "ok": True,
            "attempts": attempts,
            "glyph_results": [
                {
                    "index": glyph["index"],
                    "requested_char": glyph["requested_char"],
                    "rendered_char": glyph["rendered_char"],
                    "outcome": glyph["outcome"],
                    "condition_decisions": lock["condition_decisions"],
                }
                for glyph in lock["glyph_results"]
            ],
            "measured_units": measured,
            "condition_decisions": lock["condition_decisions"],
        }
        self.journal.append(entry)
        return entry

    # -------------------------------------------------- internal / house views

    def internal_journal(self, *, viewer_id: str) -> list[dict[str, Any]]:
        """Full render truth, restricted to the house (per-job disclosure scope
        plus internal access).  Anonymous sponsors are refused."""

        self._require_scope(viewer_id, SCOPE_PER_JOB_DISCLOSURE)
        if viewer_id != HOUSE_ACCOUNT:
            raise PermissionDeniedError(
                "the full internal render journal is house-only; named payers "
                "use reconcile_bill for their own bills"
            )
        return [dict(entry) for entry in self.journal]

    def sponsor_visible_records(self, account_id: str) -> dict[str, Any]:
        """Everything one sponsor is allowed to read, nothing internal.

        Vouchers show public faces and prices only; metered bills are never
        listed here because they are named, non-transferable instruments owned
        by their payer.  An anonymous sponsor therefore cannot see any per-job
        consumption through this view.
        """

        self._require_account(account_id)
        vouchers = [
            self.sponsor_voucher_view(vid, viewer_id=account_id)
            for vid, voucher in self.vouchers.items()
            if voucher["bearer"] == account_id
        ]
        bills = [
            self.get_bill(bid, viewer_id=account_id)
            for bid, bill in self.bills.items()
            if bill["payer_id"] == account_id
        ] if SCOPE_PER_JOB_DISCLOSURE in self.accounts[account_id]["scopes"] else []
        return {
            "account": self.public_ledger_entry(account_id),
            "vouchers": vouchers,
            "bills": bills,
        }
