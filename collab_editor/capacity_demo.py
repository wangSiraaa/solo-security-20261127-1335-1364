"""Executable capacity scenario for two 12-unit disk implementations."""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .capacity import (
    PROTECTED_PUBLIC_UNITS,
    PUBLIC_PEAK_UNITS,
    STEADY_PRIVATE_UNITS,
    TOTAL_UNITS,
    TRANSITION_UNITS,
    CapacityError,
    CapacityReceiver,
    PublicCapacityLedger,
    issue_capacity_ticket,
)
from .privacy import scan_for_leaks

PRIVATE_CANARY = "CAPACITY-CANARY：馆内正常批注轮换的私有内容"
SILENT_SENTENCE = "静音"


def _packet(request_id: str) -> Dict[str, Any]:
    return {
        "packet_id": request_id,
        "anchors": [
            {"id": "A1", "text": SILENT_SENTENCE},
            {"id": "A2", "text": SILENT_SENTENCE},
        ],
        "changes": [
            {
                "id": "PUB-C-0001",
                "kind": "edit",
                "author": "coop",
                "anchor": "A2",
                "removed": SILENT_SENTENCE,
                "inserted": "静默",
                "private_note": PRIVATE_CANARY,
            }
        ],
    }


def _public_key(receipt_or_error: Dict[str, Any]) -> Tuple[str, int, str]:
    return (
        str(receipt_or_error.get("status")),
        int(receipt_or_error.get("units", 0)),
        str(receipt_or_error.get("public_digest", "")),
    )


def run_capacity_demo(root: Path) -> Dict[str, Any]:
    root = Path(root)
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)
    windows: List[Dict[str, Any]] = []
    checks: List[Dict[str, Any]] = []

    def check(name: str, ok: bool, detail: Any = None) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            raise AssertionError(name if detail is None else f"{name}: {detail}")

    def window(name: str, fixed: CapacityReceiver, reclaimable: CapacityReceiver) -> None:
        windows.append(
            {
                "window": name,
                "fixed_protected": fixed.snapshot()["layout"],
                "reclaimable": reclaimable.snapshot()["layout"],
            }
        )

    fixed = CapacityReceiver(root / "fixed", "fixed-protected")
    reclaimable = CapacityReceiver(root / "reclaimable", "reclaimable")
    window("W0 initial", fixed, reclaimable)
    check(
        "both models start with same total and protected promise",
        fixed.layout.public_units == reclaimable.layout.public_units == 0
        and fixed.layout.snapshot()["total_units"] == TOTAL_UNITS,
    )
    check(
        "reclaimable exposes two extra idle private slots while public transition is idle",
        fixed.layout.idle_private_slots == STEADY_PRIVATE_UNITS
        and reclaimable.layout.idle_private_slots == STEADY_PRIVATE_UNITS + TRANSITION_UNITS,
    )

    # Two byte-identical "静音" public anchors are represented by distinct
    # anchor IDs.  The public edit changes only A2; the private canary is
    # stripped by the receiver allowlist.
    base_events = [
        {"id": "M1", "type": "public_merge", "units": 1},
        {"id": "H1", "type": "retained_history", "units": 1},
    ]
    same_world_answers: List[Tuple[str, bool, Dict[str, Any]]] = []
    for mode, receiver in (("fixed", fixed), ("reclaimable", reclaimable)):
        for fill in (False, True):
            if fill:
                capacity = (
                    STEADY_PRIVATE_UNITS + TRANSITION_UNITS
                    if mode == "reclaimable"
                    else STEADY_PRIVATE_UNITS
                )
                receiver.stage_private(f"PV-{mode}", capacity, durable=False)
            request_id = f"REQ-SILENT-{mode}-{int(fill)}"
            ticket = issue_capacity_ticket(
                request_id=request_id, units=2, public_events=base_events
            )
            answer = receiver.receive_public_commit(_packet(request_id), ticket)
            same_world_answers.append((mode, fill, answer))
    public_answers = {_public_key(answer) for _, _, answer in same_world_answers}
    check(
        "same public answer with private absent or internally full",
        len(public_answers) == 1 and next(iter(public_answers))[0] == "committed",
        list(public_answers),
    )
    window("W1 identical silent-word correction committed", fixed, reclaimable)
    check("both fixed and reclaimable receipts exist", all(
        any(receiver.receipt_dir.glob("REQ-SILENT-*.json")) for receiver in (fixed, reclaimable)
    ))

    # More public mail is already sent and not yet acknowledged.  These units
    # remain public reservations; they cannot be deleted as temporary space.
    ledger = PublicCapacityLedger(
        [
            {"id": "M2", "type": "public_merge", "units": 1},
            {"id": "H2", "type": "retained_history", "units": 1},
            {"id": "F1", "type": "sent_unacked_public", "units": 4},
        ]
    )
    try:
        issue_capacity_ticket(request_id="REQ-TOO-LARGE", units=1, public_events=ledger.events)
        raise AssertionError("capacity ticket should have failed")
    except CapacityError as exc:
        insufficient = exc.public_response
    check(
        "unacknowledged public mail causes public reservation shortage",
        insufficient["status"] == "public-reservation-insufficient"
        and insufficient["current_public_reservation"] == 6
        and insufficient["projected_public_reservation"] == 7,
        insufficient,
    )

    # A valid ticket still cannot be declared delivered if the receiver has
    # previously announced an independent local fault.
    fault_receiver = CapacityReceiver(root / "fault", "reclaimable")
    fault_receiver.announce_fault("FAULT-1", "receiving area is under announced maintenance")
    ticket = issue_capacity_ticket(request_id="REQ-FAULT", units=1, public_events=[])
    fault_answer = fault_receiver.receive_public_commit(_packet("REQ-FAULT"), ticket)
    check(
        "announced receiver fault prevents delivery claim",
        fault_answer["status"] == "announced-receiver-fault"
        and not fault_receiver.has_public_receipt("REQ-FAULT"),
        fault_answer,
    )

    # Power loss before atomic commit leaves no public receipt or consumed
    # ticket.  Local private staging is not treated as a settlement fact.
    power_receiver = CapacityReceiver(root / "power", "reclaimable")
    power_receiver.stage_private("PV-POWER", 1, durable=False)
    power_ticket = issue_capacity_ticket(request_id="REQ-POWER", units=1, public_events=[])
    lost = power_receiver.simulate_power_loss_before_commit(
        _packet("REQ-POWER"), power_ticket
    )
    check(
        "power loss before commit creates no public settlement",
        lost["status"] == "lost-before-durable-commit"
        and not power_receiver.has_public_receipt("REQ-POWER")
        and power_ticket["ticket_id"] not in power_receiver.consumed,
        lost,
    )
    retry = power_receiver.receive_public_commit(
        _packet("REQ-POWER"), power_ticket
    )
    check(
        "same valid ticket can be durably retried after power loss",
        retry["status"] == "committed",
    )

    # Normal internal annotation rotation: it changes local private material
    # only, so no public ticket input or public answer changes.
    before_ticket = issue_capacity_ticket(
        request_id="REQ-ROTATE", units=1, public_events=base_events
    )
    # The earlier fill scenario is distinct from the normal rotation window:
    # durable notes are only allowed in the six steady private units.
    rotation_receiver = CapacityReceiver(root / "rotation", "reclaimable")
    rotation_receiver.stage_private("PV-ROTATION", 1, durable=True)
    after_ticket = issue_capacity_ticket(
        request_id="REQ-ROTATE", units=1, public_events=base_events
    )
    public_fields = ("public_usage", "public_quota", "units", "request_id")
    check(
        "normal annotation rotation does not alter public ticket computation",
        all(before_ticket[key] == after_ticket[key] for key in public_fields),
    )
    window("W2 normal private annotation rotation", fixed, rotation_receiver)

    # The late public receipt arrives.  In-flight public mail is converted to a
    # validation receipt; total public reservation remains intact.
    ledger.acknowledge_sent("F1")
    late_usage = ledger.usage()
    check(
        "late public ack changes category but not reservation size",
        late_usage["in_flight_public"] == 0
        and late_usage["by_type"]["validation_receipt"] == 4
        and late_usage["peak_reservation"] == 6,
        late_usage,
    )
    late_ticket = issue_capacity_ticket(
        request_id="REQ-AFTER-LATE-ACK", units=0, public_events=ledger.events
    )
    check("late ack leaves no public quota", late_ticket["available_after"] == 0)

    # Build a separate reclaimable disk with borrowed temporary private notes.
    # A signed 6-unit public promise must reclaim both transition units and
    # abandon the uncommitted private bytes occupying them.
    evict = CapacityReceiver(root / "evict", "reclaimable")
    fixed_peak = CapacityReceiver(root / "fixed-peak", "fixed-protected")
    for receiver in (evict, fixed_peak):
        receiver.stage_private("PV-COMMON", STEADY_PRIVATE_UNITS, durable=False)
    evict.stage_private("PV-BORROWED", TRANSITION_UNITS, durable=False)
    check(
        "borrowed private transition slots are idle public capacity in normal state",
        evict.layout.borrowed_private_units == TRANSITION_UNITS
        and evict.layout.idle_private_slots == 0
        and fixed_peak.layout.idle_private_slots == 0,
    )
    evict_ticket = issue_capacity_ticket(
        request_id="REQ-EVICT", units=PUBLIC_PEAK_UNITS, public_events=[]
    )
    evict_answer = evict.receive_public_commit(_packet("REQ-EVICT"), evict_ticket)
    check(
        "signed public promise reclaims borrowed uncommitted private note",
        evict_answer["status"] == "committed"
        and evict.layout.public_units == PUBLIC_PEAK_UNITS
        and evict.layout.private_units == STEADY_PRIVATE_UNITS
        and evict.layout.evicted[0]["units"] == TRANSITION_UNITS,
        evict.layout.snapshot(),
    )
    # The fixed implementation never lends transition space; its two cleanup
    # units stay reserved for the same six-unit public peak.
    fixed_peak_ticket = issue_capacity_ticket(
        request_id="REQ-FIXED-PEAK", units=PUBLIC_PEAK_UNITS, public_events=[]
    )
    fixed_peak.receive_public_commit(_packet("REQ-FIXED-PEAK"), fixed_peak_ticket)
    window("W3 public peak requires abandoning borrowed private note", fixed_peak, evict)

    # A fifth protected public unit with no borrowed transition slot is the
    # state that explicitly requires giving up an uncommitted private note in
    # the reclaimable model.
    no_borrow = CapacityReceiver(root / "no-borrow", "reclaimable")
    no_borrow.layout.public_units = PROTECTED_PUBLIC_UNITS
    try:
        no_borrow.layout.allocate_public(1, reason="REQ-NEEDS-SACRIFICE")
        raise AssertionError("allocation should require abandoning a private note")
    except CapacityError as exc:
        sacrifice = exc.public_response
    check(
        "state requiring an uncommitted private sacrifice is explicit",
        sacrifice["status"] == "must-abandon-uncommitted-private"
        and sacrifice["required_reclaim"] == 1,
        sacrifice,
    )

    findings = scan_for_leaks(
        [
            fixed.public_dir,
            fixed.receipt_dir,
            reclaimable.public_dir,
            reclaimable.receipt_dir,
            evict.public_dir,
            evict.receipt_dir,
        ],
        [PRIVATE_CANARY],
    )
    check("external public files contain no private annotation", findings == [], findings)

    report = {
        "ok": all(item["ok"] for item in checks),
        "root": str(root),
        "model": {
            "total_units": TOTAL_UNITS,
            "protected_public_units": PROTECTED_PUBLIC_UNITS,
            "transition_units": TRANSITION_UNITS,
            "steady_private_units": STEADY_PRIVATE_UNITS,
            "public_peak_units": PUBLIC_PEAK_UNITS,
            "fixed_protected": (
                "four protected public units plus two reserved "
                "cleanup/transition units"
            ),
            "reclaimable": "two reclaimable transition slots and protected signed use",
        },
        "check_count": len(checks),
        "checks": checks,
        "in_flight_windows": windows,
        "public_answers": {
            "silent_word_worlds": [
                {"mode": mode, "private_filled": filled, **answer}
                for mode, filled, answer in same_world_answers
            ],
            "reservation_shortage": insufficient,
            "announced_fault": fault_answer,
            "power_loss": lost,
            "retry_after_power_loss": retry,
            "sacrifice_required": sacrifice,
        },
    }
    (root / "capacity-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    markdown = [
        "# Capacity model report",
        "",
        f"All {len(checks)} checks passed." if report["ok"] else "Some checks failed.",
        "",
        "## 12-unit in-flight windows",
        "",
        "| Window | Mode | Public | Protected | Transition | Private | "
        "Borrowed private | Idle private |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for item in windows:
        for mode_name in ("fixed_protected", "reclaimable"):
            layout = item[mode_name]
            markdown.append(
                "| {window} | {mode} | {public} | {protected} | "
                "{transition} | {private} | {borrowed} | {idle} |".format(
                    window=item["window"],
                    mode=layout["mode"],
                    public=layout["public_units"],
                    protected=layout["protected_used"],
                    transition=layout["transition_used"],
                    private=layout["private_units"],
                    borrowed=layout["borrowed_private_units"],
                    idle=layout["idle_private_slots"],
                )
            )
    markdown.extend(["", "## Checks", ""])
    markdown.extend(f"- {'PASS' if item['ok'] else 'FAIL'}: {item['name']}" for item in checks)
    (root / "CAPACITY-REPORT.md").write_text("\n".join(markdown) + "\n", encoding="utf-8")
    return report
