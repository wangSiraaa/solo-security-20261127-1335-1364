#!/usr/bin/env python3
"""Independent reviewer for the serial rights/usage bundle.

Models a stranger/library process: it copies only the published rights ZIP into
a fresh temporary directory, extracts it, and runs the verifier *inside* the
extraction with a new Python process.  It never reads ``cabinet/private`` and
never imports the cooperative builder.

It then stages fresh copies for negative/mutation experiments:

  * tampered ledger commitment          -> ledger path broken
  * flipped signature byte in a grant   -> signature-invalid
  * eager route without its local closure update -> the eager route goes stale
    (title use remains open) while the lazy route still closes it; this shows
    the two mechanisms are genuinely different, not the same code twice
  * appended revocation of the unrelated appendix grant -> only the appendix
    closes in volume B; title-endnote/body in A stay readable (inverse case)
  * same-title wrong edition supplied   -> pending, never readable as V1

Expectations are asserted; the summary is written to ``deliverables/reviews``.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

os.umask(0o022)
ROOT = Path(__file__).resolve().parent.parent
DELIVERABLES = ROOT / "deliverables"
BUNDLES = DELIVERABLES / "bundles"
REVIEWS = DELIVERABLES / "reviews"
ZIP_NAME = "rights-serial-usage.zip"


def run_verify(bundle: Path, extra: list[str] | None = None) -> tuple[int, dict[str, Any]]:
    verifier = bundle / "verify_rights.py"
    cmd = [sys.executable, str(verifier), str(bundle), "--json"]
    if extra:
        cmd += extra
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(bundle.parent),
           "PYTHONDONTWRITEBYTECODE": "1", "LANG": os.environ.get("LANG", "C.UTF-8")}
    proc = subprocess.run(cmd, cwd=bundle.parent, env=env, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError:
        report = {"ok": False, "summary": "verifier did not return JSON",
                  "stdout": proc.stdout, "stderr": proc.stderr}
    return proc.returncode, report


def _under(bundle: Path) -> Path:
    return next(bundle.glob("*/manifest.json")).parent


def stage(zip_path: Path, dest: Path) -> Path:
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(dest)
    return _under(dest)


def scenario(report: dict[str, Any], sid: str, route: str = "lazy") -> dict[str, Any]:
    for r in report.get("scenarios", {}).get("results", []):
        if r["scenario_id"] == sid:
            return r.get(route, {})
    return {}


def main() -> int:
    if not (BUNDLES / ZIP_NAME).is_file():
        raise FileNotFoundError(f"run ./coop build first: {BUNDLES / ZIP_NAME}")
    results: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="rights-review-") as td:
        stage_dir = Path(td)

        # ---- 1. standalone happy path from the ZIP -----------------------
        b = stage(BUNDLES / ZIP_NAME, stage_dir / "happy")
        rc, rep = run_verify(b)
        results.append({
            "case": "01-standalone-zip-happy",
            "passed": rc == 0 and rep.get("ok") and
                      rep.get("scenarios", {}).get("passed") == rep.get("scenarios", {}).get("total"),
            "exit_code": rc, "ok": rep.get("ok"),
            "scenarios": rep.get("scenarios", {}).get("passed"),
            "note": "extracted ZIP verified by a new process inside the staging dir",
        })

        # ---- 2. tampered ledger commitment -------------------------------
        b = stage(BUNDLES / ZIP_NAME, stage_dir / "ledger-tamper")
        ledger_path = b / "ledger.json"
        env = json.loads(ledger_path.read_text(encoding="utf-8"))
        env["data"]["entries"][5]["commitment"] = "sha256:" + "00" * 32
        ledger_path.write_text(json.dumps(env, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")
        rc, rep = run_verify(b)
        results.append({
            "case": "02-tampered-ledger-entry",
            "passed": rc == 2 and not rep.get("ok") and
                      any(f["id"] == "signature-invalid" for f in rep.get("failures", [])),
            "exit_code": rc, "ok": rep.get("ok"),
            "note": "editing a ledger entry without re-signing breaks the envelope signature",
        })

        # ---- 3. flipped signature byte in a grant ------------------------
        b = stage(BUNDLES / ZIP_NAME, stage_dir / "grant-sig")
        grant_path = b / "grants" / "G-TITLE.json"
        env = json.loads(grant_path.read_text(encoding="utf-8"))
        sig = env["signature_b64"]
        env["signature_b64"] = ("A" if sig[0] != "A" else "B") + sig[1:]
        grant_path.write_text(json.dumps(env, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8")
        rc, rep = run_verify(b)
        results.append({
            "case": "03-forged-grant-signature",
            "passed": rc == 2 and not rep.get("ok") and
                      any(f["id"] == "signature-invalid" for f in rep.get("failures", [])),
            "exit_code": rc, "ok": rep.get("ok"),
            "note": "a flipped signature byte is rejected",
        })

        # ---- 4. signed eager-stale variant: no local closure propagated ----
        stale_zip = BUNDLES / "rights-serial-eager-stale.zip"
        if stale_zip.is_file():
            b = stage(stale_zip, stage_dir / "eager-stale")
            rc, rep = run_verify(b)
            lazy = scenario(rep, "A-after-title-revocation", "lazy")
            eager = scenario(rep, "A-after-title-revocation", "eager")
            stale = ("A-BING-TITLE" in lazy.get("closed", []) and
                     "A-BING-TITLE" in eager.get("readable", []))
            results.append({
                "case": "04-eager-without-local-closure-goes-stale",
                "passed": stale and rc == 2,
                "exit_code": rc,
                "lazy_closed": lazy.get("closed"),
                "eager_readable": eager.get("readable"),
                "note": "with no local closure update the eager route keeps the revoked "
                        "title use open while the lazy route (recomputed from the ledger) "
                        "still closes it; the routes are genuinely different mechanisms, "
                        "and the divergence is surfaced (exit 2)",
            })
        else:
            results.append({
                "case": "04-eager-without-local-closure-goes-stale",
                "passed": False, "exit_code": None,
                "note": "signed variant rights-serial-eager-stale.zip missing",
            })

        # ---- 5. signed inverse variant: revoke the unrelated appendix ----
        variant_zip = BUNDLES / "rights-serial-appendix-revoked.zip"
        if variant_zip.is_file():
            b = stage(variant_zip, stage_dir / "appendix-revoked")
            rc, rep = run_verify(b)
            a = scenario(rep, "A-appendix-revoked-inverse", "lazy")
            bb = scenario(rep, "B-appendix-revoked-inverse", "lazy")
            ok = (rc == 0 and rep.get("ok") and
                  "B-APPENDIX" in bb.get("closed", []) and
                  "B-JIA-BODY" in bb.get("readable", []) and
                  "A-BING-ENDNOTE" in a.get("readable", []) and
                  "A-JIA-BODY" in a.get("readable", []))
            results.append({
                "case": "05-appendix-revocation-closes-only-appendix",
                "passed": ok, "exit_code": rc, "ok": rep.get("ok"),
                "note": "the inverse case (revoke the unrelated full-text appendix) "
                        "closes only volume B's appendix; 甲's body and 丙's uses in "
                        "volume A survive -- revocation is scoped, not whole-volume",
            })
        else:
            results.append({
                "case": "05-appendix-revocation-closes-only-appendix",
                "passed": False, "exit_code": None, "ok": None,
                "note": "signed variant rights-serial-appendix-revoked.zip missing",
            })

        # ---- 6. same-title wrong edition --------------------------------
        b = stage(BUNDLES / ZIP_NAME, stage_dir / "same-title")
        rc, rep = run_verify(b, ["--scenario", "A-same-title-wrong-edition-pending"])
        # The catalogue already contains this scenario; confirm the invariant.
        inv = rep.get("invariants", {})
        results.append({
            "case": "06-same-title-edition-not-guessed",
            "passed": rc == 0 and inv.get("same_title_edition_not_guessed") is True,
            "exit_code": rc, "ok": rep.get("ok"),
            "note": "a same-title edition with a different digest is pending, never "
                    "silently matched",
        })

    passed = sum(1 for r in results if r["passed"])
    REVIEWS.mkdir(parents=True, exist_ok=True)
    (REVIEWS / "rights-review.json").write_text(
        json.dumps({"passed": passed, "total": len(results), "results": results},
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    lines = ["# Rights/usage independent review", "",
             f"Passed expectations: **{passed}/{len(results)}**", "",
             "Each case was staged from the published ZIP into a fresh temporary",
             "directory and verified by a new process using only files inside it.", "",
             "| Case | Exit | Result | Note |", "|---|---:|---|---|"]
    for r in results:
        lines.append(f"| {r['case']} | {r.get('exit_code', '-')} | "
                     f"{'PASS' if r['passed'] else 'FAIL'} | {r['note']} |")
    (REVIEWS / "RIGHTS_REVIEW.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    for r in results:
        print(f"{'PASS' if r['passed'] else 'FAIL'} {r['case']}")
    print(f"\nWrote {REVIEWS / 'RIGHTS_REVIEW.md'}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
