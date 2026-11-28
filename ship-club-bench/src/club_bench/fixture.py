"""Trusted fixture: the only source of signed physical observations.

A receipt binds one challenge nonce, one mounting token, actual attitude,
sensor direction, and both side readings into a single atomic identity
observation.  A bench can verify the signature, but cannot combine an old left
ruler with a new right ruler: the signature would no longer cover the same
atom.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from fractions import Fraction
from typing import Iterable

from .geometry import Hydrostatics, hydrostatics
from .loading import LoadingPlan
from .model import Assembly
from .rationals import frac, frac_json


KNOWN_DIRECTIONS = ("forward-key", "reverse-key")
# Per-channel calibrated maximum absolute comparison tolerance.
DEFAULT_TOLERANCE = {
    "immersed_volume": "0",
    "left_draft": "1/100",
    "right_draft": "1/100",
    "torque": "1/100",
}
CHECK_TOLERANCE = {
    "waterline": "1/100",
    "heel_moment": "1/100",
    "gm": "1/100",
}


def canonical_json(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def sign_payload(key: bytes, payload: dict) -> dict:
    body = {k: v for k, v in payload.items() if k != "signature"}
    signature = hmac.new(key, canonical_json(body), hashlib.sha256).hexdigest()
    return {**body, "signature": signature}


def verify_signature(key: bytes, receipt: dict) -> bool:
    expected = sign_payload(key, receipt)["signature"]
    return hmac.compare_digest(expected, receipt["signature"])


@dataclass(frozen=True)
class Mount:
    mount_id: str
    assembly_id: str
    socket_direction: str
    sensor_direction: str


class Fixture:
    """Stateful stand-in for physical clamps, rulers, and torque cells."""

    def __init__(
        self,
        fixture_id: str,
        key: bytes,
        catalog: dict[str, Assembly],
        tolerance: dict[str, str] | None = None,
    ):
        self.fixture_id = fixture_id
        self._key = key
        self._catalog = catalog
        self.tolerance = dict(tolerance or DEFAULT_TOLERANCE)
        self._sessions: dict[str, dict] = {}
        self._mounts: dict[str, Mount] = {}

    @property
    def key(self) -> bytes:
        return self._key

    def begin_session(self, session_id: str, challenge: dict) -> dict:
        if session_id in self._sessions:
            raise ValueError(f"session {session_id!r} already exists")
        record = {
            "session_id": session_id,
            "challenge_id": challenge["challenge_id"],
            "attitudes": [
                (frac(a[0]), frac(a[1])) for a in challenge["attitudes"]
            ],
            "nonce_counter": 0,
        }
        self._sessions[session_id] = record
        return {
            "session_id": session_id,
            "challenge_id": challenge["challenge_id"],
            "attitudes": [[frac_json(r), frac_json(run)] for r, run in record["attitudes"]],
            "tolerance": dict(self.tolerance),
            "fixture_id": self.fixture_id,
        }

    def mount(
        self,
        session_id: str,
        mount_id: str,
        assembly_id: str,
        socket_direction: str = "forward-key",
        sensor_direction: str = "forward-key",
    ) -> str:
        if session_id not in self._sessions:
            raise ValueError("unknown session")
        if assembly_id not in self._catalog:
            raise ValueError("unknown assembly")
        if socket_direction not in KNOWN_DIRECTIONS:
            raise ValueError("illegal socket direction")
        if sensor_direction not in KNOWN_DIRECTIONS:
            raise ValueError("illegal sensor direction")
        if any(record.mount_id == mount_id for record in self._mounts.values()):
            raise ValueError("mount_id already represents a physical clamping")
        token = f"mount-token:{session_id}:{mount_id}".encode("utf-8").hex()
        self._mounts[token] = Mount(
            mount_id=mount_id,
            assembly_id=assembly_id,
            socket_direction=socket_direction,
            sensor_direction=sensor_direction,
        )
        return token

    def _resolve(self, session_id: str, mount_token: str) -> tuple[dict, Mount, Assembly]:
        if session_id not in self._sessions:
            raise ValueError("unknown session")
        mount = self._mounts.get(mount_token)
        if mount is None:
            raise ValueError("unknown or reused mount token")
        assembly = self._catalog[mount.assembly_id]
        return self._sessions[session_id], mount, assembly

    def _next_nonce(self, session: dict) -> str:
        session["nonce_counter"] += 1
        return f"{session['session_id']}:n{session['nonce_counter']:03d}"

    @staticmethod
    def _readings(h: Hydrostatics, mount: Mount) -> dict[str, str]:
        if mount.sensor_direction == "reverse-key":
            oriented = {
                "immersed_volume": h.immersed_count,
                # A directional sensor inserted backwards exchanges the rulers.
                "left_draft": h.right_draft,
                "right_draft": h.left_draft,
                "torque": -h.torque,
            }
        else:
            oriented = {
                "immersed_volume": h.immersed_count,
                "left_draft": h.left_draft,
                "right_draft": h.right_draft,
                "torque": h.torque,
            }
        return {channel: frac_json(value) for channel, value in oriented.items()}

    def observe(
        self, session_id: str, mount_token: str, attitude_index: int
    ) -> dict:
        session, mount, assembly = self._resolve(session_id, mount_token)
        if not 0 <= attitude_index < len(session["attitudes"]):
            raise ValueError("attitude is not part of this session's challenge")
        slope = session["attitudes"][attitude_index]
        h = hydrostatics(assembly, slope)
        readings = self._readings(h, mount)
        payload = {
            "receipt_type": "identity_observation",
            "fixture_id": self.fixture_id,
            "session_id": session_id,
            "challenge_id": session["challenge_id"],
            "nonce": self._next_nonce(session),
            "mount_id": mount.mount_id,
            "socket_direction": mount.socket_direction,
            "sensor_direction": mount.sensor_direction,
            "attitude_index": attitude_index,
            "actual_attitude": [frac_json(slope[0]), frac_json(slope[1])],
            "readings": readings,
        }
        return sign_payload(self._key, payload)

    def observe_suite(
        self, session_id: str, mount_token: str
    ) -> list[dict]:
        count = len(self._sessions[session_id]["attitudes"])
        return [
            self.observe(session_id, mount_token, i) for i in range(count)
        ]

    def reference_observation(
        self,
        reference_session_id: str,
        challenge: dict,
        mount_id: str,
        assembly_id: str,
        sensor_direction: str = "forward-key",
    ) -> list[dict]:
        """Pre-event batch capture for one catalog assembly."""
        self.begin_session(reference_session_id, challenge)
        token = self.mount(
            reference_session_id,
            mount_id,
            assembly_id,
            socket_direction="forward-key",
            sensor_direction=sensor_direction,
        )
        return self.observe_suite(reference_session_id, token)

    def _loaded_hydrostatics(
        self, assembly: Assembly, plan: LoadingPlan, slope: tuple[Fraction, Fraction]
    ) -> Hydrostatics:
        # Represent cargo and optional trim as one exact extra gravity point.
        total_mass = plan.extra_mass
        x = plan.extra_x_moment / total_mass if total_mass else Fraction(0)
        z = plan.extra_z_moment / total_mass if total_mass else Fraction(0)
        return hydrostatics(
            assembly,
            slope,
            extra_mass=total_mass,
            cargo_x=x,
            cargo_z=z,
        )

    def evaluate_plan(
        self,
        session_id: str,
        plan: LoadingPlan,
        candidate_ids: Iterable[str],
        allowed_waterline: str,
        heel_limit: str = "1/40",
    ) -> dict:
        if session_id not in self._sessions:
            raise ValueError("unknown session")
        session = self._sessions[session_id]
        allowed = frac(allowed_waterline)
        heel_limit = frac(heel_limit)
        results = {}
        all_pass = True
        for assembly_id in candidate_ids:
            assembly = self._catalog[assembly_id]
            upright = self._loaded_hydrostatics(
                assembly, plan, (Fraction(0), Fraction(1))
            )
            checks = {
                "waterline": {
                    "value": frac_json(upright.waterline),
                    "limit": frac_json(allowed),
                    "pass": upright.waterline <= allowed + frac(CHECK_TOLERANCE["waterline"]),
                }
            }
            if upright.gm is None:  # pragma: no cover - guarded by slope above
                raise RuntimeError("upright hydrostatics must return GM")
            checks["gm"] = {
                "value": frac_json(upright.gm),
                "limit": "0",
                "pass": upright.gm > -frac(CHECK_TOLERANCE["gm"]),
            }
            # First-order small-angle heel estimate from the exact net moment.
            heel_estimate = (
                upright.torque
                / (assembly.dry_mass + plan.extra_mass)
                / max(upright.gm, Fraction(1, 1000))
            )
            checks["heel_moment"] = {
                "value": frac_json(upright.torque),
                "estimated_heel": frac_json(heel_estimate),
                "limit": frac_json(heel_limit),
                "pass": abs(heel_estimate)
                <= heel_limit + frac(CHECK_TOLERANCE["heel_moment"]),
            }
            assembly_pass = all(item["pass"] for item in checks.values())
            results[assembly_id] = {"pass": assembly_pass, "checks": checks}
            all_pass = all_pass and assembly_pass

        payload = {
            "receipt_type": "plan_evaluation",
            "fixture_id": self.fixture_id,
            "session_id": session_id,
            "challenge_id": session["challenge_id"],
            "nonce": self._next_nonce(session),
            "plan": plan.as_json(),
            "candidate_ids": tuple(candidate_ids),
            "allowed_waterline": frac_json(allowed),
            "results": results,
            "robust": all_pass,
        }
        return sign_payload(self._key, payload)

    def verify_launch(
        self, session_id: str, mount_token: str, plan: LoadingPlan
    ) -> dict:
        session, mount, assembly = self._resolve(session_id, mount_token)
        h = self._loaded_hydrostatics(assembly, plan, (Fraction(0), Fraction(1)))
        payload = {
            "receipt_type": "launch_verification",
            "fixture_id": self.fixture_id,
            "session_id": session_id,
            "challenge_id": session["challenge_id"],
            "nonce": self._next_nonce(session),
            "mount_id": mount.mount_id,
            "assembly_id": mount.assembly_id,
            "plan": plan.as_json(),
            "readings": {
                "waterline": frac_json(h.waterline),
                "immersed_volume": frac_json(h.immersed_count),
                "left_draft": frac_json(h.left_draft),
                "right_draft": frac_json(h.right_draft),
                "torque": frac_json(h.torque),
                "gm": None if h.gm is None else frac_json(h.gm),
            },
        }
        return sign_payload(self._key, payload)
