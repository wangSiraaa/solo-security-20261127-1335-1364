"""Executable proof of the dual-audience theater workflow.

This scenario dramatizes the brief:

* the same public wording both groups receive (``正常两组都得这一句``);
* a role-identity hint exclusive to the rehearsal group, which the public
  version must never reveal -- not the name, not a "name was changed" sheet;
* one schedule in which two shared edits, one rehearsal-only edit, and one
  public-dispatcher withdrawal all interleave, with past results independently
  verifiable;
* two schemes (A: one private master semantics; B: independent histories with a
  handover clerk) that must yield identical playable text, yet whose
  resumption-cost differs;
* a recitation booth that opens programs only for releases it actually
  received and never silently re-slices;
* a final hand-over of a new page into both groups' daily directories.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Dict, List

from .booth import Booth
from .theater import TARGET_PUBLIC, TARGET_REHEARSAL, Theater

CANARY_ROLE = "CANARY-R0LE-NAME-9F3A：林小满"


def _anchor_ids(anchors: List[Dict[str, Any]]) -> List[str]:
    return [a["id"] for a in anchors]


def run_theater_demo(root: Path) -> Dict[str, Any]:
    root = Path(root)
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True)

    checks: List[Dict[str, Any]] = []

    def check(name: str, ok: bool, detail: Any = None) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            raise AssertionError(name if detail is None else f"{name}: {detail}")

    # ---------------------------------------------------------------- setup
    # Both groups open with an anchor *labelled* 序言.  Qualification keeps the
    # public number from authorizing the rehearsal one.
    theater = Theater.init(
        root,
        anchors=[
            ("序言", "public", "开场：潮水退回桥下。"),
            ("序言", "rehearsal", "排练序言：角色甲登场。"),
            ("正文", "public", "第一幕：她走进来。"),
        ],
        author="editor",
    )
    check(
        "two 序言 anchors are qualified separately",
        all(":" in a["id"] for a in theater.state["base_anchors"]),
        _anchor_ids(theater.state["base_anchors"]),
    )
    check(
        "a public authorization does not authorize the rehearsal 序言",
        theater.authorize_anchor(TARGET_PUBLIC, "public:序言")
        and not theater.authorize_anchor(TARGET_PUBLIC, "rehearsal:序言"),
    )
    check(
        "rehearsal may read both 序言 anchors",
        theater.authorize_anchor(TARGET_REHEARSAL, "public:序言")
        and theater.authorize_anchor(TARGET_REHEARSAL, "rehearsal:序言"),
    )

    # ----------------------------------- shared wording both groups receive
    # Public editor adds the shared line "现在开场" to 正文; both groups get it.
    theater.change(
        "public:正文",
        removed="她走进来。",
        inserted="现在开场。",
        target="public",
    )
    check(
        "the shared line is present in both groups",
        "现在开场。" in theater.surface_text(TARGET_PUBLIC)
        and "现在开场。" in theater.surface_text(TARGET_REHEARSAL),
    )

    # --------------------- rehearsal-exclusive role hint, secret to public
    # Replace a placeholder role name with the character's real name.
    theater.assign_role("rehearsal:序言", CANARY_ROLE, removed="角色甲")
    check(
        "rehearsal group sees the exclusive character name",
        CANARY_ROLE in theater.surface_text(TARGET_REHEARSAL),
    )
    check(
        "public version never shows the character name",
        CANARY_ROLE not in theater.surface_text(TARGET_PUBLIC),
    )
    public_ticket_json = json.dumps(theater.ticket(TARGET_PUBLIC), ensure_ascii=False)
    check(
        "public ticket shows no name and no 'name-was-changed' evidence",
        CANARY_ROLE not in public_ticket_json and "role-identity" not in public_ticket_json,
    )

    # ------------------------------------ interleaved schedule + withdrawal
    # Two shared edits, a rehearsal-only edit in the middle, and a public
    # dispatcher withdrawal of the first shared edit.
    first_shared = theater.change(
        "public:序言", removed="潮水退回桥下。", inserted="潮水漫过桥下。", target="public"
    )
    theater.change(
        "rehearsal:序言",
        removed=CANARY_ROLE,
        inserted=CANARY_ROLE + "（换装）",
        target="rehearsal",
    )
    second_shared = theater.change(
        "public:正文", removed="第一幕：现在开场。", inserted="第一幕：现在正式开场。", target="public"
    )
    theater.withdraw(first_shared["id"], target=TARGET_PUBLIC)

    public_after = theater.surface_text(TARGET_PUBLIC)
    rehearsal_after = theater.surface_text(TARGET_REHEARSAL)
    check(
        "public withdrawal reverts only the public copy",
        "潮水退回桥下。" in public_after and "潮水漫过桥下。" not in public_after,
        public_after,
    )
    check(
        "public withdrawal does not spread to rehearsal copy",
        "潮水漫过桥下。" in rehearsal_after,
        rehearsal_after,
    )
    check(
        "rehearsal-only edit never reaches the public copy",
        "换装" not in public_after and "换装" in rehearsal_after,
    )
    check(
        "a local withdrawal leaves no entry in the other group's history",
        "withdraw" not in json.dumps(theater._surface_history(TARGET_REHEARSAL), ensure_ascii=False)
        and "withdraw" in json.dumps(theater._surface_history(TARGET_PUBLIC), ensure_ascii=False),
    )

    # ---------------------------------------------- independently verifiable
    pub_ticket = theater.ticket(TARGET_PUBLIC)
    reh_ticket = theater.ticket(TARGET_REHEARSAL)
    check(
        "public ticket verifies from its own contents alone",
        Theater.verify_ticket(pub_ticket)["ok"],
    )
    check(
        "rehearsal ticket verifies from its own contents alone",
        Theater.verify_ticket(reh_ticket)["ok"],
    )
    check(
        "public ticket numbering is contiguous (no hidden-op gaps)",
        pub_ticket["consecutive_ids"]
        == [f"T-PUB-{i:04d}" for i in range(1, len(pub_ticket["events"]) + 1)],
    )
    check(
        "public ticket contains no rehearsal event",
        all(
            ev.get("target") != TARGET_REHEARSAL
            for ev in pub_ticket["events"]
        ),
    )
    # An auditor holding only the public ticket cannot learn the rehearsal
    # group's anchor or name.
    check(
        "public ticket leaks no rehearsal anchor id",
        "rehearsal:" not in json.dumps(pub_ticket, ensure_ascii=False),
    )

    # ------------------------------------- 领稿 / 返修 / 会签 tickets
    checkout = theater.checkout(TARGET_PUBLIC)
    check("checkout hands the public draft + ticket", checkout["draft_text"] == public_after)
    rework = theater.rework(TARGET_PUBLIC)
    check("rework uses a genesis baseline before first release", rework["since"] == "genesis")
    countersign = theater.countersign(TARGET_PUBLIC)
    check(
        "countersign authorizes a target's ticket",
        countersign["target"] == TARGET_PUBLIC
        and countersign["authorized_ids"] == pub_ticket["consecutive_ids"],
    )

    # -------------------------------------------------- recitation booth
    booth = Booth.init(root / "booth", name="现场朗诵台")
    pub_release1 = theater.release(TARGET_PUBLIC, cut_label="公开首演切点")
    # Booth must refuse a release it has not received.
    try:
        booth.program("未收场", pub_release1["release_id"])
        opened_without_receipt = True
    except PermissionError:
        opened_without_receipt = False
    check("booth refuses to open a program for an unreceived release", not opened_without_receipt)
    booth.receive(theater, pub_release1["release_id"])
    booth.program("公开晚间场", pub_release1["release_id"])
    recited = booth.recite("公开晚间场")
    check(
        "booth recites exactly the released text",
        recited["playable_text"] == pub_release1["text"],
    )

    # Now change the live surface, then make a second release.  The booth must
    # keep playing the first release for the first program until it chooses to
    # move on, and must surface drift rather than silently re-slice.
    theater.change("public:正文", removed="现在正式开场。", inserted="现在正式开演。", target="public")
    drift = booth.detect_drift("公开晚间场", theater.surface_text(TARGET_PUBLIC))
    check("booth reports live drift without auto-applying it", drift["drifted"] is True)
    check(
        "booth still plays the frozen first release",
        booth.recite("公开晚间场")["playable_text"] == pub_release1["text"],
    )
    pub_release2 = theater.release(TARGET_PUBLIC, cut_label="公开复审切点")
    prev = booth.receive(theater, pub_release2["release_id"])
    check(
        "new receipt records its previous actual release",
        prev["prev_release"] == pub_release1["release_id"],
    )
    chain = booth.check_previous(pub_release2["release_id"])
    check("booth verifies the previous actual release", chain["chain_ok"] and chain["changed"])

    # The rehearsal booth has its own independent programs and cut-points.
    reh_booth = Booth.init(root / "reh-booth", name="排练朗诵台")
    reh_release = theater.release(TARGET_REHEARSAL, cut_label="排练切点")
    reh_booth.receive(theater, reh_release["release_id"])
    reh_booth.program("排练内部场", reh_release["release_id"])
    check(
        "rehearsal booth plays rehearsal text containing the exclusive name",
        CANARY_ROLE in reh_booth.recite("排练内部场")["playable_text"],
    )
    check(
        "public booth never carries rehearsal text",
        CANARY_ROLE not in booth.recite("公开晚间场")["playable_text"],
    )

    # ------------------------------------------------ scheme equivalence
    score = theater.scorecard()
    check(
        "schemes A and B agree on the public playable text",
        score["schemes_agree"]["public"],
        score["playable_text"][TARGET_PUBLIC],
    )
    check(
        "schemes A and B agree on the rehearsal playable text",
        score["schemes_agree"]["rehearsal"],
        score["playable_text"][TARGET_REHEARSAL],
    )
    check(
        "carrying shared changes forward costs differently from redoing them",
        score["cost"]["carry_forward_differs_from_redo"],
        score["cost"],
    )
    check(
        "scheme B's handover clerk costs more to resume than scheme A",
        score["cost"]["scheme_b_costs_more_to_resume"],
        score["cost"]["B"],
    )

    # ----------------------------------- 试填一页新台词, handed to both dirs
    new_page = theater.add_anchor("新页", "public", "尾声：灯渐暗。")
    handed = theater.hand_over()
    public_dir = root / "public"
    rehearsal_dir = root / "rehearsal"
    check(
        "new public page is written into both groups' directories",
        "尾声：灯渐暗。" in (public_dir / "public.txt").read_text(encoding="utf-8")
        and "尾声：灯渐暗。" in (rehearsal_dir / "public.txt").read_text(encoding="utf-8"),
        new_page,
    )
    check(
        "public daily directory contains no rehearsal anchor",
        all(":" not in aid or aid.startswith("public:") for aid in handed["public"]["anchor_ids"]),
        handed["public"]["anchor_ids"],
    )
    check(
        "public daily directory holds no role name",
        CANARY_ROLE not in (public_dir / "public.txt").read_text(encoding="utf-8"),
    )

    # ------------------------------------------------ privacy audit
    findings = theater.audit([CANARY_ROLE])
    check("public directory passes privacy audit", findings == [], findings)

    report: Dict[str, Any] = {
        "ok": all(c["ok"] for c in checks),
        "root": str(root),
        "check_count": len(checks),
        "checks": checks,
        "public_text": theater.surface_text(TARGET_PUBLIC),
        "rehearsal_text": theater.surface_text(TARGET_REHEARSAL),
        "scorecard": score,
        "booth": {"public": booth.digest(), "rehearsal": reh_booth.digest()},
    }
    (root / "demo-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    markdown = [
        "# Dual-audience theater demo",
        "",
        f"All {len(checks)} checks passed." if report["ok"] else "Some checks failed.",
        "",
        "## Checks",
        "",
    ]
    for item in checks:
        markdown.append(f"- {'PASS' if item['ok'] else 'FAIL'}: {item['name']}")
    markdown.extend(
        [
            "",
            "## Public playable text",
            "",
            "```text",
            report["public_text"].rstrip("\n"),
            "```",
            "",
            "## Rehearsal playable text",
            "",
            "```text",
            report["rehearsal_text"].rstrip("\n"),
            "```",
            "",
            "## Resumption cost",
            "",
            "```json",
            json.dumps(score["cost"], ensure_ascii=False, indent=2),
            "```",
            "",
        ]
    )
    (root / "DEMO-REPORT.md").write_text("\n".join(markdown), encoding="utf-8")
    return report
