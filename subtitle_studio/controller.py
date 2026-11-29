"""The screen controller: an independent post that owns the shared display.

One shift honours exactly one control contract:

- ``partition`` (隔带): a permanent protection band splits the screen.  Each
  post holds a region-write capability for its own side and can refresh
  while disconnected.  Explanations never occupy the band; an explanation
  that would cross it only gets a short version or is deferred.
- ``composed`` (合屏): an on-site composer collects both posts'
  authorizations and rewrites the whole frame in one update, preserving
  reminder glyphs and their occupancy.  A reminder may be translated to a
  backup area only under an approval bound to that exact reminder.  With
  the composer offline, no post may write the shared screen alone.

Decisions are made from the *actual* on-screen effect: every plan is
simulated against the live device frame by frame, and a plan is only
applied when every live reminder stays fully visible in every frame —
never reduced to a suffix, never pushed out of the window, never vanished
between partial refreshes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .canonical import canonical_hash
from .errors import ContractError, StaleAdmissionError
from .impact import bbox_of_cells, rect_cells, rect_contains, rects_intersect

PARTITION = "partition"
COMPOSED = "composed"

# Decision vocabulary: 接单 / 保留旧内容 / 受限流程 / 留待 / 拒收.
ACCEPTED = "accepted"
KEPT_OLD = "kept_old"
RESTRICTED = "restricted"
DEFERRED = "deferred"
REJECTED = "rejected"


def _apply_op(matrix: list[list[int]], op: dict[str, Any]) -> list[list[int]]:
    if op["op"] == "write_frame":
        return [row[:] for row in op["rows"]]
    m = [row[:] for row in matrix]
    x, y, w, h = op["region"]
    for j in range(h):
        for i in range(w):
            m[y + j][x + i] = op["rows"][j][i]
    return m


class ScreenController:
    def __init__(self, studio: Any, device: Any, store_dir: str | Path | None = None):
        self.studio = studio
        self.device = device
        self.store_dir = Path(store_dir) if store_dir is not None else None
        self.journal = self._load_journal() or self._fresh_journal()

    # ---------- journal persistence ----------

    @staticmethod
    def _fresh_journal() -> dict[str, Any]:
        return {
            "current_shift": None,
            "shifts": {},
            "reminders": {},
            "applications": {},
            "active_explanations": {},
            "plans": {},
            "work_orders": {},
            "receipts": {},
            "frame_log": [],
            "deferrals": [],
            "counters": {"shift": 0, "reminder": 0, "order": 0, "plan": 0, "receipt": 0},
        }

    def _journal_path(self) -> Path:
        assert self.store_dir is not None
        return self.store_dir / "controller.json"

    def _load_journal(self) -> dict[str, Any] | None:
        if self.store_dir is None:
            return None
        path = self._journal_path()
        if self.store_dir.exists() and path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        return None

    def _persist(self) -> None:
        if self.store_dir is None:
            return
        self.store_dir.mkdir(parents=True, exist_ok=True)
        tmp = self._journal_path().with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(self.journal, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        tmp.replace(self._journal_path())

    @classmethod
    def restart(cls, studio: Any, device: Any, store_dir: str | Path) -> tuple["ScreenController", dict[str, Any]]:
        """Restart from the journal, adopting the device read-back as truth."""

        controller = cls(studio, device, store_dir)
        report = controller._reconcile()
        return controller, report

    def _reconcile(self) -> dict[str, Any]:
        rb = self.device.read_back()
        report: dict[str, Any] = {
            "adopted": "device_readback",
            "device_seq": rb["seq"],
            "epoch": rb["epoch"],
            "reminders": [],
            "dropped_pending_plans": [],
            "deferred_applications": [],
        }
        for rem in self.journal["reminders"].values():
            if rem["status"] == "live":
                present = self._reminder_present(rb["matrix"], rem)
                if not present:
                    rem["status"] = "lost"
                report["reminders"].append(
                    {
                        "reminder_id": rem["reminder_id"],
                        "text": rem["text"],
                        "status": rem["status"],
                        "cells_present": present,
                    }
                )
        for plan in self.journal["plans"].values():
            if plan["status"] == "pending":
                plan["status"] = "aborted"
                report["dropped_pending_plans"].append(plan["plan_id"])
        report["deferred_applications"] = [d["application_id"] for d in self.journal["deferrals"]]
        self._capture_frame("controller restart: adopted device read-back")
        self._persist()
        return report

    # ---------- shifts / contracts ----------

    def _current_shift(self) -> dict[str, Any] | None:
        sid = self.journal["current_shift"]
        return self.journal["shifts"].get(sid) if sid else None

    def open_shift(
        self,
        contract: str,
        *,
        layout: dict[str, list[int]] | None = None,
        backup_areas: list[dict[str, Any]] = (),
        coordinator_online: bool = True,
    ) -> dict[str, Any]:
        if contract not in {PARTITION, COMPOSED}:
            raise ValueError("contract must be 'partition' or 'composed'")
        if self.journal["current_shift"] is not None:
            self.close_shift()
        # Old-shift rights die at the device immediately; the ack receipt is
        # queued and may only be observed later (a late device receipt).
        revoke_receipt = self.device.revoke_all()
        self.journal["counters"]["shift"] += 1
        shift_id = f"shift_{self.journal['counters']['shift']}"
        caps: dict[str, dict[str, Any]] = {}
        if contract == PARTITION:
            if not layout or not all(k in layout for k in ("host", "band", "maintenance")):
                raise ContractError("a partition shift needs host/band/maintenance regions")
            caps["host"] = self.device.issue_capability("region", "host", region=layout["host"])
            caps["maintenance"] = self.device.issue_capability(
                "region", "maintenance", region=layout["maintenance"]
            )
        elif coordinator_online:
            caps["coordinator"] = self.device.issue_capability("frame", "coordinator")
        shift = {
            "shift_id": shift_id,
            "contract": contract,
            "layout": layout,
            "backup_areas": [dict(a) for a in backup_areas],
            "coordinator_online": coordinator_online,
            "epoch": self.device.epoch,
            "capabilities": {k: v["cap_id"] for k, v in caps.items()},
            "revoke_receipt_seq": revoke_receipt["seq"],
            "closed": False,
        }
        self.journal["shifts"][shift_id] = shift
        self.journal["current_shift"] = shift_id
        self._capture_frame(f"shift {shift_id} opened ({contract})")
        self._persist()
        return shift

    def close_shift(self) -> None:
        shift = self._current_shift()
        if shift is not None:
            shift["closed"] = True
        self.journal["current_shift"] = None
        self._persist()

    # ---------- reminders ----------

    def _live_reminders(self) -> list[dict[str, Any]]:
        return [r for r in self.journal["reminders"].values() if r["status"] == "live"]

    @staticmethod
    def _reminder_present(matrix: list[list[int]], reminder: dict[str, Any]) -> bool:
        return all(matrix[y][x] == 1 for x, y in reminder["cells"])

    def _new_reminder_record(self, app: dict[str, Any], status: str) -> dict[str, Any]:
        self.journal["counters"]["reminder"] += 1
        reminder_id = f"rem_{self.journal['counters']['reminder']}"
        rem = {
            "reminder_id": reminder_id,
            "text": app["text"],
            "proof_hash": app["proof_hash"],
            "lock_id": app["impact"]["lock_id"],
            "application_id": app["application_id"],
            "position": list(app["impact"]["placement"]),
            "home_position": list(app["impact"]["placement"]),
            "cells": list(app["impact"]["ink_cells"]),
            "status": status,
            "approvals": [],
            "registered_shift": self.journal["current_shift"],
        }
        self.journal["reminders"][reminder_id] = rem
        return rem

    def _register_live_reminder(self, app: dict[str, Any]) -> dict[str, Any]:
        hint = app.get("reminder_id")
        if hint is not None:
            rem = self.journal["reminders"].get(hint)
            if rem is not None and rem["status"] == "live":
                if rem["proof_hash"] != app["proof_hash"] or rem["position"] != app["impact"]["placement"]:
                    raise ContractError(
                        f"reminder refresh {hint!r} does not match the live proof/position"
                    )
                rem["last_refresh_seq"] = self.device.seq
                return rem
        return self._new_reminder_record(app, "live")

    def register_pending_reminder(self, app: dict[str, Any]) -> dict[str, Any]:
        """A legitimate new reminder arrived; it is not on screen yet."""

        rejection = self._verify_application(app)
        if rejection is not None:
            return self._settle(app, rejection)
        if app["kind"] != "reminder":
            raise ContractError("only reminder-kind applications register as reminders")
        rem = self._new_reminder_record(app, "pending")
        self._persist()
        return {
            "application_id": app["application_id"],
            "decision": {"action": "registered_pending", "reminder_id": rem["reminder_id"]},
            "reminder_id": rem["reminder_id"],
        }

    def approve_move(self, reminder_id: str, target: list[int] | tuple[int, int], *, area_id: str, approver: str) -> dict[str, Any]:
        """Bind a move approval to one exact reminder and its current proof."""

        rem = self.journal["reminders"].get(reminder_id)
        if rem is None or rem["status"] not in {"live", "pending"}:
            raise ContractError(f"no such reminder to move: {reminder_id!r}")
        shift = self._current_shift()
        if shift is None or shift["contract"] != COMPOSED:
            raise ContractError("reminder moves only exist under the composed contract")
        area = self._backup_area(shift, area_id)
        if area is None:
            raise ContractError(f"unknown backup area {area_id!r}")
        if area.get("approved_by") != approver:
            raise ContractError(f"backup area {area_id!r} is not approved by {approver!r}")
        dx, dy = target[0] - rem["position"][0], target[1] - rem["position"][1]
        cells = [[x + dx, y + dy] for x, y in rem["cells"]]
        area_cells = {tuple(c) for c in rect_cells(area["rect"])}
        if not all(tuple(c) in area_cells for c in cells):
            raise ContractError("the reminder would not fit the approved backup area")
        if not all(0 <= x < self.device.width and 0 <= y < self.device.height for x, y in cells):
            raise ContractError("the reminder would leave the visible window")
        approval = {
            "kind": "move",
            "reminder_id": reminder_id,
            "proof_hash": rem["proof_hash"],
            "target": [int(target[0]), int(target[1])],
            "area_id": area_id,
            "approver": approver,
            "shift_id": shift["shift_id"],
        }
        rem["approvals"].append(approval)
        self._persist()
        return approval

    @staticmethod
    def _backup_area(shift: dict[str, Any], area_id: str) -> dict[str, Any] | None:
        for area in shift["backup_areas"]:
            if area.get("id") == area_id:
                return area
        return None

    def _find_approved_move(
        self, rem: dict[str, Any], shift: dict[str, Any], new_ink: set[tuple[int, int]]
    ) -> dict[str, Any] | None:
        others = [r for r in self._live_reminders() if r["reminder_id"] != rem["reminder_id"]]
        other_cells = {tuple(c) for r in others for c in r["cells"]}
        for approval in rem.get("approvals", []):
            if approval["kind"] != "move":
                continue
            # An approval covers only its own reminder, its own proof, its own shift.
            if approval["proof_hash"] != rem["proof_hash"] or approval["shift_id"] != shift["shift_id"]:
                continue
            tx, ty = approval["target"]
            dx, dy = tx - rem["position"][0], ty - rem["position"][1]
            cells = [[x + dx, y + dy] for x, y in rem["cells"]]
            cellset = {tuple(c) for c in cells}
            if cellset & new_ink or cellset & other_cells:
                continue
            yield_move = {
                "reminder_id": rem["reminder_id"],
                "to": [tx, ty],
                "cells": cells,
                "approval": approval,
            }
            return yield_move
        return None

    # ---------- application verification ----------

    def _verify_application(self, app: dict[str, Any]) -> dict[str, Any] | None:
        check = self.studio.verify_application(app)
        if not check["valid"]:
            return {"action": REJECTED, "reason": "proof_invalid", "detail": check}
        try:
            self.studio.verify_admission(app["admission_id"])
        except StaleAdmissionError as exc:
            return {"action": REJECTED, "reason": "stale_admission", "detail": str(exc)}
        if app.get("declared_bbox") is not None and not app.get("declared_covers_actual", False):
            return {
                "action": REJECTED,
                "reason": "declared_bounds_mismatch",
                "detail": "declared bounds do not cover the actually drawn cells",
            }
        return None

    # ---------- decisions ----------

    def _decide(self, app: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        rejection = self._verify_application(app)
        if rejection is not None:
            return rejection, None
        shift = self._current_shift()
        if shift is None:
            return {"action": RESTRICTED, "reason": "no_open_shift"}, None
        if shift["contract"] == PARTITION:
            return self._decide_partition(app, shift)
        return self._decide_composed(app, shift)

    def _band_violation(self, shift: dict[str, Any]) -> dict[str, Any]:
        layout = shift["layout"]
        return {
            "action": RESTRICTED,
            "reason": "crosses_band",
            "options": ["short_version", "defer_to_other_screen"],
            "max_host_line_width": layout["host"][2],
            "detail": "an explanation never occupies the protection band",
        }

    def _decide_partition(self, app: dict[str, Any], shift: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        impact = app["impact"]
        layout = shift["layout"]
        region = layout.get(app["applicant"])
        if region is None:
            return {"action": REJECTED, "reason": "applicant_has_no_region"}, None
        if impact["update"] != "region":
            return {"action": RESTRICTED, "reason": "partition_requires_region_update"}, None
        band_cells = {tuple(c) for c in rect_cells(layout["band"])}
        own_cells = {tuple(c) for c in rect_cells(region)}
        ink = {tuple(c) for c in impact["ink_cells"]}
        if not rect_contains(region, impact["region"]) or ink & band_cells or not ink <= own_cells:
            return self._band_violation(shift), None
        cap_id = shift["capabilities"][app["applicant"]]
        rows = self._rows_for_region(impact)
        plan = {
            "app": app,
            "ops": [
                {"op": "write_region", "cap_id": cap_id, "region": impact["region"], "rows": rows}
            ],
            "reminder_moves": [],
            "note": f"partition region write by {app['applicant']}",
        }
        sim = self._simulate(plan)
        if not sim["warning_intact"]:
            return {"action": KEPT_OLD, "reason": "would_break_live_reminder"}, None
        return {"action": ACCEPTED}, plan

    def _decide_composed(self, app: dict[str, Any], shift: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
        if not shift["coordinator_online"]:
            return {
                "action": RESTRICTED,
                "reason": "coordinator_offline",
                "detail": "composed contract: no post may write the shared screen alone",
            }, None
        impact = app["impact"]
        new_ink = {tuple(c) for c in impact["ink_cells"]}
        moves = []
        blocking = []
        for rem in self._live_reminders():
            rem_cells = {tuple(c) for c in rem["cells"]}
            if new_ink & rem_cells:
                move = self._find_approved_move(rem, shift, new_ink)
                if move is None:
                    blocking.append(rem["reminder_id"])
                else:
                    moves.append(move)
        if blocking:
            return {
                "action": RESTRICTED,
                "reason": "explanation_overlaps_live_reminder",
                "options": ["move_requires_maintenance_approval", "short_version", "defer_to_other_screen"],
                "blocking_reminders": blocking,
            }, None
        frame, retire_explanations = self._compose_frame(app, shift, moves)
        plan = {
            "app": app,
            "ops": [
                {
                    "op": "write_frame",
                    "cap_id": shift["capabilities"]["coordinator"],
                    "rows": frame,
                }
            ],
            "reminder_moves": moves,
            "retire_explanations": retire_explanations,
            "note": f"composed frame for {app['applicant']}",
        }
        sim = self._simulate(plan)
        if not sim["warning_intact"]:
            return {"action": KEPT_OLD, "reason": "would_break_live_reminder"}, None
        return {"action": ACCEPTED}, plan

    def _compose_frame(
        self,
        app: dict[str, Any] | None,
        shift: dict[str, Any],
        moves: list[dict[str, Any]],
        *,
        extra_live_reminder: dict[str, Any] | None = None,
        retire_reminders: list[str] = (),
    ) -> tuple[list[list[int]], list[str]]:
        """Compose one full frame from live reminders + active explanations."""

        frame = [[0] * self.device.width for _ in range(self.device.height)]
        moved = {m["reminder_id"]: m["cells"] for m in moves}
        reminder_cells: set[tuple[int, int]] = set()
        for rem in self._live_reminders():
            if rem["reminder_id"] in retire_reminders:
                continue
            cells = moved.get(rem["reminder_id"], rem["cells"])
            for x, y in cells:
                frame[y][x] = 1
            reminder_cells |= {tuple(c) for c in cells}
        if extra_live_reminder is not None:
            for x, y in extra_live_reminder["cells"]:
                frame[y][x] = 1
            reminder_cells |= {tuple(c) for c in extra_live_reminder["cells"]}

        new_ink = {tuple(c) for c in app["impact"]["ink_cells"]} if app else set()
        retire: list[str] = []
        for aid, active in self.journal["active_explanations"].items():
            if app is not None and aid == app["application_id"]:
                continue
            cells = {tuple(c) for c in active["ink_cells"]}
            # Same-applicant redraws supersede overlapping old content; a
            # reminder always wins its cells back from an explanation.
            if cells & new_ink and active["applicant"] == (app or {}).get("applicant"):
                retire.append(aid)
                continue
            if cells & reminder_cells:
                retire.append(aid)
                continue
            for x, y in cells:
                frame[y][x] = 1
        for x, y in new_ink:
            frame[y][x] = 1
        return frame, retire

    # ---------- simulation & application ----------

    @staticmethod
    def _rows_for_region(impact: dict[str, Any]) -> list[list[int]]:
        x, y, w, h = impact["region"]
        ink = {tuple(c) for c in impact["ink_cells"]}
        return [[1 if (x + i, y + j) in ink else 0 for i in range(w)] for j in range(h)]

    def _simulate(self, plan: dict[str, Any], extra_cells: list[list[int]] | None = None) -> dict[str, Any]:
        matrix = self.device.read_back()["matrix"]
        frames = []
        intact = True
        for op in plan["ops"]:
            matrix = _apply_op(matrix, op)
            reminders = list(self._live_reminders())
            for rem in reminders:
                if rem["reminder_id"] in plan.get("retire_reminders", []):
                    continue
                cells = rem["cells"]
                for mv in plan.get("reminder_moves", []):
                    if mv["reminder_id"] == rem["reminder_id"]:
                        cells = mv["cells"]
                if not all(matrix[y][x] == 1 for x, y in cells):
                    intact = False
            if extra_cells is not None and not all(matrix[y][x] == 1 for x, y in extra_cells):
                intact = False
            frames.append([row[:] for row in matrix])
        return {"warning_intact": intact, "frames": frames}

    def _apply_plan(self, plan: dict[str, Any]) -> None:
        ops = plan["ops"]
        for i, op in enumerate(ops):
            if op["op"] == "write_region":
                x, y, w, h = op["region"]
                self.device.write_region(op["cap_id"], x, y, w, h, op["rows"])
                # The device cleared this rect: untracked content there is gone.
                region_cells = {tuple(c) for c in rect_cells(op["region"])}
                for aid, active in list(self.journal["active_explanations"].items()):
                    if {tuple(c) for c in active["ink_cells"]} & region_cells:
                        del self.journal["active_explanations"][aid]
            else:
                self.device.write_frame(op["cap_id"], op["rows"])
            if i < len(ops) - 1:
                # Intermediate frame of a multi-op plan: journal positions
                # only change with the final op, so this capture is honest.
                self._capture_frame(plan.get("note", "apply plan"))
        for move in plan.get("reminder_moves", []):
            rem = self.journal["reminders"][move["reminder_id"]]
            rem["position"] = move["to"]
            rem["cells"] = move["cells"]
        for rid in plan.get("retire_reminders", []):
            self.journal["reminders"][rid]["status"] = "retired"
        for rid in plan.get("activate_reminders", []):
            rem = self.journal["reminders"][rid]
            rem["status"] = "live"
            rem["last_refresh_seq"] = self.device.seq
        for aid in plan.get("retire_explanations", []):
            self.journal["active_explanations"].pop(aid, None)
        app = plan.get("app")
        if app is not None:
            if app["kind"] == "reminder" and not plan.get("activate_reminders"):
                self._register_live_reminder(app)
            elif app["kind"] == "explanation":
                self.journal["active_explanations"][app["application_id"]] = {
                    "applicant": app["applicant"],
                    "ink_cells": app["impact"]["ink_cells"],
                }
        # Final frame, captured after the journal matches the device.
        self._capture_frame(plan.get("note", "apply plan"))

    def _capture_frame(self, note: str) -> dict[str, Any]:
        rb = self.device.read_back()
        live = self._live_reminders()
        intact = all(self._reminder_present(rb["matrix"], r) for r in live)
        entry = {
            "seq": rb["seq"],
            "epoch": rb["epoch"],
            "note": note,
            "warning_intact": intact,
            "live_reminders": [r["reminder_id"] for r in live],
            "matrix": rb["matrix"],
        }
        self.journal["frame_log"].append(entry)
        return entry

    # ---------- public flows ----------

    def submit_application(self, app: dict[str, Any]) -> dict[str, Any]:
        decision, plan = self._decide(app)
        if decision["action"] == ACCEPTED and plan is not None:
            self._apply_plan(plan)
        return self._settle(app, decision)

    def prepare_application(self, app: dict[str, Any]) -> dict[str, Any]:
        """Two-phase composed flow: validate and hold a plan, do not apply."""

        decision, plan = self._decide(app)
        if decision["action"] != ACCEPTED or plan is None:
            return self._settle(app, decision)
        self.journal["counters"]["plan"] += 1
        plan_id = f"plan_{self.journal['counters']['plan']}"
        self.journal["plans"][plan_id] = {
            "plan_id": plan_id,
            "application_id": app["application_id"],
            "application": app,
            "plan": plan,
            "status": "pending",
            "shift_id": self.journal["current_shift"],
        }
        self._persist()
        return {
            "application_id": app["application_id"],
            "decision": {"action": "prepared", "plan_id": plan_id},
            "plan_id": plan_id,
        }

    def confirm_plan(self, plan_id: str) -> dict[str, Any]:
        rec = self.journal["plans"].get(plan_id)
        if rec is None or rec["status"] != "pending":
            raise ContractError(f"no pending plan {plan_id!r}")
        app = rec["application"]

        # 1. A legitimate new reminder arrived after preparation: never cut
        #    over it.  Keep the old content; defer the explanation.
        pending = [r for r in self.journal["reminders"].values() if r["status"] == "pending"]
        if pending:
            rec["status"] = "aborted"
            self._persist()
            return self._settle(
                app,
                {
                    "action": DEFERRED,
                    "reason": "new_reminder_pending",
                    "pending_reminders": [r["reminder_id"] for r in pending],
                    "detail": "kept old content on screen; the new warning takes priority",
                },
            )
        # 2. Stale partial write rights must be unable to cover any cell the
        #    plan moves a reminder to.
        for move in rec["plan"].get("reminder_moves", []):
            check = self.confirm_no_stale_write_right(bbox_of_cells(move["cells"]))
            if not check["clear"]:
                rec["status"] = "aborted"
                self._persist()
                return self._settle(
                    app, {"action": DEFERRED, "reason": "stale_write_right_covers_target", "detail": check}
                )
        # 3. Re-verify the proof and admission: the package may have changed.
        rejection = self._verify_application(app)
        if rejection is not None:
            rec["status"] = "aborted"
            self._persist()
            return self._settle(app, rejection)
        # 4. Re-simulate against the current screen: it may have changed.
        sim = self._simulate(rec["plan"])
        if not sim["warning_intact"]:
            rec["status"] = "aborted"
            self._persist()
            return self._settle(app, {"action": KEPT_OLD, "reason": "screen_changed_since_prepare"})
        self._apply_plan(rec["plan"])
        rec["status"] = "confirmed"
        return self._settle(app, {"action": ACCEPTED, "plan_id": plan_id})

    def urgent_reminder_replace(self, app: dict[str, Any], *, replaces: str) -> dict[str, Any]:
        """Swap a live reminder for a new one at the same visible position.

        One atomic frame write: the warning is on screen in every frame.
        The old reminder's approvals are NOT carried to the new reminder.
        """

        rejection = self._verify_application(app)
        if rejection is not None:
            return self._settle(app, rejection)
        shift = self._current_shift()
        if shift is None or shift["contract"] != COMPOSED:
            return self._settle(app, {"action": RESTRICTED, "reason": "requires_composed_contract"})
        if not shift["coordinator_online"]:
            return self._settle(app, {"action": RESTRICTED, "reason": "coordinator_offline"})
        old = self.journal["reminders"].get(replaces)
        if old is None or old["status"] != "live":
            return self._settle(app, {"action": REJECTED, "reason": "replaced_reminder_not_live"})
        if app["impact"]["placement"] != old["position"]:
            return self._settle(
                app,
                {
                    "action": RESTRICTED,
                    "reason": "new_reminder_must_take_old_position",
                    "detail": "the warning may never leave the visible window mid-swap",
                },
            )
        pending_id = app.get("reminder_id")
        pending = self.journal["reminders"].get(pending_id) if pending_id else None
        new_cells = list(app["impact"]["ink_cells"])
        frame, retire_explanations = self._compose_frame(
            None,
            shift,
            [],
            extra_live_reminder={"cells": new_cells},
            retire_reminders=[replaces],
        )
        plan = {
            "app": None,
            "ops": [
                {
                    "op": "write_frame",
                    "cap_id": shift["capabilities"]["coordinator"],
                    "rows": frame,
                }
            ],
            "reminder_moves": [],
            "retire_reminders": [replaces],
            "activate_reminders": [pending_id] if pending is not None else [],
            "retire_explanations": retire_explanations,
            "note": f"atomic reminder swap {replaces} -> {(pending_id or 'new')}",
        }
        sim = self._simulate(plan, extra_cells=new_cells)
        if not sim["warning_intact"]:
            return self._settle(app, {"action": KEPT_OLD, "reason": "would_break_live_reminder"})
        self._apply_plan(plan)
        if pending is None:
            rem = self._new_reminder_record(app, "live")
            pending_id = rem["reminder_id"]
        else:
            pending["position"] = list(app["impact"]["placement"])
            pending["cells"] = new_cells
        self._capture_frame(f"reminder {pending_id} live; {replaces} retired")
        decision = {
            "action": ACCEPTED,
            "reminder_id": pending_id,
            "replaces": replaces,
            "approvals_inherited": False,
        }
        return self._settle(app, decision)

    def expire_application(self, application_id: str) -> None:
        """An explanation's slot ended; it leaves the next composed frame."""

        self.journal["active_explanations"].pop(application_id, None)
        self._persist()

    def restore_reminder(self, reminder_id: str, *, authorized_by: str) -> dict[str, Any]:
        """Maintenance moves a reminder back to its home position (composed)."""

        shift = self._current_shift()
        if shift is None or shift["contract"] != COMPOSED:
            raise ContractError("reminder restore only exists under the composed contract")
        rem = self.journal["reminders"].get(reminder_id)
        if rem is None or rem["status"] != "live":
            raise ContractError(f"no live reminder {reminder_id!r}")
        if authorized_by != "maintenance":
            raise ContractError("only the maintenance post restores its reminder")
        home = rem["home_position"]
        if rem["position"] == home:
            return {"reminder_id": reminder_id, "action": "already_home"}
        dx, dy = home[0] - rem["position"][0], home[1] - rem["position"][1]
        cells = [[x + dx, y + dy] for x, y in rem["cells"]]
        move = {"reminder_id": reminder_id, "to": list(home), "cells": cells, "approval": None}
        frame, retire_explanations = self._compose_frame(None, shift, [move])
        plan = {
            "app": None,
            "ops": [
                {
                    "op": "write_frame",
                    "cap_id": shift["capabilities"]["coordinator"],
                    "rows": frame,
                }
            ],
            "reminder_moves": [move],
            "retire_explanations": retire_explanations,
            "note": f"reminder {reminder_id} restored home",
        }
        sim = self._simulate(plan)
        if not sim["warning_intact"]:
            return {"reminder_id": reminder_id, "action": KEPT_OLD, "reason": "would_break_live_reminder"}
        self._apply_plan(plan)
        self._persist()
        return {"reminder_id": reminder_id, "action": ACCEPTED, "position": list(home)}

    # ---------- queries ----------

    def confirm_no_stale_write_right(self, rect: list[int] | None) -> dict[str, Any]:
        """Check that no live partial (region) write right can cover rect."""

        rb = self.device.read_back()
        covering = []
        if rect is not None:
            for cap in rb["live_capabilities"]:
                if cap["kind"] == "region" and rects_intersect(cap["region"], rect):
                    covering.append(cap)
        shift = self._current_shift()
        epoch_ok = shift is None or rb["epoch"] == shift["epoch"]
        return {
            "rect": rect,
            "device_epoch": rb["epoch"],
            "shift_epoch": shift["epoch"] if shift else None,
            "stale_region_rights": covering,
            "clear": not covering and epoch_ok,
        }

    def work_order_readback(self, order_id: str) -> dict[str, Any]:
        order = self.journal["work_orders"].get(order_id)
        if order is None:
            raise ContractError(f"unknown work order {order_id!r}")
        rb = self.device.read_back()
        live = self._live_reminders()
        reminders = [
            {
                "reminder_id": r["reminder_id"],
                "text": r["text"],
                "position": r["position"],
                "cells_present": self._reminder_present(rb["matrix"], r),
            }
            for r in live
        ]
        return {
            "order": order,
            "screen": rb,
            "live_reminders": reminders,
            "warning_intact": all(r["cells_present"] for r in reminders),
        }

    def handover_receipt(self) -> dict[str, Any]:
        """The final shift handover receipt, from the actual read-back."""

        rb = self.device.read_back()
        late = self.device.drain_receipts()
        live = self._live_reminders()
        reminders = [
            {
                "reminder_id": r["reminder_id"],
                "text": r["text"],
                "position": r["position"],
                "proof_hash": r["proof_hash"],
                "cells_present": self._reminder_present(rb["matrix"], r),
            }
            for r in live
        ]
        deferred = list(self.journal["deferrals"])
        frames = [
            {"seq": f["seq"], "note": f["note"], "warning_intact": f["warning_intact"]}
            for f in self.journal["frame_log"]
        ]
        shift = self._current_shift()
        receipt = {
            "receipt_id": f"handover_{canonical_hash({'seq': rb['seq'], 'shift': self.journal['current_shift']})[:16]}",
            "kind": "handover",
            "shift_id": self.journal["current_shift"],
            "contract": shift["contract"] if shift else None,
            "device": {"seq": rb["seq"], "epoch": rb["epoch"], "frame_hash": rb["frame_hash"]},
            "screen": {"width": rb["width"], "height": rb["height"], "matrix": rb["matrix"]},
            "live_reminders": reminders,
            "warning_intact": all(r["cells_present"] for r in reminders),
            "deferred_applications": deferred,
            "frames": frames,
            "all_frames_warning_intact": all(f["warning_intact"] for f in frames),
            "late_device_receipts": late,
            "stale_write_rights_clear": self.confirm_no_stale_write_right(None)["clear"],
        }
        self.journal["counters"]["receipt"] += 1
        self.journal["receipts"][receipt["receipt_id"]] = receipt
        self._persist()
        return receipt

    # ---------- settlement ----------

    def _settle(self, app: dict[str, Any], decision: dict[str, Any]) -> dict[str, Any]:
        self.journal["counters"]["order"] += 1
        order_id = f"wo_{self.journal['counters']['order']}"
        order = {
            "order_id": order_id,
            "application_id": app["application_id"],
            "applicant": app["applicant"],
            "action": decision["action"],
            "reason": decision.get("reason"),
            "device_seq": self.device.seq,
            "shift_id": self.journal["current_shift"],
        }
        self.journal["work_orders"][order_id] = order
        if decision["action"] == DEFERRED:
            self.journal["deferrals"].append(
                {
                    "application_id": app["application_id"],
                    "text": app.get("text"),
                    "reason": decision.get("reason"),
                    "work_order_id": order_id,
                }
            )
        receipt = None
        if decision["action"] == ACCEPTED:
            receipt = self._issue_display_receipt(app, order_id)
            order["receipt_id"] = receipt["receipt_id"]
        record = {
            "application_id": app["application_id"],
            "text": app.get("text"),
            "decision": decision,
            "work_order_id": order_id,
            "receipt": receipt,
        }
        self.journal["applications"][app["application_id"]] = record
        self._persist()
        return record

    def _issue_display_receipt(self, app: dict[str, Any], order_id: str) -> dict[str, Any]:
        """The applicant's own display receipt, built from the read-back."""

        rb = self.device.read_back()
        ink = app["impact"]["ink_cells"]
        on_screen = all(rb["matrix"][y][x] == 1 for x, y in ink)
        self.journal["counters"]["receipt"] += 1
        receipt = {
            "receipt_id": f"rcpt_{self.journal['counters']['receipt']}",
            "application_id": app["application_id"],
            "applicant": app["applicant"],
            "work_order_id": order_id,
            "proof_hash": app["proof_hash"],
            "admission_id": app["admission_id"],
            "device_seq": rb["seq"],
            "epoch": rb["epoch"],
            "frame_hash": rb["frame_hash"],
            "ink_cells": ink,
            "on_screen": on_screen,
            "screen": [rb["width"], rb["height"]],
        }
        self.journal["receipts"][receipt["receipt_id"]] = receipt
        return receipt
