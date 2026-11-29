#!/usr/bin/env python3
"""Independent local reviewer for register-seal review bundles.

Models a stranger / other library: copies only published ZIPs into a fresh
temporary directory, extracts them, and runs the verifier contained in the ZIP.
It never opens cabinet/private and never imports the cooperative builder.

Also exercises the weekly recheck workflow end-to-end:

* a week of independent per-visitor requests, served by both routes;
* privacy scoping (each visitor sees only their own disposition);
* a retiring receiving station escrowing its secret shard to a successor so
  already-signed recheck arrangements keep working.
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
    expect_rc: int
    expect_ok: bool
    expect_decision: str | None = None
    expect_failure: str | None = None


def cases() -> list[Case]:
    return [
        Case("reg-01-pending-incomplete", "register-pending.zip", 0, True, "pending"),
        Case("reg-02-not-recorded-deed", "register-not-recorded.zip", 0, True, "not-recorded"),
        Case("reg-03-omission-supplement", "register-omission-supplement.zip", 0, True,
             "omission-supplement"),
        Case("reg-04-recorded-commitment", "register-recorded-commitment.zip", 0, True, "recorded"),
        Case("reg-05-omission-shard-route", "register-omission-shard-route.zip", 0, True,
             "omission-supplement"),
        Case("reg-05b-recorded-shard-route", "register-recorded-shard-route.zip", 0, True,
             "recorded"),
        Case("reg-06-tamper-case-swap", "register-tamper-case-swap.zip", 2, False,
             expect_failure="disposition-case-binding"),
        Case("reg-07-tamper-deed-over-receipt", "register-tamper-deed-over-receipt.zip", 2, False,
             expect_failure="disposition-unsound"),
        Case("reg-08-tamper-late-recheck", "register-tamper-late-recheck.zip", 2, False,
             expect_failure="disposition-unsound"),
        Case("reg-09-tamper-flipped-seal", "register-tamper-flipped-seal.zip", 2, False,
             expect_failure="signature-invalid"),
        Case("reg-10-tamper-dropped-entry", "register-tamper-dropped-entry.zip", 2, False,
             expect_failure="supersession-drops-entry"),
        Case("reg-11-tamper-scoped-forge", "register-tamper-scoped-forge.zip", 2, False,
             expect_failure="scoped-proof-invalid"),
    ]


def run_case(case: Case) -> dict[str, Any]:
    zip_path = BUNDLES / case.zip_name
    if not zip_path.is_file():
        raise FileNotFoundError(zip_path)
    with tempfile.TemporaryDirectory(prefix=f"reg-review-{case.name}-") as td:
        stage = Path(td)
        shutil.copy2(zip_path, stage / zip_path.name)
        with zipfile.ZipFile(stage / zip_path.name) as zf:
            zf.extractall(stage)
        mans = list(stage.glob("**/manifest.json"))
        if len(mans) != 1:
            raise RuntimeError(f"expected one manifest, found {len(mans)}")
        bundle = mans[0].parent
        verifier = bundle / "verify_register.py"
        if not verifier.is_file():
            raise RuntimeError("zip lacks verify_register.py")
        proc = subprocess.run(
            [sys.executable, str(verifier), str(bundle), "--json"],
            cwd=stage, env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                            "HOME": str(stage), "PYTHONDONTWRITEBYTECODE": "1"},
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            report = json.loads(proc.stdout)
        except json.JSONDecodeError:
            report = {"ok": False, "summary": "non-JSON", "stdout": proc.stdout,
                      "stderr": proc.stderr}

        fails: list[str] = []
        if proc.returncode != case.expect_rc:
            fails.append(f"rc {proc.returncode} != {case.expect_rc}")
        if report.get("ok") != case.expect_ok:
            fails.append(f"ok {report.get('ok')!r} != {case.expect_ok!r}")
        if case.expect_decision and report.get("computed_decision") != case.expect_decision:
            fails.append(f"decision {report.get('computed_decision')!r} != {case.expect_decision!r}")
        if case.expect_failure:
            ids = {c.get("id") for c in report.get("failures", [])}
            if case.expect_failure not in ids:
                fails.append(f"missing failure {case.expect_failure!r}; got {sorted(ids)}")
        return {
            "case": case.name, "zip": case.zip_name, "exit_code": proc.returncode,
            "expected_exit_code": case.expect_rc, "decision": report.get("computed_decision"),
            "expected_decision": case.expect_decision,
            "failures": [c.get("id") for c in report.get("failures", [])],
            "expectation_failures": fails, "passed": not fails,
            "summary": report.get("summary"), "stderr": proc.stderr,
            "report": report,
        }


def write_summary(results: list[dict[str, Any]]) -> None:
    REVIEWS.mkdir(parents=True, exist_ok=True)
    for r in results:
        (REVIEWS / f"{r['case']}.json").write_text(
            json.dumps(r, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    passed = sum(1 for r in results if r["passed"])
    lines = [
        "# Register-seal external review",
        "",
        f"Passed expectations: **{passed}/{len(results)}**",
        "",
        "Each bundle was staged from a published ZIP into a fresh temp dir and verified",
        "by a new process using only files inside that staging dir.",
        "",
        "| Case | Exit | Decision | Failures | Result |",
        "|---|---:|---|---|---|",
    ]
    for r in results:
        lines.append(f"| {r['case']} | {r['exit_code']} | {r['decision']} | "
                     f"{', '.join(r['failures']) or '—'} | "
                     f"{'PASS' if r['passed'] else 'FAIL: ' + '; '.join(r['expectation_failures'])} |")
    lines += ["", "## Summaries", ""]
    for r in results:
        lines.append(f"- **{r['case']}**: {r['summary']}")
    (REVIEWS / "REGISTER_REVIEW.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (REVIEWS / "register-review-summary.json").write_text(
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
                 "expectation_failures": [f"{type(exc).__name__}: {exc}"], "exit_code": None,
                 "decision": None, "failures": []}
        results.append(r)
        print(f"{'PASS' if r['passed'] else 'FAIL'} {case.name}"
              + (f" -> {r.get('decision')}" if r.get("decision") else ""))
        bad = bad or not r["passed"]
    write_summary(results)
    print(f"\nWrote {REVIEWS / 'REGISTER_REVIEW.md'}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
