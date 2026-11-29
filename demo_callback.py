#!/usr/bin/env python3
"""Narrative demo for callback delivery on top of the duty tape.

Run with:  python3 demo_callback.py
Standard library only; uses the public test sealer key.

Model: per-order continuation credentials, unlinkable across orders.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from duty_tape.callback import (
    CallbackSwitchboard,
    DutyRosterAuthority,
    ExtensionBook,
    FrontDeskExport,
    IntakeDesk,
    SelfServiceQuery,
    TellerView,
)
from duty_tape.protocol import (
    artifact_records,
    build_artifact,
    dependency_pin,
    seal_artifact,
)
from duty_tape.receiver import RecoveryTerminal
from duty_tape.query import QueryEndpoint
from duty_tape.sealer import TestSealer

ROOT = Path(__file__).resolve().parent
EXAMPLES = ROOT / "examples"
SEALER = TestSealer()
NOW = "2026-11-27T08:00:00+00:00"


def header(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def mount_duty(root: Path, *, duty_csv: str, batch: str, gen: int, contacts_csv: str) -> None:
    contacts = build_artifact(
        batch=batch, kind="contacts", generation=gen, body=contacts_csv, issued_at=NOW
    )
    lockers = build_artifact(
        batch=batch,
        kind="lockers",
        generation=gen,
        body=(EXAMPLES / "new" / "lockers.csv").read_text(encoding="utf-8"),
        issued_at=NOW,
    )
    duty = build_artifact(
        batch=batch,
        kind="duty",
        generation=gen,
        body=duty_csv,
        issued_at=NOW,
        dependencies=[dependency_pin(lockers)],
    )
    for art in (contacts, lockers, duty):
        seal_artifact(art, SEALER)
    blob = "".join(
        json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n"
        for art in (contacts, lockers, duty)
        for r in artifact_records(art)
    ).encode("utf-8")
    term = RecoveryTerminal(root, sealer=SEALER, clock=lambda: NOW)
    result = term.feed_bytes(blob)
    assert not result["rejected"], result["rejected"]


CONTACTS = """person_id,name,abbr
pA,Chen An,CA
pB,Chen An,CA
pC,Wang Yi,WY
"""

DUTY_A = """date,shift,person_id,locker_id
2026-11-27,day,pB,L2
2026-11-27,night,pA,L1
2026-11-27,night,pC,L1
"""

DUTY_B = """date,shift,person_id,locker_id
2026-11-27,day,pB,L2
2026-11-27,night,pB,L1
2026-11-27,night,pC,L1
"""


def main() -> None:
    base = Path(tempfile.mkdtemp(prefix="duty-callback-demo-"))
    term_root = base / "terminal"
    cb_root = base / "callback"
    book = ExtensionBook(base / "extensions.json")
    for person, endpoint in (("pA", "ext-A1"), ("pB", "ext-B1"), ("pC", "ext-C1")):
        book.register(person, endpoint)
        book.verify(endpoint)

    mount_duty(term_root, duty_csv=DUTY_A, batch="B-1", gen=1, contacts_csv=CONTACTS)

    def switch() -> CallbackSwitchboard:
        term = RecoveryTerminal(term_root, sealer=SEALER, clock=lambda: NOW)
        return CallbackSwitchboard(
            cb_root, book, DutyRosterAuthority(term), clock=lambda: NOW
        )

    print(f"demo state: {base}")

    header("0. Same name/abbreviation are still different people")
    q = QueryEndpoint(term_root)
    print("pA =>", q.abbreviation("pA")["person_id"], q.abbreviation("pA")["abbreviation"])
    print("pB =>", q.abbreviation("pB")["person_id"], q.abbreviation("pB")["abbreviation"])

    header("1. 甲 (pA) answers; shift switches to 乙 (pB); delivery still goes to 甲")
    sw = switch()
    opened = sw.open_order(date="2026-11-27", shift="night", answerer_person_id="pA")
    oid = opened["order"]["order_id"]
    print("order:", oid, "binds answerer pA at open time")
    mount_duty(term_root, duty_csv=DUTY_B, batch="B-2", gen=2, contacts_csv=CONTACTS)
    sw = switch()
    print("pB can run its own night duty business:",
          ("pB", "night") in {(r["person_id"], r["shift"])
                              for r in QueryEndpoint(term_root).duty_roster("2026-11-27")})
    desk = IntakeDesk(sw)
    desk.accept(oid, description="customer supplement", received_from="front-desk")
    # 乙 cannot take on 甲's behalf; only 甲's own credential opens the route.
    print("handover without 甲's credential:", desk.hand_over(oid, credential=None)["status"])
    res = desk.hand_over(oid, credential=opened["credential"])
    print("private receipt receiver:", res["private_receipt"]["received_by_person"],
          "@", res["private_receipt"]["endpoint_id"])
    s = SelfServiceQuery(sw).redeemable_status(
        oid, credential=opened["credential"], claim_note=opened["claim_note"]
    )
    print("甲's own status: available=%s claimed=%s original=%s" % (
        s["available"], s["claimed"], s["original_answerer"]))
    print("front-desk work order:", json.dumps(
        FrontDeskExport(sw).work_order(oid), ensure_ascii=False))

    header("2. Fixed roster, actual answerer 丙 (pC): must change hands to 丙")
    opened_c = sw.open_order(date="2026-11-27", shift="night", answerer_person_id="pC")
    oid_c = opened_c["order"]["order_id"]
    desk.accept(oid_c, description="papers", received_from="front-desk")
    res_c = desk.hand_over(oid_c, credential=opened_c["credential"])
    print("receiver:", res_c["private_receipt"]["received_by_person"],
          "@", res_c["private_receipt"]["endpoint_id"])

    header("3. Revoke intake endpoint without proof: material stays at desk")
    mount_duty(term_root, duty_csv=DUTY_A, batch="B-3", gen=3, contacts_csv=CONTACTS)
    sw = switch()
    opened_r = sw.open_order(date="2026-11-27", shift="night", answerer_person_id="pA")
    oid_r = opened_r["order"]["order_id"]
    desk.accept(oid_r, description="supplement", received_from="front-desk")
    sw.revoke_route(oid_r, reason="endpoint withdrawn")
    held = desk.hand_over(oid_r, credential=opened_r["credential"])
    print("handover status:", held["status"], "private receipt:", held["private_receipt"])
    st = SelfServiceQuery(sw).redeemable_status(
        oid_r, credential=opened_r["credential"], claim_note=opened_r["claim_note"])
    print("status: available=%s claimed=%s original=%s" % (
        st["available"], st["claimed"], st["original_answerer"]))

    header("4. Two orders, one person; old device scrapped, new phone legal")
    sw = switch()
    o1 = sw.open_order(date="2026-11-27", shift="night", answerer_person_id="pA")
    o2 = sw.open_order(date="2026-11-27", shift="night", answerer_person_id="pA")
    book.remove("ext-A1")
    book.register("pA", "ext-A-NEW")
    book.verify("ext-A-NEW")
    desk = IntakeDesk(sw)
    oid1, oid2 = o1["order"]["order_id"], o2["order"]["order_id"]
    for o, oo in ((oid1, o1), (oid2, o2)):
        desk.accept(o, description="old order supplement", received_from="front-desk")
        print("before re-route:", o, desk.hand_over(o, credential=oo["credential"])["status"])
    # Keep order 1's continuation credential; order 2's credential is lost.
    sw.reroute_with_credential(oid1, credential=o1["credential"], new_endpoint_id="ext-A-NEW")
    d1 = desk.hand_over(oid1, credential=o1["credential"])
    print("order1 re-routed ->", d1["status"], "receiver", d1["private_receipt"]["received_by_person"])
    try:
        sw.reroute_with_credential(oid2, credential=o1["credential"], new_endpoint_id="ext-A-NEW")
    except Exception as e:
        print("order2 cross-order credential rejected:", type(e).__name__)
    d2 = desk.hand_over(oid2, credential=o2["credential"])
    print("order2 ->", d2["status"], "private receipt:", d2["private_receipt"])

    teller = TellerView(sw)
    print("teller receipt 1:", teller.receipt(oid1))
    print("teller receipt 2:", teller.receipt(oid2))
    print("teller linkage verdict:", teller.linkage(oid1, oid2))
    raw_teller = (cb_root / "teller_receipts.json").read_text(encoding="utf-8")
    print("teller store mentions ext/person?", any(x in raw_teller for x in
          ("ext-", "pA", "person_id", "name", "abbr")))

    print("\nAll callback demo steps completed.")


if __name__ == "__main__":
    main()
