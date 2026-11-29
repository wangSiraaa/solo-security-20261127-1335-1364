#!/usr/bin/env python3
"""Independent local reviewer for the sealed contest-intake deliverables.

This models a stranger / external process: it copies only published ZIPs and
the published front page into a fresh temporary directory, extracts them, and
runs the verifier contained in the ZIP.  It never opens ``cabinet/private`` and
never imports the cooperative builder.

Covered expectations
--------------------
sealed-intake  (public page, both custody modes)      -> exit 0
sealed-unseal authorized holder, v1                   -> exit 0
sealed-unseal authorized holder, plaintext mode       -> exit 0
sealed-unseal backup print, no opening                -> exit 2, break opening
sealed-unseal backup print, but no original carrier   -> exit 2, break carrier-witness
sealed-unseal second draft re-sealed under v1 opening -> exit 2, break carrier-witness
sealed-unseal v2 bytes with v1-only opening           -> exit 2, break opening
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
SEALED = DELIVERABLES / "sealed"
BUNDLES = SEALED / "bundles"
REVIEWS = DELIVERABLES / "reviews"


@dataclass(frozen=True)
class Case:
    name: str
    zip_path: Path
    expect_rc: int
    expect_ok: bool
    expect_break_id: str | None = None
    # page comparison dir (published front page), or None
    page_dir: Path | None = None
    now: str = "2026-12-06T09:00:00Z"


def cases() -> list[Case]:
    return [
        Case("s01-public-intake-sealed", SEALED / "public-intake.zip",
             expect_rc=0, expect_ok=True, page_dir=None, now="2026-11-27T09:00:00Z"),
        Case("s02-public-intake-plaintext", SEALED / "public-intake-plain.zip",
             expect_rc=0, expect_ok=True, page_dir=None, now="2026-11-27T09:00:00Z"),
        Case("s03-unseal-authorized-v1", BUNDLES / "unseal-authorized-v1.zip",
             expect_rc=0, expect_ok=True, page_dir=SEALED / "public-intake"),
        Case("s04-unseal-authorized-plaintext", BUNDLES / "unseal-authorized-v1-plain.zip",
             expect_rc=0, expect_ok=True, page_dir=SEALED / "public-intake-plain"),
        Case("s05-backup-print-no-opening", BUNDLES / "unseal-backup-print-only.zip",
             expect_rc=2, expect_ok=False, expect_break_id="opening",
             page_dir=SEALED / "public-intake"),
        Case("s06-backup-print-no-carrier", BUNDLES / "unseal-backup-print-no-carrier.zip",
             expect_rc=2, expect_ok=False, expect_break_id="carrier-witness",
             page_dir=SEALED / "public-intake"),
        Case("s07-carrier-resealed-v2", BUNDLES / "unseal-carrier-resealed-v2.zip",
             expect_rc=2, expect_ok=False, expect_break_id="carrier-witness",
             page_dir=SEALED / "public-intake"),
        Case("s08-v2-bytes-v1-opening", BUNDLES / "unseal-v2-with-v1-opening.zip",
             expect_rc=2, expect_ok=False, expect_break_id="opening",
             page_dir=SEALED / "public-intake"),
        Case("s09-page-swapped-vs-initial", BUNDLES / "unseal-page-swapped.zip",
             expect_rc=2, expect_ok=False, expect_break_id="public-page",
             page_dir=SEALED / "public-intake"),
    ]


def run_case(case: Case) -> dict[str, Any]:
    if not case.zip_path.is_file():
        raise FileNotFoundError(f"missing deliverable zip: {case.zip_path}")
    with tempfile.TemporaryDirectory(prefix=f"sealed-review-{case.name}-") as td:
        stage = Path(td)
        zip_path = stage / case.zip_path.name
        shutil.copy2(case.zip_path, zip_path)
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(stage)
        manifests = list(stage.glob("**/manifest.json"))
        if len(manifests) != 1:
            raise RuntimeError(f"expected one manifest, found {len(manifests)}")
        bundle = manifests[0].parent
        verifier = bundle / "verify_sealed.py"
        if not verifier.is_file():
            raise RuntimeError("bundle does not contain verify_sealed.py")

        # Stage the originally published front page separately (reader-side copy).
        cmd = [sys.executable, str(verifier), str(bundle), "--json", "--now", case.now]
        if case.page_dir is not None:
            page_stage = stage / "front-page-as-published"
            page_stage.mkdir()
            for f in ("page.json", "commitment.json", "arrival-receipt.json"):
                src = case.page_dir / f
                if src.is_file():
                    shutil.copy2(src, page_stage / f)
            cmd += ["--page", str(page_stage)]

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

        failures: list[str] = []
        if proc.returncode != case.expect_rc:
            failures.append(f"exit {proc.returncode} != expected {case.expect_rc}")
        if report.get("ok") is not case.expect_ok:
            failures.append(f"ok={report.get('ok')!r} != expected {case.expect_ok!r}")
        break_id = (report.get("break_at") or {}).get("artifact_id")
        if case.expect_break_id and break_id != case.expect_break_id:
            failures.append(f"break {break_id!r} != expected {case.expect_break_id!r}")
        return {
            "case": case.name,
            "zip": case.zip_path.name,
            "exit_code": proc.returncode,
            "expected_exit_code": case.expect_rc,
            "break_id": break_id,
            "expected_break_id": case.expect_break_id,
            "summary": report.get("summary"),
            "expectation_failures": failures,
            "passed": not failures,
            "stderr": proc.stderr[:300],
        }


def write_summary(results: list[dict[str, Any]]) -> None:
    REVIEWS.mkdir(parents=True, exist_ok=True)
    passed = sum(1 for r in results if r["passed"])
    lines = [
        "# Sealed intake / unsealing — external local-process review",
        "",
        f"Passed expectations: **{passed}/{len(results)}**",
        "",
        "Each case was staged from a published ZIP into a fresh temporary directory and",
        "verified by a new Python process using only files inside that staging directory.",
        "The originally published front page was staged separately and passed via --page.",
        "",
        "| Case | Exit | Expected | Break | Result |",
        "|---|---:|---:|---|---|",
    ]
    for r in results:
        status = "PASS" if r["passed"] else "REVIEW FAILURE"
        lines.append(f"| {r['case']} | {r['exit_code']} | {r['expected_exit_code']} | "
                     f"{r.get('break_id') or ''} | {status} |")
        if not r["passed"]:
            for f in r["expectation_failures"]:
                lines.append(f"| | | | | ↳ {f} |")
    lines += ["", "## Summaries", ""]
    for r in results:
        lines.append(f"### {r['case']}")
        lines.append("")
        lines.append(f"- expectation: {'passed' if r['passed'] else 'FAILED'}")
        lines.append(f"- verifier: {r.get('summary')}")
        if r.get("stderr"):
            lines.append(f"- stderr: `{r['stderr'].replace(chr(10), ' ')}`")
        lines.append("")
    (REVIEWS / "SEALED_REVIEW.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (REVIEWS / "sealed-review-summary.json").write_text(
        json.dumps({"passed": passed, "total": len(results), "results": results},
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    results = []
    bad = False
    for case in cases():
        try:
            result = run_case(case)
        except Exception as exc:  # noqa: BLE001
            result = {"case": case.name, "passed": False,
                      "expectation_failures": [f"reviewer exception: {type(exc).__name__}: {exc}"]}
        results.append(result)
        if result["passed"]:
            print(f"PASS {case.name}")
        else:
            bad = True
            print(f"FAIL {case.name}: {result.get('expectation_failures')}")
    write_summary(results)
    print(f"\nWrote {REVIEWS / 'SEALED_REVIEW.md'}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
