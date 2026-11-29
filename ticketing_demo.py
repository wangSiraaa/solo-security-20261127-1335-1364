#!/usr/bin/env python3
"""Runnable demo: public queue over one signing machine, with confidential work.

Run with:  python3 ticketing_demo.py

It shows, with the same public request/device state, two worlds -- one with
confidential work and one without -- producing an *identical* public surface,
and how a real device incident is the only thing allowed to re-appoint a public
commitment.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from duty_tape.protocol import artifact_records, build_artifact, dependency_pin, seal_artifact
from duty_tape.receiver import RecoveryTerminal
from duty_tape.sealer import TestSealer
from duty_tape.ticketing import AuthorityStore, IssuingSeat, Scheduler, issue_authority

ROOT = Path(__file__).resolve().parent
EXAMPLES = ROOT / "examples"
SEALER = TestSealer()
NOW = "2026-11-29T08:00:00+00:00"


def read(gen: str, name: str) -> str:
    return (EXAMPLES / gen / name).read_text(encoding="utf-8")


def mount_desk(root: Path) -> RecoveryTerminal:
    gen = (3, 2, 7)
    contacts = build_artifact(batch="B-DEMO", kind="contacts", generation=gen[0], body=read("new", "contacts.csv"), issued_at=NOW)
    lockers = build_artifact(batch="B-DEMO", kind="lockers", generation=gen[1], body=read("new", "lockers.csv"), issued_at=NOW)
    duty = build_artifact(batch="B-DEMO", kind="duty", generation=gen[2], body=read("new", "duty.csv"), issued_at=NOW, dependencies=[dependency_pin(lockers)])
    for art in (contacts, lockers, duty):
        seal_artifact(art, SEALER)
    term = RecoveryTerminal(root, sealer=SEALER, clock=lambda: NOW)
    for art in (contacts, lockers, duty):
        blob = "".join(json.dumps(r, sort_keys=True) + "\n" for r in artifact_records(art)).encode()
        term.feed_bytes(blob)
    return RecoveryTerminal(root, sealer=SEALER, clock=lambda: NOW)


def authority(*, workload: str, publicly: bool, confidential_permission: bool = False, urgent: bool = False):
    return issue_authority(
        SEALER,
        subject="Ashou",
        shift_id="S-NEW",
        issued_at=NOW,
        confidential_permission=confidential_permission,
        authorizations=[
            {
                "workload": workload,
                "basis": {
                    "basis_id": "contract-17" if publicly else "contract-17-sealed",
                    "source": "sealed-catalog:contract-17",
                    "publicly_disclosable": publicly,
                },
                "queue_level": 2,
                "urgent_eligible": urgent,
            }
        ],
    )


def make_seat():
    desk = mount_desk(Path(tempfile.mkdtemp()) / "desk")
    store = AuthorityStore(SEALER)
    store.add(authority(workload="public-storehouse", publicly=True, urgent=True))
    store.add(authority(workload="confidential-storehouse", publicly=False, confidential_permission=True))
    return IssuingSeat(desk=desk, authority_store=store)


def build_world(seat, root: Path, *, with_private: bool) -> Scheduler:
    sched = Scheduler(root, shift_id="S-NEW", beats=3, machine_count=1, sealer=SEALER)
    sc = seat.inspect(subject="Ashou", shift_id="S-NEW")
    print("  granted authority:", json.dumps(sc["authorizations"], ensure_ascii=False))

    sched.accept(seat.issue_job(
        order_id="A", applicant="member", subject="Ashou", shift_id="S-NEW",
        workload="public-storehouse", requested_beat=1, earliest=True, accept_late=True,
    ))
    if with_private:
        sched.accept(seat.issue_job(
            order_id="Q1", applicant="member", subject="Ashou", shift_id="S-NEW",
            workload="confidential-storehouse", deadline_beat=2,
        ))
        sched.accept(seat.issue_job(
            order_id="Q2", applicant="member", subject="Ashou", shift_id="S-NEW",
            workload="confidential-storehouse", deadline_beat=2,
        ))
    sched.accept(seat.issue_job(
        order_id="C", applicant="member", subject="Ashou", shift_id="S-NEW",
        workload="public-storehouse", requested_beat=3, earliest=False, accept_late=True, fixed_beat=3,
    ))
    return sched


def main() -> None:
    seat = make_seat()
    print("=" * 78)
    print("Issuance seat: classification comes from the sealed basis, not the applicant")
    print("=" * 78)
    # Try to self-declare a confidential order: only the basis decides.
    j = seat.issue_job(order_id="DEMO", applicant="member", subject="Ashou", shift_id="S-NEW", workload="public-storehouse")
    print("  public basis ->", j["classification"])

    base = Path(tempfile.mkdtemp(prefix="ticketing-demo-"))
    print("\nBuilding two worlds: without / with confidential work")
    without = build_world(seat, base / "without.json", with_private=False)
    with_priv = build_world(seat, base / "with.json", with_private=True)

    print("\nPublic queue before any signing:")
    print("  without private:", json.dumps(without.public_status()["queue"], ensure_ascii=False))
    print("  with private   :", json.dumps(with_priv.public_status()["queue"], ensure_ascii=False))
    assert without.public_status() == with_priv.public_status(), "public surface leaked private load"

    for sched in (without, with_priv):
        sched.run_beat(1)  # A really commits at beat 1
        sched.fail_beat(3, reason="beat-3 signing machine failed")  # shared public incident
        sched.run_beat(2)
        sched.run_beat(3)

    print("\nPublic status after signing + shared beat-3 incident:")
    print(json.dumps(with_priv.public_status(), ensure_ascii=False, indent=2))
    assert without.public_status() == with_priv.public_status(), "incident handling diverged"

    print("\nPublic ticket A (a real signature, not a schedule row):")
    print(json.dumps(with_priv.public_ticket("A")["ticket"], ensure_ascii=False, indent=2))

    print("\nStaff-only confidential view (with private world):")
    print(json.dumps(with_priv.confidential_records(staff=True), ensure_ascii=False, indent=2))

    print("\nPublic cannot tell a confidential order from a missing one:")
    for oid in ("Q1", "no-such-order"):
        try:
            with_priv.public_ticket(oid)
        except Exception as e:  # noqa: BLE001 - demo of the invariant
            print(f"  {oid}: {type(e).__name__}: {e}")

    print("\nCommitment report (with private world):")
    print(json.dumps(with_priv.commitment_report(), ensure_ascii=False, indent=2))

    print("\nDemo assertions passed.")


if __name__ == "__main__":
    main()
