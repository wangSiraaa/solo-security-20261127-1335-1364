#!/usr/bin/env python3
"""Independent reviewer for the preservation / single-page restoration family.

Each case copies a published ZIP into a fresh temporary directory, extracts it,
and runs the verifier contained *inside* that ZIP.  It never reads
``cabinet/private`` and never imports the cooperative builder.

The negative cases encode the questions the exercise asks:

* a whole-item receipt alone cannot localize the spare/label, and cannot prove
  the picked piece belonged to the entrusted recovery set -> fail at segment;
* issuance basis switched to 乙二 while the on-site spare stays 甲二 -> fail at
  basis;
* the on-site 甲二 withdrawn before signing "restored" -> fail at stock;
* a same-packaged reflowed page used as the old edition -> fail at segment;
* a later-picked spare outside the entrusted set -> fail at spare-auth;
* a repair citing a pre-rotation set/locator after the in-house rotation ->
  fail at stock-locator, while the whole-item and earlier proof are retained;
* a collection whose second repair uses a stale set -> only that repair fails.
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
    expect_break_id: str | None = None
    expect_failure_id: str | None = None
    expect_retained: bool = True


def cases() -> list[Case]:
    return [
        Case("r01-restore-single-page-ok", "zhan-gui-ok.zip", 0, True,
             expect_retained=True),
        Case("r02-basis-switched-to-yi-b2", "zhan-gui-basis-b2.zip", 2, False,
             expect_break_id="issuance-spare-basis",
             expect_failure_id="basis-disagrees-with-used-spare"),
        Case("r03-on-site-spare-withdrawn", "zhan-gui-spare-withdrawn.zip", 2, False,
             expect_break_id="on-site-spare-stock",
             expect_failure_id="used-spare-withdrawn"),
        Case("r04-reflowed-page-as-old-edition", "zhan-gui-reflowed-page.zip", 2, False,
             expect_break_id="segment-register",
             expect_failure_id="segment-digest-mismatch"),
        Case("r05-unentrusted-spare", "zhan-gui-unentrusted-spare.zip", 2, False,
             expect_break_id="repair-record",
             expect_failure_id="spare-not-in-entrusted-set"),
        Case("r06-stale-set-after-rotation", "zhan-gui-rotation-stale-set.zip", 2, False,
             expect_break_id="repair-record",
             expect_failure_id="stale-locator-after-rotation",
             expect_retained=True),
        Case("r07-whole-item-receipt-only", "zhan-gui-whole-item-only.zip", 2, False,
             expect_break_id="segment-register",
             expect_failure_id="segment-register-missing"),
        Case("r08-collection-two-repairs-ok", "zhan-gui-two-repairs-ok.zip", 0, True),
        Case("r09-collection-stale-second-repair", "zhan-gui-two-repairs-stale-second.zip", 2, False,
             expect_break_id="repair-record-2",
             expect_failure_id="stale-locator-after-rotation",
             expect_retained=True),
    ]


def find_bundle_root(stage: Path) -> Path:
    manifests = list(stage.glob("**/manifest.json"))
    if len(manifests) != 1:
        raise RuntimeError(f"expected one manifest.json in staged zip, found {len(manifests)}")
    return manifests[0].parent


def run_case(case: Case) -> dict[str, Any]:
    zip_path = BUNDLES / case.zip_name
    if not zip_path.is_file():
        raise FileNotFoundError(f"missing actual deliverable zip: {zip_path}")

    with tempfile.TemporaryDirectory(prefix=f"restoration-review-{case.name}-") as td:
        stage = Path(td)
        staged_zip = stage / zip_path.name
        shutil.copy2(zip_path, staged_zip)
        with zipfile.ZipFile(staged_zip) as zf:
            zf.extractall(stage)

        bundle = find_bundle_root(stage)
        verifier = bundle / "verify_restoration.py"
        if not verifier.is_file():
            raise RuntimeError("deliverable zip does not contain verify_restoration.py")

        cmd = [sys.executable, str(verifier), str(bundle), "--json",
               "--now", "2026-11-27T09:00:00Z"]
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(stage),
            "PYTHONDONTWRITEBYTECODE": "1",
            "LANG": os.environ.get("LANG", "C.UTF-8"),
        }
        proc = subprocess.run(cmd, cwd=stage, env=env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            report = json.loads(proc.stdout)
        except json.JSONDecodeError:
            report = {"ok": False, "summary": "verifier did not return JSON",
                      "stdout": proc.stdout, "stderr": proc.stderr}

        result: dict[str, Any] = {
            "case": case.name,
            "zip": case.zip_name,
            "exit_code": proc.returncode,
            "expected_exit_code": case.expect_rc,
            "report": report,
            "stderr": proc.stderr,
        }

        failures: list[str] = []
        if proc.returncode != case.expect_rc:
            failures.append(f"exit code {proc.returncode} != expected {case.expect_rc}")
        if report.get("ok") != case.expect_ok:
            failures.append(f"ok={report.get('ok')!r} != expected {case.expect_ok!r}")
        break_id = (report.get("break_at") or {}).get("artifact_id")
        if case.expect_break_id and break_id != case.expect_break_id:
            failures.append(f"break id {break_id!r} != expected {case.expect_break_id!r}")
        fail_ids = {c.get("id") for c in report.get("checks", []) if c.get("status") == "fail"}
        if case.expect_failure_id and case.expect_failure_id not in fail_ids:
            failures.append(f"missing expected failure {case.expect_failure_id}; got {sorted(fail_ids)}")
        if case.expect_retained and case.expect_rc == 2:
            if not report.get("retained_valid_proofs"):
                failures.append("expected retained valid proofs, got none")
        result["expectation_failures"] = failures
        result["passed"] = not failures
        return result


def write_summary(results: list[dict[str, Any]]) -> None:
    REVIEWS.mkdir(parents=True, exist_ok=True)
    for r in results:
        (REVIEWS / f"{r['case']}.json").write_text(
            json.dumps(r, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    passed = sum(1 for r in results if r["passed"])
    lines = [
        "# Preservation / single-page restoration review",
        "",
        f"Passed expectations: **{passed}/{len(results)}**",
        "",
        "Each case was staged from a published ZIP into a fresh temporary directory and",
        "verified by a new Python process using only files inside that staging directory.",
        "",
        "| Case | Exit | Expected | Result | Break / layer |",
        "|---|---:|---:|---|---|",
    ]
    for r in results:
        report = r.get("report") or {}
        b = (report.get("break_at") or {}).get("artifact_id") if report else None
        layers = report.get("layers") or {}
        failed_layers = [k for k, v in layers.items() if v == "fail"]
        extra = b or (", ".join(failed_layers) if failed_layers else "all layers pass")
        status = "PASS EXPECTATION" if r["passed"] else "REVIEW FAILURE"
        lines.append(f"| {r['case']} | {r.get('exit_code', 'ERR')} | {r.get('expected_exit_code', '-')} | "
                     f"{status} | {extra} |")
        if not r["passed"]:
            for f in r.get("expectation_failures", []):
                lines.append(f"| | | | ↳ {f} | |")
    lines += ["", "## Verifier summaries", ""]
    for r in results:
        report = r.get("report") or {}
        lines.append(f"### {r['case']}")
        lines.append("")
        lines.append(f"- expectation: {'passed' if r['passed'] else 'FAILED'}")
        lines.append(f"- summary: {report.get('summary', 'reviewer exception; see expectation failures')}")
        retained = report.get("retained_valid_proofs") or []
        if retained:
            lines.append(f"- retained: {', '.join(retained)}")
        if r["expectation_failures"]:
            lines.append(f"- failures: {json.dumps(r['expectation_failures'], ensure_ascii=False)}")
        lines.append("")
    (REVIEWS / "RESTORATION_REVIEW.md").write_text("\n".join(lines), encoding="utf-8")
    (REVIEWS / "restoration-review-summary.json").write_text(
        json.dumps({"passed": passed, "total": len(results), "results": results},
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    results = []
    unexpected = False
    for case in cases():
        try:
            result = run_case(case)
        except Exception as exc:  # noqa: BLE001 - report and continue
            result = {"case": case.name, "passed": False,
                      "expectation_failures": [f"reviewer exception: {type(exc).__name__}: {exc}"]}
        results.append(result)
        if result["passed"]:
            print(f"PASS {case.name}")
        else:
            unexpected = True
            print(f"FAIL {case.name}: {result.get('expectation_failures')}")
    write_summary(results)
    print(f"\nWrote {REVIEWS / 'RESTORATION_REVIEW.md'}")
    return 1 if unexpected else 0


if __name__ == "__main__":
    raise SystemExit(main())
