"""Bridge: anchor a frame qualification in an *actual* probe-station session.

The frame layer (``frame`` / ``lab``) reasons about assemblies and range
evidence.  But the task requires that clamping, **independent probe
slot-recognition**, and calibration happen in a real session on the original
probe bench, and that the resulting *approved clamping relation* is what feeds
the frame-review desk.

This module runs the existing rig session, checks that the frame's probe is
actually the identity recognised at the expected slot (not merely asserted by a
part name), and packages that as an :class:`ApprovedClamp`.  A frame whose
probe was **not** recognised in-session cannot have its clamping relation
approved, and the review desk then refuses to grant any range.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional

from .frame import Assembly
from .rig import Session
from .scenarios import INSERTION_B, run_preplan


@dataclass
class ApprovedClamp:
    """The result of recognising the frame's probe in a live session.

    ``session_ok`` is the *only* thing the review desk trusts: it is true iff
    the session reconstructed completely **and** the identity recognised at
    ``slot`` is exactly the frame's probe.  ``evidence`` is the re-checkable
    proof from the slot reconstruction (supporting beats / exclusions).
    """

    slot: str
    expected_probe: str
    recognized_probe: Optional[str]
    assembly_id: str
    session_ok: bool
    evidence: Dict[str, object]

    def as_dict(self) -> dict:
        return {
            "slot": self.slot,
            "expected_probe": self.expected_probe,
            "recognized_probe": self.recognized_probe,
            "assembly_id": self.assembly_id,
            "session_ok": self.session_ok,
            "evidence": self.evidence,
        }


def approve_clamping_relation(
    assembly: Assembly,
    slot: str = "甲",
    insertion: Optional[Dict[str, str]] = None,
    exercise: str = "FRAME-SESSION",
) -> ApprovedClamp:
    """Run a real probe-station session and approve the clamping relation.

    ``insertion`` is what the technician actually plugged in; if omitted the
    default exercises insertion B (P-A1 seated at 甲).  The frame's own probe
    must be the identity the session recognises at ``slot`` -- otherwise the
    clamping relation is *not* approved (we do not trust a part name alone).
    """
    insertion = insertion or INSERTION_B
    run = run_preplan(insertion, Session.new(), exercise)
    rec = run.reconstruction
    recognized = rec.fixed.get(slot)
    ok = bool(rec.complete) and recognized == assembly.probe.probe_id
    ev = rec.evidence.get(slot)
    return ApprovedClamp(
        slot=slot,
        expected_probe=assembly.probe.probe_id,
        recognized_probe=recognized,
        assembly_id=assembly.assembly_id,
        session_ok=ok,
        evidence=(ev.as_dict() if ev else {"reason": rec.reasons.get(slot, "")}),
    )
