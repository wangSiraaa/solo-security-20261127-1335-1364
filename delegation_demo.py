#!/usr/bin/env python3
"""Runnable narrative demo for delegated reading-room access.

Run with:  python3 delegation_demo.py

It walks the whole story end to end on a throwaway state directory and uses
only simulated identities and the public test sealer:

1. issue a sealed duty volume; 甲库 (L1) night is really held by Guan;
2. issue an *open* delegation warrant Guan -> Lin for that post/shift;
3. register a fresh count case C5 and a per-case-approval case C9 in the room;
4. Lin has not entered yet -> both leave a pending trace;
5. Lin enters, C5 is delivered (chosen after arrival), C9 stays pending;
6. the superseded-page round: pin C4 v1, then reassign C4 to another post and
   add a v2 page.  The promised v1 is still redeemable in the room that kept
   it; the new v2 under the old warrant is refused.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from duty_tape.delegation import desk_verdict_for_warrant, issue_delegation
from duty_tape.protocol import build_artifact, dependency_pin, seal_artifact
from duty_tape.reading_room import CaseDesk, ReadingRoom
from duty_tape.receiver import RecoveryTerminal
from duty_tape.sealer import TestSealer

ROOT = Path(__file__).resolve().parent
EXAMPLES = ROOT / "examples" / "delegation"
SEALER = TestSealer()
NOW = "2026-11-29T20:00:00+00:00"


def header(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def read(name: str) -> str:
    return (EXAMPLES / name).read_text(encoding="utf-8")


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="delegation-demo-"))
    print(f"demo state: {tmp}")
    clock = lambda: NOW

    term = RecoveryTerminal(tmp / "terminal", sealer=SEALER, clock=clock)
    contacts = build_artifact(batch="B-DEMO", kind="contacts", generation=1,
                              body=read("contacts.csv"), issued_at=NOW)
    lockers = build_artifact(batch="B-DEMO", kind="lockers", generation=1,
                             body=read("lockers.csv"), issued_at=NOW)
    duty = build_artifact(batch="B-DEMO", kind="duty", generation=1,
                          body=read("duty.csv"), issued_at=NOW,
                          dependencies=[dependency_pin(lockers)])
    for art in (contacts, lockers, duty):
        seal_artifact(art, SEALER)

    header("1. Sealed duty volume is issued and fed")
    from duty_tape.protocol import write_tape

    tape = tmp / "volume.jsonl"
    write_tape(tape, [contacts, lockers, duty])
    fed = term.feed_file(tape)
    print("verified artifacts:", len(fed["verified"]), "rejected:", fed["rejected"])
    print("night L1 (甲库) is held by p-guan; night L2 is a different post held by p-tao")

    header("2. Open delegation warrant Guan -> Lin for 甲库 night")
    result = issue_delegation(
        term, SEALER, duty,
        post="L1", shift="night",
        original_person_id="p-guan", delegate_person_id="p-lin",
        mode="open", item_classes=["count_page", "approval_required"],
        allow_custodian_approval=True, max_items=1,
        valid_from="2026-11-29T18:00:00+00:00",
        valid_until="2026-11-30T06:00:00+00:00",
        issued_at=NOW,
    )
    warrant = result["warrant"]
    print("desk confirms original holder:", result["verdict"]["verified"],
          "(post", result["verdict"]["original_post"] + ")")
    print("warrant digest:", warrant["payload"]["warrant_digest"])
    print("warrant masks no case number up front:", warrant["payload"]["case_whitelist"] == [])

    header("3. Reading room registers its own C5 (fresh) and C9 (approval)")
    desk = CaseDesk(tmp / "room-L1" / "cases.json", clock=clock)
    desk.register_case("C5", post="L1", item_class="count_page", registered_by="clerk")
    desk.add_page("C5", text="C5 v1: freshly registered count page (甲库 L1)\n", added_by="clerk")
    desk.register_case("C9", post="L1", item_class="approval_required", registered_by="clerk")
    desk.add_page("C9", text="C9 v1: per-case-approval accident dossier count\n", added_by="clerk")
    room = ReadingRoom(room_id="L1", desk=desk, access_log_path=tmp / "room-L1" / "access.jsonl",
                       sealer=SEALER, clock=clock)
    verdict = desk_verdict_for_warrant(term, warrant)

    header("4. Lin has not entered yet -> pending traces, nothing delivered")
    for case_id in ("C5", "C9"):
        r = room.intake(warrant=warrant, desk_verdict=verdict, person_id="p-lin",
                        case_id=case_id, want_current=True, recorded_at=NOW)
        print(f"  {case_id}: {r['decision']} ({r['code']})")
    print("  pending:", [p["case_id"] + ":" + p["code"] for p in room.pending_items()])

    header("5. Lin enters; C5 is delivered, C9 remains pending")
    room.log_entry(person_id="p-lin", at=NOW)
    r5 = room.intake(warrant=warrant, desk_verdict=verdict, person_id="p-lin",
                     case_id="C5", want_current=True, recorded_at=NOW)
    print("  C5:", r5["decision"], "->", r5.get("page_text", "").strip())
    r9 = room.intake(warrant=warrant, desk_verdict=verdict, person_id="p-lin",
                     case_id="C9", want_current=True, recorded_at=NOW)
    print("  C9:", r9["decision"], "(" + r9["code"] + ")")
    print("  pending now:", [p["case_id"] + ":" + p["code"] for p in room.pending_items()])

    # A second distinct item cannot be taken: the warrant allows exactly one.
    desk.register_case("C6", post="L1", item_class="count_page", registered_by="clerk")
    desk.add_page("C6", text="C6 v1: another count page\n", added_by="clerk")
    r6 = room.intake(warrant=warrant, desk_verdict=verdict, person_id="p-lin",
                     case_id="C6", want_current=True, recorded_at=NOW)
    print("  C6 (second item):", r6["decision"], "(" + r6["code"] + ")")

    header("6. Superseded page: promised v1 stays redeemable; new v2 is refused")
    desk2 = CaseDesk(tmp / "room-L1b" / "cases.json", clock=clock)
    desk2.register_case("C4", post="L1", item_class="count_page", registered_by="clerk")
    v1 = desk2.add_page("C4", text="C4 v1: night inventory count page, 甲库 L1\n", added_by="clerk")
    room2 = ReadingRoom(room_id="L1", desk=desk2, access_log_path=tmp / "room-L1b" / "access.jsonl",
                        sealer=SEALER, clock=clock)
    room2.log_entry(person_id="p-lin", at=NOW)
    # An early, explicit, single-version warrant pinning C4 v1.
    from duty_tape.delegation import issue_delegation as _iss

    pin_warrant = _iss(
        term, SEALER, duty, post="L1", shift="night",
        original_person_id="p-guan", delegate_person_id="p-lin",
        mode="case_specific", item_classes=["count_page"], case_whitelist=["C4"],
        page_pins=[{"case_id": "C4", "version": 1, "digest": v1["digest"]}],
        max_items=1, valid_from="2026-11-29T18:00:00+00:00",
        valid_until="2026-11-30T06:00:00+00:00", issued_at=NOW,
    )["warrant"]
    pin_verdict = desk_verdict_for_warrant(term, pin_warrant)

    first = room2.intake(warrant=pin_warrant, desk_verdict=pin_verdict, person_id="p-lin",
                         case_id="C4", version=1, recorded_at=NOW)
    print("  first read of C4 v1:", first["decision"], "digest", first["page_digest"][:18] + "...")

    # Reassign C4 to the other room and generate a new page version.
    room2.reassign_case("C4", to_post="L2", by="supervisor", note="case moved to 乙库")
    v2 = desk2.add_page("C4", text="C4 v2: reattributed count, now 乙库 L2\n", added_by="clerk")
    print("  reassigned C4 to L2; new v2 post_at_creation =", v2["post_at_creation"])

    again = room2.intake(warrant=pin_warrant, desk_verdict=pin_verdict, person_id="p-lin",
                         case_id="C4", version=1, recorded_at=NOW)
    print("  promised C4 v1 still redeemable:", again["decision"], "digest",
          again["page_digest"][:18] + "...")
    newer = room2.intake(warrant=pin_warrant, desk_verdict=pin_verdict, person_id="p-lin",
                         case_id="C4", version=v2["version"], recorded_at=NOW)
    print("  new C4 v2 under old warrant:", newer["decision"], "(" + newer["code"] + ")")

    header("7. Reopen from disk: same judgements and pending items are recoverable")
    reopened = ReadingRoom(room_id="L1", desk=desk, access_log_path=tmp / "room-L1" / "access.jsonl",
                           sealer=SEALER, clock=clock)
    print("  pending after reopen:", [p["case_id"] + ":" + p["code"] for p in reopened.pending_items()])
    print("  access ledger valid:", reopened.ledger.verify()["valid"])
    print("\nAll demo steps completed.")


if __name__ == "__main__":
    main()
