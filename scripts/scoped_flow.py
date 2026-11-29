#!/usr/bin/env python3
"""Scoped trust-correction on-site flow.

Story implemented (all offline, using published ZIPs + signed gazettes only):

1. Pre-trip registration.  The office must ship one *fixed* package that can
   survive either of two plausible future gazette versions.  The day before the
   trip only allows the review seat to re-examine ONE set, so the package we
   choose is the review seat's signed *basis detail* (material form 2), which
   names two independent bases (A-6 and B-9).  Raw historical copies (material
   form 1) would work equally, but only one form can be completed in time.
2. Three on-site checks the next afternoon.  The SAME package material is run
   three times against three different arriving corrections.  The device
   re-verifies every old record page (every signature) each run, then applies
   the correction for that run only.  We log exactly which basis was struck and
   which was retained, and the resulting verdict.

The resulting log is written to ``deliverables/reviews/SCOPED_FLOW.md`` and
``deliverables/reviews/scoped-flow.json``.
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
READER = DELIVERABLES / "reader-originals"
GAZETTES = DELIVERABLES / "gazettes"
REVIEWS = DELIVERABLES / "reviews"

READER_ORIGINAL = "YUEKAN-QIXI-v1.txt"


def extract_zip(zip_path: Path, dest: Path) -> Path:
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(dest)
    manifests = list(dest.glob("**/manifest.json"))
    if len(manifests) != 1:
        raise RuntimeError(f"{zip_path}: expected one manifest, found {len(manifests)}")
    return manifests[0].parent


def verify(bundle: Path, original: Path, gazettes: list[Path]) -> tuple[int, dict[str, Any]]:
    verifier = bundle / "verify_independent.py"
    cmd = [sys.executable, str(verifier), str(bundle), "--original", str(original),
           "--json", "--now", "2026-11-27T09:00:00Z"]
    for g in gazettes:
        cmd += ["--gazette", str(g)]
    proc = subprocess.run(
        cmd, cwd=bundle.parent,
        env={"PATH": os.environ["PATH"], "HOME": str(bundle.parent),
             "PYTHONDONTWRITEBYTECODE": "1"},
        text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError:
        report = {"ok": False, "summary": "verifier returned non-JSON",
                  "stdout": proc.stdout, "stderr": proc.stderr}
    return proc.returncode, report


def summarize(report: dict[str, Any]) -> dict[str, Any]:
    effects = report.get("scope_effects") or {}
    return {
        "ok": report.get("ok"),
        "status": "PASS" if report.get("ok") else "FAIL",
        "struck": effects.get("struck"),
        "retained": effects.get("retained"),
        "surviving_independent_bases": effects.get("surviving_independent_bases"),
        "material_form": effects.get("material_form"),
        "signatures_rechecked": sum(1 for c in report.get("checks", [])
                                    if c.get("id") == "signature-valid"),
        "gazettes_applied": [c.get("message") for c in report.get("checks", [])
                             if c.get("id") == "gazette-applied"],
        "break_at": (report.get("break_at") or {}).get("artifact_id"),
        "summary": report.get("summary"),
    }


def main() -> int:
    original_src = READER / READER_ORIGINAL
    if not original_src.is_file():
        raise FileNotFoundError(original_src)

    gazette_files = {
        "A6": GAZETTES / "gaz-a6-strike.json",
        "B9": GAZETTES / "gaz-b9-strike.json",
        "A-May": GAZETTES / "gaz-a-may-strike.json",
    }
    for g in gazette_files.values():
        if not g.is_file():
            raise FileNotFoundError(f"{g}; run ./coop build first")

    result: dict[str, Any] = {
        "pre_trip": {},
        "onsite": [],
        "decision": {},
    }

    with tempfile.TemporaryDirectory(prefix="scoped-flow-") as td:
        stage = Path(td)

        # --- Pre-trip: review seat re-examines ONE set -> signed basis detail.
        basis_bundle = extract_zip(BUNDLES / "yuekan-basis-detail.zip", stage / "basis")
        dual_bundle = extract_zip(BUNDLES / "yuekan-dual-source.zip", stage / "dual")
        reader = stage / "reader"
        reader.mkdir()
        original = reader / READER_ORIGINAL
        shutil.copy2(original_src, original)

        # Staged, in-bundle gazettes so only staged files are consulted.
        gz = {}
        for name, path in gazette_files.items():
            dst = stage / f"gazette-{name}.json"
            shutil.copy2(path, dst)
            gz[name] = dst

        # The fixed package must survive BOTH plausible first gazettes.  We
        # evaluate both accepted material forms against both futures, then state
        # which single set the review seat could actually complete in time.
        pre = {}
        for label, bundle in (("raw-copies", dual_bundle),
                              ("review-basis-detail", basis_bundle)):
            rc_a, rep_a = verify(bundle, original, [gz["A6"]])
            rc_b, rep_b = verify(bundle, original, [gz["B9"]])
            pre[label] = {
                "handles_gazette_A6": summarize(rep_a),
                "handles_gazette_B9": summarize(rep_b),
                "both_survive": bool(rep_a.get("ok")) and bool(rep_b.get("ok")),
            }
        result["pre_trip"] = {
            "registered_review": "review-seat-2026 re-examined ONE set: the A-6/B-9 basis detail",
            "material_form_chosen": "review-basis-detail",
            "why": ("Only one set can be reviewed the day before the trip; the signed "
                    "basis detail is the fixed package shipped, and it is accepted by "
                    "the receiving policy alongside raw historical copies."),
            "forms": pre,
            "both_forms_survive_both_versions": all(v["both_survive"] for v in pre.values()),
            "chosen_form_survives_both_versions": pre["review-basis-detail"]["both_survive"],
        }

        # --- Three on-site checks, same fixed package, three corrections.
        onsite_specs = [
            ("check-1-A6", [gz["A6"]], True),
            ("check-2-B9", [gz["B9"]], True),       # same fixed package, other version
            ("check-3-A6-and-B9", [gz["A6"], gz["B9"]], False),
        ]
        for name, gaz, expect_ok in onsite_specs:
            rc, report = verify(basis_bundle, original, gaz)
            s = summarize(report)
            s["check"] = name
            s["expected_ok"] = expect_ok
            s["passed"] = (bool(report.get("ok")) == expect_ok)
            result["onsite"].append(s)

    # --- Decision: which material to complete pre-trip, how the device acts.
    result["decision"] = {
        "material_to_complete_before_departure": "review-basis-detail",
        "reason": ("A single fixed package must survive two plausible future gazette "
                   "versions; the review seat can only re-examine one set the day "
                   "before, so we ship its signed source-by-source detail (which names "
                   "A-6 and B-9). Raw historical copies are also accepted but were not "
                   "the one set reviewed in time."),
        "device_behaviour": ("For every arriving gazette the device re-verifies every "
                             "old record page signature, then applies the correction "
                             "ONLY to its (seat, work-date interval). It never voids all "
                             "receipts of an institution by name, and sources that "
                             "derive from the same struck basis collapse into one basis."),
        "outcome": {
            "strike_A6_only": "B-9 survives -> PASS",
            "strike_B9_only": "A-6 survives -> PASS",
            "strike_A6_and_B9": "no independent basis remains -> FAIL (as expected)",
        },
    }

    passed = (result["pre_trip"]["chosen_form_survives_both_versions"]
              and all(s["passed"] for s in result["onsite"]))

    REVIEWS.mkdir(parents=True, exist_ok=True)
    (REVIEWS / "scoped-flow.json").write_text(
        json.dumps({"passed": passed, **result}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")

    lines = [
        "# Scoped trust-correction flow",
        "",
        f"Overall: **{'PASS' if passed else 'FAIL'}**",
        "",
        "All runs used only published ZIPs and signed gazettes staged into a fresh "
        "temporary directory. Each on-site run re-verified every old record page.",
        "",
        "## Pre-trip registration (one review the day before)",
        "",
        f"- material form completed: **{result['pre_trip']['material_form_chosen']}**",
        "",
        "| Material form | Survives gazette A-6 | Survives gazette B-9 | Both |",
        "|---|---|---|---|",
    ]
    for form, info in result["pre_trip"]["forms"].items():
        def cell(ok: bool) -> str:
            return "PASS" if ok else "FAIL"
        lines.append(
            f"| {form} | {cell(info['handles_gazette_A6']['ok'])} | "
            f"{cell(info['handles_gazette_B9']['ok'])} | "
            f"{'PASS' if info['both_survive'] else 'FAIL'} |")
    lines += [
        "",
        f"Chosen: **{result['pre_trip']['material_form_chosen']}** — "
        + result["pre_trip"]["why"],
        "",
        "## Three on-site checks the next afternoon (same fixed package)",
        "",
        "| Check | Correction(s) | Signatures rechecked | Struck | Retained | Verdict |",
        "|---|---|---:|---|---|---|",
    ]
    for s in result["onsite"]:
        lines.append(
            f"| {s['check']} | {', '.join(s['gazettes_applied']) or '—'} | "
            f"{s['signatures_rechecked']} | {s['struck']} | {s['retained']} | "
            f"{'PASS' if s['ok'] else 'FAIL'}{'' if s['passed'] else ' (unexpected)'} |")
    lines += ["", "## Decision", "", f"- complete before departure: "
              f"**{result['decision']['material_to_complete_before_departure']}**",
              f"- {result['decision']['reason']}", "",
              f"- device: {result['decision']['device_behaviour']}", ""]
    (REVIEWS / "SCOPED_FLOW.md").write_text("\n".join(lines), encoding="utf-8")

    print(f"chosen form survives both versions: {result['pre_trip']['chosen_form_survives_both_versions']}")
    print(f"both accepted forms survive both versions: {result['pre_trip']['both_forms_survive_both_versions']}")
    for s in result["onsite"]:
        print(f"{'PASS' if s['passed'] else 'FAIL'} {s['check']}: ok={s['ok']} "
              f"struck={s['struck']} retained={s['retained']}")
    print(f"Wrote {REVIEWS / 'SCOPED_FLOW.md'}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
