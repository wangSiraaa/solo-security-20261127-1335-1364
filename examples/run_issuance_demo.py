#!/usr/bin/env python3
"""End-to-end demo: real typesetting -> credential -> seal -> fulfilment.

Run: python examples/run_issuance_demo.py

Narrative (from the acceptance brief):

* A whole-set-signed provider (`fangyuan`) may not be split for sale.
* A segmentable provider (`gewu`) may be cut into independent segments.
* A two-segment order: segment 1 does not use 永, segment 2 does.
* We pick the *separately-redeemable pickup item* route: segment 1 is watched,
  segment 2 and its receipt are in transit when 永 is suspended.
* "not used" is proven from the real execution trace, never a filename.
* The old arrangement never reopens; settlement follows what was really
  watched; the back-order is redeemed later under a separate screening.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from subtitle_studio import FontStudio
from subtitle_studio.fulfilment import FulfilmentOffice
from subtitle_studio.issuance import (
    SEGMENT,
    WHOLE_PAGE,
    Cabinet,
    Hall,
    IssuanceOffice,
)

PACKAGES = Path(__file__).resolve().parents[1] / "packages"


def show(title: str) -> None:
    print(f"\n=== {title} ===")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="subtitle-issuance-") as tmp:
        studio = FontStudio(store_dir=tmp)
        studio.import_path(PACKAGES / "fangyuan.json")
        studio.import_path(PACKAGES / "gewu.json")

        office = IssuanceOffice(studio)
        fulfil = FulfilmentOffice(office)
        hall = Hall("hall-east", "east-wing", allowed_granularities=frozenset({SEGMENT, WHOLE_PAGE}))
        cabinet = Cabinet("cabinet-east", studio, hall)

        show("1. real fabrication distinguishes the chosen branch from the spare")
        lock2 = studio.lock_layout("永", package_id="gewu", line_width=16)
        fab2 = office.fabricate(lock2["lock_id"])
        print("used :", fab2.primitives_used)
        print("spare:", fab2.spare_primitives)
        print("branch:", fab2.branch_for("永"))
        print("verified:", office.verify_fabrication(fab2)["valid"])

        show("2. whole-set-signed provider cannot be split")
        fy_lock = studio.lock_layout("启明", package_id="fangyuan")
        fy_fab = office.fabricate(fy_lock["lock_id"])
        try:
            office.issue_segment(fy_fab, segment_id="split")
        except Exception as exc:
            print("refused:", type(exc).__name__)
        whole = office.issue_whole([fy_fab], signature="provider-a/whole-set")
        print("whole-set terms:", json.dumps(whole.terms, ensure_ascii=False, sort_keys=True))

        show("3. two-segment order, segment 1 watched, segment 2 suspended mid-transit")
        s1 = studio.lock_layout("启明", package_id="gewu", line_width=16)
        order = fulfil.create_order(
            customer="ticket-0042",
            package_id="gewu",
            hall=hall,
            screening_id="screening-1",
            segments=[
                {"segment_id": "s1", "lock_id": s1["lock_id"], "text": "启明", "kind": SEGMENT},
                {"segment_id": "s2", "lock_id": lock2["lock_id"], "text": "永", "kind": SEGMENT},
            ],
        )
        print("pickup s1:", fulfil.pickup(order.order_id, "s1", cabinet=cabinet)["delivered"])
        fulfil.begin_pickup(order.order_id, "s2")
        office.revocations.revoke("gewu", "yong_wide2")
        res = fulfil.confirm_pickup(order.order_id, "s2", cabinet=cabinet)
        print("s2 -> back-order:", res["backorder"]["backorder_id"], "stroke:", res["backorder"]["stroke"])

        show("4. use the original order: make-up list + settle by watched portion")
        print("makeup:", json.dumps(fulfil.request_makeup(order.order_id), ensure_ascii=False))
        settlement = fulfil.settle(order.order_id, suspension_id="susp-yong")
        print("fulfilled:", settlement["fulfilled"], "| watched:", settlement["viewed"], "| owed:", settlement["owed_count"])
        try:
            fulfil.pickup(order.order_id, "s1", cabinet=cabinet)
        except Exception as exc:
            print("old arrangement reopen refused:", type(exc).__name__)

        show("5. restore licence, redeem back-order under a separate screening")
        office.revocations.restore("gewu", "yong_wide2")
        redeemed = fulfil.redeem_backorder(order.order_id, "s2", cabinet=cabinet)
        print("redeemed:", redeemed["delivered"], "on", redeemed["screening_id"])

        show("6. relock segment 1 to the narrow line; old witness cannot follow")
        narrow = studio.lock_layout("永", package_id="gewu", line_width=15)
        narrow_fab = office.fabricate(narrow["lock_id"])
        print("narrow selected case:", narrow_fab.branch_for("永")["selected_case"], "used:", narrow_fab.primitives_used)
        witness = fulfil.issue_witness(order.order_id, "s1", suspension_id="susp-yong")
        try:
            fulfil.validate_witness(witness, narrow_fab)
        except Exception as exc:
            print("old witness rejected for new item:", type(exc).__name__)

        show("7. revoking only the cabinet day qualification blocks viewing")
        cred = office.issue_segment(office.fabricate(s1["lock_id"]), segment_id="live")
        cabinet.revoke_day_qualification()
        print("can view:", cabinet.can_view(cred))


if __name__ == "__main__":
    main()
