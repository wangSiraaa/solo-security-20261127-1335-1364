"""Exercise runner: applies overlays, executes orders and checks expectations."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Optional

from .intervals import Interval
from .model import ReviewDecision, ReviewRequest, Route, Status, Task
from .registry import Registry
from .scheduler import Scheduler, load_tasks
from .store import apply_overlay, load_store


def _route(value: str) -> Route:
    return Route(value)


def _request(order: dict) -> ReviewRequest:
    return ReviewRequest(
        order_id=order["order_id"],
        point=order["point"],
        window=Interval(*order["window"]),
        route=_route(order["route"]),
        evidence_batch=order.get("batch", "base"),
    )


def _status_key(d: ReviewDecision) -> str:
    return {
        Status.ISSUED: "issued",
        Status.SUSPENDED: "suspended",
        Status.DENIED: "denied",
        Status.REISSUED: "reissued",
        Status.REALLOCATED: "reallocated",
        Status.PRACTICE: "practice",
    }[d.status]


def _check(order: dict, decisions: list[ReviewDecision]) -> list[str]:
    errors: list[str] = []
    expect = order["expect"]
    keys = [_status_key(d) for d in decisions]
    if expect == "issued":
        if not any(k == "issued" for k in keys):
            errors.append(f"expected an issued segment, got {keys}")
    elif expect == "reissued":
        if not any(k == "reissued" for k in keys):
            errors.append(f"expected reissue, got {keys}")
    elif expect == "denied":
        if not any(k == "denied" for k in keys):
            errors.append(f"expected denial, got {keys}")
        if "expect_reason" in order and not any(
            order["expect_reason"] in d.reason for d in decisions
        ):
            errors.append(f"denial reason missing {order['expect_reason']}")
    elif expect == "suspended":
        if not any(k == "suspended" for k in keys):
            errors.append(f"expected suspension, got {keys}")
        if "expect_reason" in order and not any(
            order["expect_reason"] in d.reason for d in decisions
        ):
            errors.append(f"suspension reason missing {order['expect_reason']}")
    elif expect == "all_suspended":
        if not keys or any(k != "suspended" for k in keys):
            errors.append(f"expected every segment suspended, got {keys}")
    elif expect == "partial_issued":
        for wanted in order.get("expect_segments", []):
            match = next(
                (d for d in decisions
                 if d.segment.as_pair() == wanted["segment"]
                 and _status_key(d) == wanted["status"]
                 and (wanted.get("profile") in (None, d.profile))),
                None,
            )
            if match is None:
                errors.append(f"missing expected segment {wanted}")
    else:
        errors.append(f"unknown expectation {expect}")
    return errors


def run_registry_exercise(base_dir: str | Path, exercise: dict) -> dict:
    store = load_store(base_dir)
    apply_overlay(store, exercise.get("overlay", {}))
    registry = Registry(store)

    # Optional explicit stitching refusals are registered up front.
    for order in exercise.get("orders", []):
        if "stitch_profiles" in order:
            registry.prohibit_combined_proof(
                _request(order), *order["stitch_profiles"]
            )

    for token in exercise.get("practice_tokens", []):
        registry.issue_practice_token(token["point"], Interval(*token["window"]))

    decisions: list[ReviewDecision] = []
    first_serial_by_order: dict[str, str] = {}
    for order in exercise.get("orders", []):
        if "stitch_profiles" in order:
            current = [
                d for d in registry.decisions if d.order_id == order["order_id"]
            ]
        elif "renew_order" in order:
            previous_order = order["renew_order"]
            previous = next(
                d.cert for d in registry.decisions
                if d.order_id == previous_order and d.cert is not None
            )
            current = registry.renew(previous.serial, _request(order))
        elif "reissue_from" in order:
            current = registry.reissue_to_backup(
                order_id=order["order_id"],
                failed_point=order["reissue_from"],
                backup_point=order["point"],
                route=_route(order["route"]),
                window=Interval(*order["window"]),
                batch=order.get("batch", "base"),
                original_order_id=order["supersedes_order"],
            )
        else:
            current = registry.review(_request(order))
        decisions.extend(current)
        for d in current:
            if d.cert is not None:
                first_serial_by_order[order["order_id"]] = d.cert.serial

    errors: list[str] = []
    for order in exercise.get("orders", []):
        relevant = [d for d in decisions if d.order_id == order["order_id"]]
        errors.extend(_check(order, relevant))

    return {
        "id": exercise["id"],
        "title": exercise["title"],
        "passed": not errors,
        "errors": errors,
        "decisions": [d.to_jsonable() for d in decisions],
        "practice_tokens": [t.to_jsonable() for t in registry.practice_certs],
        "manifest": registry.issuance_manifest(),
    }


def run_all(base_dir: str | Path, exercises_path: str | Path) -> list[dict]:
    doc = json.loads(Path(exercises_path).read_text())
    return [
        run_registry_exercise(base_dir, ex)
        for ex in doc["registry_exercises"]
    ]


def run_dispatch_exercises(base_dir: str | Path,
                           exercises_path: str | Path) -> list[dict]:
    """Entrance-side moves, evaluated against the inspector-route registry
    so that an S-period certificate (line S) actually exists.
    """
    doc = json.loads(Path(exercises_path).read_text())
    results: list[dict] = []
    for exercise in doc["dispatch_exercises"]:
        # A fresh registry built under the log route: G/H hold R-period
        # certs, line S holds the S-period cert covering [6, 7).
        scenario = run_base_scenario(base_dir, Route.INSPECTOR_LOG)
        scheduler: Scheduler = scenario["scheduler"]
        errors: list[str] = []
        subs = []
        for move in exercise.get("moves", []):
            task = Task(
                owner="甲", task=move["task"],
                range=Interval(*move["old_window"]),
                options=tuple(scheduler.registry.store.points),
                movable=True,
            )
            sub = scheduler.move_task(
                task,
                from_point=move["from_point"],
                to_point=move["to_point"],
                new_window=Interval(*move["new_window"]),
            )
            subs.append(sub.to_jsonable())
            wanted = move["expect"] == "accepted"
            if sub.accepted != wanted:
                errors.append(f"acceptance mismatch: {sub.reason}")
            if "reject_field" in move and sub.accepted is False:
                checks = {"start_slot": sub.start_change,
                          "device": sub.to_point != sub.from_point,
                          "department": sub.department_change}
                if checks.get(move["reject_field"], False):
                    errors.append(
                        f"{move['reject_field']} should have failed the guard"
                    )
        results.append({
            "id": exercise["id"],
            "title": exercise["title"],
            "passed": not errors,
            "errors": errors,
            "substitutions": subs,
        })
    return results


# --------------------------------------------------------------------------
# Base-dataset end-to-end scenario (registry + entrance hand-off)
# --------------------------------------------------------------------------

def run_base_scenario(base_dir: str | Path, route: Route,
                      out_dir: Optional[str | Path] = None) -> dict:
    store = load_store(base_dir)
    registry = Registry(store)
    window = Interval(3, 8)

    for point in sorted(store.points):
        registry.review(ReviewRequest(
            order_id=f"{route.value.upper()}-{point}",
            point=point, window=window, route=route, evidence_batch="base",
        ))

    tasks, exclusive = load_tasks(Path(base_dir) / "dispatch" / "work_plans.json")
    scheduler = Scheduler(registry)
    allocations = [scheduler.dispatch(t) for t in tasks]
    allocations.append(scheduler.dispatch(exclusive))

    result = {
        "route": route.value,
        "decisions": [d.to_jsonable() for d in registry.decisions],
        "dispatch": scheduler.dispatch_manifest(),
        "registry": registry,
        "scheduler": scheduler,
    }
    if out_dir is not None:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        tag = route.value
        registry.write_manifest(out / f"issuance_{tag}.json")
        scheduler.write_manifest(out / f"dispatch_{tag}.json")
    return result
