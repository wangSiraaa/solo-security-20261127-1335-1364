#!/usr/bin/env python3
"""Runnable narrative demo for the exercise/production isolation drill.

Run with:  python3 demo_training.py

It walks the whole story: a real volume is serving; a sealed exercise volume
with the *same* locker numbers is recovered on a dedicated machine; Tao cashes
a practice receipt while the real Liu B2 slip still pays at the business
counter; re-issuing without Tao cannot sign his receipt; a practice locker is
switched off; the short number 07 collides across rolls; and a borrowed
machine either holds two seats or queues real pending work.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from duty_tape.environment import (
    ExerciseTerminal,
    ProductionFrontDesk,
    TrainingRegistry,
    build_exercise_batch,
)
from duty_tape.protocol import artifact_records, build_artifact, dependency_pin, seal_artifact
from duty_tape.receiver import RecoveryTerminal
from duty_tape.sealer import TestSealer

SEALER = TestSealer()
NOW = "2026-11-29T08:00:00+00:00"

REAL = {
    "contacts": "person_id,name,abbr\nliu,Liu Yan,LY\ntao,Tao Lian,TL\nchen,Chen An,CA\n",
    "lockers": "locker_id,locker_number\nB1,A-101\nB2,B-207\n",
    "duty": "date,shift,person_id,locker_id\n2026-11-29,day,liu,B2\n2026-11-29,night,chen,B1\n",
}
EXERCISE_SAME_NUMBERS = dict(REAL)
EXERCISE_SAME_NUMBERS["duty"] = (
    "date,shift,person_id,locker_id\n"
    "2026-11-29,day,tao,B2\n"
    "2026-11-29,night,chen,B1\n"
)


def show(title):
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def blob(arts, mark=None):
    return "".join(json.dumps(r) + "\n" for a in arts for r in artifact_records(a, mark=mark)).encode()


def prod_batch():
    c = build_artifact(batch="B-PROD", kind="contacts", generation=1, body=REAL["contacts"], issued_at=NOW)
    l = build_artifact(batch="B-PROD", kind="lockers", generation=1, body=REAL["lockers"], issued_at=NOW)
    d = build_artifact(
        batch="B-PROD", kind="duty", generation=1, body=REAL["duty"], issued_at=NOW,
        dependencies=[dependency_pin(l)],
    )
    for a in (c, l, d):
        seal_artifact(a, SEALER)
    return [c, l, d]


def main():
    root = Path(tempfile.mkdtemp(prefix="duty-train-demo-"))
    print("demo state:", root)
    prod_root = root / "prod"
    registry_path = root / "registry.json"

    show("1. Real business volume is serving (Liu at B2, Chen at B1)")
    RecoveryTerminal(prod_root, sealer=SEALER).feed_bytes(blob(prod_batch()))
    front = ProductionFrontDesk(prod_root, sealer=SEALER)
    print("real B2 :", json.dumps(front.open_locker("B2", date="2026-11-29"), ensure_ascii=False))

    show("2. Training supervisor's window: devices, port, practice counters")
    reg = TrainingRegistry(registry_path, sealer=SEALER, clock=lambda: NOW)
    reg.register_device("new-reader", mark_output=True, addressed_storage=True)
    reg.register_device("old-drive", tail_characterization="short=07")
    reg.register_output_port("TRN-OUT-07", bound_tail="07")
    reg.register_practice_lockers(["B1", "B2"])
    reg.bind_whole_machine(
        "new-reader", delivery_capability=2, output_port="TRN-OUT-07",
        expected_batch_prefix="EX-", allowed_lockers=["B1", "B2"],
        training_commission="TC-1", environment_source="warehouse-1",
    )
    front = ProductionFrontDesk(prod_root, sealer=SEALER, training_registry=reg)
    print("devices:", list(reg.status()["devices"]), "practice lockers:", reg.practice_lockers())

    show("3. Recover a sealed exercise volume with the SAME locker numbers")
    ex = ExerciseTerminal(root / "exercise", sealer=SEALER, registry=reg)
    ex_arts = build_exercise_batch(
        batch="EX-2026-11-29", contacts_body=EXERCISE_SAME_NUMBERS["contacts"],
        lockers_body=EXERCISE_SAME_NUMBERS["lockers"], duty_body=EXERCISE_SAME_NUMBERS["duty"],
        issued_at=NOW, sealer=SEALER,
    )
    res = ex.feed_bytes(blob(ex_arts, mark="07"), device_id="new-reader")
    print("accepted:", res["accepted"], "exercised:", res["exercised"])
    print("tickets  :", [(d["ticket_number"], d["kind"], d["locker_numbers"]) for d in res["delivered"]])
    print("exercise view production_authority:", ex.view()["production_authority"])

    show("4. Tao cashes a practice receipt; the real Liu B2 slip still pays")
    duty_ticket = next(
        t["ticket_number"] for t in reg.status()["tickets"].values() if t["kind"] == "duty"
    )
    redeemed = ex.redeem(
        duty_ticket, device_id="new-reader", output_port="TRN-OUT-07", person_id="tao"
    )
    print("Tao practice receipt redeemed:", redeemed["redeemed"], "->", redeemed["opened_lockers"])
    front.issue_slip("07", locker_id="B2", person_id="liu", batch="B-PROD", date="2026-11-29")
    print("exercise ticket at business:", front.present_ticket(duty_ticket)["reason"])
    print("real 07 at business       :", front.present_slip("07", origin_batch="B-PROD")["person_id"])

    show("5. Re-issue without Tao on shift: acceptance kept, receipt cannot sign")
    new_duty = "date,shift,person_id,locker_id\n2026-11-29,day,liu,B2\n2026-11-29,night,chen,B1\n"
    reissued = build_exercise_batch(
        batch="EX-2026-11-29-B", contacts_body=EXERCISE_SAME_NUMBERS["contacts"],
        lockers_body=EXERCISE_SAME_NUMBERS["lockers"], duty_body=new_duty,
        issued_at=NOW, sealer=SEALER,
        contacts_gen=2, lockers_gen=2, duty_gen=2,
    )
    ex.feed_bytes(blob(reissued, mark="07"), device_id="new-reader")
    again = ex.redeem(
        duty_ticket, device_id="new-reader", output_port="TRN-OUT-07", person_id="tao"
    )
    print("Tao receipt after re-issue:", again["redeemed"], "reason:", again.get("reason"))

    show("6. Switch off one exercise locker: number kept, cannot sign redeemed")
    reg.disable_exercise_locker("B2")
    off = ex.redeem(duty_ticket, device_id="new-reader", output_port="TRN-OUT-07", person_id="tao")
    print("redeem:", off["redeemed"], "reason:", off.get("reason"), "ticket:", off["ticket_number"])
    print("coach lookup:", json.dumps(reg.lookup(duty_ticket)["disabled"]))

    show("7. Short number 07 on both rolls: origin decides, digits do not")
    # Make a genuine exercise ticket that also carries the short number 07.
    from duty_tape.environment import seal_ticket

    reg.record_ticket(
        seal_ticket(
            SEALER,
            {
                "schema": "duty-tape.exercise-ticket/v1",
                "environment": "exercise",
                "production_authority": False,
                "ticket_number": "07",
                "artifact_digest": "sha256:" + "0" * 64,
                "artifact_id": "duty-g1-ex07",
                "kind": "duty",
                "batch": "EX-2026-11-29",
                "assignments": [],
                "locker_ids": ["B2"],
                "locker_numbers": ["B-207"],
                "issued_at": NOW,
                "device_id": "new-reader",
                "output_port": "TRN-OUT-07",
                "offline_valid": False,
            },
        )
    )
    print("real 07 via B-PROD     :", front.present_slip("07", origin_batch="B-PROD")["opened"])
    print("ticket 07 via EX batch :", front.present_slip("07", origin_batch="EX-2026-11-29")["opened"])
    print("07 with no origin      :", front.present_slip("07")["reason"])

    show("8. New machine lent out overnight: two-seat promise or real pending task")
    reg2 = TrainingRegistry(root / "registry2.json", sealer=SEALER, clock=lambda: NOW)
    reg2.register_device("only-new", mark_output=True)
    reg2.register_output_port("OUT-07", bound_tail="07")
    reg2.register_practice_lockers(["B1", "B2"])
    reg2.bind_whole_machine("only-new", delivery_capability=2, output_port="OUT-07",
                            expected_batch_prefix="EX-", allowed_lockers=["B1", "B2"])
    for i in range(3):
        term = ExerciseTerminal(root / f"seat-{i}", sealer=SEALER, registry=reg2)
        r = term.feed_bytes(
            blob(build_exercise_batch(batch=f"EX-SEAT-{i}", contacts_body=REAL["contacts"],
                                      lockers_body=REAL["lockers"], duty_body=REAL["duty"],
                                      issued_at=NOW, sealer=SEALER), mark="07"),
            device_id="only-new",
        )
        note = "delivered" if r["accepted"] else f"pending task {r['pending_task']['task_id']}"
        print(f"  session {i + 1}: {note}")

    show("9. Reopen: trained lockers are lookable, real catalog unchanged")
    reopened_reg = TrainingRegistry(registry_path, sealer=SEALER, clock=lambda: NOW)
    reopened_ex = ExerciseTerminal(root / "exercise", sealer=SEALER, registry=reopened_reg)
    print("reopened exercise duty present:", "duty" in reopened_ex.view()["artifacts"])
    info = reopened_reg.lookup(duty_ticket)
    print("ticket", duty_ticket, "trained lockers:", info["locker_ids"], "disabled:", info["disabled"])
    reopened_front = ProductionFrontDesk(prod_root, sealer=SEALER, training_registry=reopened_reg)
    print("real 07 still pays:", reopened_front.present_slip("07", origin_batch="B-PROD")["opened"])

    print("\nDone. Run `python3 -m unittest discover -s tests -v` for the full matrix.")


if __name__ == "__main__":
    main()
