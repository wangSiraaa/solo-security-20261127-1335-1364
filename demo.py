#!/usr/bin/env python3
"""Runnable narrative demo for the signed segmented duty tape.

Run with:  python3 demo.py
The demo uses only the standard library and the public test sealer key.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from duty_tape.protocol import (
    artifact_records,
    build_artifact,
    dependency_pin,
    seal_artifact,
    write_tape,
)
from duty_tape.query import QueryEndpoint
from duty_tape.receiver import RecoveryTerminal
from duty_tape.sealer import TestSealer, new_revocation

ROOT = Path(__file__).resolve().parent
EXAMPLES = ROOT / "examples"
SEALER = TestSealer()
NOW = "2026-11-27T08:00:00+00:00"


def make_terminal(path: Path) -> RecoveryTerminal:
    return RecoveryTerminal(path, sealer=SEALER, clock=lambda: NOW)


def read_example(generation_dir: str, name: str) -> str:
    return (EXAMPLES / generation_dir / name).read_text(encoding="utf-8")


def batch(generation: str, batch_id: str):
    gen = {"old": (1, 1, 1), "new": (3, 2, 7)}[generation]
    subdir = generation
    contacts = build_artifact(
        batch=batch_id,
        kind="contacts",
        generation=gen[0],
        body=read_example(subdir, "contacts.csv"),
        issued_at=NOW,
    )
    lockers = build_artifact(
        batch=batch_id,
        kind="lockers",
        generation=gen[1],
        body=read_example(subdir, "lockers.csv"),
        issued_at=NOW,
    )
    duty = build_artifact(
        batch=batch_id,
        kind="duty",
        generation=gen[2],
        body=read_example(subdir, "duty.csv"),
        issued_at=NOW,
        dependencies=[dependency_pin(lockers)],
    )
    for art in (contacts, lockers, duty):
        seal_artifact(art, SEALER)
    return contacts, lockers, duty


def feed_artifacts(root: Path, artifacts) -> None:
    for art in artifacts:
        blob = "".join(
            json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
            for record in artifact_records(art)
        ).encode("utf-8")
        result = make_terminal(root).feed_bytes(blob)
        if result["rejected"]:
            raise RuntimeError(result["rejected"])


def print_header(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def main() -> None:
    demo_root = Path(tempfile.mkdtemp(prefix="duty-tape-demo-"))
    state = demo_root / "terminal"
    print(f"demo state: {demo_root}")

    old = batch("old", "B-2026-11-20")
    new = batch("new", "B-2026-11-27")

    print_header("1. An older correct volume is already serving")
    feed_artifacts(state, old)
    q = QueryEndpoint(state)
    print("Lin Zhao old assignment:", json.dumps(q.person("Lin Zhao", "2026-11-27"), ensure_ascii=False))

    print_header("2. New tape tail fails after the independently sealed contacts table")
    contacts, lockers, duty = new
    contact_blob = "".join(
        json.dumps(r) + "\n" for r in artifact_records(contacts)
    ).encode()
    make_terminal(state).feed_bytes(contact_blob)

    # A little unverified locker prefix arrives before the read error.
    locker_prefix = artifact_records(lockers)[:2]
    prefix_blob = ("\n".join(json.dumps(r) for r in locker_prefix) + "\n").encode()
    make_terminal(state).feed_bytes(prefix_blob)
    make_terminal(state).tail_failed("simulated CRC failure at tape tail")
    make_terminal(state).clear_temporary_area()

    q = QueryEndpoint(state)
    print("Safe early rescue — abbreviation only:")
    print("  Zhou Ning =>", q.abbreviation("Zhou Ning")["abbreviation"])
    print("Old consistent duty pair still serves:")
    lin = q.person("Lin Zhao", "2026-11-27")
    print("  Lin Zhao =>", lin["abbreviation"], lin["locker_number"])
    status = make_terminal(state).status()
    print("Active generations:", {k: v["generation"] for k, v in status["active"].items()})

    print_header("3. Correct full tape is recovered and terminal can switch")
    tape_path = demo_root / "correct-volume.jsonl"
    write_tape(tape_path, [contacts, lockers, duty])
    result = make_terminal(state).feed_file(tape_path)
    assert not result["rejected"]
    chen = QueryEndpoint(state).person("Chen An", "2026-11-27")
    print("Chen An =>", chen["abbreviation"], chen["locker_number"])

    print_header("4. Another desk copies contacts; later revocation cannot erase that fact")
    copied = make_terminal(state).export_active("contacts", demo_root / "desk-2-copy")
    print("Copied to:", copied["destination"])
    rev = new_revocation(
        SEALER,
        artifact_digest=contacts["digest"],
        reason="demonstration revocation",
        issued_at=NOW,
    )
    make_terminal(state).revoke(rev)
    copy_still_exists = Path(copied["destination"]).exists()
    history = make_terminal(state).history({"table_copied", "revocation_received"})
    chain = make_terminal(state).verify_history()
    print("Copied file still exists outside local catalog:", copy_still_exists)
    print("Copy/revocation audit events:", len(history), "hash chain:", chain["valid"])

    print_header("5. Old-generation locker pin blocks the same verified new duty table")
    locked_state = demo_root / "locked-terminal"
    feed_artifacts(locked_state, old)
    old_locker_digest = old[1]["digest"]
    make_terminal(locked_state).pin_kind("lockers", old_locker_digest)
    feed_artifacts(locked_state, new)
    term = make_terminal(locked_state)
    new_duty_readiness = term.readiness_for(duty)
    print("New duty verified:", duty["artifact_id"])
    print("Ready to claim new locker numbers?", new_duty_readiness["ready"])
    print("Reason:", "; ".join(new_duty_readiness["reasons"]))
    print(
        "Query still on old generation:",
        QueryEndpoint(locked_state).person("Lin Zhao", "2026-11-27")["locker_number"],
    )

    print_header("6. Cross-batch same-name locker segment cannot satisfy this duty pin")
    mixed_state = demo_root / "mixed-batch"
    b_batch = batch("new", "B-OTHER-BATCH")
    b_lockers = b_batch[1]
    a_contacts, a_lockers, a_duty = new
    feed_artifacts(mixed_state, [b_lockers, a_contacts, a_duty])
    readiness = make_terminal(mixed_state).readiness_for(a_duty)
    print("A-duty ready with B locker segment?", readiness["ready"])
    feed_artifacts(mixed_state, [a_lockers])
    p2 = QueryEndpoint(mixed_state).person("p2", "2026-11-27")
    print("After exact A locker arrives, p2 =>", p2["locker_number"])

    demo_returns(demo_root)

    print("\nAll demo assertions/queries completed. Run `python3 -m unittest discover -s tests -v`.")


def demo_returns(demo_root: Path) -> None:
    """Sealed evidence-return narrative (witness independence + custody)."""
    from duty_tape.custody import CustodyPost, build_evidence_body
    from duty_tape.protocol import build_artifact, seal_artifact
    from duty_tape.returns import ReturnDesk
    from duty_tape.witness import (
        POLICY_ANTI_LOSS,
        Delegation,
        Post,
        Signature,
    )

    state = demo_root / "returns-terminal"
    desk = ReturnDesk(SEALER, root=demo_root / "returns-desk", clock=lambda: NOW)
    custody = CustodyPost(make_terminal(state), clock=lambda: NOW)

    posts = [
        Post(post="A", person_id="jia", location="SITE-1"),
        Post(post="B", person_id="yi", location="SITE-1"),
    ]
    normal_sigs = [
        Signature(signer="A", role="self", person_id="jia", slip="S-1", shift="night", batch="B-1"),
        Signature(signer="B", role="self", person_id="yi", slip="S-1", shift="night", batch="B-1"),
    ]

    print_header("7. Normal return: two real, independent self witnesses -> release")
    res = desk.issue(slip="S-1", box_seal="BOX-1", shift="night", batch="B-1",
                     posts=posts, signatures=normal_sigs)
    print("Authorization granted:", res.granted, "| return_id:", res.return_id)
    _feed_one(state, res.artifact)
    ev_body = build_evidence_body(
        return_id=res.return_id, slip="S-1", box_seal="BOX-1", field_seal="BOX-1",
        acceptance_no="ACC-1001", item="flagged radio", batch="B-1", shift="night",
        received_at=NOW, custodian="custody-1",
    )
    ev = build_artifact(batch="B-1", kind="physical_seal", generation=1, body=ev_body, issued_at=NOW)
    seal_artifact(ev, SEALER)
    _feed_one(state, ev)
    custody = CustodyPost(make_terminal(state), clock=lambda: NOW)
    print("Decision:", custody.evaluate(res.return_id, now=NOW).window)
    released = custody.hand_over(res.return_id, now=NOW, claimant="clerk-7")
    print("Released acceptance no:", released["acceptance_no"])

    print_header("8. Only the upstream signatures change: one person self+proxy -> retain")
    dlg = [Delegation(delegator_person_id="yi", proxy_person_id="jia", slip="S-2",
                      shift="night", batch="B-1", delegation_id="D-2")]
    collapse_sigs = [
        Signature(signer="A", role="self", person_id="jia", slip="S-2", shift="night", batch="B-1"),
        Signature(signer="B", role="proxy", person_id="jia", delegator_person_id="yi",
                  slip="S-2", shift="night", batch="B-1"),
    ]
    res2 = desk.issue(slip="S-2", box_seal="BOX-2", shift="night", batch="B-1",
                      posts=posts, delegations=dlg, signatures=collapse_sigs)
    print("Authorization granted:", res2.granted, "| reasons:", res2.analysis.reasons)
    _feed_one(state, res2.artifact)
    ev2_body = build_evidence_body(
        return_id=res2.return_id, slip="S-2", box_seal="BOX-2", field_seal="BOX-2",
        acceptance_no="ACC-1002", item="sealed tray", batch="B-1", shift="night",
        received_at=NOW, custodian="custody-1",
    )
    ev2 = build_artifact(batch="B-1", kind="physical_seal", generation=1, body=ev2_body, issued_at=NOW)
    seal_artifact(ev2, SEALER)
    _feed_one(state, ev2)
    custody = CustodyPost(make_terminal(state), clock=lambda: NOW)
    decision2 = custody.evaluate(res2.return_id, now=NOW)
    print("Decision:", decision2.window, "| reasons:", decision2.reasons)

    print_header("9. Restore valid authorization but swap the field seal -> still retain")
    res3 = desk.issue(slip="S-3", box_seal="BOX-3", field_seal="BOX-3", shift="night", batch="B-1",
                      posts=posts, signatures=[
                          Signature(signer="A", role="self", person_id="jia", slip="S-3", shift="night", batch="B-1"),
                          Signature(signer="B", role="self", person_id="yi", slip="S-3", shift="night", batch="B-1"),
                      ])
    _feed_one(state, res3.artifact)
    ev3_body = build_evidence_body(
        return_id=res3.return_id, slip="S-3", box_seal="BOX-3", field_seal="BOX-TAMPERED",
        acceptance_no="ACC-1003", item="sealed tray", batch="B-1", shift="night",
        received_at=NOW, custodian="custody-1",
    )
    ev3 = build_artifact(batch="B-1", kind="physical_seal", generation=1, body=ev3_body, issued_at=NOW)
    seal_artifact(ev3, SEALER)
    _feed_one(state, ev3)
    custody = CustodyPost(make_terminal(state), clock=lambda: NOW)
    decision3 = custody.evaluate(res3.return_id, now=NOW)
    print("Decision:", decision3.window, "| reasons:", decision3.reasons)
    print("Witness re-check passed:", decision3.witness_ok, "| physical check passed:", decision3.physical_ok)
    print("\nClaimant lookup after reopening:", custody.lookup_acceptance("ACC-1001") is not None)
    print("Inventory awaiting:", custody.inventory()["awaiting"])


def _feed_one(state: Path, artifact) -> None:
    blob = "".join(
        json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
        for record in artifact_records(artifact)
    ).encode("utf-8")
    result = make_terminal(state).feed_bytes(blob)
    if result["rejected"]:
        raise RuntimeError(result["rejected"])


if __name__ == "__main__":
    main()
