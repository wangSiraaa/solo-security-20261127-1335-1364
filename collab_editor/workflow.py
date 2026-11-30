"""Executable proof of the clearance-freezing and broadcast-window workflow.

This complements the base editor demo.  It exercises, end to end:

1. Two program makers jointly review a traffic-safety script; one owns the
   lead-in wording and the other owns inline bracketed notes.  The real merged
   / withdrawn public words are located; a private motive is never exported.
2. 签章 freezes approval to the exact stable segment, not to identical
   syllables; unrelated added paragraphs stay covered, a changed condition
   does not.
3. The station's real program settings (program membership, child voice,
   substitute copy) drive a simulated window; unapproved audience cannot air.
4. Four runs a day: morning rehearsal, two copy-only corrections, evening
   rehearsal, live.  The third correction changes a shared premise.
5. Compare how many genuine judgments the secretary must re-make under narrow
   approvals vs. a full assurance, and which version boundary the station may
   accept.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Dict, List

from .broadcast import build_run
from .clearance import (
    make_approval,
    make_assurance,
    recheck_assurance,
    recheck_clearance,
    recheck_approval,
    revision_between,
    shared_conditions,
    to_clearance_set,
)
from .privacy import scan_for_leaks
from .workspace import Workspace

CANARY = "CANARY-MUSEUM-MOTIVE-4D1E：馆内为何删掉条件词，不能出门。"


def _check(checks: List[Dict[str, Any]], name: str, ok: bool, detail: Any = None) -> None:
    checks.append({"name": name, "ok": bool(ok), "detail": detail})
    if not ok:
        raise AssertionError(name if detail is None else f"{name}: {detail}")


def cur_anchor_text(doc: Dict[str, Any], anchor_id: str) -> str:
    return next(a["text"] for a in doc["anchors"] if a["id"] == anchor_id)


def run_workflow(root: Path) -> Dict[str, Any]:
    root = Path(root)
    shutil.rmtree(root, ignore_errors=True)
    exchange = root / "exchange"
    exchange.mkdir(parents=True)

    checks: List[Dict[str, Any]] = []

    # ---- 1. Shared script with a lead-in, an explained condition, a group. ----
    museum_dir = root / "museum"
    coop_dir = root / "coop"
    museum = Workspace.init(
        museum_dir,
        role="museum",
        author="museum",
        anchors=[
            ("G1", "见到绿灯时请走右门。"),
            ("G2", "右门只在本场次开放。"),
            ("K1", "这是本场次的安全解释。"),
            ("N1", "今日天气晴。"),
            ("P1", "见到绿灯时（请留意脚下）请走右门。"),
            ("D1", "重复的提示句。"),
            ("D2", "重复的提示句。"),
        ],
    )
    museum.deliver_to(coop_dir, exchange_packet=exchange / "00-delivery.json")
    coop = Workspace(coop_dir)

    # Reviewers: one checks the lead-in, one checks inline bracketed notes.
    reviewers = {"lead_in": "主持甲", "margin_note": "主持乙"}

    # The approved group: lead-in G1 through the explanatory K1, plus G2.
    approval = make_approval(
        "APR-GREEN-RIGHT",
        anchor="G1",
        doc=museum.doc,
        group=["G1", "G2", "K1"],
        conditions=[
            {"anchor": "G1", "token": "见到绿灯时"},
            {"anchor": "G2", "token": "本场次"},
        ],
        audience="家庭观众",
        scope="public",
        reviewers=reviewers,
        issued_head=museum.doc["head"],
    )
    _check(
        checks,
        "approval binds lead-in through the explanatory sentence",
        approval["group"] == ["G1", "G2", "K1"],
        approval["group"],
    )
    _check(
        checks,
        "condition token is located inside the approved group",
        [c["token"] for c in approval["conditions"]] == ["见到绿灯时", "本场次"],
    )

    # ---- 2. A genuine merged public revision is located (coop edits lead-in). ----
    coop.edit("G1", "见到绿灯请走右门。", old="见到绿灯时请走右门。")
    coop.push(exchange / "10-coop-leadin.json")
    merge_report = museum.merge_packet(
        exchange / "10-coop-leadin.json", answer_out=exchange / "11-answer.json"
    )
    _check(checks, "lead-in revision merges", merge_report["status"] == "merged", merge_report)
    hunks = [h for h in merge_report["affected_locations"] if h["anchor"] == "G1"]
    _check(
        checks,
        "merge locates the truly withdrawn word 时",
        len(hunks) == 1 and hunks[0]["before"] == "时" and hunks[0]["after"] == "",
        hunks,
    )
    # The same withdrawn word, located directly against the pre-edit copy.
    direct = revision_between(
        {**museum.doc, "anchors": [
            {"id": a["id"], "text": (
                "见到绿灯时请走右门。" if a["id"] == "G1" else a["text"]
            )}
            for a in museum.doc["anchors"]
        ]},
        museum.doc,
    )
    g1_hunks = direct["changes"].get("G1", {}).get("hunks", [])
    _check(
        checks,
        "revision diff points at the same character interval",
        len(g1_hunks) == 1 and g1_hunks[0]["text"] == "",
        g1_hunks,
    )

    # The reviewed snapshot predates this revision; rechecking now must fail
    # because the condition word 时 is gone from G1.
    recheck_g1 = recheck_approval(approval, museum.doc)
    _check(
        checks,
        "same-syllable rest does not pass when condition word is deleted",
        recheck_g1["result"] == "invalidated"
        and {"anchor": "G1", "token": "见到绿灯时"} in recheck_g1["invalidated_conditions"],
        recheck_g1,
    )

    # Restore the approved wording so we can freeze a valid clearance for air.
    museum.edit("G1", "见到绿灯时请走右门。", old="见到绿灯请走右门。")
    museum.acknowledge_answer(exchange / "11-answer.json")
    recheck_restored = recheck_approval(approval, museum.doc)
    _check(
        checks,
        "restoring the condition word re-validates the binding",
        recheck_restored["result"] == "survives",
        recheck_restored,
    )

    # ---- 3. Unrelated added paragraph does not disturb the approval. ----
    museum.edit("N1", "今日天气晴。\n临时插入的无关段落。", old="今日天气晴。")
    recheck_added = recheck_approval(approval, museum.doc)
    _check(
        checks,
        "unrelated paragraph elsewhere keeps the approval reusable",
        recheck_added["result"] == "survives"
        and recheck_added["missing_anchors"] == [],
        recheck_added,
    )
    # Capture the currently approved broadcast copy for the assurance strategy.
    approved_snapshot = json.loads(json.dumps(museum.doc))

    # ---- 3b. Lead-in parenthetical, and freezing on the reviewed twin. ----
    # The reviewer declared only the lead-in phrase as the condition; the
    # trailing bracketed note is not one.  Deleting that note is therefore a
    # copy edit and the rest of the approved group may still be read.
    approval_p = make_approval(
        "APR-P1",
        anchor="P1",
        doc=museum.doc,
        group=["P1"],
        conditions=[{"anchor": "P1", "token": "见到绿灯时"}],
        audience="家庭观众",
        reviewers=reviewers,
        issued_head=museum.doc["head"],
    )
    museum.edit("P1", "见到绿灯时请走右门。", old="见到绿灯时（请留意脚下）请走右门。")
    recheck_p = recheck_approval(approval_p, museum.doc)
    _check(
        checks,
        "deleting a bracketed note outside the pinned condition stays readable",
        recheck_p["result"] == "survives",
        recheck_p,
    )
    # If the bracketed note itself were pinned as a condition, deletion must
    # invalidate instead.  This shows the answer is decided by what was pinned.
    pinned_p = make_approval(
        "APR-P1-PIN",
        anchor="P1",
        doc={**museum.doc, "anchors": [
            {"id": a["id"], "text": (
                "见到绿灯时（请留意脚下）请走右门。" if a["id"] == "P1" else a["text"]
            )}
            for a in museum.doc["anchors"]
        ]},
        group=["P1"],
        conditions=[{"anchor": "P1", "token": "请留意脚下"}],
        audience="家庭观众",
        reviewers=reviewers,
    )
    pinned_recheck = recheck_approval(pinned_p, museum.doc)
    _check(
        checks,
        "deleting a pinned bracketed condition invalidates the approval",
        pinned_recheck["result"] == "invalidated",
        pinned_recheck,
    )

    # Two byte-identical segments.  The signer reviewed only D1; an edit to the
    # twin D2 must not disturb the frozen approval, and the twin may not borrow
    # D1's clearance at airtime.
    approval_d = make_approval(
        "APR-D1",
        anchor="D1",
        doc=museum.doc,
        group=["D1"],
        audience="家庭观众",
        reviewers=reviewers,
        issued_head=museum.doc["head"],
    )
    museum.edit("D2", "重复的提示句，已改。", old="重复的提示句。")
    recheck_d = recheck_approval(approval_d, museum.doc)
    _check(
        checks,
        "editing an identical twin does not disturb the frozen approval",
        recheck_d["result"] == "survives",
        recheck_d,
    )
    twin_run = build_run(
        day={"audience": "家庭观众", "programs": [{"id": "P-200", "segments": ["D2"]}]},
        air_order=["D2"],
        doc=museum.doc,
        approvals=[approval_d],
        substitutions={},
        run_id="twin",
    )
    _check(
        checks,
        "the un-reviewed identical twin cannot borrow the approval",
        twin_run["slots"][0]["action"] == "blank",
        twin_run["slots"][0],
    )
    _check(
        checks,
        "the reviewed twin D1 still airs under its own approval",
        build_run(
            day={"audience": "家庭观众", "programs": [{"id": "P-201", "segments": ["D1"]}]},
            air_order=["D1"],
            doc=museum.doc,
            approvals=[approval_d],
            substitutions={},
            run_id="twin-ok",
        )["slots"][0]["action"]
        == "air",
    )

    # ---- 4. Broadcast window: only today's approved audience may air. ----
    day = {
        "audience": "家庭观众",
        "trial_scope": "public",
        "child_voice": True,
        "programs": [
            {"id": "P-101", "segments": ["G1", "G2", "K1"]},
            {"id": "P-102", "segments": ["N1"]},
        ],
    }
    run_main = build_run(
        day=day,
        air_order=["G1", "G2", "K1", "N1"],
        doc=museum.doc,
        approvals=[approval],
        substitutions={},
        run_id="live-家庭观众",
    )
    _check(
        checks,
        "approved group airs in the scheduled program",
        all(slot["action"] == "air" for slot in run_main["slots"][:3]),
        [s["action"] for s in run_main["slots"]],
    )
    _check(
        checks,
        "announcer can look up which segment used which approval by program",
        run_main["lookup"]["G1"]["program"] == "P-101"
        and run_main["lookup"]["G1"]["approval_id"] == "APR-GREEN-RIGHT",
        run_main["lookup"],
    )

    # Swap in an audience for which the approval was never granted.  Even
    # though the program/text are unchanged, the window must not air it.
    day_other = dict(day, audience="成人专场")
    run_other = build_run(
        day=day_other,
        air_order=["G1", "G2", "K1"],
        doc=museum.doc,
        approvals=[approval],
        substitutions={"G2": {"audiences": ["成人专场"], "text": "备用：本场次右门开放。",
                              "approval_id": "APR-BACKUP-G2"}},
        run_id="成人专场",
    )
    actions = [slot["action"] for slot in run_other["slots"]]
    _check(
        checks,
        "unapproved audience cannot air the segment",
        actions[0] != "air",
        actions,
    )
    _check(
        checks,
        "unapproved slots fall back to approved substitute or blank",
        set(actions) <= {"substitute", "blank"},
        actions,
    )

    # ---- 5. A day: two copy-only corrections, then a shared-premise change. ----
    # Two approvals share the premise 本场次 (G2), consumed by K1.  The
    # premise anchor is included in K1's snapshot so the cross-anchor
    # condition is checkable.
    approval_k = make_approval(
        "APR-K1",
        anchor="K1",
        doc=museum.doc,
        group=["K1", "G2"],
        conditions=[{"anchor": "G2", "token": "本场次"}],
        audience="家庭观众",
        reviewers=reviewers,
        issued_head=museum.doc["head"],
    )
    shared = shared_conditions([approval, approval_k])
    shared_view = [
        {"anchor": key[0], "token": key[1], "approvals": ids}
        for key, ids in shared.items()
    ]
    _check(
        checks,
        "shared premise is discovered across approvals",
        shared.get(("G2", "本场次")) == ["APR-GREEN-RIGHT", "APR-K1"],
        shared_view,
    )

    # Copy-only correction #1 (typo) on an unrelated anchor.
    museum.edit("N1", "今日天气晴朗。", old="今日天气晴。")
    copy1 = recheck_clearance([approval, approval_k], museum.doc)
    _check(
        checks,
        "typo copy edit re-opens no genuine judgment",
        copy1["rereview_count"] == 0,
        copy1,
    )

    # Copy-only correction #2 (cosmetic punctuation outside conditions).
    museum.edit("G2", "右门只在本场次开放！", old="右门只在本场次开放。")
    copy2 = recheck_clearance([approval, approval_k], museum.doc)
    _check(
        checks,
        "cosmetic edit beside a condition leaves it valid",
        copy2["rereview_count"] == 0,
        copy2,
    )
    # The station may accept this copy-corrected boundary: conditions still hold.
    run_copy = build_run(
        day={"audience": "家庭观众", "programs": [
            {"id": "P-101", "segments": ["G1", "G2", "K1"]}]},
        air_order=["G1", "G2", "K1"],
        doc=museum.doc,
        approvals=[approval, approval_k],
        run_id="after-copy-corrections",
    )
    _check(
        checks,
        "station may accept the copy-corrected boundary",
        all(slot["action"] == "air" for slot in run_copy["slots"]),
        [s["action"] for s in run_copy["slots"]],
    )

    # Third correction: change the shared premise 本场次 -> 下一场次.
    museum.edit("G2", "右门只在下一场次开放！", old="右门只在本场次开放！")
    premise = recheck_clearance([approval, approval_k], museum.doc)
    invalidated_ids = sorted(r["approval_id"] for r in premise["invalidated"])
    _check(
        checks,
        "shared-premise change re-opens both dependent judgments",
        invalidated_ids == ["APR-GREEN-RIGHT", "APR-K1"],
        invalidated_ids,
    )
    _check(
        checks,
        "secretary must re-make exactly two genuine judgments",
        premise["rereview_count"] == 2,
        premise["rereview_count"],
    )

    # The station can only accept a version in which no unverified condition
    # change is read aloud: a stale approval must not air the changed premise.
    day_after = dict(day)
    run_after = build_run(
        day=day_after,
        air_order=["G1", "G2", "K1"],
        doc=museum.doc,
        approvals=[approval, approval_k],
        substitutions={},
        run_id="after-premise-change",
    )
    _check(
        checks,
        "stale approvals cannot read the changed condition aloud",
        all(slot["action"] != "air" for slot in run_after["slots"]),
        [s["action"] for s in run_after["slots"]],
    )

    # ---- 6. Alternative: a full assurance, and how many anchors need rereview. ----
    # The assurance is issued against the approved broadcast copy captured above.
    assurance = make_assurance(
        "ASR-LIVE",
        approved_snapshot,
        audience="家庭观众",
        dependencies=[{"premise": "G2", "token": "本场次", "consumer": "K1"}],
    )
    # A copy-only change to N1 keeps the assurance boundary but reruns only N1.
    cur = json.loads(json.dumps(approved_snapshot))
    for anchor in cur["anchors"]:
        if anchor["id"] == "N1":
            anchor["text"] = "今日天气很好。"
    assurance_after = recheck_assurance(assurance, cur)
    _check(
        checks,
        "full assurance rechecks only the genuinely changed anchor",
        assurance_after["changed_anchors"] == ["N1"],
        assurance_after,
    )

    # A shared-premise change forces the unchanged consumer back too.
    cur_premise = json.loads(json.dumps(approved_snapshot))
    for anchor in cur_premise["anchors"]:
        if anchor["id"] == "G2":
            anchor["text"] = "右门只在下一场次开放！"
    assurance_premise = recheck_assurance(assurance, cur_premise)
    _check(
        checks,
        "full assurance still pulls the dependent consumer back to review",
        set(assurance_premise["changed_anchors"]) >= {"G2", "K1"},
        assurance_premise,
    )

    # Narrow approvals re-open the decisions the copy edit did not touch; the
    # secretary compares the genuine re-judgments the two strategies demand.
    narrow_copy = recheck_clearance([approval, approval_k], cur).copy()
    narrow_premise = recheck_clearance([approval, approval_k], cur_premise)
    _check(
        checks,
        "narrow approval leaves copy-only corrections at zero re-judgments",
        narrow_copy["rereview_count"] == 0,
        narrow_copy["rereview_count"],
    )

    # "逐处核绑定": after confirming survival, re-bind to the accepted copy so
    # the next diff is measured from this version, not the original review.
    from .clearance import rebind_approval

    rebound = rebind_approval(approval, cur)
    _check(
        checks,
        "a surviving narrow approval can be re-bound to the accepted copy",
        rebound["reviewed"]["G1"] == cur_anchor_text(cur, "G1")
        and recheck_approval(rebound, cur)["result"] == "survives",
        rebound["reviewed_hash"],
    )

    # ---- 7. Privacy: clearance artifacts never carry the museum motive. ----
    museum.add_private_note("G2", CANARY, placement="after")
    museum.push(exchange / "90-museum-clearance.json", peer="coop")
    clearance_set = to_clearance_set([approval, approval_k], clearance_id="CL-0001")
    (exchange / "91-clearance.json").write_text(
        json.dumps(clearance_set, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    findings = scan_for_leaks(
        [exchange, coop_dir, museum_dir / "outbox", museum_dir / "reports"], [CANARY]
    )
    _check(checks, "clearance artifacts leak no museum motive", findings == [], findings)

    report: Dict[str, Any] = {
        "ok": all(c["ok"] for c in checks),
        "root": str(root),
        "check_count": len(checks),
        "checks": checks,
        "genuine_judgments": {
            "copy_only_corrections": {"typo": 0, "cosmetic": 0},
            "shared_premise_change": premise["rereview_count"],
        },
        "boundary": {
            "station_may_accept": "only a version whose conditions match an active approval",
            "narrow_approval": "per-segment, per-condition rebinding",
            "full_assurance": "per-copy guarantee, unchanged anchors inherited",
        },
    }
    (root / "workflow-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return report
