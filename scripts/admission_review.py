#!/usr/bin/env python3
"""Independent reviewer for the event admission layer.

Like ``external_review.py`` for the archive evidence chain, this copies only
published admission ZIPs into a fresh temporary directory and runs the verifier
*inside the ZIP* in a new Python process with a minimal environment.  It never
opens ``cabinet/private`` and never imports the cooperative builder.

Both implementation routes (A: per-event participation id; B: occupancy
write-back with no stable id) are exercised.  Negative bundles that are
correctly signed but semantically invalid must be rejected.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

os.umask(0o022)
WORKSPACE = Path(__file__).resolve().parent.parent
DELIVERABLES = WORKSPACE / "deliverables"
BUNDLES = DELIVERABLES / "bundles"
REVIEWS = DELIVERABLES / "reviews"


@dataclass(frozen=True)
class Case:
    name: str
    zip_name: str
    now: str
    expect_rc: int
    expect_ok: bool
    expect_fail_id: str | None = None


def cases() -> list[Case]:
    n26 = "2026-11-26T10:00:00Z"
    n27 = "2027-03-01T10:00:00Z"
    return [
        # Happy paths, both routes.
        Case("a01-happy-A", "admission-happy-A.zip", n26, 0, True),
        Case("a02-happy-B", "admission-happy-B.zip", n26, 0, True),
        # Duplicate same-version folds to one seat.
        Case("a03-duplicate-A", "admission-duplicate-A.zip", n26, 0, True),
        Case("a04-duplicate-B", "admission-duplicate-B.zip", n26, 0, True),
        # Closed category cannot be ticketed.
        Case("a05-category-closed-A", "admission-category-closed-A.zip", n26, 0, True),
        Case("a06-category-closed-B", "admission-category-closed-B.zip", n26, 0, True),
        # Later re-edited same-name edition is rejected at evidence check.
        Case("a07-swap-rejected-A", "admission-swap-rejected-A.zip", n26, 0, True),
        # Lost-receipt appeal + cross-year re-registration, both routes.
        Case("a08-appeal-crossyear-A", "admission-appeal-crossyear-A.zip", n27, 0, True),
        Case("a09-appeal-crossyear-B", "admission-appeal-crossyear-B.zip", n27, 0, True),
        # Acceptance -> occupancy break recovered to a single seat.
        Case("a10-occupancy-break-B", "admission-occupancy-break-B.zip", n26, 0, True),
        # Withdrawal conditions: allowed before ticket, refused after.
        Case("a11-withdrawal-A", "admission-withdrawal-A.zip", n26, 0, True),
        Case("a12-withdrawal-B", "admission-withdrawal-B.zip", n26, 0, True),
        # Correctly-signed but semantically invalid -> must be rejected.
        Case("a90-negative-leak-handle", "admission-negative-leak-handle.zip", n26, 2, False,
             "private-handle-leak"),
        Case("a91-negative-extra-activity", "admission-negative-extra-activity.zip", n26, 2, False,
             "qualification-extra-fields"),
        Case("a92-negative-double-seat", "admission-negative-double-seat.zip", n26, 2, False,
             "multiple-seats"),
        Case("a93-negative-closed-ticket", "admission-negative-closed-ticket.zip", n26, 2, False,
             "closed-category-ticketed"),
        Case("a94-negative-decision-before-occupancy",
             "admission-negative-late-decision-before-occupancy.zip", n26, 2, False,
             "decision-before-occupancy"),
        Case("a95-negative-withdraw-after-ticket",
             "admission-negative-withdraw-after-ticket.zip", n26, 2, False,
             "withdrawn-seat-ticketed"),
    ]


def find_root(stage: Path) -> Path:
    manifests = list(stage.glob("**/manifest.json"))
    if len(manifests) != 1:
        raise RuntimeError(f"expected one manifest.json, found {len(manifests)}")
    return manifests[0].parent


def run_case(case: Case) -> dict[str, Any]:
    zip_path = BUNDLES / case.zip_name
    if not zip_path.is_file():
        raise FileNotFoundError(f"missing admission deliverable zip: {zip_path}")
    with tempfile.TemporaryDirectory(prefix=f"admission-review-{case.name}-") as td:
        stage = Path(td)
        staged = stage / zip_path.name
        shutil.copy2(zip_path, staged)
        with zipfile.ZipFile(staged) as zf:
            zf.extractall(stage)
        bundle = find_root(stage)
        verifier = bundle / "verify_admission.py"
        if not verifier.is_file():
            raise RuntimeError("deliverable zip does not contain verify_admission.py")
        cmd = [sys.executable, str(verifier), str(bundle), "--json", "--now", case.now]
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(stage),
               "PYTHONDONTWRITEBYTECODE": "1", "LANG": os.environ.get("LANG", "C.UTF-8")}
        proc = subprocess.run(cmd, cwd=stage, env=env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            report = json.loads(proc.stdout)
        except json.JSONDecodeError:
            report = {"ok": False, "summary": "verifier did not return JSON",
                      "stdout": proc.stdout, "stderr": proc.stderr}

        fails = [c.get("id") for c in report.get("checks", []) if c.get("status") == "fail"]
        expectation_failures: list[str] = []
        if proc.returncode != case.expect_rc:
            expectation_failures.append(f"exit {proc.returncode} != {case.expect_rc}")
        if report.get("ok") != case.expect_ok:
            expectation_failures.append(f"ok={report.get('ok')!r} != {case.expect_ok!r}")
        if case.expect_fail_id and case.expect_fail_id not in fails:
            expectation_failures.append(
                f"missing expected failure {case.expect_fail_id!r}; got {fails}")
        result = {
            "case": case.name,
            "zip": case.zip_name,
            "route": "B" if case.zip_name.endswith("-B.zip") else "A",
            "exit_code": proc.returncode,
            "expected_exit_code": case.expect_rc,
            "ok": report.get("ok"),
            "failures": fails,
            "summary": report.get("summary"),
            "expectation_failures": expectation_failures,
            "passed": not expectation_failures,
        }
        return result


def write_summary(results: list[dict[str, Any]]) -> None:
    REVIEWS.mkdir(parents=True, exist_ok=True)
    for r in results:
        (REVIEWS / f"{r['case']}.json").write_text(
            json.dumps(r, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    passed = sum(1 for r in results if r["passed"])
    lines = [
        "# Event admission external review",
        "",
        f"Passed expectations: **{passed}/{len(results)}**",
        "",
        "Each case was staged from a published admission ZIP into a fresh temporary",
        "directory and verified by a new Python process using only the files inside",
        "that staging directory. Both routes (A and B) are exercised, including",
        "correctly-signed-but-invalid negatives that must be rejected.",
        "",
        "| Case | Route | Exit | Expected | Result | Failure(s) |",
        "|---|---|---:|---:|---|---|",
    ]
    for r in results:
        fails = ", ".join(r.get("failures") or [])
        status = "PASS EXPECTATION" if r["passed"] else "REVIEW FAILURE"
        lines.append(f"| {r['case']} | {r.get('route','')} | {r.get('exit_code')} | "
                     f"{r.get('expected_exit_code')} | {status} | {fails} |")
        for f in r.get("expectation_failures", []):
            lines.append(f"| | | | | ↳ {f} | |")
    lines += ["", "## Summaries", ""]
    for r in results:
        lines.append(f"### {r['case']}")
        lines.append("")
        lines.append(f"- expectation: {'passed' if r['passed'] else 'FAILED'}")
        lines.append(f"- summary: {r.get('summary')}")
        lines.append("")
    (REVIEWS / "ADMISSION_REVIEW.md").write_text("\n".join(lines), encoding="utf-8")
    (REVIEWS / "admission-review-summary.json").write_text(
        json.dumps({"passed": passed, "total": len(results), "results": results},
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    results = []
    bad = False
    for case in cases():
        try:
            r = run_case(case)
        except Exception as exc:  # noqa: BLE001
            r = {"case": case.name, "passed": False,
                 "expectation_failures": [f"reviewer exception: {type(exc).__name__}: {exc}"]}
        results.append(r)
        if r["passed"]:
            print(f"PASS {case.name}")
        else:
            bad = True
            print(f"FAIL {case.name}: {r.get('expectation_failures')}")
    write_summary(results)
    print(f"\nWrote {REVIEWS / 'ADMISSION_REVIEW.md'}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
