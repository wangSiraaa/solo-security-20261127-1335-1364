#!/usr/bin/env python3
"""End-to-end demonstration of the quarterly archive-reading arrangement.

Scenarios (each maps to one rule cluster in the arbitration brief):

  S1  Two owners 甲/乙, two seats X/Y, original sealed preferences.
      Proposal 甲→Y, 乙→X; X opens only for 乙.  Expected: signed.
  S2  Same case, but X's effective sealed preference is proved to be 甲>乙.
      Expected: mutual objection (甲, X) against the proposal; the only stable
      matching violates X's cabinet limit, so nothing can be signed that day.
  S3  Original four documents, but both X and Y open only for 乙.
      Expected: held in isolation, no half-key plates.
  S4  A stranger library re-adjudicates an exported rejected sheet from S2.
  S5  Three owners / three seats: multiple restriction sheets in one season,
      two stable matchings exist and the lexicographically smallest one is
      chosen; plate exchange is exercised on a later restriction day.
  S6  Evidence defects: ambiguous twin terminal documents and a late,
      incomplete replacement, both forcing suspension (待补证).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from quarterlib.engine import (  # noqa: E402
    HELD_NO_FEASIBLE,
    REJECTED_OBJECTIONS,
    SIGNED,
    SUSPENDED_EVIDENCE,
    Case,
    PrefDoc,
    arbitrate,
)
from quarterlib.season import SeasonRegistry, review_bundle  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "deliverables" / "quarterly"
SEASON = "2026-Q4"
DEADLINE = "2026-11-30T17:00:00Z"


def banner(title: str) -> None:
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def show_report(report) -> None:
    print(f"  案件 {report.case_id} 状态: {report.status}")
    print(f"  一对一全配: {report.is_perfect}")
    if report.effective_docs:
        print("  生效志愿: "
              + ", ".join(f"{k}←{v}" for k, v in report.effective_docs.items()))
    if report.objections:
        for o in report.objections:
            print(f"  有效异议: ({o.owner},{o.seat})  依据封件 "
                  f"{o.owner_doc_id} + {o.seat_doc_id}; "
                  f"现配 {o.owner}→{o.owner_current}, {o.seat}→{o.seat_current}")
    else:
        print("  有效异议: 无")
    print(f"  全部稳定全配数: {len(report.stable_matchings)}")
    for m in report.stable_matchings:
        print(f"    - {m}")
    print(f"  满足开柜限制的稳定全配数: {len(report.feasible_matchings)}")
    if report.chosen:
        print(f"  签全方案: {report.chosen}  字典序键={report.lex_key}")
    if report.defects:
        for subject, items in report.defects.items():
            for item in items:
                print(f"  证据缺陷[{subject}]: {item}")
    print(f"  说明: {report.note}")


def doc(case_id, subject, kind, ranking, doc_id=None, witnessed=True, signed=True,
        at="2026-11-28T10:00:00Z", supersedes=None, season=SEASON,
        supersedes_extra=()):
    return PrefDoc(
        doc_id=doc_id or f"{case_id}-{subject}-1",
        season=season, subject=subject, subject_kind=kind,
        ranking=tuple(ranking), witnessed=witnessed, signed=signed,
        witnessed_at=at, deadline=DEADLINE, supersedes=supersedes,
        supersedes_extra=tuple(supersedes_extra),
    )


def main() -> int:
    registry = SeasonRegistry(OUT / "cases")

    # ------------------------------------------------------------------ #
    banner("S1 两档主两席：甲 X>Y、乙 Y>X；X 乙>甲、Y 甲>乙；X 只接乙")
    # ------------------------------------------------------------------ #
    c1 = Case(case_id="Q4-A", season=SEASON,
              owners=("甲", "乙"), seats=("X", "Y"), deadline=DEADLINE,
              proposed={"甲": "Y", "乙": "X"},
              cabinet={"X": ("乙",), "Y": ("甲", "乙")})
    registry.open_case(c1)
    registry.seal_doc("Q4-A", doc("Q4-A", "甲", "owner", ("X", "Y")))
    registry.seal_doc("Q4-A", doc("Q4-A", "乙", "owner", ("Y", "X")))
    registry.seal_doc("Q4-A", doc("Q4-A", "X", "seat", ("乙", "甲")))
    registry.seal_doc("Q4-A", doc("Q4-A", "Y", "seat", ("甲", "乙")))
    entry = registry.add_restriction_sheet(
        "Q4-A", day="2026-12-01",
        cabinet={"X": ("乙",), "Y": ("甲", "乙")})
    r1 = arbitrate(c1)
    show_report(r1)
    assert r1.status == SIGNED and r1.chosen == {"甲": "Y", "乙": "X"}
    print("  已发钥牌: " + ", ".join(
        f"{p.plate_id}({p.owner}→{p.seat},{p.status})"
        for p in c1.plates.values()))

    # ------------------------------------------------------------------ #
    banner("S2 反证：截止前 X 的有效志愿实为 甲>乙（同一封件包重裁）")
    # ------------------------------------------------------------------ #
    c2 = Case(case_id="Q4-A2", season=SEASON,
              owners=("甲", "乙"), seats=("X", "Y"), deadline=DEADLINE,
              proposed={"甲": "Y", "乙": "X"},
              cabinet={"X": ("乙",), "Y": ("甲", "乙")})
    registry.open_case(c2)
    registry.seal_doc("Q4-A2", doc("Q4-A2", "甲", "owner", ("X", "Y")))
    registry.seal_doc("Q4-A2", doc("Q4-A2", "乙", "owner", ("Y", "X")))
    registry.seal_doc("Q4-A2", doc("Q4-A2", "X", "seat", ("甲", "乙")))
    registry.seal_doc("Q4-A2", doc("Q4-A2", "Y", "seat", ("甲", "乙")))
    r2 = arbitrate(c2)
    show_report(r2)
    assert r2.status == HELD_NO_FEASIBLE
    assert {(o.owner, o.seat) for o in r2.objections} == {("甲", "X")}
    assert r2.objections[0].owner_doc_id == "Q4-A2-甲-1"
    assert r2.objections[0].seat_doc_id == "Q4-A2-X-1"
    assert r2.stable_matchings == [{"甲": "X", "乙": "Y"}]
    assert not c2.plates, "held case must never mint plates"
    registry.add_restriction_sheet(
        "Q4-A2", day="2026-12-01",
        cabinet={"X": ("乙",), "Y": ("甲", "乙")})

    # ------------------------------------------------------------------ #
    banner("S3 最初四份档案；Y 当日也只肯为乙开柜 → 暂存隔离")
    # ------------------------------------------------------------------ #
    c3 = Case(case_id="Q4-B", season=SEASON,
              owners=("甲", "乙"), seats=("X", "Y"), deadline=DEADLINE,
              proposed={"甲": "Y", "乙": "X"},
              cabinet={"X": ("乙",), "Y": ("乙",)})
    registry.open_case(c3)
    registry.seal_doc("Q4-B", doc("Q4-B", "甲", "owner", ("X", "Y")))
    registry.seal_doc("Q4-B", doc("Q4-B", "乙", "owner", ("Y", "X")))
    registry.seal_doc("Q4-B", doc("Q4-B", "X", "seat", ("乙", "甲")))
    registry.seal_doc("Q4-B", doc("Q4-B", "Y", "seat", ("甲", "乙")))
    r3 = arbitrate(c3)
    show_report(r3)
    assert r3.status == HELD_NO_FEASIBLE
    assert not c3.plates
    registry.add_restriction_sheet(
        "Q4-B", day="2026-12-01", cabinet={"X": ("乙",), "Y": ("乙",)})

    # ------------------------------------------------------------------ #
    banner("S4 陌生馆仅凭导出包复查被驳排单（S2）")
    # ------------------------------------------------------------------ #
    bundle = registry.export_bundle("Q4-A2", OUT / "bundles" / "Q4-A2-review")
    external = review_bundle(bundle)
    show_report(external)
    assert external.status == HELD_NO_FEASIBLE
    assert {(o.owner, o.seat) for o in external.objections} == {("甲", "X")}
    print(f"  复查包: {bundle} （仅标准库，离线重裁结果一致）")

    # ------------------------------------------------------------------ #
    banner("S5 第三册参加：3×3，当季多份限制单 + 收换柜牌 + 原封件追查")
    # ------------------------------------------------------------------ #
    owners3 = ("甲", "乙", "丙")
    seats3 = ("X", "Y", "Z")
    c5 = Case(case_id="Q4-C", season=SEASON,
              owners=owners3, seats=seats3, deadline=DEADLINE,
              proposed={"甲": "Y", "乙": "X", "丙": "Z"},
              cabinet={"X": owners3, "Y": owners3, "Z": owners3})
    registry.open_case(c5)
    # Classic instance with exactly two stable matchings.
    registry.seal_doc("Q4-C", doc("Q4-C", "甲", "owner", ("Y", "X", "Z")))
    registry.seal_doc("Q4-C", doc("Q4-C", "乙", "owner", ("X", "Y", "Z")))
    registry.seal_doc("Q4-C", doc("Q4-C", "丙", "owner", ("X", "Y", "Z")))
    registry.seal_doc("Q4-C", doc("Q4-C", "X", "seat", ("甲", "乙", "丙")))
    registry.seal_doc("Q4-C", doc("Q4-C", "Y", "seat", ("乙", "甲", "丙")))
    registry.seal_doc("Q4-C", doc("Q4-C", "Z", "seat", ("甲", "乙", "丙")))

    # Day 1: fully open; two stable matchings exist, lex-smallest signed.
    day1 = registry.add_restriction_sheet(
        "Q4-C", day="2026-12-01",
        cabinet={s: owners3 for s in seats3})
    r5a = arbitrate(c5)
    show_report(r5a)
    assert r5a.status == SIGNED
    assert len(r5a.stable_matchings) == 2
    assert r5a.chosen == {"甲": "X", "乙": "Y", "丙": "Z"}
    print("  首日钥牌: " + ", ".join(
        f"{p.plate_id}({p.owner}→{p.seat})" for p in c5.plates.values()))

    # Day 2: reopen with a restriction that rules out the lex-smallest
    # matching (X may no longer open for 甲); the other stable one is signed
    # and every day-1 plate is reclaimed.
    day2 = registry.add_restriction_sheet(
        "Q4-C", day="2026-12-08",
        cabinet={"X": ("乙", "丙"), "Y": owners3, "Z": owners3})
    r5b = arbitrate(c5)
    show_report(r5b)
    assert r5b.status == SIGNED
    assert r5b.chosen == {"甲": "Y", "乙": "X", "丙": "Z"}
    old_ids = [p.plate_id for p in c5.plates.values()
               if p.status == "reclaimed"]
    assert len(old_ids) == 3
    print("  首日旧牌回收: " + ", ".join(old_ids))

    # Day 3: explicit plate exchange for 丙 (cabinet re-organisation), chained
    # to the token it replaces; the exchange stays within a stable matching.
    plate_bing = next(p for p in c5.plates.values()
                      if p.owner == "丙" and p.status == "held")
    exchanged = registry.exchange("Q4-C", plate_bing.plate_id,
                                  new_seat="Z", day="2026-12-15")
    print(f"  换柜牌: {exchanged.plate_id} 取代 {exchanged.exchange_of} "
          f"({exchanged.owner}→{exchanged.seat})")

    # Day 4: restriction under which no stable matching fits -> hold, and the
    # currently held plates are NOT revoked automatically (no new signing);
    # registry records the failed sheet while traceability remains intact.
    day4 = registry.add_restriction_sheet(
        "Q4-C", day="2026-12-22",
        cabinet={"X": ("丙",), "Y": ("丙",), "Z": ("丙",)})
    r5c = arbitrate(c5)
    show_report(r5c)
    assert r5c.status == HELD_NO_FEASIBLE
    trace = registry.trace("Q4-C")
    print(f"  当季限制单数量: {len(trace['restriction_sheets'])}; "
          f"封件链完整: {len(trace['sealed_docs'])} 份原始志愿在册")
    registry.export_bundle("Q4-C", OUT / "bundles" / "Q4-C-trace")

    # ------------------------------------------------------------------ #
    banner("S6 证据缺陷：双末件无从定夺 / 截止后且未列全 → 待补证隔离")
    # ------------------------------------------------------------------ #
    c6 = Case(case_id="Q4-D", season=SEASON,
              owners=("甲", "乙"), seats=("X", "Y"), deadline=DEADLINE,
              proposed={"甲": "Y", "乙": "X"})
    registry.open_case(c6)
    registry.seal_doc("Q4-D", doc("Q4-D", "甲", "owner", ("X", "Y"),
                                  doc_id="Q4-D-甲-a"))
    registry.seal_doc("Q4-D", doc("Q4-D", "甲", "owner", ("Y", "X"),
                                  doc_id="Q4-D-甲-b"))  # twin terminal
    registry.seal_doc("Q4-D", doc("Q4-D", "X", "seat", ("乙", "甲")))
    registry.seal_doc("Q4-D", doc("Q4-D", "Y", "seat", ("甲", "乙")))
    # 乙's only document is late and incomplete -> two independent defects.
    registry.seal_doc("Q4-D", doc(
        "Q4-D", "乙", "owner", ("Y",),
        doc_id="Q4-D-乙-late",
        at="2026-12-01T09:00:00Z"))
    r6 = arbitrate(c6)
    show_report(r6)
    assert r6.status == SUSPENDED_EVIDENCE
    assert any("ambiguous-terminal" in x for x in r6.defects.get("甲", []))
    assert any("witnessed-after-deadline" in x
               for x in r6.defects.get("乙", []))
    assert any("ranking-not-strict-complete" in x
               for x in r6.defects.get("乙", []))
    assert not c6.plates

    # First replacement only removes one of the twin terminals: a and c are
    # now both terminal, so the ambiguity persists until the chain is closed.
    registry.replace_doc("Q4-D", doc(
        "Q4-D", "甲", "owner", ("X", "Y"),
        doc_id="Q4-D-甲-c", supersedes="Q4-D-甲-a"))
    r6b = arbitrate(c6)
    print("\n  第一次补正（c 取代 a）后："
          f"甲缺陷={r6b.defects.get('甲', [])}; 状态={r6b.status}")
    assert any("ambiguous-terminal" in x for x in r6b.defects.get("甲", []))

    # Closing both branches in one replacement (d names both predecessors):
    # a was superseded by c; d now supersedes c and b, leaving d alone.
    registry.replace_doc("Q4-D", doc(
        "Q4-D", "甲", "owner", ("X", "Y"),
        doc_id="Q4-D-甲-d", supersedes="Q4-D-甲-c",
        supersedes_extra=("Q4-D-甲-b",)))
    r6c = arbitrate(c6)
    print("  第二次补正（d 再取代 b）后："
          f"甲缺陷={r6c.defects.get('甲', []) or '已消除'}; "
          f"生效件={r6c.effective_docs.get('甲')}; "
          f"案件仍因乙的缺陷状态={r6c.status}")
    assert r6c.defects.get("甲", []) == []
    assert r6c.effective_docs["甲"] == "Q4-D-甲-d"
    assert r6c.status == SUSPENDED_EVIDENCE

    summary = {
        "S1": r1.status, "S2": r2.status, "S3": r3.status,
        "S4-external-review": external.status,
        "S5-day1": r5a.status, "S5-day2": r5b.status, "S5-day4": r5c.status,
        "S6": r6.status, "S6-after-partial-cure": r6b.status,
        "S6-after-full-cure": r6c.status,
    }
    (OUT / "demo-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    banner("全部断言通过；摘要写入 deliverables/quarterly/demo-summary.json")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
