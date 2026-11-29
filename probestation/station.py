"""Metrology station wrapper for the warehouse exercises.

A thin, stateful facade over the certification machinery
(:mod:`probestation.entities`, :mod:`probestation.rig`,
:mod:`probestation.reconstruct`, :mod:`probestation.calibrate`).

It adds *rounds*: each round gets its own fresh :class:`Session` (nonce),
records the fixed parallel schedule, verifies the hand-off log, and keeps the
resulting reconstruction plus the per-slot raw readings.  The same physical
probe registry and rig are reused across rounds; only the session nonce and
the raw readings change.  Consequently a probe may read the *same integer* in
the morning and the afternoon without the two ever being conflated: tickets
and holds are keyed by ``(round, probe)``, never by display value.

The station also carries the live *effective hold* set.  The warehouse pushes
it in whenever a correction re-evaluates the effective book, so ticket
issuance can never hand out an ordinary pass for a tray containing a held
probe in that round -- whatever the stale paper sheet says.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Set, Tuple, TYPE_CHECKING

from .calibrate import (
    CalibrationCurve,
    CalibrationReport,
    SlotReading,
    default_curves,
    issue_report,
)
from .entities import ProbeRegistry
from .plan import preset_beats
from .reconstruct import Reconstruction, ValidBeat, reconstruct
from .rig import SLOT_LABELS, Rig, SamplingLog, Session

if TYPE_CHECKING:  # pragma: no cover
    from .handover import Ticket


@dataclass
class RoundRun:
    """One completed measurement round and its verified reconstruction."""

    round_id: str
    session: Session
    bench_key: bytes
    log: SamplingLog
    valid: List[ValidBeat]
    reconstruction: Reconstruction
    raws_by_slot: Dict[str, int]
    raws_by_probe: Dict[str, int]

    def fixed(self) -> Dict[str, str]:
        return dict(self.reconstruction.fixed)


class Station:
    """A calibration room that runs measurement rounds for the warehouse."""

    def __init__(
        self,
        probe_ids: Sequence[str] = ("P-A1", "P-B2", "P-C3", "P-D4", "P-E5", "P-F6"),
        slots: Sequence[str] = SLOT_LABELS,
    ):
        self.registry = ProbeRegistry(tuple(probe_ids))
        self.registry.start_exercise("WAREHOUSE")
        self.slots = tuple(slots)
        self.rig = Rig(self.registry, self.slots)
        self._inserted = False
        self.rounds: Dict[str, RoundRun] = {}
        self.round_raws: Dict[str, Dict[str, int]] = {}
        self._sessions: Dict[str, Session] = {}
        self._effective_holds: Set[Tuple[str, str]] = set()
        self._pending_raws: Dict[str, Dict[str, int]] = {}
        self.curves = default_curves()

    # ----------------------------------------------------------- rounds
    def new_round(
        self, round_id: str, insertion: Optional[Dict[str, str]] = None
    ) -> Session:
        """Begin a round with a fresh session nonce."""
        if round_id in self._sessions or round_id in self.rounds:
            raise ValueError(f"round {round_id!r} already started")
        if insertion is not None:
            self.rig.insert(insertion)
            self._inserted = True
        elif not self._inserted:
            raise ValueError("first round needs a physical insertion")
        session = Session.new()
        self._sessions[round_id] = session
        self._pending_raws.setdefault(round_id, {})
        return session

    def session(self, round_id: str) -> Session:
        try:
            return self._sessions[round_id]
        except KeyError:
            raise ValueError(f"round {round_id!r} not started")

    def attach_head(self, round_id: str, probe_id: str, raw: int) -> None:
        """Attach the raw value read from a probe's head this round."""
        if probe_id not in self.registry.probe_ids:
            raise ValueError(f"unknown probe {probe_id!r}")
        if round_id not in self._sessions:
            raise ValueError(f"round {round_id!r} not started")
        self._pending_raws.setdefault(round_id, {})[probe_id] = raw

    # Alias used by the correction narrative: the metrology institute accepts
    # a *new probe raw source value* for an already-run round.  This changes
    # the raw reading only; it does not by itself change any ticket verdict.
    accept_new_source_values = attach_head

    def override_curve(
        self, probe_id: str, points, *, revision: str
    ) -> CalibrationCurve:
        """Replace one probe's **live** calibration curve (the room's own).

        This changes how the room converts raw readings *from now on*.  It is
        deliberately a separate operation from the warehouse's already-issued
        paper slip: changing the live curve does **not** by itself flip any
        ticket verdict, and the warehouse must still apply a composed
        correction to make a hold effective (see
        :meth:`Warehouse.apply_correction`).
        """
        if probe_id not in self.curves:
            raise ValueError(f"unknown probe {probe_id!r}")
        curve = CalibrationCurve(probe_id, points, revision=revision)
        self.curves[probe_id] = curve
        return curve

    def complete_round(
        self, round_id: str, missing_per_beat: Optional[Dict[int, Sequence[str]]] = None
    ) -> RoundRun:
        session = self.session(round_id)
        bench = self.rig.make_bench()
        missing_per_beat = missing_per_beat or {}
        log = SamplingLog()
        for beat, call in preset_beats():
            log.add(
                bench.record_beat(
                    beat, call, session, missing_slots=missing_per_beat.get(beat, ())
                )
            )
        vlog = log.verify(session, self.registry, bench.sign_key())
        recon = reconstruct(
            vlog.beats, self.registry.probe_ids, self.slots, vlog.authenticated
        )
        probe_raws = dict(self._pending_raws.get(round_id, {}))
        raws_by_slot: Dict[str, int] = {}
        for slot in self.slots:
            pid = recon.fixed.get(slot)
            if pid is not None and pid in probe_raws:
                raws_by_slot[slot] = probe_raws[pid]
        run = RoundRun(
            round_id=round_id,
            session=session,
            bench_key=bench.sign_key(),
            log=log,
            valid=vlog.beats,
            reconstruction=recon,
            raws_by_slot=raws_by_slot,
            raws_by_probe=probe_raws,
        )
        self.rounds[round_id] = run
        self.round_raws[round_id] = dict(raws_by_slot)
        return run

    def round_report(self, round_id: str) -> CalibrationReport:
        run = self.rounds[round_id]
        readings = [SlotReading(s, run.raws_by_slot[s]) for s in run.raws_by_slot]
        return issue_report(readings, run.reconstruction, self.curves)

    def live_raws_by_slot(self, round_id: str) -> Dict[str, int]:
        run = self.rounds.get(round_id)
        if run is None:
            return {}
        return dict(run.raws_by_slot)

    # --------------------------------------------------- effective holds
    def set_effective_holds(self, holds: Set[Tuple[str, str]]) -> None:
        """Install the authoritative live hold set pushed by the warehouse."""
        self._effective_holds = set(holds)

    def mark_effective_hold(self, probes: Sequence[str], rounds: Sequence[str]) -> None:
        for p in probes:
            for r in rounds:
                self._effective_holds.add((r, p))

    def clear_effective_hold(self, probes: Sequence[str], rounds: Sequence[str]) -> None:
        for p in probes:
            for r in rounds:
                self._effective_holds.discard((r, p))

    def is_effective_hold(self, probe_id: str, round_id: str) -> bool:
        return (round_id, probe_id) in self._effective_holds

    def effective_holds(self) -> Set[Tuple[str, str]]:
        return set(self._effective_holds)

    # -------------------------------------------------------- ticketing
    def _raw(self, probe_id: str, round_id: str) -> Optional[int]:
        raw = self._pending_raws.get(round_id, {}).get(probe_id)
        if raw is None and round_id in self.rounds:
            raw = self.rounds[round_id].raws_by_probe.get(probe_id)
        return raw

    def _verdict(self, probe_id: str, round_id: str) -> str:
        from .handover import HOLD, LEGACY_PASS  # local import (avoid cycle)

        if self.is_effective_hold(probe_id, round_id):
            return HOLD
        return LEGACY_PASS

    def ticket_for(self, probe_id: str, round_id: str) -> "Ticket":
        from .handover import Ticket

        raw = self._raw(probe_id, round_id)
        converted = None
        if raw is not None and probe_id in self.curves:
            converted = self.curves[probe_id].convert(raw)
        return Ticket(
            ticket_id=f"T-{round_id}-{probe_id}",
            probe_id=probe_id,
            verdict=self._verdict(probe_id, round_id),
            curve_revision=self.curves[probe_id].revision,
            round=round_id,
            raw=raw,
            converted=converted,
        )

    def tray_ticket(self, probes: Sequence[str], round_id: str) -> "Ticket":
        """A tray ticket: a hold ticket for the first offending probe, else a
        tray-level pass."""
        from .handover import PASS, Ticket

        for pid in probes:
            if self.is_effective_hold(pid, round_id):
                return self.ticket_for(pid, round_id)
        return Ticket(
            ticket_id=f"T-{round_id}-TRAY-{'-'.join(probes)}",
            probe_id=None,
            verdict=PASS,
            curve_revision=f"tray:{round_id}",
            round=round_id,
        )

    # ------------------------------------------------- reissue / revision
    def curves_with_revision(
        self, correction_id: str, probes: Sequence[str]
    ) -> Dict[str, CalibrationCurve]:
        """The current curves, re-tagged with the correction's own revision for
        the affected probes (points unchanged, so attribution/value basis is
        identical to the original session)."""
        out: Dict[str, CalibrationCurve] = {}
        for pid, curve in self.curves.items():
            if pid in probes:
                out[pid] = CalibrationCurve(
                    pid, curve.points, revision=f"correction:{correction_id}"
                )
            else:
                out[pid] = curve
        return out

    def reissue_report(
        self,
        run: RoundRun,
        raws_by_slot: Dict[str, int],
        curves: Dict[str, CalibrationCurve],
    ) -> CalibrationReport:
        return issue_report(
            [SlotReading(s, raws_by_slot[s]) for s in raws_by_slot],
            run.reconstruction,
            curves,
        )

    def slot_of_probe(self, round_id: str, probe_id: str) -> Optional[str]:
        run = self.rounds.get(round_id)
        if run is None:
            return None
        for s, p in run.reconstruction.fixed.items():
            if p == probe_id:
                return s
        return None
