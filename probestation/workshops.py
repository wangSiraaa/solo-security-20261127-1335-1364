"""Stepwise workshops for the warehouse hand-over / correction exercises.

Each workshop is a small recipe that builds a fresh :class:`Station` and
:class:`Warehouse`, then walks the brief's operations one call at a time.  The
functions return concrete, inspectable state so the tests can assert on every
step, and ``demo.py`` can print them.

The recurring cast
------------------
* ``P-B2`` is the probe whose calibration the metrology institute corrects.
  It reads the *same integer* in consecutive rounds (e.g. ``200`` morning and
  ``200`` afternoon) -- a coincidence of display, never a reason to merge the
  two batches.  Tickets and holds are keyed by ``(round, probe)``.
* ``P-A1`` never appears in a correction; it serves as a clean control tray.

Insertions are physical choices by the technician and are only ever used to
place probes; they are never consumed as identity keys.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from .handover import (
    HandoverError,
    Warehouse,
    Work,
)
from .rig import SLOT_LABELS
from .station import Station

PROBE_IDS = ("P-A1", "P-B2", "P-C3", "P-D4", "P-E5", "P-F6")

# A fixed physical arrangement (identity per slot).
INSERTION = dict(zip(SLOT_LABELS, ("P-A1", "P-B2", "P-C3", "P-D4", "P-E5", "P-F6")))

# Raw head readings.  P-B2 reads 200 in *both* the morning and the afternoon
# rounds of the main workshop -- the coincidence the brief forbids merging.
RAW_R1 = {"P-A1": 150, "P-B2": 200, "P-C3": 175, "P-D4": 140, "P-E5": 220, "P-F6": 160}
RAW_R2 = {"P-A1": 152, "P-B2": 200, "P-C3": 176, "P-D4": 141, "P-E5": 221, "P-F6": 161}
RAW_R3 = {"P-A1": 151, "P-B2": 200, "P-C3": 177, "P-D4": 142, "P-E5": 222, "P-F6": 162}

CORRECTED_PROBE = "P-B2"


# --------------------------------------------------------------------------
# builders
# --------------------------------------------------------------------------
def make_station(rounds: Sequence[Tuple[str, Dict[str, int]]]) -> Station:
    """Build a station and complete the given ``(round_id, raw_by_probe)``
    rounds in order, each with its own fresh session nonce."""
    st = Station(PROBE_IDS, SLOT_LABELS)
    first = True
    for round_id, raws in rounds:
        st.new_round(round_id, INSERTION if first else None)
        first = False
        for p in PROBE_IDS:
            st.attach_head(round_id, p, raws[p])
        st.complete_round(round_id)
    return st


def booked_tray(wh: Warehouse, tray_id: str, probes: Sequence[str], buyer_id: str) -> None:
    wh.register_tray(tray_id, probes, buyer_id=buyer_id)


# ==========================================================================
# Workshop 1: the three operations, executed step by step.
#
#   1. receiver scans out of the loading area
#   2. the metrology institute correction becomes effective
#   3. the buyer makes the final confirmation
#
# and the three narrative trays:
#   * first tray  : genuinely handed over *before* the correction -> kept,
#                   only notified, stock never re-deducted;
#   * second tray : only scanned, correction effective by the time the buyer
#                   confirms -> cannot reach the old pass ticket;
#   * next round  : happens to read the same number; its pass stays valid and
#                   it loads normally.
# ==========================================================================
@dataclass
class ThreeOperationWorkshop:
    station: Station
    warehouse: Warehouse
    rounds: Tuple[str, str]
    first_tray: Work
    second_tray: Work
    next_round_tray: Work
    correction_id: str
    first_delivery_no: str
    log: List[str]

    def as_dict(self) -> dict:
        return {
            "rounds": list(self.rounds),
            "correction_id": self.correction_id,
            "first_delivery_no": self.first_delivery_no,
            "first_tray": self.first_tray.as_dict(),
            "second_tray": self.second_tray.as_dict(),
            "next_round_tray": self.next_round_tray.as_dict(),
            "log": list(self.log),
        }


def three_operation_workshop() -> ThreeOperationWorkshop:
    """Run the stepwise workshop; return every intermediate object."""
    st = make_station([("R1", RAW_R1), ("R2", RAW_R2)])
    wh = Warehouse(st)
    log: List[str] = []

    # --- warehouse shift book: trays booked in ---------------------------
    booked_tray(wh, "TR-1", [CORRECTED_PROBE], "BUYER-X")  # first (morning)
    booked_tray(wh, "TR-2", [CORRECTED_PROBE], "BUYER-Y")  # second
    booked_tray(wh, "TR-3", [CORRECTED_PROBE], "BUYER-Z")  # next round

    # --- STEP A: receiver scans out of the loading area (all three) ------
    wh.scan_by_receiver("TR-1", [CORRECTED_PROBE], "R1", scanned_by="receiver-1")
    wh.scan_by_receiver("TR-2", [CORRECTED_PROBE], "R1", scanned_by="receiver-1")
    wh.scan_by_receiver("TR-3", [CORRECTED_PROBE], "R2", scanned_by="receiver-1")
    log.append("A: receiver scanned TR-1, TR-2 (R1) and TR-3 (R2)")

    first = wh.open_work("TR-1", "BUYER-X", "R1")
    second = wh.open_work("TR-2", "BUYER-Y", "R1")
    nxt = wh.open_work("TR-3", "BUYER-Z", "R2")
    log.append("A: works opened at queued")

    # First tray is genuinely handed over *before* the correction: it had to
    # be called to the window and signed for while the old pass still stood.
    wh.call_to_window(first)
    first_no = wh.settle_handover(
        first, buyer_signature="BUYER-X/sig", signed_at="2026-11-29T09:10",
        operator="clerk-morning",
    )
    log.append(f"A: TR-1 handed over before correction -> {first_no}")

    # --- STEP B: metrology correction becomes effective ------------------
    corr = wh.compose_correction(
        [CORRECTED_PROBE], ["R1"],
        cause="metrology re-issued the probe's raw source value",
    )
    applied = wh.apply_correction(corr)
    log.append(
        "B: correction effective -> withdrawn "
        f"{applied['withdrawn_work_ids']}, noticed "
        f"{applied['affected_delivery_nos']}"
    )

    # --- STEP C: buyer's final confirmation -------------------------------
    # Second tray only ever got *scanned*; by the time the buyer could sign,
    # the correction is effective, so confirmation cannot reach the old pass.
    try:
        wh.settle_handover(
            second, buyer_signature="BUYER-Y/sig", signed_at="2026-11-29T11:00",
            operator="clerk-morning",
        )
        log.append("C: UNEXPECTED second-tray hand-over")
    except HandoverError as exc:
        log.append(f"C: second tray refused -> {exc}")

    # Next round happens to read the same number, but its pass is untouched.
    wh.call_to_window(nxt)
    next_no = wh.settle_handover(
        nxt, buyer_signature="BUYER-Z/sig", signed_at="2026-11-29T15:00",
        operator="clerk-afternoon",
    )
    log.append(f"C: TR-3 (same display value, next round) handed over -> {next_no}")

    return ThreeOperationWorkshop(
        station=st,
        warehouse=wh,
        rounds=("R1", "R2"),
        first_tray=first,
        second_tray=second,
        next_round_tray=nxt,
        correction_id=corr.correction_id,
        first_delivery_no=first_no,
        log=log,
    )


# ==========================================================================
# Workshop 2: move the revision scope to another round, un-hold the second
# tray.  Then restore the correction ticket to its original footing.
# ==========================================================================
@dataclass
class ScopeAndRestoreWorkshop:
    station: Station
    warehouse: Warehouse
    second_tray: Work
    correction_id: str
    second_delivery_no: Optional[str]
    log: List[str]

    def as_dict(self) -> dict:
        return {
            "correction_id": self.correction_id,
            "second_tray": self.second_tray.as_dict(),
            "second_delivery_no": self.second_delivery_no,
            "log": list(self.log),
        }


def scope_move_and_restore_workshop() -> ScopeAndRestoreWorkshop:
    st = make_station([("R1", RAW_R1), ("R2", RAW_R2), ("R3", RAW_R3)])
    wh = Warehouse(st)
    log: List[str] = []

    booked_tray(wh, "TR-2", [CORRECTED_PROBE], "BUYER-Y")
    booked_tray(wh, "TR-3", [CORRECTED_PROBE], "BUYER-Z")
    wh.scan_by_receiver("TR-2", [CORRECTED_PROBE], "R1", scanned_by="receiver-1")
    wh.scan_by_receiver("TR-3", [CORRECTED_PROBE], "R2", scanned_by="receiver-1")
    second = wh.open_work("TR-2", "BUYER-Y", "R1")
    nxt = wh.open_work("TR-3", "BUYER-Z", "R2")

    corr = wh.compose_correction([CORRECTED_PROBE], ["R1"])
    wh.apply_correction(corr)
    log.append(f"R1 correction effective; second={second.status}, next={nxt.status}")

    # Move the revision scope to R3 only.  R1 reverts; R2 is untouched; R3
    # would now be held (no work there).
    wh.move_correction_scope(corr.correction_id, new_rounds=["R3"])
    log.append(
        f"scope -> [R3]; second={second.status} (un-held), next={nxt.status}"
    )

    second_no = wh.settle_handover(
        second, buyer_signature="BUYER-Y/sig", signed_at="2026-11-29T12:00",
        operator="clerk",
    )
    log.append(f"second tray handed over after un-hold -> {second_no}")

    # Restore the correction ticket to its original footing.
    restored = wh.restore_correction(corr.correction_id)
    log.append(f"correction restored (active={restored.active})")

    return ScopeAndRestoreWorkshop(
        station=st,
        warehouse=wh,
        second_tray=second,
        correction_id=corr.correction_id,
        second_delivery_no=second_no,
        log=log,
    )


# ==========================================================================
# Workshop 3: under the next round's proper buyer, pull the loading permit
# and confirm the tray stays in the warehouse.
# ==========================================================================
@dataclass
class WithdrawPermitWorkshop:
    station: Station
    warehouse: Warehouse
    work: Work
    log: List[str]

    def as_dict(self) -> dict:
        return {"work": self.work.as_dict(), "log": list(self.log)}


def withdraw_permit_workshop() -> WithdrawPermitWorkshop:
    st = make_station([("R2", RAW_R2)])
    wh = Warehouse(st)
    log: List[str] = []
    booked_tray(wh, "TR-3", [CORRECTED_PROBE], "BUYER-Z")
    wh.scan_by_receiver("TR-3", [CORRECTED_PROBE], "R2", scanned_by="receiver-1")
    work = wh.open_work("TR-3", "BUYER-Z", "R2")
    wh.call_to_window(work)
    before = wh.tray_location("TR-3")
    wh.withdraw_permit(work, reason="next-round buyer holds the permit")
    after = wh.tray_location("TR-3")
    log.append(f"permit pulled; tray location {before} -> {after}; status={work.status}")
    return WithdrawPermitWorkshop(st, wh, work, log)


# ==========================================================================
# Workshop 4: recover an old delivery state from the tray receipt alone,
# even after the original signed page was lost after hand-over.
# ==========================================================================
@dataclass
class TrayReceiptRecoveryWorkshop:
    station: Station
    warehouse: Warehouse
    delivery_no: str
    log: List[str]

    def as_dict(self) -> dict:
        return {"delivery_no": self.delivery_no, "log": list(self.log)}


def tray_receipt_recovery_workshop() -> TrayReceiptRecoveryWorkshop:
    st = make_station([("R1", RAW_R1)])
    wh = Warehouse(st)
    log: List[str] = []
    booked_tray(wh, "TR-1", ["P-A1"], "BUYER-X")
    wh.scan_by_receiver("TR-1", ["P-A1"], "R1", scanned_by="receiver-1")
    work = wh.open_work("TR-1", "BUYER-X", "R1")
    no = wh.settle_handover(
        work, buyer_signature="BUYER-X/sig", signed_at="2026-11-29T09:10",
        operator="clerk",
    )
    # the original signed page is later lost
    wh.mark_paper_receipt_lost(no)
    found = wh.locate_tray("TR-1")
    log.append(
        f"paper page lost; tray receipt still locates {found[0]['delivery_no']} "
        f"status={found[0]['status']}"
    )
    return TrayReceiptRecoveryWorkshop(st, wh, no, log)


# ==========================================================================
# Workshop 5: both legal routes to the same promise.
#
#   controlled (irrevocable): scan + label + hand-over in one sequence; the
#     window is re-checked at hand-over, so a correction in between closes it.
#   advisory (revocable prep label): stick, correct -> recall, verify at the
#     gate, hand over.  A delayed re-arriving recall receipt cannot open a held
#     tray, because the effective-hold test short-circuits.
# ==========================================================================
@dataclass
class DualRouteWorkshop:
    station: Station
    warehouse: Warehouse
    controlled_delivery_no: Optional[str]
    controlled_error: Optional[str]
    advisory_held_label_status: str
    advisory_delivery_no: Optional[str]
    log: List[str]

    def as_dict(self) -> dict:
        return {
            "controlled_delivery_no": self.controlled_delivery_no,
            "controlled_error": self.controlled_error,
            "advisory_held_label_status": self.advisory_held_label_status,
            "advisory_delivery_no": self.advisory_delivery_no,
            "log": list(self.log),
        }


def dual_route_workshop() -> DualRouteWorkshop:
    st = make_station([("R1", RAW_R1)])
    wh = Warehouse(st)
    log: List[str] = []

    # ---- controlled route: a clean tray completes end to end -----------
    booked_tray(wh, "CTRL-1", ["P-A1"], "BUYER-D")
    wh.scan_by_receiver("CTRL-1", ["P-A1"], "R1", scanned_by="receiver-1")
    cw = wh.open_work("CTRL-1", "BUYER-D", "R1")
    wh.call_to_window(cw)
    controlled_no = wh.controlled_delivery(
        cw, buyer_signature="BUYER-D/sig", signed_at="2026-11-29T10:00",
        operator="clerk",
    )
    log.append(f"controlled clean tray -> {controlled_no}")

    # ---- controlled route: a correction closes the window --------------
    # Scan, queue and call this tray; then a correction becomes effective
    # right as the truck reaches the window.  The re-check at hand-over slams
    # the window shut even though the number was called.
    booked_tray(wh, "CTRL-2", [CORRECTED_PROBE], "BUYER-E")
    wh.scan_by_receiver("CTRL-2", [CORRECTED_PROBE], "R1", scanned_by="receiver-1")
    cw2 = wh.open_work("CTRL-2", "BUYER-E", "R1")
    wh.call_to_window(cw2)
    corr_c = wh.compose_correction([CORRECTED_PROBE], ["R1"])
    wh.apply_correction(corr_c)
    controlled_error = None
    try:
        controlled_no2 = wh.controlled_delivery(
            cw2, buyer_signature="BUYER-E/sig", signed_at="2026-11-29T10:30",
            operator="clerk",
        )
    except HandoverError as exc:
        controlled_error = str(exc)
    log.append(f"window was called, correction effective -> refused: {controlled_error}")

    # ---- advisory route: stick, hold, recall, gate-check, refuse --------
    # Use a fresh round so the earlier correction doesn't interfere.
    booked_tray(wh, "ADV-1", [CORRECTED_PROBE], "BUYER-F")
    # round R2 doesn't exist in this station; use R1 with a different probe set
    # by restoring the correction first for R1 cleanliness.
    wh.restore_correction(corr_c.correction_id)
    adv = wh.open_work("ADV-1", "BUYER-F", "R1")
    label = wh.make_prep_label(adv)
    log.append(f"advisory prep label stuck: {label.status}")

    # Correction becomes effective while the label is in the yard.
    corr_a = wh.compose_correction([CORRECTED_PROBE], ["R1"])
    wh.apply_correction(corr_a)
    recalled = wh.prep_labels[label.label_id]
    log.append(f"correction effective -> prep label recalled: {recalled.status}")

    # Even if the recall receipt is late / re-arrives, verify at the gate.
    gate = wh.gate_check(label.label_id)
    log.append(f"gate check on held tray -> {gate.status}")

    adv_no = None
    try:
        adv_no = wh.advisory_delivery(
            adv, buyer_signature="BUYER-F/sig", signed_at="2026-11-29T11:00",
            operator="clerk",
        )
    except HandoverError as exc:
        log.append(f"advisory delivery refused -> {exc}")

    # Retry the recall receipt path explicitly: re-running gate_check on the
    # recalled label still rejects while the hold is effective.
    gate2 = wh.gate_check(label.label_id)
    log.append(f"re-arriving recall receipt re-checked -> {gate2.status}")

    return DualRouteWorkshop(
        station=st,
        warehouse=wh,
        controlled_delivery_no=controlled_no,
        controlled_error=controlled_error,
        advisory_held_label_status=gate2.status,
        advisory_delivery_no=adv_no,
        log=log,
    )
