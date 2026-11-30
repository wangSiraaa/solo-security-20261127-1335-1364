#!/usr/bin/env python3
"""Admission mutation sequence: seat uniqueness under naive tampering.

A fresh temporary lab using only published ZIPs.  Each step mutates one signed
admission artifact (as an attacker without the desk keys would) and checks the
verifier rejects; a final step shows an honest re-signed semantic defect is
also rejected by rule, not merely by signature.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

os.umask(0o022)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
BUNDLES = ROOT / "deliverables" / "bundles"
REVIEWS = ROOT / "deliverables" / "reviews"


def extract(zip_path: Path, dest: Path) -> Path:
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(dest)
    manifests = list(dest.glob("**/manifest.json"))
    if len(manifests) != 1:
        raise RuntimeError(f"{zip_path}: expected one manifest")
    return manifests[0].parent


def verify(bundle: Path, now: str) -> tuple[int, dict[str, Any]]:
    v = bundle / "verify_admission.py"
    proc = subprocess.run([sys.executable, str(v), str(bundle), "--json", "--now", now],
                          cwd=bundle.parent,
                          env={"PATH": os.environ["PATH"], "HOME": str(bundle.parent),
                               "PYTHONDONTWRITEBYTECODE": "1"},
                          text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError:
        report = {"ok": False, "summary": "non-JSON", "stdout": proc.stdout}
    return proc.returncode, report


def step(name: str, exp: dict[str, Any], rc: int, report: dict[str, Any]) -> dict[str, Any]:
    fails = [c.get("id") for c in report.get("checks", []) if c.get("status") == "fail"]
    ok = rc == exp["rc"] and report.get("ok") is exp["ok"]
    if "fail_id" in exp:
        ok = ok and exp["fail_id"] in fails
    result = {"step": name, "passed": ok, "exit_code": rc, "expected_exit_code": exp["rc"],
              "ok": report.get("ok"), "expected_ok": exp["ok"], "failures": fails,
              "expected_fail_id": exp.get("fail_id"), "summary": report.get("summary")}
    print(f"{'PASS' if ok else 'FAIL'} {name}: rc={rc} fails={fails}")
    if not ok:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def find(bundle: Path, typ: str) -> Path:
    for p in bundle.glob("artifacts/*.json"):
        try:
            if json.loads(p.read_text(encoding="utf-8"))["data"].get("type") == typ:
                return p
        except Exception:  # noqa: BLE001
            continue
    raise FileNotFoundError(typ)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="admission-mutation-") as td:
        stage = Path(td)
        now = "2026-11-26T10:00:00Z"
        work = extract(BUNDLES / "admission-happy-A.zip", stage / "src")
        results: list[dict[str, Any]] = []

        rc, report = verify(work, now)
        results.append(step("1-baseline-happy", {"rc": 0, "ok": True}, rc, report))

        # 2) Edit the decision body without re-signing (signature must fail).
        dec = find(work, "decision")
        env = json.loads(dec.read_text(encoding="utf-8"))
        env["data"]["category"] = "essay"  # forged reassignment
        dec.write_text(json.dumps(env, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        rc, report = verify(work, now)
        results.append(step("2-edit-decision-no-resign",
                            {"rc": 2, "ok": False, "fail_id": "signature-invalid"}, rc, report))

        # 3) Restore, then forge a second seat by cloning the slip (signed file
        #    unchanged, but a second distinct seat_ref appears => rule reject).
        work = extract(BUNDLES / "admission-happy-A.zip", stage / "src2")
        slip = find(work, "admission-slip")
        s = json.loads(slip.read_text(encoding="utf-8"))
        s["data"]["seat_ref"] = "seat-cloned-second"
        s["data"]["registration_no"] = "reg-cloned-second"
        (work / "artifacts" / "cloned-slip.json").write_text(
            json.dumps(s, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        signer = __import__("cooplib.admission", fromlist=["sign"])
        cloned_env = signer.sign(s["data"], "desk")  # honestly signed by the desk
        (work / "artifacts" / "cloned-slip.json").write_text(
            json.dumps(cloned_env, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        m = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
        m["artifacts"].append({"id": "cloned-slip", "path": "artifacts/cloned-slip.json"})
        (work / "manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n",
                                            encoding="utf-8")
        rc, report = verify(work, now)
        results.append(step("3-honest-resigned-second-seat",
                            {"rc": 2, "ok": False, "fail_id": "multiple-seats"}, rc, report))

        # 4) Restore, swap the slip's manuscript digest to the *other* edition
        #    while keeping the decision bound to the original (cross-binding).
        work = extract(BUNDLES / "admission-happy-A.zip", stage / "src3")
        slip = find(work, "admission-slip")
        s = json.loads(slip.read_text(encoding="utf-8"))
        s["data"]["manuscript_sha256"] = "4801" + "0" * 60
        (work / "artifacts" / "digest-swapped-slip.json").write_text(
            json.dumps(__import__("cooplib.admission", fromlist=["sign"]).sign(s["data"], "desk"),
                       ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        m = json.loads((work / "manifest.json").read_text(encoding="utf-8"))
        # Replace the slip artifact in place.
        for a in m["artifacts"]:
            if a["id"] == "admission-slip":
                a["path"] = "artifacts/digest-swapped-slip.json"
        (work / "manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n",
                                            encoding="utf-8")
        rc, report = verify(work, now)
        results.append(step("4-swap-slip-digest-cross-binding",
                            {"rc": 2, "ok": False, "fail_id": "seat-decision-digest-mismatch"},
                            rc, report))

    passed = all(r["passed"] for r in results)
    REVIEWS.mkdir(parents=True, exist_ok=True)
    (REVIEWS / "admission-mutation-sequence.json").write_text(
        json.dumps({"passed": passed, "results": results}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    lines = ["# Admission mutation sequence", "",
             f"Overall: **{'PASS' if passed else 'FAIL'}**", "",
             "All operations ran in a fresh temporary lab using published ZIPs only.", "",
             "| Step | Result | Exit | Failures | Summary |", "|---|---|---:|---|---|"]
    for r in results:
        lines.append(f"| {r['step']} | {'PASS' if r['passed'] else 'FAIL'} | {r['exit_code']} | "
                     f"{', '.join(r['failures'])} | {r['summary']} |")
    (REVIEWS / "ADMISSION_MUTATION_SEQUENCE.md").write_text("\n".join(lines) + "\n",
                                                             encoding="utf-8")
    print(f"\nWrote {REVIEWS / 'ADMISSION_MUTATION_SEQUENCE.md'}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
