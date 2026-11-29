"""Archive intake (归档端): shifts, presses, deliveries, orders, enrollment.

The archive is the receiving authority.  It maintains:

* **intake shifts** — who is on duty for a window, and which presses are
  qualified during that window;
* **presses** — named presses with their machine slice (canvas + budgets);
* **delivery receipts** — the studio's actual printed readout: the credential
  it claims, the press that ran it, the delivery number, and the actual
  matrix read back at print time;
* **plate orders** — the archive side of a new print, pinned to one credential;
* **enrollments** — the formal registry entry, produced only when a valid
  delivery receipt and a usable credential agree.

Key rules enforced here:

* A delivery receipt is bound to a credential *version*.  A receipt printed
  from another revision that happens to look pixel-identical is a **wrong
  plate** and is refused, even if the matrices match.
* The press that actually printed must be qualified for the intake shift, and
  the machine it ran on must match the credential's machine.  A restored
  credential run on an unqualified press is refused.
* An expired credential can still be used to *verify history*, but cannot
  stand for a new print (no fresh enrollment).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
import copy
import json

from .canonical import canonical_hash
from .errors import (
    DeliveryMismatchError,
    ExpiredCredentialError,
    StudioError,
    UnqualifiedPressError,
    WrongPlateError,
)
from . import plate as plate_mod


def _receipt_id(receipt: dict[str, Any]) -> str:
    body = {
        "credential_id": receipt["credential_id"],
        "press_id": receipt["press_id"],
        "delivery_no": receipt["delivery_no"],
        "matrix_hash": receipt["matrix_hash"],
        "shift_id": receipt.get("shift_id"),
    }
    return "dlv_" + canonical_hash(body)[:24]


class Archive:
    """Persistent receiving authority for plate credentials and deliveries."""

    def __init__(self, store_dir: str | Path | None = None):
        self.store_dir = Path(store_dir) if store_dir is not None else None
        self._shifts: dict[str, dict[str, Any]] = {}
        self._presses: dict[str, dict[str, Any]] = {}
        self._deliveries: dict[str, dict[str, Any]] = {}
        self._orders: dict[str, dict[str, Any]] = {}
        self._enrollments: dict[str, dict[str, Any]] = {}
        if self.store_dir is not None:
            self.store_dir.mkdir(parents=True, exist_ok=True)
            self._path = self.store_dir / "archive.json"
            if self._path.exists():
                self._load()
        else:
            self._path = None

    # ---------- persistence ----------

    def _load(self) -> None:
        assert self._path is not None
        state = json.loads(self._path.read_text(encoding="utf-8"))
        self._shifts = state.get("shifts", {})
        self._presses = state.get("presses", {})
        self._deliveries = state.get("deliveries", {})
        self._orders = state.get("orders", {})
        self._enrollments = state.get("enrollments", {})

    def _persist(self) -> None:
        if self._path is None:
            return
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(
                {
                    "shifts": self._shifts,
                    "presses": self._presses,
                    "deliveries": self._deliveries,
                    "orders": self._orders,
                    "enrollments": self._enrollments,
                },
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        tmp.replace(self._path)

    # ---------- shifts & presses ----------

    def open_shift(self, shift_id: str, *, qualified_presses: list[str]) -> dict[str, Any]:
        record = {
            "shift_id": shift_id,
            "qualified_presses": sorted(dict.fromkeys(qualified_presses)),
            "open": True,
        }
        self._shifts[shift_id] = record
        self._persist()
        return copy.deepcopy(record)

    def close_shift(self, shift_id: str) -> dict[str, Any]:
        shift = self._shifts.get(shift_id)
        if shift is None:
            raise StudioError(f"unknown intake shift {shift_id!r}")
        shift["open"] = False
        self._persist()
        return copy.deepcopy(shift)

    def register_press(
        self,
        press_id: str,
        *,
        machine: dict[str, int],
        delivery_prefix: str | None = None,
    ) -> dict[str, Any]:
        required = {"canvas_width", "canvas_height", "work_budget", "cell_budget"}
        missing = required - set(machine)
        if missing:
            raise StudioError(f"press machine is missing {sorted(missing)}")
        record = {
            "press_id": press_id,
            "machine": {k: int(machine[k]) for k in required},
            "delivery_prefix": delivery_prefix or press_id,
        }
        self._presses[press_id] = record
        self._persist()
        return copy.deepcopy(record)

    def get_press(self, press_id: str) -> dict[str, Any]:
        press = self._presses.get(press_id)
        if press is None:
            raise StudioError(f"unknown press {press_id!r}")
        return copy.deepcopy(press)

    def _press_qualified(self, shift_id: str | None, press_id: str) -> None:
        if shift_id is None:
            raise UnqualifiedPressError("a delivery receipt must name the intake shift that received it")
        shift = self._shifts.get(shift_id)
        if shift is None:
            raise UnqualifiedPressError(f"unknown intake shift {shift_id!r}")
        if not shift.get("open"):
            raise UnqualifiedPressError(f"intake shift {shift_id!r} is closed")
        if press_id not in shift["qualified_presses"]:
            raise UnqualifiedPressError(
                f"press {press_id!r} is not qualified for shift {shift_id!r}"
            )

    # ---------- delivery receipts ----------

    def record_delivery(
        self,
        *,
        credential_id: str,
        press_id: str,
        delivery_no: str,
        actual_matrix: list[list[int]],
        shift_id: str | None = None,
    ) -> dict[str, Any]:
        press = self._presses.get(press_id)
        if press is None:
            raise StudioError(f"unknown press {press_id!r}")
        receipt = {
            "credential_id": credential_id,
            "press_id": press_id,
            "delivery_no": delivery_no,
            "actual_matrix": actual_matrix,
            "matrix_hash": canonical_hash(actual_matrix),
            "shift_id": shift_id,
            "machine": dict(press["machine"]),
        }
        rid = _receipt_id(receipt)
        receipt["delivery_id"] = rid
        self._deliveries[rid] = receipt
        self._persist()
        return copy.deepcopy(receipt)

    def get_delivery(self, delivery_id: str) -> dict[str, Any]:
        receipt = self._deliveries.get(delivery_id)
        if receipt is None:
            raise StudioError(f"unknown delivery receipt {delivery_id!r}")
        return copy.deepcopy(receipt)

    # ---------- plate orders (archive side) ----------

    def open_plate_order(
        self,
        *,
        credential_id: str,
        shift_id: str | None = None,
    ) -> dict[str, Any]:
        # An order is pinned to one credential version.  Usability (expiry) is
        # checked at enrollment time, so a credential that expires between order
        # and delivery still blocks a fresh print.
        order = {
            "credential_id": credential_id,
            "shift_id": shift_id,
            "status": "open",
        }
        oid = "ord_" + canonical_hash(order)[:20]
        order["order_id"] = oid
        self._orders[oid] = order
        self._persist()
        return copy.deepcopy(order)

    def get_order(self, order_id: str) -> dict[str, Any]:
        order = self._orders.get(order_id)
        if order is None:
            raise StudioError(f"unknown plate order {order_id!r}")
        return copy.deepcopy(order)

    # ---------- enrollment ----------

    def _resolve_plate(self, credential_id: str, plates: "plate_mod.PlateLedger | None") -> dict[str, Any]:
        if plates is not None:
            return plates.get(credential_id)
        raise StudioError("enrollment requires the issuing plate ledger to resolve the credential")

    def enroll(
        self,
        order_id: str,
        delivery_id: str,
        *,
        plates: "plate_mod.PlateLedger | None",
        allow_expired_for_history: bool = False,
    ) -> dict[str, Any]:
        """Formally enter a delivered print into the registry.

        Refuses when:

        * the order or delivery does not exist;
        * the delivery is bound to a credential version other than the order's
          (a pixel-identical print from a different revision is still wrong);
        * the delivered actual matrix differs from the credential;
        * the press/machine is unqualified for the shift or disagrees with the
          credential machine;
        * the credential is expired (unless enrolling purely for history).
        """

        order = self._orders.get(order_id)
        if order is None:
            raise StudioError(f"unknown plate order {order_id!r}")
        delivery = self._deliveries.get(delivery_id)
        if delivery is None:
            raise StudioError(f"unknown delivery receipt {delivery_id!r}")

        expected = order["credential_id"]
        actual = delivery["credential_id"]
        if expected != actual:
            raise WrongPlateError(order_id, delivery_id, expected, actual)

        plate = self._resolve_plate(expected, plates)
        plate_mod.validate_plate(plate)

        # The delivered readout must be exactly the plate.
        if delivery["matrix_hash"] != plate["matrix_hash"]:
            raise DeliveryMismatchError(
                f"delivery {delivery_id} actual matrix does not match credential "
                f"{plate['credential_id']}"
            )

        # The press that printed must be qualified for the receiving shift, and
        # the machine it ran must match the credential machine.
        shift_id = delivery.get("shift_id")
        self._press_qualified(shift_id, delivery["press_id"])
        machine = self._presses[delivery["press_id"]]["machine"]
        expected_machine = {
            "canvas_width": plate["machine"]["canvas_width"],
            "canvas_height": plate["machine"]["canvas_height"],
            "work_budget": plate["machine"]["work_budget"],
            "cell_budget": plate["machine"]["cell_budget"],
        }
        if machine != expected_machine:
            raise UnqualifiedPressError(
                f"press {delivery['press_id']!r} machine {machine} does not match "
                f"credential machine {expected_machine}"
            )

        if plate.get("expired") and not allow_expired_for_history:
            raise ExpiredCredentialError(
                f"credential {plate['credential_id']} is expired; it cannot stand for a new print"
            )

        enrollment = {
            "order_id": order_id,
            "delivery_id": delivery_id,
            "credential_id": plate["credential_id"],
            "version": plate["version"],
            "package_id": plate["package_id"],
            "package_hash": plate["package_hash"],
            "matrix_hash": plate["matrix_hash"],
            "viewport": plate["viewport"],
            "shift_id": shift_id,
            "press_id": delivery["press_id"],
            "delivery_no": delivery["delivery_no"],
            "whole_count": plate["whole_count"],
            "substituted_count": plate["substituted_count"],
            "historical": bool(plate.get("expired")),
        }
        eid = "enr_" + canonical_hash(enrollment)[:24]
        enrollment["enrollment_id"] = eid
        self._enrollments[eid] = enrollment
        order["status"] = "enrolled"
        order["enrollment_id"] = eid
        self._persist()
        return copy.deepcopy(enrollment)

    def get_enrollment(self, enrollment_id: str) -> dict[str, Any]:
        entry = self._enrollments.get(enrollment_id)
        if entry is None:
            raise StudioError(f"unknown enrollment {enrollment_id!r}")
        return copy.deepcopy(entry)

    def list_enrollments(self) -> list[dict[str, Any]]:
        rows = [copy.deepcopy(e) for e in self._enrollments.values()]
        rows.sort(key=lambda r: (r["package_id"], r["version"], r["enrollment_id"]))
        return rows

    # ---------- history queries ----------

    def verify_enrollment(self, enrollment_id: str, *, plates: "plate_mod.PlateLedger") -> dict[str, Any]:
        """Re-verify an existing enrollment, even after the credential expires.

        Expiry blocks *new prints*, not the historical audit of already-
        enrolled ones.
        """

        entry = self._enrollments.get(enrollment_id)
        if entry is None:
            raise StudioError(f"unknown enrollment {enrollment_id!r}")
        plate = plates.get(entry["credential_id"])
        plate_mod.validate_plate(plate)
        if plate["matrix_hash"] != entry["matrix_hash"]:
            raise DeliveryMismatchError("enrolled matrix hash no longer matches credential")
        delivery = self._deliveries.get(entry["delivery_id"])
        if delivery is None or delivery["matrix_hash"] != entry["matrix_hash"]:
            raise DeliveryMismatchError("delivery receipt no longer matches enrollment")
        return {
            "valid": True,
            "enrollment_id": enrollment_id,
            "credential_id": entry["credential_id"],
            "version": entry["version"],
            "package_id": entry["package_id"],
            "matrix_hash": entry["matrix_hash"],
            "credential_expired": bool(plate.get("expired")),
            "historical_only": bool(plate.get("expired")),
        }
