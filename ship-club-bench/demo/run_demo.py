"""Runnable narrative demonstration of the offline model-boat bench."""

from __future__ import annotations

from fractions import Fraction

from club_bench.bench import ReceiptError, ReceiptJournal
from club_bench.loading import LoadingPlan, TrimBallast
from club_bench.loading_desk import CargoBrief
from club_bench.scenario import (
    attempt_old_receipt,
    build_fixture,
    capture_reference_library,
    equivalence_partition,
    identify,
    identify_mounting,
    loading_scenario,
    make_challenge,
    splice_old_side,
)


def heading(title: str) -> None:
    print(f"\n=== {title} ===")


def main() -> None:
    fixture = build_fixture()
    challenge = make_challenge("race-day-2026-11-28")
    forward_refs = capture_reference_library(
        fixture, challenge, sensor_direction="forward-key"
    )
    reverse_refs = capture_reference_library(
        fixture, challenge, sensor_direction="reverse-key"
    )
    journal = ReceiptJournal(fixture.fixture_id, fixture.key)

    heading("1. Pre-event batch attitudes and exact rational readings")
    print("attitudes:", challenge["attitudes"])
    print("tolerance:", fixture.tolerance)
    print("equivalence classes:", equivalence_partition(forward_refs, fixture.tolerance))

    heading("2. Same shell/name does not substitute for this mounting")
    a1_result, a1_receipts, a1_token = identify_mounting(
        fixture,
        journal,
        challenge,
        forward_refs,
        "session-a1",
        "clamp-a1",
        "A1",
    )
    print("opaque mount token:", a1_token)
    print("result:", a1_result)
    print("first signed atomic receipt:")
    for key, value in a1_receipts[0].items():
        print(f"  {key}: {value}")

    heading("3. B1/B2 are allowed to remain indistinguishable in this suite")
    b_result, b_receipts, b_token = identify_mounting(
        fixture,
        journal,
        challenge,
        forward_refs,
        "session-b",
        "clamp-b",
        "B2",
    )
    print("result:", b_result)
    print("B1 and B2 first receipt compare equal:",
          forward_refs["B1"][0]["readings"] == forward_refs["B2"][0]["readings"])

    heading("4. Old challenge/old clamp cannot repair a current left-side gap")
    old_journal = ReceiptJournal(fixture.fixture_id, fixture.key)
    _, old_receipts, _ = identify_mounting(
        fixture,
        old_journal,
        challenge,
        forward_refs,
        "previous-session",
        "previous-clamp",
        "A2",
    )
    fixture.begin_session("current-session", challenge)
    current_token = fixture.mount("current-session", "current-clamp", "B1")
    current_receipt = fixture.observe("current-session", current_token, 1)
    spliced = splice_old_side(current_receipt, old_receipts[1])
    try:
        journal.record_identity(spliced, "current-session", "current-clamp")
    except ReceiptError as exc:
        print("spliced receipt rejected:", exc)
    print("whole old receipt rejected:",
          attempt_old_receipt(journal, "current-clamp", "current-session", old_receipts[1]))

    heading("5. Direction is part of the same identity observation")
    from club_bench.scenario import filter_reference_library

    partial_reverse = filter_reference_library(reverse_refs, ("B1",))
    reverse_b_result, reverse_receipts, _ = identify_mounting(
        fixture,
        journal,
        challenge,
        partial_reverse,
        "session-reverse-b",
        "clamp-reverse-b",
        "B1",
        sensor_direction="reverse-key",
    )
    print("forward B suite status:", b_result.status, b_result.candidate_ids)
    print("after direction change with a B1 reverse reference:",
          reverse_b_result.status, reverse_b_result.candidate_ids)
    print("forward left ruler:", b_receipts[1]["readings"]["left_draft"])
    print("reverse left ruler:", reverse_receipts[1]["readings"]["left_draft"])
    try:
        identify(
            ReceiptJournal(fixture.fixture_id, fixture.key),
            "clamp-reverse-b",
            reverse_receipts,
            forward_refs,
            "session-reverse-b",
            fixture.tolerance,
            candidate_ids=tuple(forward_refs),
        )
    except ReceiptError as exc:
        print("forward library cannot claim reverse mount:", exc)

    heading("6. Loading desk must be robust over every still-possible assembly")
    fixture.begin_session("loading-session", challenge)
    first_brief = CargoBrief(Fraction(1), Fraction(0), Fraction(2), Fraction(3))
    shifted_brief = CargoBrief(Fraction(1), Fraction(3), Fraction(2), Fraction(3))
    first = loading_scenario(
        fixture, journal, "loading-session", ("B1", "B2"), first_brief
    )
    shifted = loading_scenario(
        fixture, journal, "loading-session", ("B1", "B2"), shifted_brief
    )
    print("initial signable common commitments:", [r["plan"]["plan_id"] for r in first])
    print("after cargo CoG moves only:", [r["plan"]["plan_id"] for r in shifted])
    only_plan = shifted[0]["plan"]
    print("surviving receipt is robust for both B1 and B2:", shifted[0]["robust"])

    heading("7. Real mounted hull returns for launch verification")
    launch = fixture.verify_launch("session-b", b_token, LoadingPlan(
        plan_id="with-trim-2",
        cargo_mass=Fraction(1),
        cargo_x=Fraction(3),
        cargo_z=Fraction(2),
        trim=TrimBallast("trim-2", Fraction(-1), Fraction(0), Fraction(2)),
    ))
    journal.record_other(launch, "session-b")
    print("launch receipt mount:", launch["mount_id"])
    print("launch readings:", launch["readings"])
    print("journal identity receipts:", len(journal.identity_receipts))
    print("journal rejected receipts:", len(journal.rejected))
    print("journal other signed receipts:", len(journal.other_receipts))


if __name__ == "__main__":
    main()
