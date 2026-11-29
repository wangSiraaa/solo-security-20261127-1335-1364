"""Remote inspection artifacts for touring exhibition halls.

This module layers a *proof-of-display* workflow on top of the studio's
import -> lock -> readback pipeline.  The studio owns the "subtitle room"
side: it can import a pack, lock the one actual show layout, and read the
true emitted grid back.  The inspection office never trusts that readback as
evidence of what an audience saw; it only uses it to build the *commission*
(this round's pocket acceptance sheet) and to re-validate that commission
before it can be signed.

The cast of independent actors:

* ``InspectionOffice`` - the piece that issues the pocket acceptance sheet and
  decides whether a return slip (回单) can be signed.
* ``ReadHead``         - a simulated on-site sensor.  It captures the display
  as it physically appears (including any short-lived visible marker) and signs
  the capture with a device-only secret.  The office must verify that signature;
  a matrix pulled out of the studio's own ``read_canvas`` interface is not
  accepted as on-site observation.
* hall devices, custody segments, signing authority and checking permission -
  all registered independently of the pack, per hall.

Guarantees this module makes concrete:

1. A cell-for-cell identical picture from a previous round can never sign a
   new round.  The round nonce, the two-beat validity window and the device
   sampling credential are bound together; the picture alone is not identity.
2. A plan is invalidated when the actually emitted picture stops matching the
   commission: protected glyphs becoming substitutes, the real ink filling the
   approved margin, or any other change to the free region.
3. The visible option embeds this round's identity into a short-lived marker
   confined to approved side columns; it never occludes a protected glyph and
   does not need a continuous custody chain.
4. The hidden option keeps the picture untouched and proves the round from an
   independent per-hall/per-round sampling credential plus a currently
   witnessed custody segment.
5. Missing local evidence yields "under inspection" (欠查), never a pass.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
from typing import Any, Iterable, Sequence

from .canonical import canonical_bytes, canonical_hash
from .errors import StudioError
from .studio import FontStudio


class InspectionError(StudioError):
    """Malformed inspection configuration or request."""


PASSED = "passed"
UNDER_INSPECTION = "under_inspection"


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def _cells_set(cells: Iterable[Sequence[int]]) -> set[tuple[int, int]]:
    return {(int(x), int(y)) for x, y in cells}


def _matrix_filled(matrix: Sequence[Sequence[int]]) -> set[tuple[int, int]]:
    out: set[tuple[int, int]] = set()
    for y, row in enumerate(matrix):
        for x, value in enumerate(row):
            if value:
                out.add((x, y))
    return out


def _credential(secret: str, payload: dict[str, Any]) -> str:
    return hmac.new(
        secret.encode("utf-8"), canonical_bytes(payload), hashlib.sha256
    ).hexdigest()


def compute_marker(nonce: str, margin_columns: Sequence[int], height: int) -> list[list[int]]:
    """Deterministic short-lived marker that fits entirely inside the margin.

    The marker carries this round's identity (derived from ``nonce``) and is
    confined to the approved side columns.  A beacon is always present so the
    marker is never empty and can always be checked by an on-site inspector.
    """

    columns = [int(c) for c in margin_columns]
    if not columns or height <= 0:
        return []
    digest = hashlib.sha256(("inspect-marker:" + nonce).encode("utf-8")).digest()
    bits: list[int] = []
    for byte in digest:
        for shift in range(8):
            bits.append((byte >> shift) & 1)

    marker: dict[tuple[int, int], int] = {}
    index = 0
    for y in range(height):
        column = columns[y % len(columns)]
        if bits[index % len(bits)]:
            marker[(column, y)] = 1
        index += 1
    # Always keep a visible, checkable beacon inside the margin.
    marker[(columns[0], 0)] = 1
    marker[(columns[-1], height - 1)] = 1
    return sorted([[x, y] for (x, y) in marker])


def _nonmargin_equal(
    actual: Sequence[Sequence[int]],
    expected: Sequence[Sequence[int]],
    exclude_columns: set[int],
) -> bool:
    if len(actual) != len(expected):
        return False
    for y in range(len(actual)):
        if len(actual[y]) != len(expected[y]):
            return False
        for x in range(len(actual[y])):
            if x in exclude_columns:
                continue
            if actual[y][x] != expected[y][x]:
                return False
    return True


# --------------------------------------------------------------------------
# on-site read head (a separate actor / process)
# --------------------------------------------------------------------------

class ReadHead:
    """Simulated on-site sensor bound to one touring-organization device.

    The read head is the only actor allowed to produce "what was on screen"
    evidence.  It captures a display matrix handed to it by the show and signs
    the capture with its private secret; the office verifies that signature
    against the independently registered device.
    """

    def __init__(self, device_id: str, secret: str):
        self.device_id = device_id
        self.secret = secret

    def capture(
        self,
        display: Sequence[Sequence[int]],
        *,
        hall_id: str,
        round_nonce: str,
        beat: int,
    ) -> dict[str, Any]:
        picture = [list(row) for row in display]
        picture_hash = canonical_hash(picture)
        payload = {
            "device_id": self.device_id,
            "hall_id": hall_id,
            "round_nonce": round_nonce,
            "beat": int(beat),
            "picture_hash": picture_hash,
        }
        return {
            "kind": "onsite_read",
            "device_id": self.device_id,
            "hall_id": hall_id,
            "round_nonce": round_nonce,
            "beat": int(beat),
            "picture": picture,
            "picture_hash": picture_hash,
            "credential": _credential(self.secret, payload),
        }


# --------------------------------------------------------------------------
# inspection office
# --------------------------------------------------------------------------

class InspectionOffice:
    """Issue pocket acceptance sheets and adjudicate return slips per hall."""

    def __init__(self, studio: FontStudio, store_dir: str | Path | None = None):
        self.studio = studio
        if store_dir is not None:
            base: Path | None = Path(store_dir)
        elif studio.store_dir is not None:
            base = Path(studio.store_dir) / "inspection"
        else:
            base = None
        self.store_dir = base
        if self.store_dir is not None:
            self.store_dir.mkdir(parents=True, exist_ok=True)
        self._state: dict[str, Any] = self._empty_state()
        self._refresh()

    # ---------- persistence ----------

    @staticmethod
    def _empty_state() -> dict[str, Any]:
        return {
            "counter": 0,
            "halls": {},
            "devices": {},
            "custody": {},
            "signers": {},
            "checkers": {},
            "rounds": {},
            "plans": {},
            "receipts": {},
        }

    def _state_path(self) -> Path | None:
        if self.store_dir is None:
            return None
        return self.store_dir / "state.json"

    def _refresh(self) -> None:
        path = self._state_path()
        if path is not None and path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                loaded = {}
            state = self._empty_state()
            state.update(loaded)
            self._state = state

    def _save(self) -> None:
        path = self._state_path()
        if path is None:
            return
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(self._state, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        tmp.replace(path)

    # ---------- independent registration ----------

    def register_hall(
        self,
        hall_id: str,
        *,
        approved_margin_columns: Sequence[int] = (),
        allow_visible_marker: bool = True,
        allow_hidden: bool = True,
        require_marker_observation: bool = True,
    ) -> dict[str, Any]:
        self._refresh()
        record = {
            "hall_id": hall_id,
            "approved_margin_columns": [int(c) for c in approved_margin_columns],
            "allow_visible_marker": bool(allow_visible_marker),
            "allow_hidden": bool(allow_hidden),
            "require_marker_observation": bool(require_marker_observation),
        }
        self._state["halls"][hall_id] = record
        self._save()
        return record

    def register_device(
        self, device_id: str, secret: str, halls: Iterable[str] = ()
    ) -> dict[str, Any]:
        self._refresh()
        record = {"device_id": device_id, "secret": secret, "halls": sorted(set(halls))}
        self._state["devices"][device_id] = record
        self._save()
        return {"device_id": device_id, "halls": record["halls"]}

    def set_custody(self, device_id: str, segments: Sequence[dict[str, Any]]) -> None:
        self._refresh()
        normalized = [
            {
                "hall_id": seg["hall_id"],
                "start_beat": int(seg["start_beat"]),
                "end_beat": int(seg["end_beat"]),
                "witnessed": bool(seg.get("witnessed", False)),
            }
            for seg in segments
        ]
        self._state["custody"][device_id] = normalized
        self._save()

    def grant_signer(self, hall_id: str, who: str) -> None:
        self._refresh()
        self._state["signers"].setdefault(hall_id, [])
        if who not in self._state["signers"][hall_id]:
            self._state["signers"][hall_id].append(who)
        self._save()

    def revoke_signer(self, hall_id: str, who: str) -> None:
        self._refresh()
        current = self._state["signers"].get(hall_id, [])
        self._state["signers"][hall_id] = [w for w in current if w != who]
        self._save()

    def grant_checker(self, hall_id: str, who: str) -> None:
        self._refresh()
        self._state["checkers"].setdefault(hall_id, [])
        if who not in self._state["checkers"][hall_id]:
            self._state["checkers"][hall_id].append(who)
        self._save()

    def authority(self, hall_id: str) -> list[str]:
        self._refresh()
        return list(self._state["signers"].get(hall_id, []))

    # ---------- commission: the pocket acceptance sheet ----------

    def _next_nonce(self, hall_id: str, lock_id: str) -> str:
        counter = int(self._state.get("counter", 0)) + 1
        self._state["counter"] = counter
        digest = canonical_hash({"n": counter, "hall": hall_id, "lock": lock_id})[:12]
        return f"nonce-{counter}-{digest}"

    @staticmethod
    def _protected_columns(lock: dict[str, Any], protected_chars: Sequence[str]) -> list[int]:
        """Columns actually inked by the protected glyphs in the emitted picture.

        Using the real ink footprint (not the advance box, which includes the
        trailing inter-glyph gap) keeps a legitimately free side column
        available for the short-lived marker without ever covering a protected
        stroke.
        """

        wanted = set(protected_chars)
        picture = (lock.get("canvas") or {}).get("matrix") or []
        height = len(picture)
        width = len(picture[0]) if height else 0
        columns: set[int] = set()
        for glyph in lock.get("glyph_results", []):
            if glyph.get("requested_char") not in wanted:
                continue
            start = int(glyph.get("x", 0))
            advance = int(glyph.get("advance", 0))
            for c in range(start, start + max(advance, 1)):
                if 0 <= c < width and any(picture[y][c] for y in range(height)):
                    columns.add(c)
        return sorted(columns)

    def open_round(
        self,
        hall_id: str,
        lock_id: str,
        *,
        protected_chars: Sequence[str],
        modes: Sequence[str] = ("visible", "hidden"),
        start_beat: int = 0,
    ) -> dict[str, Any]:
        """Bind this round's pocket acceptance sheet to the truly emitted picture.

        The sheet is derived from the locked, actually emitted canvas and from
        the region that must remain whole-glyph.  It stores the observable
        verification material (marker for the visible option) and the correct
        display conditions.  It does not assume any previous round's state.
        """

        self._refresh()
        if hall_id not in self._state["halls"]:
            raise InspectionError(f"hall {hall_id!r} is not registered")
        hall = self._state["halls"][hall_id]

        lock = self.studio.get_lock(lock_id)
        readback = self.studio.read_canvas(lock_id)
        picture = [list(row) for row in readback.matrix]
        height = len(picture)
        width = len(picture[0]) if height else 0

        margin_columns = [int(c) for c in hall["approved_margin_columns"]]
        for column in margin_columns:
            if column < 0 or column >= width:
                raise InspectionError(
                    f"approved margin column {column} is outside the {width}-wide canvas"
                )

        protected_columns = self._protected_columns(lock, protected_chars)
        overlap = set(margin_columns) & set(protected_columns)
        if overlap:
            raise InspectionError(
                f"approved margin columns {sorted(overlap)} overlap the protected glyph region"
            )

        nonce = self._next_nonce(hall_id, lock_id)
        round_id = "rnd_" + canonical_hash({"hall": hall_id, "lock": lock_id, "nonce": nonce})[:16]
        window_start = int(start_beat)
        window_end = window_start + 1  # exactly two local sample beats

        plan_ids: list[str] = []
        for mode in modes:
            if mode not in {"visible", "hidden"}:
                raise InspectionError(f"unknown inspection mode {mode!r}")
            marker_cells = (
                compute_marker(nonce + "|" + mode, margin_columns, height)
                if mode == "visible"
                else []
            )
            plan_id = "plan_" + canonical_hash({"round": round_id, "mode": mode})[:16]
            plan = {
                "plan_id": plan_id,
                "round_id": round_id,
                "round_nonce": nonce,
                "hall_id": hall_id,
                "mode": mode,
                "audience_visible": mode == "visible",
                "lock_id": lock_id,
                "package_hash": lock.get("package_hash"),
                "picture": picture,
                "picture_hash": canonical_hash(picture),
                "protected_chars": list(protected_chars),
                "protected_columns": protected_columns,
                "margin_columns": margin_columns,
                "marker_cells": marker_cells,
                "window_start": window_start,
                "window_end": window_end,
                "display_conditions": {
                    "must_remain_whole": list(protected_chars),
                    "protected_columns": protected_columns,
                    "margin_columns": margin_columns,
                    "marker_required": mode == "visible",
                    "marker_must_not_occlude_protected": True,
                    "content_unchanged_required": True,
                },
            }
            self._state["plans"][plan_id] = plan
            plan_ids.append(plan_id)

        round_record = {
            "round_id": round_id,
            "hall_id": hall_id,
            "lock_id": lock_id,
            "package_hash": lock.get("package_hash"),
            "nonce": nonce,
            "start_beat": window_start,
            "end_beat": window_end,
            "protected_chars": list(protected_chars),
            "plan_ids": plan_ids,
            "closed": False,
        }
        self._state["rounds"][round_id] = round_record
        self._save()
        return json.loads(json.dumps(round_record))

    def close_round(self, round_id: str) -> dict[str, Any]:
        self._refresh()
        record = self._state["rounds"].get(round_id)
        if record is None:
            raise InspectionError(f"unknown round {round_id!r}")
        record["closed"] = True
        self._save()
        return json.loads(json.dumps(record))

    def get_plan(self, plan_id: str) -> dict[str, Any]:
        self._refresh()
        plan = self._state["plans"].get(plan_id)
        if plan is None:
            raise InspectionError(f"unknown plan {plan_id!r}")
        return json.loads(json.dumps(plan))

    def plan_for(self, round_id: str, mode: str) -> dict[str, Any]:
        self._refresh()
        record = self._state["rounds"].get(round_id)
        if record is None:
            raise InspectionError(f"unknown round {round_id!r}")
        for plan_id in record["plan_ids"]:
            plan = self._state["plans"][plan_id]
            if plan["mode"] == mode:
                return json.loads(json.dumps(plan))
        raise InspectionError(f"round {round_id!r} has no {mode!r} plan")

    def build_display(self, plan_id: str) -> list[list[int]]:
        """The subtitle-room side rendering of the screen (base picture + marker)."""

        plan = self.get_plan(plan_id)
        display = [list(row) for row in plan["picture"]]
        for x, y in plan["marker_cells"]:
            if 0 <= y < len(display) and 0 <= x < len(display[y]):
                display[y][x] = 1
        return display

    # ---------- adjudication ----------

    @staticmethod
    def _dedupe(items: Iterable[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for item in items:
            if item not in seen:
                seen.add(item)
                out.append(item)
        return out

    def _material_violations(
        self, plan: dict[str, Any], current_lock: dict[str, Any]
    ) -> list[str]:
        violations: list[str] = []
        canvas = current_lock.get("canvas") or {}
        picture = canvas.get("matrix")
        if picture is None:
            return ["current_lock_malformed"]

        outcomes: dict[str, str] = {}
        for glyph in current_lock.get("glyph_results", []):
            outcomes.setdefault(glyph.get("requested_char"), glyph.get("outcome"))
        for char in plan.get("protected_chars", []):
            if char not in outcomes:
                violations.append(f"protected_char_missing:{char}")
            elif outcomes[char] != "committed":
                violations.append(f"protected_glyph_substituted:{char}")

        planned = plan["picture"]
        if len(picture) != len(planned) or len(picture[0] if picture else []) != len(
            planned[0] if planned else []
        ):
            violations.append("emitted_picture_geometry_changed")
            return self._dedupe(violations)

        margin_columns = set(plan.get("margin_columns", [])) if plan["mode"] == "visible" else set()

        if plan["mode"] == "visible":
            for y in range(len(picture)):
                for x in set(plan.get("margin_columns", [])):
                    if 0 <= x < len(picture[y]) and picture[y][x]:
                        violations.append("margin_not_free")

        if not _nonmargin_equal(picture, planned, margin_columns):
            violations.append("emitted_picture_changed")

        if set(plan.get("margin_columns", [])) & set(plan.get("protected_columns", [])):
            violations.append("marker_would_occlude_protected")

        return self._dedupe(violations)

    def _verify_read_item(self, read_item: dict[str, Any]) -> tuple[bool, str | None]:
        device = self._state["devices"].get(read_item.get("device_id", ""))
        if device is None:
            return False, "device_not_registered"
        if canonical_hash(read_item.get("picture")) != read_item.get("picture_hash"):
            return False, "tampered_read_picture"
        payload = {
            "device_id": read_item["device_id"],
            "hall_id": read_item["hall_id"],
            "round_nonce": read_item["round_nonce"],
            "beat": int(read_item["beat"]),
            "picture_hash": read_item["picture_hash"],
        }
        expected = _credential(device["secret"], payload)
        if not hmac.compare_digest(expected, read_item.get("credential", "")):
            return False, "invalid_sampling_credential"
        return True, None

    def _custody_segment(
        self, device_id: str, beat: int, hall_id: str
    ) -> dict[str, Any] | None:
        """The witnessed custody segment placing the device in this hall at beat.

        A segment in another hall never satisfies this round, and a later
        overlapping segment (for instance after a hall change) wins.
        """

        chosen: dict[str, Any] | None = None
        for segment in self._state["custody"].get(device_id, []):
            if segment["hall_id"] != hall_id:
                continue
            if segment["start_beat"] <= beat < segment["end_beat"]:
                chosen = segment
        return chosen

    def _round_for_nonce(self, nonce: str) -> dict[str, Any] | None:
        for record in self._state["rounds"].values():
            if record["nonce"] == nonce:
                return record
        return None

    def _under(
        self,
        plan: dict[str, Any],
        deficiencies: Sequence[str],
        signer: str,
        explanation: str,
    ) -> dict[str, Any]:
        return {
            "status": UNDER_INSPECTION,
            "result": "欠查",
            "plan_id": plan.get("plan_id"),
            "round_id": plan.get("round_id"),
            "hall_id": plan.get("hall_id"),
            "mode": plan.get("mode"),
            "signer": signer,
            "deficiencies": list(deficiencies),
            "explanation": explanation,
        }

    def submit_inspection(
        self,
        plan_id: str,
        read_item: dict[str, Any] | None,
        signer: str,
        *,
        current_lock_id: str | None = None,
        observed_marker: Sequence[Sequence[int]] | None = None,
    ) -> dict[str, Any]:
        """Try to sign one return slip from material + local evidence.

        ``read_item`` must be a signed capture from a ``ReadHead``; a bare
        picture or a readback from the studio's canvas interface is not
        evidence.  When the material exists but the local evidence does not,
        the result is under-inspection, never a pass.
        """

        self._refresh()
        plan = self._state["plans"].get(plan_id)
        if plan is None:
            raise InspectionError(f"unknown plan {plan_id!r}")
        round_record = self._state["rounds"].get(plan["round_id"])
        hall = self._state["halls"].get(plan["hall_id"])
        if round_record is None or hall is None:
            raise InspectionError("plan is not attached to a registered round/hall")

        # 1. The current emission must still satisfy the commission.
        effective_lock_id = current_lock_id or plan["lock_id"]
        try:
            current_lock = self.studio.get_lock(effective_lock_id)
        except StudioError:
            return self._under(
                plan, ["current_lock_unavailable"], signer,
                "the currently emitted lock could not be located",
            )
        material = self._material_violations(plan, current_lock)
        if material:
            return self._under(
                plan,
                ["plan_invalidated", *material],
                signer,
                "the emitted picture no longer satisfies the accepted plan "
                "(protected glyphs and/or the approved margin changed)",
            )

        # 2. Local evidence is mandatory; material alone is under-inspection.
        if read_item is None:
            return self._under(
                plan, ["missing_local_evidence"], signer,
                "only the pocket acceptance sheet was supplied; there is no "
                "on-site read to bind this round's observation",
            )

        ok, why = self._verify_read_item(read_item)
        if not ok:
            return self._under(
                plan, [why or "invalid_local_evidence"], signer,
                "the supplied picture is not a signed on-site read from a "
                "registered device (the studio canvas interface cannot stand "
                "in for field observation)",
            )

        # 3. Round binding: open, right nonce, inside the two-beat window.
        deficiencies: list[str] = []
        if round_record["closed"]:
            deficiencies.append("round_closed")
        if read_item["round_nonce"] != round_record["nonce"]:
            deficiencies.append("stale_round_nonce")
            origin = self._round_for_nonce(read_item["round_nonce"])
            if origin is not None and origin["closed"]:
                deficiencies.append("old_proof_from_closed_round")
        if not (round_record["start_beat"] <= read_item["beat"] <= round_record["end_beat"]):
            deficiencies.append("outside_validity_window")
        if read_item["hall_id"] != plan["hall_id"]:
            deficiencies.append("device_in_other_hall")

        device = self._state["devices"].get(read_item["device_id"], {})
        if plan["hall_id"] not in device.get("halls", []):
            deficiencies.append("device_not_registered_for_hall")

        if deficiencies:
            return self._under(
                plan, self._dedupe(deficiencies), signer,
                "the local evidence does not belong to this open round: a "
                "same-image proof from an earlier round cannot carry a new slip",
            )

        # 4. Hall policy for the chosen mode.
        if plan["mode"] == "visible" and not hall["allow_visible_marker"]:
            return self._under(
                plan, ["visible_marker_not_allowed_by_hall"], signer,
                "this hall forbids any marker an audience could notice; use the "
                "hidden option with independent sampling proof",
            )
        if plan["mode"] == "hidden" and not hall["allow_hidden"]:
            return self._under(
                plan, ["hidden_inspection_not_allowed_by_hall"], signer,
                "this hall does not permit hidden inspection",
            )

        # 5. Picture binding for the chosen mode.
        checks: dict[str, Any] = {
            "window": [round_record["start_beat"], round_record["end_beat"]],
            "beat": read_item["beat"],
            "round_nonce": round_record["nonce"],
            "device_id": read_item["device_id"],
        }

        if plan["mode"] == "visible":
            expected_marker = _cells_set(plan["marker_cells"])
            margin = set(plan["margin_columns"])
            actual_marker = {
                (x, y)
                for y in range(len(read_item["picture"]))
                for x in margin
                if 0 <= x < len(read_item["picture"][y]) and read_item["picture"][y][x]
            }
            if actual_marker != expected_marker:
                return self._under(
                    plan, ["on_site_marker_mismatch"], signer,
                    "the short-lived round marker seen on site does not match "
                    "this round's identity",
                )
            if not _nonmargin_equal(read_item["picture"], plan["picture"], margin):
                return self._under(
                    plan, ["read_picture_differs_from_plan"], signer,
                    "the main picture seen on site differs from the accepted plan",
                )
            if observed_marker is not None:
                if _cells_set(observed_marker) != expected_marker:
                    return self._under(
                        plan, ["inspector_marker_mismatch"], signer,
                        "the inspector's reported marker does not match this round",
                    )
            elif hall.get("require_marker_observation", True):
                return self._under(
                    plan, ["marker_observation_missing"], signer,
                    "the visible option requires the inspector to report the "
                    "marker actually seen on site",
                )
            checks["marker"] = "matched"
            checks["custody"] = "not_required_for_visible_binding"
            reason = (
                f"visible pass: protected region identical to the plan; margin "
                f"marker bound round {round_record['nonce']} in columns "
                f"{plan['margin_columns']}; observed at beat {read_item['beat']} "
                f"within window {round_record['start_beat']}-{round_record['end_beat']}"
            )
        else:
            if read_item["picture"] != plan["picture"]:
                return self._under(
                    plan, ["read_picture_differs_from_plan"], signer,
                    "the picture seen on site differs from the accepted plan",
                )
            segment = self._custody_segment(read_item["device_id"], read_item["beat"], plan["hall_id"])
            if segment is None:
                return self._under(
                    plan, ["device_not_present_in_hall"], signer,
                    "the device has no custody segment placing it in this hall "
                    "during this round's window",
                )
            if not segment["witnessed"]:
                return self._under(
                    plan, ["current_custody_not_witnessed"], signer,
                    "the device's current custody in this hall is not witnessed; "
                    "a previous handoff cannot be extended to this round",
                )
            checks["custody"] = {
                "hall_id": segment["hall_id"],
                "beat": read_item["beat"],
                "witnessed": True,
            }
            checks["sampling_credential"] = "verified"
            reason = (
                f"hidden pass: picture unchanged; independent sampling "
                f"credential verified for device {read_item['device_id']} in "
                f"hall {plan['hall_id']} at beat {read_item['beat']} with "
                f"witnessed custody"
            )

        # 6. Current signing authority for the hall.
        if signer not in self._state["signers"].get(plan["hall_id"], []):
            return self._under(
                plan, ["signer_not_authorized"], signer,
                "the signer does not currently hold signing authority for this hall",
            )

        receipt_id = "rcpt_" + canonical_hash(
            {
                "plan": plan_id,
                "beat": read_item["beat"],
                "device": read_item["device_id"],
                "signer": signer,
                "picture": read_item["picture_hash"],
            }
        )[:20]
        receipt = {
            "receipt_id": receipt_id,
            "status": PASSED,
            "result": "通过",
            "plan_id": plan_id,
            "round_id": plan["round_id"],
            "hall_id": plan["hall_id"],
            "mode": plan["mode"],
            "audience_visible": plan["audience_visible"],
            "lock_id": plan["lock_id"],
            "package_hash": plan["package_hash"],
            "round_nonce": round_record["nonce"],
            "beat": read_item["beat"],
            "signer": signer,
            "device_id": read_item["device_id"],
            "actual_read_picture": [list(row) for row in read_item["picture"]],
            "pass_reason": reason,
            "checks": checks,
        }
        self._state["receipts"][receipt_id] = receipt
        self._save()
        return json.loads(json.dumps(receipt))

    # ---------- auditable return slips ----------

    def reopen_receipt(self, receipt_id: str, who: str) -> dict[str, Any]:
        """Return the actual-read picture and pass reason to a permitted checker."""

        self._refresh()
        receipt = self._state["receipts"].get(receipt_id)
        if receipt is None:
            raise InspectionError(f"unknown receipt {receipt_id!r}")
        permitted = self._state["checkers"].get(receipt["hall_id"], [])
        if who not in permitted:
            raise InspectionError(
                f"{who!r} is not permitted to inspect return slips for hall "
                f"{receipt['hall_id']!r}"
            )
        return {
            "receipt_id": receipt_id,
            "hall_id": receipt["hall_id"],
            "round_id": receipt["round_id"],
            "mode": receipt["mode"],
            "audience_visible": receipt["audience_visible"],
            "actual_read_picture": receipt["actual_read_picture"],
            "pass_reason": receipt["pass_reason"],
            "checks": receipt["checks"],
            "signer": receipt["signer"],
            "beat": receipt["beat"],
        }

    def list_receipts(self, hall_id: str | None = None) -> list[dict[str, Any]]:
        self._refresh()
        out = []
        for receipt in self._state["receipts"].values():
            if hall_id is None or receipt["hall_id"] == hall_id:
                out.append(
                    {
                        "receipt_id": receipt["receipt_id"],
                        "hall_id": receipt["hall_id"],
                        "mode": receipt["mode"],
                        "beat": receipt["beat"],
                        "signer": receipt["signer"],
                    }
                )
        return sorted(out, key=lambda r: r["receipt_id"])
