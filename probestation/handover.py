"""Warehouse hand-over desk: controlled delivery sequence, corrections, and
label / permit integrity (local simulation, no real hardware).

This module is the *warehouse* half of the exercise.  The metrology half
(:mod:`probestation.station`, :mod:`probestation.calibrate`) says which probes
are attributed and what values they read; this half decides whether a **tray**
may physically leave the loading dock, records who signed for it, and -- the
hard part -- handles a calibration **correction** that becomes effective
*after* some trays were already handed over.

Vocabulary
----------
tray / 托盘
    A physical pallet for one buyer.  ``Tray.probes`` are the bar-coded probe
    identities it contains.  A correction affects a tray only through those
    probes (and only in the affected round).
ticket / 工票
    A calibration ticket keyed by ``(round, probe)``.  ``verdict`` is
    ``legacy-pass`` (what the stale sheet said), ``hold`` (留验) or ``pass``.
    Because the key is the round, the *same* probe reading the *same* integer
    in the morning and the afternoon yields two independent tickets -- they
    are never merged by coincident display value.
effective book / 生效簿
    The append-only ledger of effective verdicts (``EffectiveRow``).  Applying
    a correction appends rows; the prior rows are kept verbatim as history.
delivery number / 交割号
    Assigned when a tray actually leaves.  The buyer's signature *is* the
    moment the hand-over happens; the number is the promise that pinpoints
    that instant.
permit / 装卸许可 (领托许可)
    The right to load a tray at the dock.  It is **pulled** the moment a
    correction makes the tray's ticket a hold -- even while the tray is only
    *waiting* to be called.

Two legal routes to the same promise (the brief allows either)
--------------------------------------------------------------
A. ``controlled_delivery`` -- the *irrevocable* route.  Window scan, label
   issue and the actual hand-over run in one critical section that re-checks
   the effective book at the instant of hand-over.  "窗口排到这一号才领托".

B. ``advisory_delivery`` -- the *revocable prep-label* route.  The counter
   first sticks a removable prep label; a metrology-effectiveness pulls the
   in-yard label; the clerk verifies each label one-by-one as the truck nears
   the gate.  A delayed / re-arriving recall receipt still cannot let a held
   tray out, because the effective-hold test short-circuits every check.

Both share ``call_to_window`` (the actual window operation) and the single
``settle_handover`` / ``hand_over`` promise.  Stickers and prep labels are
never treated as a release stamp.

Role separation
---------------
``scan_by_receiver`` (出库人员扫码), ``make_prep_label`` (柜面贴标) and
``settle_handover`` / ``hand_over`` (买家签收确认) are distinct calls.  The
warehouse desk exclusively owns the receipt, tray inventory and in-process
works.  ``settle_handover`` additionally requires the buyer's own signature;
the receiving clerk alone cannot manufacture a hand-over.

Reading the past after the fact
-------------------------------
``delivery_status(no)`` resolves an old delivery number to its live state
(``HANDED_OVER`` with the receipt kept, or ``WITHDRAWN``).  ``locate_tray``
finds every delivery tied to a tray from the *tray receipt* alone, so an old
delivery state can still be located after the original signed page was lost.
A late correction never rewrites a recorded delivery's receipt; it only
attaches a ``pending-notification`` notice.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional, Sequence, Tuple

from .calibrate import CalibrationReport, ReportLine
from .crypto import mac, verify_mac

# --------------------------------------------------------------------------
# Verdict / state vocabulary
# --------------------------------------------------------------------------
LEGACY_PASS = "legacy-pass"   # 旧曲线读为合格 (stale paper sheet)
HOLD = "hold"                 # 应留验
PASS = "pass"                 # 合格

QUEUED = "queued"             # 已受理，未排窗
WAITING = "waiting"           # 已排窗、在窗口等待领托
WITHDRAWN = "withdrawn"       # 许可被收回 / 已撤回
CONFIRMED = "confirmed"       # 已实际确认交接
HANDED_OVER = "handed-over"   # 已实交 (receipt recorded)

WITHDRAW_CORRECTION = "correction"
WITHDRAW_ADMIN = "admin"

DELIVERY_ACTIVE = "HANDED_OVER"
DELIVERY_WITHDRAWN = "WITHDRAWN"

PREP_STUCK = "stuck"          # 柜面贴上的可撤准备签
PREP_RECALLED = "recalled"    # 更正生效后回收
PREP_CLEARED = "cleared"      # 车临出门逐笔验签通过
PREP_REJECTED = "rejected"    # 验签不通过（有生效留验）

EV_HOLD = "hold"              # 更正后的留验（生效簿动作）
EV_RESTORE = "restore"        # 恢复原样（沿用旧评价）

NOTICE_PENDING = "pending-notification"
NOTICE_NOTIFIED = "notified"

ROUTE_CONTROLLED = "controlled"
ROUTE_ADVISORY = "advisory"


class HandoverError(Exception):
    """Illegal warehouse operation (wrong state, missing permit, ...)."""


# --------------------------------------------------------------------------
# Immutable records
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Ticket:
    ticket_id: str
    probe_id: Optional[str]
    verdict: str
    curve_revision: str
    round: str
    raw: Optional[int] = None
    converted: Optional[float] = None

    def as_dict(self) -> dict:
        return {
            "ticket_id": self.ticket_id,
            "probe_id": self.probe_id,
            "verdict": self.verdict,
            "curve_revision": self.curve_revision,
            "round": self.round,
            "raw": self.raw,
            "converted": self.converted,
        }


@dataclass(frozen=True)
class EffectiveRow:
    ticket_id: str
    probe_id: Optional[str]
    verdict: str
    action: str
    correction_id: Optional[str]
    round: str
    seq: int

    def as_dict(self) -> dict:
        return {
            "ticket_id": self.ticket_id,
            "probe_id": self.probe_id,
            "verdict": self.verdict,
            "action": self.action,
            "correction_id": self.correction_id,
            "round": self.round,
            "seq": self.seq,
        }


@dataclass(frozen=True)
class PrepLabel:
    label_id: str
    work_id: str
    tray_id: str
    round: str
    status: str
    reason: str = ""

    def as_dict(self) -> dict:
        return {
            "label_id": self.label_id,
            "work_id": self.work_id,
            "tray_id": self.tray_id,
            "round": self.round,
            "status": self.status,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class Delivery:
    delivery_no: str
    work_id: str
    tray_id: str
    buyer_id: str
    receipt: dict
    round: str
    docking_log: dict
    correction_notice: str = ""
    known_at: str = "original"
    paper_receipt_lost: bool = False

    def as_dict(self) -> dict:
        return {
            "delivery_no": self.delivery_no,
            "work_id": self.work_id,
            "tray_id": self.tray_id,
            "buyer_id": self.buyer_id,
            "receipt": self.receipt,
            "round": self.round,
            "docking_log": self.docking_log,
            "correction_notice": self.correction_notice,
            "known_at": self.known_at,
            "paper_receipt_lost": self.paper_receipt_lost,
        }


@dataclass(frozen=True)
class Correction:
    correction_id: str
    probes: Tuple[str, ...]
    rounds: Tuple[str, ...]
    old_verdict_summary: Dict[str, str]
    new_verdict: str
    source: str
    alert_status: str
    cause: str
    active: bool = False   # composed/issued, but not yet made effective
    round_verdicts: Dict[str, str] = field(default_factory=dict)
    withdrawn_work_ids: Tuple[str, ...] = ()
    affected_delivery_nos: Tuple[str, ...] = ()
    issued_document_tag: str = ""

    def as_dict(self) -> dict:
        return {
            "correction_id": self.correction_id,
            "probes": list(self.probes),
            "rounds": list(self.rounds),
            "old_verdict_summary": dict(self.old_verdict_summary),
            "new_verdict": self.new_verdict,
            "source": self.source,
            "alert_status": self.alert_status,
            "cause": self.cause,
            "active": self.active,
            "round_verdicts": dict(self.round_verdicts),
            "withdrawn_work_ids": list(self.withdrawn_work_ids),
            "affected_delivery_nos": list(self.affected_delivery_nos),
        }


@dataclass
class Work:
    work_id: str
    tray_id: str
    buyer_id: str
    round: str
    status: str
    ticket_id: Optional[str] = None
    withdrawn_reason: str = ""
    delivery_no: Optional[str] = None

    def as_dict(self) -> dict:
        return {
            "work_id": self.work_id,
            "tray_id": self.tray_id,
            "buyer_id": self.buyer_id,
            "round": self.round,
            "status": self.status,
            "ticket_id": self.ticket_id,
            "withdrawn_reason": self.withdrawn_reason,
            "delivery_no": self.delivery_no,
        }


@dataclass
class Tray:
    tray_id: str
    probes: Tuple[str, ...]
    buyer_id: Optional[str] = None
    location: str = "yard"   # yard / dock / out

    def as_dict(self) -> dict:
        return {
            "tray_id": self.tray_id,
            "probes": list(self.probes),
            "buyer_id": self.buyer_id,
            "location": self.location,
        }


@dataclass(frozen=True)
class DeliveryStatus:
    delivery_no: str
    status: str
    tray_id: str
    work_id: str
    receipt: Optional[dict]
    correction_notice: str
    notice_source: str

    def as_dict(self) -> dict:
        return {
            "delivery_no": self.delivery_no,
            "status": self.status,
            "tray_id": self.tray_id,
            "work_id": self.work_id,
            "receipt": self.receipt,
            "correction_notice": self.correction_notice,
            "notice_source": self.notice_source,
        }


# --------------------------------------------------------------------------
# The warehouse
# --------------------------------------------------------------------------
class Warehouse:
    """A warehouse / loading-dock desk with an append-only effective book."""

    def __init__(self, station, warehouse_key: Optional[bytes] = None):
        self.station = station
        self._key = warehouse_key if warehouse_key is not None else uuid.uuid4().bytes
        self._lock = threading.RLock()

        self.trays: Dict[str, Tray] = {}
        self.works: Dict[str, Work] = {}
        self.tickets: Dict[str, Ticket] = {}
        self.effective: List[EffectiveRow] = []
        self._eff_index: Dict[str, EffectiveRow] = {}
        self._target: Dict[Tuple[str, str], str] = {}   # (round, probe) -> verdict
        self.corrections: List[Correction] = []
        self._docs: Dict[str, dict] = {}
        self.deliveries: Dict[str, Delivery] = {}
        self.prep_labels: Dict[str, PrepLabel] = {}
        self._work_labels: Dict[str, List[str]] = {}
        self.receiving_log: List[dict] = []
        self.dock_register: List[dict] = []
        self.shift_book: List[dict] = []
        self.notices: List[dict] = []
        self.deductions: List[dict] = []   # stock pull records (never by notice)
        self._seq = 0
        self._delivery_seq = 0

    # ------------------------------------------------------------ helpers
    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def _next_delivery_no(self) -> str:
        self._delivery_seq += 1
        return f"DH-{self._delivery_seq:05d}"

    def _tray(self, tray_id: str) -> Tray:
        t = self.trays.get(tray_id)
        if t is None:
            raise HandoverError(f"unknown tray {tray_id!r}; register it first")
        return t

    def _find_correction(self, correction_id: str) -> Correction:
        for c in reversed(self.corrections):
            if c.correction_id == correction_id:
                return c
        raise HandoverError(f"unknown correction {correction_id!r}")

    # --------------------------------------------------- T1 registration
    def register_tray(
        self, tray_id: str, probes: Sequence[str], *, buyer_id: Optional[str] = None
    ) -> Tray:
        """Record a new tray in the warehouse shift book (仓管当班簿)."""
        with self._lock:
            if tray_id in self.trays:
                raise HandoverError(f"tray {tray_id!r} already registered")
            tray = Tray(tray_id, tuple(probes), buyer_id)
            self.trays[tray_id] = tray
            self.shift_book.append(
                {
                    "seq": self._next_seq(),
                    "event": "tray-registered",
                    "tray_id": tray_id,
                    "probes": list(probes),
                    "buyer_id": buyer_id,
                }
            )
            return tray

    def scan_by_receiver(
        self, tray_id: str, probe_ids: Sequence[str], round_: str, *, scanned_by: str
    ) -> dict:
        """出库人员扫码登记.  The raw scan is never erased by a correction."""
        with self._lock:
            tray = self._tray(tray_id)
            unknown = [p for p in probe_ids if p not in self.station.registry.probe_ids]
            if unknown:
                raise HandoverError(f"unknown probe(s) on tray: {unknown}")
            if tray.probes and set(probe_ids) != set(tray.probes):
                raise HandoverError(
                    f"scanned probes {sorted(probe_ids)} do not match tray roster "
                    f"{sorted(tray.probes)}"
                )
            entry = {
                "seq": self._next_seq(),
                "kind": "receiver-scan",
                "tray_id": tray_id,
                "probe_ids": list(probe_ids),
                "round": round_,
                "scanned_by": scanned_by,
            }
            self.receiving_log.append(entry)
            return entry

    def _tray_used_in_round(self, tray_id: str, round_: str) -> bool:
        return any(
            w.tray_id == tray_id and w.round == round_ for w in self.works.values()
        )

    def open_work(
        self, tray_id: str, buyer_id: str, round_: str, *, allow_reuse: bool = False
    ) -> Work:
        """Receive a delivery request (受理) at ``queued``.

        A tray already used by a work in the same round is refused unless
        ``allow_reuse`` -- the one-tray-one-round guard that stops the same
        readout being counted twice.
        """
        with self._lock:
            tray = self._tray(tray_id)
            if tray.buyer_id is not None and tray.buyer_id != buyer_id:
                raise HandoverError(
                    f"tray {tray_id!r} belongs to buyer {tray.buyer_id!r}, "
                    f"not {buyer_id!r}"
                )
            if not allow_reuse and self._tray_used_in_round(tray_id, round_):
                raise HandoverError(
                    f"tray {tray_id!r} already used in round {round_!r} "
                    "(one tray, one round -- do not count the same reading twice)"
                )
            ticket = self.station.tray_ticket(tray.probes, round_)
            self.tickets[ticket.ticket_id] = ticket
            work = Work(
                work_id=f"W-{uuid.uuid4().hex[:10]}",
                tray_id=tray_id,
                buyer_id=buyer_id,
                round=round_,
                status=QUEUED,
                ticket_id=ticket.ticket_id,
            )
            self.works[work.work_id] = work
            return work

    # ----------------------------------------------- effective-hold engine
    def _target_for(self, round_: str, probe_id: str) -> str:
        target = LEGACY_PASS
        for c in self.corrections:
            if not c.active or probe_id not in c.probes or round_ not in c.rounds:
                continue
            v = c.round_verdicts.get(round_, c.new_verdict)
            if v == "restore":
                v = LEGACY_PASS
            if v == HOLD:
                target = HOLD
        return target

    def _work_affected(self, work: Work) -> bool:
        tray = self.trays.get(work.tray_id)
        probes = set(tray.probes) if tray else set()
        if work.ticket_id and work.ticket_id in self.tickets:
            tp = self.tickets[work.ticket_id].probe_id
            if tp is not None:
                probes.add(tp)
        return any(
            self._target_for(work.round, p) == HOLD for p in probes
        )

    def _buyer_ok(self, work: Work) -> bool:
        tray = self.trays.get(work.tray_id)
        return tray is None or tray.buyer_id is None or tray.buyer_id == work.buyer_id

    def _recompute(self, correction_id: Optional[str]) -> dict:
        """Re-evaluate the whole effective book against the correction list.

        Appends effective-book rows for changed ``(round, probe)`` targets,
        pushes the live hold set into the station, pulls / reinstates permits,
        recalls in-yard prep labels, and attaches delivery notices.  Reading
        the past is never rewritten: receipts stay verbatim.
        """
        station = self.station
        # First settle every (round, probe) target, then push the live hold set
        # into the station *before* building any ticket, so cached tickets and
        # freshly issued ones agree.
        changed: List[dict] = []
        for round_ in station.rounds:
            for probe_id in station.registry.probe_ids:
                key = (round_, probe_id)
                old = self._target.get(key, LEGACY_PASS)
                new = self._target_for(round_, probe_id)
                if old != new:
                    self._target[key] = new
        holds = {k for k, v in self._target.items() if v == HOLD}
        station.set_effective_holds(holds)

        for round_ in station.rounds:
            for probe_id in station.registry.probe_ids:
                key = (round_, probe_id)
                new = self._target.get(key, LEGACY_PASS)
                prev = self._eff_index.get(f"T-{round_}-{probe_id}")
                if prev is not None and prev.verdict == new:
                    continue
                ticket = station.ticket_for(probe_id, round_)
                self.tickets[ticket.ticket_id] = ticket
                action = EV_HOLD if new == HOLD else EV_RESTORE
                row = EffectiveRow(
                    ticket_id=ticket.ticket_id,
                    probe_id=probe_id,
                    verdict=new,
                    action=action,
                    correction_id=correction_id,
                    round=round_,
                    seq=self._next_seq(),
                )
                self.effective.append(row)
                self._eff_index[ticket.ticket_id] = row
                changed.append(row.as_dict())

        # permits: pull affected queued/waiting, reinstate clean correction-pulls
        withdrawn: List[str] = []
        reinstated: List[str] = []
        for work in self.works.values():
            # keep the work's cached tray ticket consistent with the live book
            if work.status not in (HANDED_OVER, CONFIRMED):
                fresh = station.tray_ticket(
                    self.trays[work.tray_id].probes, work.round
                )
                self.tickets[fresh.ticket_id] = fresh
                work.ticket_id = fresh.ticket_id
            if work.status in (HANDED_OVER, CONFIRMED):
                continue
            if work.status in (QUEUED, WAITING) and self._work_affected(work):
                if work.status == WAITING:
                    self.trays[work.tray_id].location = "yard"
                work.status = WITHDRAWN
                work.withdrawn_reason = WITHDRAW_CORRECTION
                withdrawn.append(work.work_id)
                for lid in self._work_labels.get(work.work_id, []):
                    lab = self.prep_labels[lid]
                    if lab.status == PREP_STUCK:
                        self.prep_labels[lid] = replace(
                            lab,
                            status=PREP_RECALLED,
                            reason=f"correction {correction_id}",
                        )
            elif (
                work.status == WITHDRAWN
                and work.withdrawn_reason == WITHDRAW_CORRECTION
                and not self._work_affected(work)
                and self._buyer_ok(work)
            ):
                work.status = QUEUED
                work.withdrawn_reason = ""
                reinstated.append(work.work_id)

        # deliveries: receipt kept; attach / clear pending notice
        affected_deliveries: List[str] = []
        for no, dv in list(self.deliveries.items()):
            tray = self.trays.get(dv.tray_id)
            probes = set(tray.probes) if tray else set()
            work = self.works.get(dv.work_id)
            if work and work.ticket_id in self.tickets:
                tp = self.tickets[work.ticket_id].probe_id
                if tp is not None:
                    probes.add(tp)
            affected = any(self._target_for(dv.round, p) == HOLD for p in probes)
            if affected:
                if dv.correction_notice != NOTICE_NOTIFIED:
                    self.deliveries[no] = replace(
                        dv,
                        correction_notice=NOTICE_PENDING,
                        known_at=f"notice:{correction_id}",
                    )
                affected_deliveries.append(no)
            elif dv.correction_notice == NOTICE_PENDING:
                self.deliveries[no] = replace(dv, correction_notice="")

        self.notices.append(
            {
                "seq": self._next_seq(),
                "kind": "effective-recompute",
                "correction_id": correction_id,
                "changed_rows": len(changed),
                "withdrawn": list(withdrawn),
                "reinstated": list(reinstated),
                "affected_delivery_nos": affected_deliveries,
            }
        )
        return {
            "changed_rows": changed,
            "withdrawn_work_ids": withdrawn,
            "reinstated_work_ids": reinstated,
            "affected_delivery_nos": affected_deliveries,
        }

    # ---------------------------------------------- T2 compose / effective
    def compose_correction(
        self,
        probes: Sequence[str],
        rounds: Sequence[str],
        *,
        new_verdict: str = HOLD,
        source: str = "metrology-institute",
        alert_status: str = NOTICE_PENDING,
        cause: str = "",
    ) -> Correction:
        """Compose an *issuable* correction from the current evaluations.

        Nothing is made effective here: the document simply records the old
        verdicts, the affected rounds and the independent revision basis.  The
        live curves and the warehouse's already-issued paper slip are treated
        as two separate facts (not one automatic operation).
        """
        with self._lock:
            old: Dict[str, str] = {}
            for r in rounds:
                for p in probes:
                    old[f"{r}:{p}"] = self._target.get((r, p), LEGACY_PASS)
            corr = Correction(
                correction_id=f"C-{uuid.uuid4().hex[:8]}",
                probes=tuple(probes),
                rounds=tuple(rounds),
                old_verdict_summary=old,
                new_verdict=new_verdict,
                source=source,
                alert_status=alert_status,
                cause=cause,
                active=False,
            )
            self.corrections.append(corr)
            return corr

    def apply_correction(self, correction: Correction) -> dict:
        """Make a composed correction effective, atomically.

        Immediately pulls still-waiting permits for affected trays, recalls
        in-yard prep labels, appends the correction tickets to the effective
        book, and attaches a pending-notification to any already-delivered
        tray while keeping its receipt byte-for-byte.  Stock is *not*
        re-deducted.
        """
        with self._lock:
            if not any(
                c.correction_id == correction.correction_id for c in self.corrections
            ):
                self.corrections.append(correction)
            # mark it effective (append-only: only the active flag flips)
            self._replace_correction(replace(correction, active=True))
            result = self._recompute(correction.correction_id)
            # record the affected deliveries on the published correction
            self._replace_correction(
                replace(
                    correction,
                    active=True,
                    withdrawn_work_ids=tuple(result["withdrawn_work_ids"]),
                    affected_delivery_nos=tuple(result["affected_delivery_nos"]),
                )
            )
            return result

    def move_correction_scope(
        self,
        correction_id: str,
        *,
        new_rounds: Sequence[str],
        round_verdicts: Optional[Dict[str, str]] = None,
    ) -> Correction:
        """Move a correction's scope to other round(s) and re-evaluate.

        Works whose old-round permit was pulled and which become clean are
        reinstated; works in the newly-targeted round lose their permit.
        """
        with self._lock:
            base = self._find_correction(correction_id)
            updated = replace(
                base,
                rounds=tuple(new_rounds),
                round_verdicts=dict(round_verdicts or base.round_verdicts),
            )
            self._replace_correction(updated)
            self._recompute(correction_id)
            return updated

    def restore_correction(self, correction_id: str) -> Correction:
        """Restore a correction's work ticket to its pre-correction footing.

        Every hold it imposed is superseded by a ``restore`` row carrying the
        legacy verdict; pulled permits are reinstated.  Recorded deliveries
        are not altered (history stays append-only).
        """
        with self._lock:
            base = self._find_correction(correction_id)
            updated = replace(base, active=False)
            self._replace_correction(updated)
            self._recompute(correction_id)
            return updated

    def _replace_correction(self, updated: Correction) -> None:
        for i in range(len(self.corrections) - 1, -1, -1):
            if self.corrections[i].correction_id == updated.correction_id:
                self.corrections[i] = updated
                return
        self.corrections.append(updated)

    # ------------------------------------------------ T3 controlled route
    def _window_operations(self, work: Work) -> None:
        """Shared window ops (scan + shift-book note).  Lock already held."""
        tray = self.trays[work.tray_id]
        self.receiving_log.append(
            {
                "seq": self._next_seq(),
                "kind": "window-scan",
                "tray_id": work.tray_id,
                "probe_ids": list(tray.probes),
                "round": work.round,
                "scanned_by": "receiver@window",
            }
        )
        self.shift_book.append(
            {
                "seq": self._next_seq(),
                "event": "work-to-window",
                "work_id": work.work_id,
                "tray_id": work.tray_id,
                "round": work.round,
            }
        )

    def _require_window_clean(self, work: Work) -> None:
        if work.status == WITHDRAWN:
            raise HandoverError(f"work {work.work_id} permit withdrawn")
        if self._work_affected(work):
            raise HandoverError(
                f"work {work.work_id} is affected by an effective correction"
            )
        if not self._buyer_ok(work):
            raise HandoverError(
                f"buyer {work.buyer_id!r} does not own tray {work.tray_id!r}"
            )

    def call_to_window(self, work: Work) -> Work:
        """The window calls this number: the tray moves to ``waiting``.

        Before this, the work is only *queued*; only a called number may be
        picked (领托).  A correction-effective while the work is queued pulls
        it straight to ``withdrawn``; a called (``waiting``) work is likewise
        pulled.  In neither case may the buyer's later signature revive it.
        """
        with self._lock:
            if work.status != QUEUED:
                raise HandoverError(
                    f"work {work.work_id} is {work.status}; only queued works "
                    "can be called to the window"
                )
            self._require_window_clean(work)
            work.status = WAITING
            self.trays[work.tray_id].location = "dock"
            self._window_operations(work)
            return work

    def controlled_delivery(
        self,
        work: Work,
        *,
        buyer_signature: str,
        signed_at: str,
        operator: str,
        receipt_ref: str = "",
    ) -> str:
        """Controlled sequence: called-to-window + label + hand-over in one lock.

        The work must already have been called to the window
        (:meth:`call_to_window`) -- "窗口排到这一号才领托".  The effective book
        is re-checked at the instant of hand-over, so a correction cannot slip
        between "window is clear" and "handed over"; a held work is refused
        outright even if the window called its number.
        """
        with self._lock:
            if work.status == WITHDRAWN:
                raise HandoverError(
                    f"work {work.work_id} permit withdrawn; cannot dispatch"
                )
            if work.status != WAITING:
                raise HandoverError(
                    f"work {work.work_id} is {work.status}; the window must call "
                    "this number first"
                )
            self._require_window_clean(work)
            label = self._issue_label(work, route=ROUTE_CONTROLLED)
            if self._work_affected(work):   # invariant guard
                raise HandoverError("effective hold landed before hand-over")
            return self._settle_locked(
                work,
                buyer_signature=buyer_signature,
                signed_at=signed_at,
                operator=operator,
                receipt_ref=receipt_ref,
                route=ROUTE_CONTROLLED,
                label_id=label.label_id,
            )

    # ------------------------------------------------ T4 advisory route
    def make_prep_label(self, work: Work) -> PrepLabel:
        """Counter sticks a *removable* prep label.

        Deliberately **not** gated by correction state: the counter may stick
        one on an already-affected tray so it can be recalled.  A prep label
        never authorises loading.
        """
        with self._lock:
            if work.status not in (QUEUED, WAITING):
                raise HandoverError(f"work {work.work_id} is {work.status}")
            status, reason = PREP_STUCK, ""
            if self._work_affected(work) or not self._buyer_ok(work):
                status = PREP_RECALLED
                reason = "effective hold / buyer mismatch at sticking time"
            label = PrepLabel(
                label_id=f"PL-{uuid.uuid4().hex[:8]}",
                work_id=work.work_id,
                tray_id=work.tray_id,
                round=work.round,
                status=status,
                reason=reason,
            )
            self.prep_labels[label.label_id] = label
            self._work_labels.setdefault(work.work_id, []).append(label.label_id)
            self.shift_book.append(
                {
                    "seq": self._next_seq(),
                    "event": "prep-label-stuck",
                    "work_id": work.work_id,
                    "tray_id": work.tray_id,
                    "label_id": label.label_id,
                    "status": status,
                }
            )
            return label

    def _issue_label(self, work: Work, *, route: str) -> PrepLabel:
        label = PrepLabel(
            label_id=f"PL-{uuid.uuid4().hex[:8]}",
            work_id=work.work_id,
            tray_id=work.tray_id,
            round=work.round,
            status=PREP_STUCK,
        )
        self.prep_labels[label.label_id] = label
        self._work_labels.setdefault(work.work_id, []).append(label.label_id)
        self.shift_book.append(
            {
                "seq": self._next_seq(),
                "event": "label-issued",
                "work_id": work.work_id,
                "label_id": label.label_id,
                "route": route,
            }
        )
        return label

    def recall_prep_label(self, label_id: str, *, reason: str = "") -> PrepLabel:
        with self._lock:
            label = self.prep_labels.get(label_id)
            if label is None:
                raise HandoverError(f"unknown prep label {label_id!r}")
            if label.status == PREP_CLEARED:
                raise HandoverError("cannot recall an already-cleared label")
            label = replace(label, status=PREP_RECALLED, reason=reason or "recalled")
            self.prep_labels[label_id] = label
            return label

    def gate_check(self, label_id: str) -> PrepLabel:
        """Clerk verifies one label as the truck nears the gate.

        Rejects whenever the work is held / withdrawn or the tray has an
        effective hold -- regardless of any recall receipt.  Only a clean work
        with a still-stuck label is cleared for loading.
        """
        with self._lock:
            label = self.prep_labels.get(label_id)
            if label is None:
                raise HandoverError(f"unknown prep label {label_id!r}")
            work = self.works.get(label.work_id)
            if work is None:
                raise HandoverError(f"label {label_id!r} has no live work")
            if work.status == WITHDRAWN:
                status, reason = PREP_REJECTED, "permit withdrawn"
            elif self._work_affected(work) or not self._buyer_ok(work):
                status, reason = PREP_REJECTED, "effective hold on tray probe"
            elif label.status == PREP_RECALLED:
                # recall receipt may be late, but a clean work can simply be
                # re-verified; a held work was already rejected above.
                status, reason = PREP_CLEARED, ""
            else:
                status, reason = PREP_CLEARED, ""
            label = replace(label, status=status, reason=reason)
            self.prep_labels[label_id] = label
            self.shift_book.append(
                {
                    "seq": self._next_seq(),
                    "event": "gate-check",
                    "label_id": label_id,
                    "status": status,
                    "reason": reason,
                }
            )
            return label

    def _label_clears(self, work: Work) -> bool:
        for lid in self._work_labels.get(work.work_id, []):
            label = self.prep_labels[lid]
            if label.status == PREP_CLEARED and not self._work_affected(work):
                return True
        return False

    def advisory_delivery(
        self,
        work: Work,
        *,
        buyer_signature: str,
        signed_at: str,
        operator: str,
        receipt_ref: str = "",
    ) -> str:
        """Revocable route: a cleared prep label is required and the window is
        re-checked immediately before hand-over.  A delayed / re-arriving
        recall receipt cannot reopen a held tray: the effective-hold test
        short-circuits.
        """
        with self._lock:
            if work.status not in (QUEUED, WAITING):
                raise HandoverError(f"work {work.work_id} is {work.status}")
            self._require_window_clean(work)
            if not self._label_clears(work):
                raise HandoverError("no cleared prep label at the gate; refuse to load")
            if work.status == QUEUED:
                self.call_to_window(work)
            if self._work_affected(work):   # invariant guard
                raise HandoverError("effective hold appeared before hand-over")
            return self._settle_locked(
                work,
                buyer_signature=buyer_signature,
                signed_at=signed_at,
                operator=operator,
                receipt_ref=receipt_ref,
                route=ROUTE_ADVISORY,
                label_id=None,
            )

    # ---------------------------------------------- T5 the hand-over promise
    def settle_handover(
        self,
        work: Work,
        *,
        buyer_signature: str,
        signed_at: str,
        operator: str,
        receipt_ref: str = "",
    ) -> str:
        """Actual confirmation: the buyer signs; the warehouse digests every
        correction effective *by this instant* and records the docking log.

        The buyer's signature is the moment the hand-over happens; the
        delivery number is the promise that pinpoints it.  Pulling inventory
        is role-separated -- the buyer must sign.
        """
        with self._lock:
            if not buyer_signature:
                raise HandoverError(
                    "buyer signature required; the clerk cannot close a hand-over alone"
                )
            if work.status == WITHDRAWN:
                raise HandoverError(
                    f"work {work.work_id} permit withdrawn; buyer confirmation "
                    "cannot reach the old pass ticket"
                )
            if work.status in (HANDED_OVER, CONFIRMED):
                raise HandoverError("already handed over")
            if self._work_affected(work):
                raise HandoverError(
                    "an effective hold covers this tray at signing time; refuse to confirm"
                )
            if not self._buyer_ok(work):
                raise HandoverError("buyer mismatch")
            return self._settle_locked(
                work,
                buyer_signature=buyer_signature,
                signed_at=signed_at,
                operator=operator,
                receipt_ref=receipt_ref,
                route="separate",
                label_id=None,
            )

    hand_over = settle_handover

    def _settle_locked(
        self,
        work: Work,
        *,
        buyer_signature: str,
        signed_at: str,
        operator: str,
        receipt_ref: str,
        route: str,
        label_id: Optional[str],
    ) -> str:
        work.status = CONFIRMED
        tray = self.trays[work.tray_id]
        receipt = {
            "work_id": work.work_id,
            "tray_id": work.tray_id,
            "buyer_id": work.buyer_id,
            "buyer_signature": buyer_signature,
            "signed_at": signed_at,
            "operator": operator,
            "receipt_ref": receipt_ref,
            "round": work.round,
            "route": route,
        }
        receipt["wh_tag"] = mac(self._key, receipt)
        no = self._next_delivery_no()
        docking = {
            "seq": self._next_seq(),
            "delivery_no": no,
            "tray_id": work.tray_id,
            "work_id": work.work_id,
            "round": work.round,
            "signed_at": signed_at,
            "operator": operator,
            "route": route,
            "receipt_ref": receipt_ref,
            "probes": list(tray.probes),
        }
        self.dock_register.append(docking)
        delivery = Delivery(
            delivery_no=no,
            work_id=work.work_id,
            tray_id=work.tray_id,
            buyer_id=work.buyer_id,
            receipt=receipt,
            round=work.round,
            docking_log=docking,
        )
        self.deliveries[no] = delivery
        work.delivery_no = no
        work.status = HANDED_OVER
        tray.location = "out"
        # stock pull happens exactly once, at actual hand-over
        self.deductions.append(
            {"delivery_no": no, "work_id": work.work_id, "tray_id": work.tray_id}
        )
        if label_id is not None and label_id in self.prep_labels:
            lab = self.prep_labels[label_id]
            if lab.status == PREP_STUCK:
                self.prep_labels[label_id] = replace(lab, status=PREP_CLEARED)
        self.shift_book.append(
            {
                "seq": self._next_seq(),
                "event": "handed-over",
                "delivery_no": no,
                "work_id": work.work_id,
                "tray_id": work.tray_id,
                "round": work.round,
                "route": route,
            }
        )
        return no

    # -------------------------------------------- T6 administrative permits
    def withdraw_permit(self, work: Work, *, reason: str = "") -> Work:
        """Administratively pull a work's loading permit (e.g. under the
        next-round buyer's proper order).  The tray stays in the warehouse."""
        with self._lock:
            if work.status in (HANDED_OVER, CONFIRMED):
                raise HandoverError("cannot withdraw an already-handed-over work")
            if work.status == WAITING:
                self.trays[work.tray_id].location = "yard"
            work.status = WITHDRAWN
            work.withdrawn_reason = WITHDRAW_ADMIN
            for lid in self._work_labels.get(work.work_id, []):
                lab = self.prep_labels[lid]
                if lab.status == PREP_STUCK:
                    self.prep_labels[lid] = replace(
                        lab, status=PREP_RECALLED, reason=reason or "permit withdrawn"
                    )
            self.shift_book.append(
                {
                    "seq": self._next_seq(),
                    "event": "permit-withdrawn",
                    "work_id": work.work_id,
                    "tray_id": work.tray_id,
                    "reason": reason,
                }
            )
            return work

    def make_restored_work(
        self, withdrawn_work: Work, *, new_round: str, buyer_id: Optional[str] = None
    ) -> Work:
        """Re-issue a fresh work for a buyer whose earlier work was withdrawn.

        ``allow_reuse`` is used because the earlier permit was revoked -- not
        because a reading coincidentally matched.  Stock was never
        re-deducted, so this is a re-permit, not a new deduction.
        """
        with self._lock:
            if withdrawn_work.status != WITHDRAWN:
                raise HandoverError("can only re-issue a withdrawn work")
            buyer = buyer_id or withdrawn_work.buyer_id
            return self.open_work(
                withdrawn_work.tray_id, buyer, new_round, allow_reuse=True
            )

    # ------------------------------------------------ T7 reissue document
    def reissue_correction_report(
        self, correction_id: str, *, readings: Optional[Dict[str, int]] = None
    ) -> Tuple[CalibrationReport, dict]:
        """Compose an *issuable* correction document.

        The affected probe's new raw values are re-attributed through the
        existing session/round binding (the original attribution is kept); the
        document records the independent calibration revision used, the
        affected rounds, and the old / new evaluation of every affected
        ticket.  Unnamed slots keep their raw value and get no conversion.
        """
        with self._lock:
            base = self._find_correction(correction_id)
            station = self.station
            entries: List[dict] = []
            merged_lines: List[dict] = []
            merged_unresolved: List[str] = []
            attribution: Dict[str, dict] = {}
            for round_ in base.rounds:
                run = station.rounds.get(round_)
                if run is None:
                    raise HandoverError(f"no recorded round {round_!r} to re-issue")
                curves = station.curves_with_revision(base.correction_id, base.probes)
                raws_by_slot = dict(readings) if readings is not None else station.live_raws_by_slot(round_)
                rep = station.reissue_report(run, raws_by_slot, curves)
                merged_lines.extend(ln.as_dict() for ln in rep.lines)
                merged_unresolved.extend(rep.unresolved_slots)
                attribution[round_] = {
                    # the original session's signature-verified attribution is
                    # reused unchanged; the correction only changes evaluation.
                    "session_nonce": run.session.nonce,
                    "attribution_complete": run.reconstruction.complete,
                    "probe_slot": {
                        p: station.slot_of_probe(round_, p) for p in base.probes
                    },
                    "evidence_kind": {
                        s: (e.kind if (e := run.reconstruction.evidence.get(s)) else None)
                        for s in run.reconstruction.fixed
                    },
                }
                for probe_id in base.probes:
                    ticket = station.ticket_for(probe_id, round_)
                    self.tickets.setdefault(ticket.ticket_id, ticket)
                    entries.append(
                        {
                            "round": round_,
                            "probe_id": probe_id,
                            "old_verdict": base.old_verdict_summary.get(
                                f"{round_}:{probe_id}", LEGACY_PASS
                            ),
                            "new_verdict": self._target.get(
                                (round_, probe_id), LEGACY_PASS
                            ),
                            "ticket": ticket.as_dict(),
                            "curve_revision": curves[probe_id].revision,
                        }
                    )
            doc = {
                "document": "可发行更正件",
                "correction_id": base.correction_id,
                "source": base.source,
                "cause": base.cause,
                "affected_rounds": list(base.rounds),
                "affected_probes": list(base.probes),
                "independent_revision": f"correction:{base.correction_id}",
                "old_verdict_summary": dict(base.old_verdict_summary),
                "new_verdict": base.new_verdict,
                "alert_status": base.alert_status,
                "round_entries": entries,
                "attribution": attribution,
                "lines": merged_lines,
                "unresolved_slots": merged_unresolved,
            }
            doc["doc_tag"] = mac(self._key, doc)
            self._docs[base.correction_id] = doc
            self._replace_correction(
                replace(base, issued_document_tag=doc["doc_tag"])
            )
            self.notices.append(
                {
                    "seq": self._next_seq(),
                    "kind": "correction-document-issued",
                    "correction_id": base.correction_id,
                    "doc_tag": doc["doc_tag"],
                }
            )
            report = CalibrationReport(
                lines=[ReportLine(**ln) for ln in merged_lines],
                curve_revision=f"correction:{base.correction_id}",
                unresolved_slots=merged_unresolved,
            )
            return report, doc

    def correction_document(self, correction_id: str) -> dict:
        return self._docs[correction_id]

    # -------------------------------------------------- lookup / audit
    def delivery_status(self, delivery_no: str) -> DeliveryStatus:
        dv = self.deliveries.get(delivery_no)
        if dv is None:
            raise HandoverError(f"unknown delivery {delivery_no!r}")
        work = self.works.get(dv.work_id)
        if dv.correction_notice:
            return DeliveryStatus(
                dv.delivery_no, DELIVERY_ACTIVE, dv.tray_id, dv.work_id,
                dv.receipt, dv.correction_notice, "delivery",
            )
        if work is not None and work.status == WITHDRAWN:
            return DeliveryStatus(
                dv.delivery_no, DELIVERY_WITHDRAWN, dv.tray_id, dv.work_id,
                dv.receipt, "", "delivery",
            )
        return DeliveryStatus(
            dv.delivery_no, DELIVERY_ACTIVE, dv.tray_id, dv.work_id,
            dv.receipt, "", "none",
        )

    def locate_tray(self, tray_id: str) -> List[dict]:
        """Find every delivery tied to a tray *from the tray receipt alone*

        (``tray_id`` -> deliveries -> works), so an old delivery state can be
        located even when the original signed page was lost after hand-over.
        """
        found: List[dict] = []
        for no, dv in self.deliveries.items():
            if dv.tray_id != tray_id:
                continue
            st = self.delivery_status(no)
            found.append(
                {
                    "delivery_no": no,
                    "status": st.status,
                    "work_id": dv.work_id,
                    "buyer_id": dv.buyer_id,
                    "round": dv.round,
                    "receipt_present": bool(dv.receipt),
                    "paper_receipt_lost": dv.paper_receipt_lost,
                    "correction_notice": dv.correction_notice,
                    "notice_source": "tray",
                }
            )
        for work in self.works.values():
            if work.tray_id != tray_id or work.status == HANDED_OVER:
                continue
            found.append(
                {
                    "delivery_no": work.delivery_no,
                    "status": work.status,
                    "work_id": work.work_id,
                    "buyer_id": work.buyer_id,
                    "round": work.round,
                    "receipt_present": False,
                    "paper_receipt_lost": False,
                    "correction_notice": "",
                    "notice_source": "tray",
                }
            )
        return found

    def mark_paper_receipt_lost(self, delivery_no: str) -> Delivery:
        """Simulate the *original signed page* being lost after hand-over.

        The warehouse's recorded receipt stays (history is append-only); only
        the paper page flag flips, and ``locate_tray`` still finds the state.
        """
        dv = self.deliveries.get(delivery_no)
        if dv is None:
            raise HandoverError(f"unknown delivery {delivery_no!r}")
        dv = replace(dv, paper_receipt_lost=True)
        self.deliveries[delivery_no] = dv
        return dv

    def tray_location(self, tray_id: str) -> str:
        return self._tray(tray_id).location

    def dock_logs(self) -> List[dict]:
        return list(self.dock_register)

    def receipt_kept(self, delivery_no: str) -> bool:
        dv = self.deliveries.get(delivery_no)
        if dv is None or not dv.receipt:
            return False
        body = {k: v for k, v in dv.receipt.items() if k != "wh_tag"}
        return verify_mac(self._key, body, dv.receipt.get("wh_tag", ""))

    def work_status_counts(self, round_: Optional[str] = None) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for w in self.works.values():
            if round_ is not None and w.round != round_:
                continue
            counts[w.status] = counts.get(w.status, 0) + 1
        return counts

    def notify_customer(self, correction_id: str, *, status: str = NOTICE_NOTIFIED) -> None:
        base = self._find_correction(correction_id)
        for no in base.affected_delivery_nos:
            dv = self.deliveries.get(no)
            if dv is not None:
                self.deliveries[no] = replace(dv, correction_notice=status)
        self.notices.append(
            {
                "seq": self._next_seq(),
                "kind": "customer-notified",
                "correction_id": correction_id,
                "status": status,
                "affected_delivery_nos": list(base.affected_delivery_nos),
            }
        )

    def check_permit(self, work: Work) -> Tuple[bool, str]:
        """Would this work be allowed to load right now?"""
        with self._lock:
            if work.status == WITHDRAWN:
                return False, f"work withdrawn ({work.withdrawn_reason})"
            if work.status in (HANDED_OVER, CONFIRMED):
                return False, f"already {work.status}"
            if self._work_affected(work):
                return False, "effective hold on tray probe"
            if not self._buyer_ok(work):
                return False, "buyer mismatch"
            return True, "ok"
