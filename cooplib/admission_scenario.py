"""Build event admission evidence bundles from real, independently verified chains.

The record clerk here does what a real one would: it runs the *published*
independent verifier against the *published* archive evidence bundle, and only
a verified result becomes the evidence reference behind an event-limited
qualification.  Nothing from ``cabinet/private`` is copied into the bundles.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from cooplib.admission import (
    SeatLedger,
    authority_data,
    event_policy_data,
    participant_handle,
    qualification_data,
    sign,
    slip_data,
)
from cooplib.common import (
    BUNDLE_DIR,
    DELIVERABLES,
    READER_DIR,
    TRUST_DIR,
    sha256_file,
    write_json,
)

VERIFIER = DELIVERABLES / "verify_independent.py"
ADMISSION_VERIFIER = DELIVERABLES / "verify_admission.py"

NOW_2026 = "2026-11-26T09:00:00Z"
NOW_2027 = "2027-02-10T09:00:00Z"

EVENT_2026 = {
    "event_id": "READERS-CHOICE-2026",
    "title": "年度读本评稿 2026",
    "deadline": "2026-11-25T23:59:59Z",
    "categories": {
        "poetry": {"capacity": 2, "open": True},
        "essay": {"capacity": 2, "open": True},
    },
    "now": NOW_2026,
}

EVENT_2027 = {
    "event_id": "READERS-CHOICE-2027",
    "title": "年度读本评稿 2027",
    "deadline": "2027-02-08T23:59:59Z",
    "categories": {
        "poetry": {"capacity": 2, "open": True},
        "essay": {"capacity": 2, "open": True},
    },
    "now": NOW_2027,
}

# Real source evidence: published ZIPs + the reader's own original.
SOURCE_DENGYING = {
    "zip": BUNDLE_DIR / "dengying-registry-timely.zip",
    "original": READER_DIR / "DENG-YING-v1-tui.txt",
    "digest_v1": sha256_file(READER_DIR / "DENG-YING-v1-tui.txt"),
}
SOURCE_DENGYING_V2 = {
    "zip": BUNDLE_DIR / "dengying-registry-timely.zip",
    "original": READER_DIR / "DENG-YING-v2-qiao.txt",
    "digest_v2": sha256_file(READER_DIR / "DENG-YING-v2-qiao.txt"),
}
SOURCE_QIXIA = {
    "zip": BUNDLE_DIR / "qixia-crosslibrary.zip",
    "original": None,
}


def run_real_verifier(source: dict[str, Any], now: str) -> tuple[int, dict[str, Any]]:
    """Run the delivered independent verifier in a separate process."""
    if not VERIFIER.is_file():
        raise FileNotFoundError("run ./coop build first (missing verify_independent.py)")
    cmd = [sys.executable, str(VERIFIER), str(source["zip"]), "--json",
           "--now", now]
    if source.get("original"):
        cmd += ["--original", str(source["original"])]
    proc = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError:
        report = {"ok": False, "summary": "verifier returned non-JSON", "stdout": proc.stdout}
    return proc.returncode, report


def fresh_bundle(name: str) -> Path:
    bundle = BUNDLE_DIR / name
    if bundle.exists():
        shutil.rmtree(bundle)
    bundle.mkdir(parents=True)
    shutil.copytree(TRUST_DIR, bundle / "trust", dirs_exist_ok=True)
    shutil.copy2(ADMISSION_VERIFIER, bundle / "verify_admission.py")
    (bundle / "verify_admission.py").chmod(0o755)
    emit(bundle, "admission-authority.json", authority_data(), "governance")
    return bundle


def emit(bundle: Path, rel: str, data: dict[str, Any], role: str) -> tuple[str, str]:
    env = sign(data, role)
    path = bundle / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(env, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return rel, sha256_file(path)


def zip_bundle(bundle: Path) -> Path:
    base = BUNDLE_DIR / bundle.name
    return Path(shutil.make_archive(str(base), "zip", root_dir=bundle.parent,
                                    base_dir=bundle.name))


def _event_policy(bundle: Path, conf: dict[str, Any]) -> str:
    rel, _ = emit(bundle, "event-policy.json",
                  event_policy_data(conf["event_id"], conf["title"], conf["categories"],
                                    conf["deadline"], conf["now"]),
                  "governance")
    return rel


def _evidence_summary(source: dict[str, Any], rc: int, report: dict[str, Any],
                      now: str) -> dict[str, Any]:
    return {
        "verified": rc == 0 and bool(report.get("ok")),
        "verifier_exit": rc,
        "evidence_bundle_sha256": sha256_file(source["zip"]),
        "verified_at": now,
    }


def _seat_snapshot(ledger: SeatLedger) -> dict[str, Any]:
    return {
        "type": "seat-ledger",
        "schema": "admission-seat-ledger/1",
        "event_id": ledger.event_id,
        "route": ledger.route,
        "seats": ledger.public_seats(),
        "decisions": ledger.public_decisions(),
        "closure": ledger.closure,
    }


def _trace(ledger: SeatLedger) -> dict[str, Any]:
    return {
        "type": "receiving-trace",
        "schema": "admission-receiving-trace/1",
        "event_id": ledger.event_id,
        "route": ledger.route,
        "entries": ledger.occupancy_log,
    }


def _manifest(bundle: Path, *, event_id: str, route: str, claim: str,
              artifacts: list[dict[str, Any]], expect: dict[str, Any]) -> Path:
    manifest = {
        "schema": "admission-manifest/1",
        "event_id": event_id,
        "route": route,
        "claim": claim,
        "event_policy": "event-policy.json",
        "authority": "admission-authority.json",
        "trust_dir": "trust",
        "artifacts": [{"id": "admission-authority", "path": "admission-authority.json"}] + artifacts,
        "expect": expect,
    }
    write_json(bundle / "manifest.json", manifest)
    return bundle


# ------------------------------- scenarios ---------------------------------

def build_happy(route: str) -> Path:
    conf = EVENT_2026
    bundle = fresh_bundle(f"admission-happy-{route}")
    policy_rel = _event_policy(bundle, conf)
    rc, report = run_real_verifier(SOURCE_DENGYING, conf["now"])
    handle = participant_handle("seed-heng-2026", conf["event_id"])

    q = qualification_data(conf["event_id"], "poetry", "DENG-YING-LU", "v1-tui",
                           SOURCE_DENGYING["digest_v1"],
                           _evidence_summary(SOURCE_DENGYING, rc, report, conf["now"]),
                           route, handle, conf["now"])
    _, q_sha = emit(bundle, "artifacts/qualification.json", q, "clerk")

    ledger = SeatLedger(conf["event_id"], route, event_policy_data(
        conf["event_id"], conf["title"], conf["categories"], conf["deadline"], conf["now"]))
    result, seat = ledger.occupy(handle, SOURCE_DENGYING["digest_v1"], "v1-tui",
                                 "DENG-YING-LU", "poetry", conf["now"])
    assert result == "CLAIMED", result
    pid = seat.get("participation_id")
    slip = slip_data(conf["event_id"], "poetry", seat["registration_no"], seat["seat_ref"],
                     SOURCE_DENGYING["digest_v1"], "v1-tui", q_sha, conf["now"], route, pid)
    _, _ = emit(bundle, "artifacts/admission-slip.json", slip, "desk")
    dres, decision = ledger.decide(seat, conf["now"])
    assert dres == "ISSUED", dres
    _, _ = emit(bundle, "artifacts/decision.json", decision, "board")
    _, _ = emit(bundle, "artifacts/seat-ledger.json", _seat_snapshot(ledger), "clerk")
    _, _ = emit(bundle, "artifacts/receiving-trace.json", _trace(ledger), "clerk")

    expect = {
        "requires_usable_qualification": True,
        "evidence_verified": True,
        "seats_total": 1,
        "decisions_total": 1,
        "digest_category_counts": [{"digest": SOURCE_DENGYING["digest_v1"],
                                    "category": "poetry", "count": 1}],
    }
    _manifest(bundle, event_id=conf["event_id"], route=route, claim="admission",
              artifacts=[{"id": "event-policy", "path": policy_rel},
                         {"id": "qualification", "path": "artifacts/qualification.json"},
                         {"id": "admission-slip", "path": "artifacts/admission-slip.json"},
                         {"id": "decision", "path": "artifacts/decision.json"},
                         {"id": "seat-ledger", "path": "artifacts/seat-ledger.json"},
                         {"id": "receiving-trace", "path": "artifacts/receiving-trace.json"}],
              expect=expect)
    return zip_bundle(bundle)


def build_duplicate(route: str) -> Path:
    conf = EVENT_2026
    bundle = fresh_bundle(f"admission-duplicate-{route}")
    policy_rel = _event_policy(bundle, conf)
    rc, report = run_real_verifier(SOURCE_DENGYING, conf["now"])
    handle = participant_handle("seed-heng-2026", conf["event_id"])

    q = qualification_data(conf["event_id"], "poetry", "DENG-YING-LU", "v1-tui",
                           SOURCE_DENGYING["digest_v1"],
                           _evidence_summary(SOURCE_DENGYING, rc, report, conf["now"]),
                           route, handle, conf["now"])
    _, q_sha = emit(bundle, "artifacts/qualification.json", q, "clerk")

    ledger = SeatLedger(conf["event_id"], route, event_policy_data(
        conf["event_id"], conf["title"], conf["categories"], conf["deadline"], conf["now"]))
    r1, seat = ledger.occupy(handle, SOURCE_DENGYING["digest_v1"], "v1-tui",
                             "DENG-YING-LU", "poetry", conf["now"])
    assert r1 == "CLAIMED"
    pid = seat.get("participation_id")
    slip1 = slip_data(conf["event_id"], "poetry", seat["registration_no"], seat["seat_ref"],
                      SOURCE_DENGYING["digest_v1"], "v1-tui", q_sha, conf["now"], route, pid)
    emit(bundle, "artifacts/slip-1.json", slip1, "desk")

    # Second submission of the same exact version in the same category.
    r2, seat2 = ledger.occupy(handle, SOURCE_DENGYING["digest_v1"], "v1-tui",
                              "DENG-YING-LU", "poetry", conf["now"])
    assert r2 == "ALREADY"
    notice = {
        "type": "occupancy-notice",
        "schema": "admission-occupancy-notice/1",
        "event_id": conf["event_id"],
        "result": "ALREADY",
        "seat_ref": seat["seat_ref"],
        "registration_no": seat["registration_no"],
        "manuscript_sha256": SOURCE_DENGYING["digest_v1"],
        "issued_at": conf["now"],
        "statement": "Same registrant submitted the same exact version again; folds to the existing single seat.",
    }
    emit(bundle, "artifacts/duplicate-notice.json", notice, "desk")

    dres, decision = ledger.decide(seat, conf["now"])
    assert dres == "ISSUED"
    emit(bundle, "artifacts/decision.json", decision, "board")
    emit(bundle, "artifacts/seat-ledger.json", _seat_snapshot(ledger), "clerk")
    emit(bundle, "artifacts/receiving-trace.json", _trace(ledger), "clerk")

    expect = {
        "requires_usable_qualification": True,
        "duplicate_folds": True,
        "seats_total": 1,
        "decisions_total": 1,
        "digest_category_counts": [{"digest": SOURCE_DENGYING["digest_v1"],
                                    "category": "poetry", "count": 1}],
    }
    _manifest(bundle, event_id=conf["event_id"], route=route, claim="duplicate-single-seat",
              artifacts=[{"id": "event-policy", "path": policy_rel},
                         {"id": "qualification", "path": "artifacts/qualification.json"},
                         {"id": "slip-1", "path": "artifacts/slip-1.json"},
                         {"id": "duplicate-notice", "path": "artifacts/duplicate-notice.json"},
                         {"id": "decision", "path": "artifacts/decision.json"},
                         {"id": "seat-ledger", "path": "artifacts/seat-ledger.json"},
                         {"id": "receiving-trace", "path": "artifacts/receiving-trace.json"}],
              expect=expect)
    return zip_bundle(bundle)


def build_category_closed(route: str) -> Path:
    conf = EVENT_2026
    bundle = fresh_bundle(f"admission-category-closed-{route}")
    policy_rel = _event_policy(bundle, conf)
    rc, report = run_real_verifier(SOURCE_DENGYING, conf["now"])
    handle = participant_handle("seed-heng-2026", conf["event_id"])

    q = qualification_data(conf["event_id"], "poetry", "DENG-YING-LU", "v1-tui",
                           SOURCE_DENGYING["digest_v1"],
                           _evidence_summary(SOURCE_DENGYING, rc, report, conf["now"]),
                           route, handle, conf["now"])
    _, q_sha = emit(bundle, "artifacts/qualification.json", q, "clerk")

    ledger = SeatLedger(conf["event_id"], route, event_policy_data(
        conf["event_id"], conf["title"], conf["categories"], conf["deadline"], conf["now"]))
    r1, seat = ledger.occupy(handle, SOURCE_DENGYING["digest_v1"], "v1-tui",
                             "DENG-YING-LU", "poetry", conf["now"])
    assert r1 == "CLAIMED"
    pid = seat.get("participation_id")
    slip = slip_data(conf["event_id"], "poetry", seat["registration_no"], seat["seat_ref"],
                     SOURCE_DENGYING["digest_v1"], "v1-tui", q_sha, conf["now"], route, pid)
    emit(bundle, "artifacts/admission-slip.json", slip, "desk")

    # This event stops accepting the category after admission was filed.
    closure = ledger.close_category("poetry", conf["now"])
    _, _ = emit(bundle, "artifacts/category-closure.json", closure, "governance")

    # The review side still cannot open a ticket.
    dres, decision = ledger.decide(seat, conf["now"])
    assert dres == "CATEGORY_CLOSED", dres
    assert decision is None
    emit(bundle, "artifacts/seat-ledger.json", _seat_snapshot(ledger), "clerk")
    emit(bundle, "artifacts/receiving-trace.json", _trace(ledger), "clerk")

    expect = {
        "requires_usable_qualification": True,
        "category_closed_blocks_ticket": True,
        "seats_total": 1,
        "decisions_total": 0,
        "closed_category": "poetry",
    }
    _manifest(bundle, event_id=conf["event_id"], route=route, claim="category-closed",
              artifacts=[{"id": "event-policy", "path": policy_rel},
                         {"id": "qualification", "path": "artifacts/qualification.json"},
                         {"id": "admission-slip", "path": "artifacts/admission-slip.json"},
                         {"id": "category-closure", "path": "artifacts/category-closure.json"},
                         {"id": "seat-ledger", "path": "artifacts/seat-ledger.json"},
                         {"id": "receiving-trace", "path": "artifacts/receiving-trace.json"}],
              expect=expect)
    return zip_bundle(bundle)


def build_swap_rejected() -> Path:
    conf = EVENT_2026
    route = "A"
    bundle = fresh_bundle("admission-swap-rejected-A")
    policy_rel = _event_policy(bundle, conf)
    handle = participant_handle("seed-swap", conf["event_id"])

    # 1) The first, compliant original (v1) is verified and *retains* its
    #    qualification and registration seat.
    rc1, report1 = run_real_verifier(SOURCE_DENGYING, conf["now"])
    assert rc1 == 0 and report1.get("ok")
    q = qualification_data(conf["event_id"], "poetry", "DENG-YING-LU", "v1-tui",
                           SOURCE_DENGYING["digest_v1"],
                           _evidence_summary(SOURCE_DENGYING, rc1, report1, conf["now"]),
                           route, handle, conf["now"])
    _, q_sha = emit(bundle, "artifacts/qualification.json", q, "clerk")
    ledger = SeatLedger(conf["event_id"], route, event_policy_data(
        conf["event_id"], conf["title"], conf["categories"], conf["deadline"], conf["now"]))
    r1, seat = ledger.occupy(handle, SOURCE_DENGYING["digest_v1"], "v1-tui",
                             "DENG-YING-LU", "poetry", conf["now"])
    assert r1 == "CLAIMED"
    slip = slip_data(conf["event_id"], "poetry", seat["registration_no"], seat["seat_ref"],
                     SOURCE_DENGYING["digest_v1"], "v1-tui", q_sha, conf["now"], route,
                     seat.get("participation_id"))
    emit(bundle, "artifacts/admission-slip.json", slip, "desk")

    # 2) The reader then swaps in a *later, re-edited same-name* version (v2)
    #    that was never witnessed before the activity.  The record clerk checks
    #    it against the real chain and it fails: the digest is not the witnessed
    #    edition, so a replacement qualification is refused.  v1's seat stands.
    rc, report = run_real_verifier(SOURCE_DENGYING_V2, conf["now"])
    check = {
        "type": "evidence-check",
        "schema": "admission-evidence-check/1",
        "event_id": conf["event_id"],
        "manuscript_id": "DENG-YING-LU",
        "edition": "v2-qiao",
        "manuscript_sha256": SOURCE_DENGYING_V2["digest_v2"],
        "replaces_edition": "v1-tui",
        "evidence_bundle_sha256": sha256_file(SOURCE_DENGYING_V2["zip"]),
        "verifier_exit": rc,
        "verified": rc == 0 and bool(report.get("ok")),
        "reason": "reader supplied a later re-edited same-name version; its digest is not bound by any original-time receipt",
        "break_at": (report.get("break_at") or {}).get("artifact_id"),
        "checked_at": conf["now"],
    }
    assert check["verified"] is False
    _, _ = emit(bundle, "artifacts/evidence-check.json", check, "clerk")
    refusal = {
        "type": "qualification-refusal",
        "schema": "admission-qualification-refusal/1",
        "event_id": conf["event_id"],
        "category": "poetry",
        "manuscript_sha256": SOURCE_DENGYING_V2["digest_v2"],
        "replaces_edition": "v1-tui",
        "result": "REFUSED",
        "reason": "evidence-check did not verify; the first compliant original and its registration qualification are retained",
        "issued_at": conf["now"],
    }
    _, _ = emit(bundle, "artifacts/refusal.json", refusal, "clerk")
    emit(bundle, "artifacts/receiving-trace.json", {
        "type": "receiving-trace", "schema": "admission-receiving-trace/1",
        "event_id": conf["event_id"], "route": route,
        "entries": [
            {"seq": 1, "action": "evidence-check", "result": "VERIFIED",
             "edition": "v1-tui", "at": conf["now"], "verifier_exit": rc1},
            {"seq": 2, "action": "occupy", "result": "CLAIMED", "at": conf["now"]},
            {"seq": 3, "action": "admission-slip", "result": "ISSUED",
             "edition": "v1-tui", "at": conf["now"]},
            {"seq": 4, "action": "evidence-check", "result": "FAILED",
             "edition": "v2-qiao", "at": conf["now"], "verifier_exit": rc},
            {"seq": 5, "action": "qualification-refusal", "result": "REFUSED",
             "edition": "v2-qiao", "at": conf["now"]},
        ],
    }, "clerk")
    emit(bundle, "artifacts/seat-ledger.json", _seat_snapshot(ledger), "clerk")

    expect = {
        "requires_usable_qualification": True,
        "evidence_verified": True,
        "swap_edition_rejected": True,
        "retains_first_compliant_edition": True,
        "seats_total": 1,
        "decisions_total": 0,
        "digest_category_counts": [{"digest": SOURCE_DENGYING["digest_v1"],
                                    "category": "poetry", "count": 1}],
    }
    _manifest(bundle, event_id=conf["event_id"], route=route, claim="swap-rejected",
              artifacts=[{"id": "event-policy", "path": policy_rel},
                         {"id": "qualification", "path": "artifacts/qualification.json"},
                         {"id": "admission-slip", "path": "artifacts/admission-slip.json"},
                         {"id": "evidence-check", "path": "artifacts/evidence-check.json"},
                         {"id": "refusal", "path": "artifacts/refusal.json"},
                         {"id": "seat-ledger", "path": "artifacts/seat-ledger.json"},
                         {"id": "receiving-trace", "path": "artifacts/receiving-trace.json"}],
              expect=expect)
    return zip_bundle(bundle)


def build_appeal_crossyear(route: str) -> Path:
    """Same person: same-event double order with lost receipt -> appeal; and a
    later-event normal re-registration.  One seat per event, unlinkable."""
    conf = EVENT_2026
    conf2 = EVENT_2027
    bundle = fresh_bundle(f"admission-appeal-crossyear-{route}")
    policy_rel = _event_policy(bundle, conf)
    policy2_rel, _ = emit(bundle, "event-policy-2027.json",
                          event_policy_data(conf2["event_id"], conf2["title"],
                                            conf2["categories"], conf2["deadline"],
                                            conf2["now"]), "governance")
    rc, report = run_real_verifier(SOURCE_DENGYING, conf["now"])
    rc2, report2 = run_real_verifier(SOURCE_QIXIA, conf2["now"])

    # Same participant seed, but event-scoped handle -> unlinkable across events.
    handle_2026 = participant_handle("seed-heng", conf["event_id"])
    handle_2027 = participant_handle("seed-heng", conf2["event_id"])
    assert handle_2026 != handle_2027

    ledger = SeatLedger(conf["event_id"], route, event_policy_data(
        conf["event_id"], conf["title"], conf["categories"], conf["deadline"], conf["now"]))
    ledger2 = SeatLedger(conf2["event_id"], route, event_policy_data(
        conf2["event_id"], conf2["title"], conf2["categories"], conf2["deadline"], conf2["now"]))

    # ---- event 2026: first order succeeds, then receipt is lost ----
    q = qualification_data(conf["event_id"], "poetry", "DENG-YING-LU", "v1-tui",
                           SOURCE_DENGYING["digest_v1"],
                           _evidence_summary(SOURCE_DENGYING, rc, report, conf["now"]),
                           route, handle_2026, conf["now"])
    _, q_sha = emit(bundle, "artifacts/2026-qualification.json", q, "clerk")
    r1, seat = ledger.occupy(handle_2026, SOURCE_DENGYING["digest_v1"], "v1-tui",
                             "DENG-YING-LU", "poetry", conf["now"])
    assert r1 == "CLAIMED"
    pid = seat.get("participation_id")
    slip = slip_data(conf["event_id"], "poetry", seat["registration_no"], seat["seat_ref"],
                     SOURCE_DENGYING["digest_v1"], "v1-tui", q_sha, conf["now"], route, pid)
    emit(bundle, "artifacts/2026-slip-original.json", slip, "desk")

    # Second order at the same normal entry; the first receipt was lost.
    r2, seat_again = ledger.occupy(handle_2026, SOURCE_DENGYING["digest_v1"], "v1-tui",
                                   "DENG-YING-LU", "poetry", conf["now"])
    assert r2 == "ALREADY" and seat_again["seat_ref"] == seat["seat_ref"]
    appeal = {
        "type": "lost-receipt-appeal",
        "schema": "admission-appeal/1",
        "event_id": conf["event_id"],
        "entry": "same-normal-entry",
        "reported": "lost-initial-admission-record",
        "already_recorded": True,
        "seat_ref": seat["seat_ref"],
        "registration_no": seat["registration_no"],
        "accepted_duplicate": True,
        "at": conf["now"],
    }
    emit(bundle, "artifacts/2026-appeal.json", appeal, "desk")
    reissue = slip_data(conf["event_id"], "poetry", seat["registration_no"], seat["seat_ref"],
                        SOURCE_DENGYING["digest_v1"], "v1-tui", q_sha, conf["now"],
                        route, pid, reissued=True, reason="lost-admission-record-appeal")
    emit(bundle, "artifacts/2026-slip-reissued.json", reissue, "desk")
    dres, decision = ledger.decide(seat, conf["now"])
    assert dres == "ISSUED"
    emit(bundle, "artifacts/2026-decision.json", decision, "board")

    # ---- event 2027: normal re-registration of a different work ----
    digest_q = _qixia_digest()
    q2 = qualification_data(conf2["event_id"], "essay", "QIXIA-KAO", "v3",
                            digest_q,
                            _evidence_summary(SOURCE_QIXIA, rc2, report2, conf2["now"]),
                            route, handle_2027, conf2["now"])
    _, q2_sha = emit(bundle, "artifacts/2027-qualification.json", q2, "clerk")
    r3, seat2 = ledger2.occupy(handle_2027, digest_q, "v3", "QIXIA-KAO", "essay", conf2["now"])
    assert r3 == "CLAIMED"
    pid2 = seat2.get("participation_id")
    slip2 = slip_data(conf2["event_id"], "essay", seat2["registration_no"], seat2["seat_ref"],
                      digest_q, "v3", q2_sha, conf2["now"], route, pid2)
    emit(bundle, "artifacts/2027-slip.json", slip2, "desk")
    d2res, decision2 = ledger2.decide(seat2, conf2["now"])
    assert d2res == "ISSUED"
    emit(bundle, "artifacts/2027-decision.json", decision2, "board")

    emit(bundle, "artifacts/2026-seat-ledger.json", _seat_snapshot(ledger), "clerk")
    emit(bundle, "artifacts/2027-seat-ledger.json", _seat_snapshot(ledger2), "clerk")
    emit(bundle, "artifacts/2026-receiving-trace.json", _trace(ledger), "clerk")
    emit(bundle, "artifacts/2027-receiving-trace.json", _trace(ledger2), "clerk")
    # Public cross-event observation: only decision numbers are compared.
    obs = {
        "type": "public-observation",
        "schema": "admission-public-observation/1",
        "route": route,
        "events": [
            {"event_id": conf["event_id"], "decision_no": decision["decision_no"]},
            {"event_id": conf2["event_id"], "decision_no": decision2["decision_no"]},
        ],
        "note": "Across events, public observation is limited to these different decision numbers.",
    }
    emit(bundle, "artifacts/public-observation.json", obs, "governance")

    expect = {
        "requires_usable_qualification": True,
        "reissue_same_seat": True,
        "seats_total": 2,          # one per event
        "decisions_total": 2,      # one per event
        "cross_event": {"event_ids": [conf["event_id"], conf2["event_id"]], "unlinkable": True},
        "digest_category_counts": [
            {"digest": SOURCE_DENGYING["digest_v1"], "category": "poetry", "count": 1},
            {"digest": digest_q, "category": "essay", "count": 1},
        ],
    }
    _manifest(bundle, event_id=conf["event_id"], route=route, claim="appeal-crossyear",
              artifacts=[{"id": "event-policy", "path": policy_rel},
                         {"id": "event-policy-2027", "path": policy2_rel},
                         {"id": "2026-qualification", "path": "artifacts/2026-qualification.json"},
                         {"id": "2026-slip-original", "path": "artifacts/2026-slip-original.json"},
                         {"id": "2026-appeal", "path": "artifacts/2026-appeal.json"},
                         {"id": "2026-slip-reissued", "path": "artifacts/2026-slip-reissued.json"},
                         {"id": "2026-decision", "path": "artifacts/2026-decision.json"},
                         {"id": "2027-qualification", "path": "artifacts/2027-qualification.json"},
                         {"id": "2027-slip", "path": "artifacts/2027-slip.json"},
                         {"id": "2027-decision", "path": "artifacts/2027-decision.json"},
                         {"id": "2026-seat-ledger", "path": "artifacts/2026-seat-ledger.json"},
                         {"id": "2027-seat-ledger", "path": "artifacts/2027-seat-ledger.json"},
                         {"id": "2026-receiving-trace", "path": "artifacts/2026-receiving-trace.json"},
                         {"id": "2027-receiving-trace", "path": "artifacts/2027-receiving-trace.json"},
                         {"id": "public-observation", "path": "artifacts/public-observation.json"}],
              expect=expect)
    return zip_bundle(bundle)


def _qixia_digest() -> str:
    # The published qixia bundle embeds its original; read it from the ZIP.
    import zipfile
    with zipfile.ZipFile(SOURCE_QIXIA["zip"]) as zf:
        name = next(n for n in zf.namelist() if n.endswith("manifest.json"))
        m = json.loads(zf.read(name))
    return m["original"]["sha256"]


def build_occupancy_break(route: str = "B") -> Path:
    conf = EVENT_2026
    bundle = fresh_bundle(f"admission-occupancy-break-{route}")
    policy_rel = _event_policy(bundle, conf)
    rc, report = run_real_verifier(SOURCE_DENGYING, conf["now"])
    handle = participant_handle("seed-heng-2026", conf["event_id"])

    q = qualification_data(conf["event_id"], "poetry", "DENG-YING-LU", "v1-tui",
                           SOURCE_DENGYING["digest_v1"],
                           _evidence_summary(SOURCE_DENGYING, rc, report, conf["now"]),
                           route, handle, conf["now"])
    _, q_sha = emit(bundle, "artifacts/qualification.json", q, "clerk")

    ledger = SeatLedger(conf["event_id"], route, event_policy_data(
        conf["event_id"], conf["title"], conf["categories"], conf["deadline"], conf["now"]))
    r1, seat = ledger.occupy(handle, SOURCE_DENGYING["digest_v1"], "v1-tui",
                             "DENG-YING-LU", "poetry", conf["now"])
    assert r1 == "CLAIMED"

    # The review side accepts the intent, but the write-back from acceptance to
    # qualification-occupancy is interrupted (lost receipt / crash window).
    ledger.accept_intent(seat, conf["now"])
    ledger.interrupt_writeback(seat, conf["now"])

    # Retry at the same normal entry: occupancy is idempotent, no second seat.
    r2, seat_again = ledger.occupy(handle, SOURCE_DENGYING["digest_v1"], "v1-tui",
                                   "DENG-YING-LU", "poetry", conf["now"])
    assert r2 == "ALREADY" and seat_again["seat_ref"] == seat["seat_ref"]
    ledger.complete_occupancy(seat, conf["now"], result="ALREADY")

    pid = seat.get("participation_id")
    slip = slip_data(conf["event_id"], "poetry", seat["registration_no"], seat["seat_ref"],
                     SOURCE_DENGYING["digest_v1"], "v1-tui", q_sha, conf["now"], route, pid,
                     reissued=True, reason="recovered-after-interrupted-writeback")
    emit(bundle, "artifacts/admission-slip.json", slip, "desk")
    # Only after the write-back terminal is committed does the board issue.
    dres, decision = ledger.decide(seat, conf["now"])
    assert dres == "ISSUED"
    emit(bundle, "artifacts/decision.json", decision, "board")
    emit(bundle, "artifacts/seat-ledger.json", _seat_snapshot(ledger), "clerk")
    emit(bundle, "artifacts/receiving-trace.json", _trace(ledger), "clerk")

    expect = {
        "requires_usable_qualification": True,
        "occupancy_interrupted_then_completed": True,
        "seats_total": 1,
        "decisions_total": 1,
    }
    _manifest(bundle, event_id=conf["event_id"], route=route, claim="occupancy-break",
              artifacts=[{"id": "event-policy", "path": policy_rel},
                         {"id": "qualification", "path": "artifacts/qualification.json"},
                         {"id": "admission-slip", "path": "artifacts/admission-slip.json"},
                         {"id": "decision", "path": "artifacts/decision.json"},
                         {"id": "seat-ledger", "path": "artifacts/seat-ledger.json"},
                         {"id": "receiving-trace", "path": "artifacts/receiving-trace.json"}],
              expect=expect)
    return zip_bundle(bundle)


def build_withdrawal(route: str) -> Path:
    """Registrant withdraws before a ticket; the freed seat is re-occupiable and
    the record states the withdrawal conditions.  A ticketed seat cannot be
    withdrawn."""
    conf = EVENT_2026
    bundle = fresh_bundle(f"admission-withdrawal-{route}")
    policy_rel = _event_policy(bundle, conf)
    rc, report = run_real_verifier(SOURCE_DENGYING, conf["now"])
    handle = participant_handle("seed-withdraw", conf["event_id"])

    q = qualification_data(conf["event_id"], "poetry", "DENG-YING-LU", "v1-tui",
                           SOURCE_DENGYING["digest_v1"],
                           _evidence_summary(SOURCE_DENGYING, rc, report, conf["now"]),
                           route, handle, conf["now"])
    _, q_sha = emit(bundle, "artifacts/qualification.json", q, "clerk")
    ledger = SeatLedger(conf["event_id"], route, event_policy_data(
        conf["event_id"], conf["title"], conf["categories"], conf["deadline"], conf["now"]))
    _, seat = ledger.occupy(handle, SOURCE_DENGYING["digest_v1"], "v1-tui",
                            "DENG-YING-LU", "poetry", conf["now"])
    slip = slip_data(conf["event_id"], "poetry", seat["registration_no"], seat["seat_ref"],
                     SOURCE_DENGYING["digest_v1"], "v1-tui", q_sha, conf["now"], route,
                     seat.get("participation_id"))
    emit(bundle, "artifacts/admission-slip.json", slip, "desk")

    allowed = ledger.withdrawal_is_allowed(seat)
    wres, wseat = ledger.withdraw(seat, conf["now"], reason="registrant-withdrawal")
    assert allowed and wres == "WITHDRAWN"
    withdrawal = {
        "type": "withdrawal",
        "schema": "admission-withdrawal/1",
        "event_id": conf["event_id"],
        "seat_ref": seat["seat_ref"],
        "registration_no": seat["registration_no"],
        "result": "WITHDRAWN",
        "conditions_met": True,
        "conditions": ["before_decision_issued", "not_already_ticketed"],
        "issued_at": conf["now"],
        "reason": "registrant-withdrawal",
    }
    emit(bundle, "artifacts/withdrawal.json", withdrawal, "desk")

    # A ticketed seat is no longer withdrawable.
    _, seat2 = ledger.occupy(handle, SOURCE_DENGYING["digest_v1"], "v1-tui",
                             "DENG-YING-LU", "poetry", conf["now"])
    assert seat2 is not None and seat2["seat_ref"] != seat["seat_ref"]
    slip2 = slip_data(conf["event_id"], "poetry", seat2["registration_no"], seat2["seat_ref"],
                      SOURCE_DENGYING["digest_v1"], "v1-tui", q_sha, conf["now"], route,
                      seat2.get("participation_id"))
    emit(bundle, "artifacts/admission-slip-2.json", slip2, "desk")
    dres, decision = ledger.decide(seat2, conf["now"])
    assert dres == "ISSUED"
    block_res, _ = ledger.withdraw(seat2, conf["now"])
    assert block_res == "REFUSED_TICKETED"
    blocked = {
        "type": "withdrawal-refusal",
        "schema": "admission-withdrawal-refusal/1",
        "event_id": conf["event_id"],
        "seat_ref": seat2["seat_ref"],
        "result": "REFUSED_TICKETED",
        "conditions_met": False,
        "reason": "ticket-already-issued",
        "issued_at": conf["now"],
    }
    emit(bundle, "artifacts/withdrawal-refusal.json", blocked, "desk")
    emit(bundle, "artifacts/decision.json", decision, "board")
    emit(bundle, "artifacts/seat-ledger.json", _seat_snapshot(ledger), "clerk")
    emit(bundle, "artifacts/receiving-trace.json", _trace(ledger), "clerk")

    expect = {
        "requires_usable_qualification": True,
        "withdrawal_allowed_before_ticket": True,
        "withdrawal_refused_after_ticket": True,
        "seats_total": 1,
        "decisions_total": 1,
    }
    _manifest(bundle, event_id=conf["event_id"], route=route, claim="withdrawal",
              artifacts=[{"id": "event-policy", "path": policy_rel},
                         {"id": "qualification", "path": "artifacts/qualification.json"},
                         {"id": "admission-slip", "path": "artifacts/admission-slip.json"},
                         {"id": "admission-slip-2", "path": "artifacts/admission-slip-2.json"},
                         {"id": "withdrawal", "path": "artifacts/withdrawal.json"},
                         {"id": "withdrawal-refusal", "path": "artifacts/withdrawal-refusal.json"},
                         {"id": "decision", "path": "artifacts/decision.json"},
                         {"id": "seat-ledger", "path": "artifacts/seat-ledger.json"},
                         {"id": "receiving-trace", "path": "artifacts/receiving-trace.json"}],
              expect=expect)
    return zip_bundle(bundle)


def build_negative(kind: str) -> Path:
    """Correctly-signed but *semantically invalid* bundles.

    The builder here plays a misbehaving desk that still holds valid keys; the
    independent verifier must reject each of these without relying on bad
    signatures.
    """
    conf = EVENT_2026
    route = "A"
    bundle = fresh_bundle(f"admission-negative-{kind}")
    policy_rel = _event_policy(bundle, conf)
    rc, report = run_real_verifier(SOURCE_DENGYING, conf["now"])
    handle = participant_handle("seed-neg", conf["event_id"])
    q = qualification_data(conf["event_id"], "poetry", "DENG-YING-LU", "v1-tui",
                           SOURCE_DENGYING["digest_v1"],
                           _evidence_summary(SOURCE_DENGYING, rc, report, conf["now"]),
                           route, handle, conf["now"])
    _, q_sha = emit(bundle, "artifacts/qualification.json", q, "clerk")

    ledger = SeatLedger(conf["event_id"], route, event_policy_data(
        conf["event_id"], conf["title"], conf["categories"], conf["deadline"], conf["now"]))
    _, seat = ledger.occupy(handle, SOURCE_DENGYING["digest_v1"], "v1-tui",
                            "DENG-YING-LU", "poetry", conf["now"])
    slip = slip_data(conf["event_id"], "poetry", seat["registration_no"], seat["seat_ref"],
                     SOURCE_DENGYING["digest_v1"], "v1-tui", q_sha, conf["now"], route,
                     seat.get("participation_id"))
    emit(bundle, "artifacts/admission-slip.json", slip, "desk")
    _, decision = ledger.decide(seat, conf["now"])
    expect: dict[str, Any] = {}

    if kind == "leak-handle":
        # Leak a private participant handle into the published qualification.
        q2 = dict(q)
        q2["handle"] = handle
        emit(bundle, "artifacts/qualification.json", q2, "clerk")
        expect = {"requires_usable_qualification": True}
    elif kind == "extra-activity":
        # Smuggle another solicitation activity's participation into the
        # committee-visible qualification.
        q2 = dict(q)
        q2["other_activities"] = ["ANOTHER-CONTEST-2026"]
        emit(bundle, "artifacts/qualification.json", q2, "clerk")
        expect = {"requires_usable_qualification": True}
    elif kind == "double-seat":
        # Issue a *second, distinct* seat for the same exact version.
        seat2 = dict(seat)
        seat2["seat_ref"] = "seat-forged-second"
        seat2["registration_no"] = "reg-forged-second"
        slip2 = dict(slip)
        slip2["seat_ref"] = seat2["seat_ref"]
        slip2["registration_no"] = seat2["registration_no"]
        emit(bundle, "artifacts/admission-slip-2.json", slip2, "desk")
        expect = {"requires_usable_qualification": True}
    elif kind == "closed-ticket":
        # A decision gets issued for a category that was closed.
        closure = ledger.close_category("poetry", conf["now"])
        emit(bundle, "artifacts/category-closure.json", closure, "governance")
        expect = {"requires_usable_qualification": True}
    elif kind == "late-decision-before-occupancy":
        # Trace claims the board issued before occupancy committed.
        emit(bundle, "artifacts/receiving-trace.json", {
            "type": "receiving-trace", "schema": "admission-receiving-trace/1",
            "event_id": conf["event_id"], "route": route,
            "entries": [
                {"seq": 1, "action": "decide", "result": "ISSUED", "at": conf["now"],
                 "decision_no": decision["decision_no"]},
                {"seq": 2, "action": "occupy", "result": "CLAIMED", "at": conf["now"]},
            ],
        }, "clerk")
        expect = {"requires_usable_qualification": True}
    elif kind == "withdraw-after-ticket":
        # A withdrawal receipt claims a ticketed seat was withdrawn.
        emit(bundle, "artifacts/withdrawal.json", {
            "type": "withdrawal", "schema": "admission-withdrawal/1",
            "event_id": conf["event_id"], "seat_ref": seat["seat_ref"],
            "registration_no": seat["registration_no"], "result": "WITHDRAWN",
            "conditions_met": True, "issued_at": conf["now"],
            "conditions": ["before_decision_issued"],
        }, "desk")
        expect = {"requires_usable_qualification": True}
    else:
        raise ValueError(kind)

    emit(bundle, "artifacts/decision.json", decision, "board")
    emit(bundle, "artifacts/seat-ledger.json", _seat_snapshot(ledger), "clerk")
    if kind != "late-decision-before-occupancy":
        emit(bundle, "artifacts/receiving-trace.json", _trace(ledger), "clerk")
    artifacts = [{"id": "event-policy", "path": policy_rel},
                 {"id": "qualification", "path": "artifacts/qualification.json"},
                 {"id": "admission-slip", "path": "artifacts/admission-slip.json"},
                 {"id": "decision", "path": "artifacts/decision.json"},
                 {"id": "seat-ledger", "path": "artifacts/seat-ledger.json"},
                 {"id": "receiving-trace", "path": "artifacts/receiving-trace.json"}]
    if kind == "double-seat":
        artifacts.append({"id": "admission-slip-2", "path": "artifacts/admission-slip-2.json"})
    if kind == "closed-ticket":
        artifacts.append({"id": "category-closure", "path": "artifacts/category-closure.json"})
    if kind == "withdraw-after-ticket":
        artifacts.append({"id": "withdrawal", "path": "artifacts/withdrawal.json"})
    _manifest(bundle, event_id=conf["event_id"], route=route, claim=f"negative-{kind}",
              artifacts=artifacts, expect=expect)
    return zip_bundle(bundle)


def build_all_admission() -> dict[str, Path]:
    out: dict[str, Path] = {}
    out["happy_A"] = build_happy("A")
    out["happy_B"] = build_happy("B")
    out["duplicate_A"] = build_duplicate("A")
    out["duplicate_B"] = build_duplicate("B")
    out["category_closed_A"] = build_category_closed("A")
    out["category_closed_B"] = build_category_closed("B")
    out["swap_rejected_A"] = build_swap_rejected()
    out["appeal_crossyear_A"] = build_appeal_crossyear("A")
    out["appeal_crossyear_B"] = build_appeal_crossyear("B")
    out["occupancy_break_B"] = build_occupancy_break("B")
    out["withdrawal_A"] = build_withdrawal("A")
    out["withdrawal_B"] = build_withdrawal("B")
    for kind in ("leak-handle", "extra-activity", "double-seat", "closed-ticket",
                 "late-decision-before-occupancy", "withdraw-after-ticket"):
        out[f"negative_{kind.replace('-', '_')}"] = build_negative(kind)
    return out
