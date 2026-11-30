#!/usr/bin/env python3
"""lesson_run.py -- end-to-end demonstration of the classroom symbol+warning
delivery flow (警注/警语 与蓝色符号图 的课程交付).

Narrative steps (all through the normal library entry points):

  1. issue the lesson booklet: a blue symbol figure with its authorised warning
     note; both blocks sit inside the screen's four columns; a registered
     student can claim the figure.
  2. keep the student and screen fixed, swap ONLY the note to the old-version
     near-synonym and change the publication record -> this lesson can no
     longer be claimed in its original form.
  3. restore the compliant version; set the screen to three columns so the
     output at first glance exposes only the figure -> it must wait for a legal
     re-layout to actually succeed before delivery; it must NOT be reported as
     already taught in the meantime.
  4. ingest a newly hand-drawn symbol + its note; open a dual-window lesson and
     let a student claim the figure by lesson number.
  5. publisher may lock warning+figure into one block -> on the client the
     whole block must fall inside the actual screen.
  6. when separate printed pieces are used, preserve the originals AND the
     in-edition relationship; support legal re-layout in the local layout, and
     pre-print check every real piece plus the current co-visible range.
  7. the classroom's allowed zoom / figure+warning set equals the terminal's;
     the engineer decides who bears version vs visibility duty for shrink/wrap.

Writes out/lesson_report.json and prints a human summary.
"""
import os
import sys

from platedoc import symbol, lesson
from platedoc.iohelp import save_json, ensure_dir

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "out")
ISSUANCE = os.path.join(OUT, "issuance")


def main():
    os.makedirs(OUT, exist_ok=True)
    report = {}
    entries = [{"comp": 0, "edition": 0}]
    built = symbol.build_publication_order(entries, b"\x11" * 32)
    order, sig = built["order"], built["signature_hex"]
    key = "c0_e0"

    print("[1] 发行小册：蓝符号图 + 授权警注，两块落在四列屏内")
    out1 = ensure_dir(os.path.join(OUT, "lesson_claim"))
    sess = lesson.new_session(ISSUANCE, roster=["stu-A", "stu-B"])
    sess["_out"] = out1
    lesson.add_lesson(sess, 7, order, sig, key, columns=4, rows=12)
    c1 = lesson.claim(sess, "stu-A", 7, out1)
    report["step1_claim"] = {
        "ok": c1["ok"], "status": c1["status"],
        "co_visible": c1["verify"]["co_visible"],
        "region_recovered": c1["verify"]["region_recovered"],
        "blue_symbol_pixels": c1["verify"]["blue_symbol_pixels"],
        "layout": c1["artifact"]["layout"],
    }

    print("[2] 只把警注换成旧版近义件并改出版记录 -> 领不到原结果")
    old = symbol.build_old_order(entries, b"\x22" * 32)
    lesson.set_publication_record(sess, 7, old["order"], old["signature_hex"])
    c2 = lesson.claim(sess, "stu-A", 7, out1)
    report["step2_old_note_changed_record"] = {
        "ok": c2["ok"], "status": c2["status"], "reason": c2.get("reason"),
        "authorised_note": order["editions"][key]["warning_text"],
        "old_note": old["order"]["editions"][key]["warning_text"],
    }

    print("[3] 取回合规版；屏改三列，本次输出只露图 -> 等合法重排成功才交付")
    lesson.restore_publication_record(sess, 7)
    out3 = ensure_dir(os.path.join(OUT, "lesson_3col"))
    sess3 = lesson.new_session(ISSUANCE, roster=["stu-A"])
    sess3["_out"] = out3
    lesson.add_lesson(sess3, 8, order, sig, key, columns=3, rows=12)
    honest = lesson.build_artifact(out3, 8, order, sig, ISSUANCE, key,
                                   columns=3, rows=12)
    hv = lesson.verify_artifact(honest, out3)
    # mirrored smaller screen where even a legal re-layout cannot succeed yet
    sess_tight = lesson.new_session(ISSUANCE, roster=["stu-A"])
    sess_tight["_out"] = ensure_dir(os.path.join(OUT, "lesson_tight"))
    lesson.add_lesson(sess_tight, 81, order, sig, key, columns=3, rows=10)
    tight = lesson.claim(sess_tight, "stu-A", 81, sess_tight["_out"])
    c3 = lesson.claim(sess3, "stu-A", 8, out3)
    report["step3_three_columns"] = {
        "honest_output_exposes_only_figure": (not hv["ok"]
                                              and len(honest["pages"]) == 2),
        "honest_page1_has_warning": honest["pages"][0]["warning_bbox"]
        is not None,
        "tight_screen_status": tight["status"],
        "tight_screen_taught": list(sess_tight["taught"]),
        "delivered_after_relayout": c3["ok"],
        "relayout": c3.get("relayout"),
        "taught_after_success": list(sess3["taught"]),
        "engineer_duty": lesson.engineer_duty_report(c3["artifact"]["layout"],
                                                      c3["relayout"])
        if c3["ok"] else None,
    }

    print("[4] 手画新符号 + 配套警语入库；开双窗课，按课号领图")
    store = ensure_dir(os.path.join(OUT, "drawn_store"))
    drawn = lesson.ingest_drawn_symbol(store, b"\x66" * 32, entries)
    out4 = ensure_dir(os.path.join(OUT, "lesson_dual"))
    dw = lesson.dual_window_lesson(out4, 20, order, sig, ISSUANCE,
                                   qualifications={key: "A"},
                                   columns=4, rows=12)
    sess4 = lesson.new_session(ISSUANCE, roster=["stu-A"])
    sess4["_out"] = out4
    lesson.add_dual_lesson(sess4, 20, dw)
    cd = lesson.claim_dual_window(sess4, "stu-A", 20, out4)
    sess4_drawn = lesson.new_session(ISSUANCE, roster=["stu-A"])
    sess4_drawn["_out"] = ensure_dir(os.path.join(OUT, "lesson_drawn"))
    lesson.add_lesson(sess4_drawn, 30, drawn["order"], drawn["sig"], key,
                      columns=4, rows=12)
    cdr = lesson.claim_drawn(sess4_drawn, "stu-A", 30, sess4_drawn["_out"],
                             drawn)
    report["step4_drawn_dual"] = {
        "drawn_artwork_sha256": drawn["artwork_sha256"],
        "dual_all_windows_deliverable": dw["plan"]["all_windows_deliverable"],
        "dual_claim_ok": cd["ok"], "dual_claim_lesson": cd.get("lesson_no"),
        "drawn_claim_ok": cdr["ok"],
        "drawn_verified": cdr.get("drawn_verified", {}).get("ok"),
        "drawn_co_visible": cdr.get("co_visible"),
    }

    print("[5] 出版员把警语与图锁进一块 -> 课端整块须落入实屏")
    out5 = ensure_dir(os.path.join(OUT, "lesson_locked"))
    locked = lesson.locked_block_artifact(out5, 40, order, sig, ISSUANCE, key,
                                          screen_columns=4, screen_rows=12)
    locked_small = lesson.locked_block_artifact(
        ensure_dir(os.path.join(OUT, "lesson_locked_tight")), 41, order, sig,
        ISSUANCE, key, screen_columns=4, screen_rows=8)
    lv = lesson.verify_artifact(locked, out5)
    report["step5_locked_block"] = {
        "block_rows": locked["block"]["block_rows"],
        "fits_4x12": locked["block"]["fits_screen"],
        "verify_ok_on_4x12": lv["ok"],
        "fits_4x8": locked_small["block"]["fits_screen"],
    }

    print("[6] 分置印件：保全原件+版内关系；本地合法重排；打印前逐件核对")
    out6 = ensure_dir(os.path.join(OUT, "lesson_separate"))
    combo = lesson.separate_pieces(out6, 50, order, sig, ISSUANCE, key,
                                   columns=4, rows=12)
    vc = lesson.verify_combo(combo, out6)
    combo_small = lesson.separate_pieces(
        ensure_dir(os.path.join(OUT, "lesson_separate_tight")), 51, order, sig,
        ISSUANCE, key, columns=4, rows=8)
    vc_small = lesson.verify_combo(combo_small,
                                   os.path.join(OUT, "lesson_separate_tight"))
    report["step6_separate"] = {
        "preprint_checks_ok": vc["ok"], "checks": vc["checks"],
        "small_local_co_visible_now": vc_small["checks"]["co_visible_now"],
        "small_relayout_failed_reason": combo_small["relayout"].get("reason"),
    }

    print("[7] 工程师：缩小/换行的版本与可见性义务归属")
    report["step7_engineer_duty"] = lesson.engineer_duty_report(
        c3["artifact"]["layout"] if c3["ok"] else honest["layout"],
        c3["relayout"] if c3["ok"] else {"applied": False})

    save_json(os.path.join(OUT, "lesson_report.json"), report)
    _summary(report)
    return 0


def _summary(r):
    print("\n" + "=" * 64)
    print("课程交付总结 / LESSON DELIVERY SUMMARY")
    print("=" * 64)
    s1 = r["step1_claim"]
    print("  [1] claim ok=%s co_visible=%s region=%s blue_px=%s"
          % (s1["ok"], s1["co_visible"], s1["region_recovered"],
             s1["blue_symbol_pixels"]))
    s2 = r["step2_old_note_changed_record"]
    print("  [2] old-note+changed-record claim ok=%s status=%s"
          % (s2["ok"], s2["status"]))
    s3 = r["step3_three_columns"]
    print("  [3] honest figure-only=%s | tight taught=%s | delivered=%s"
          " after relayout | taught=%s"
          % (s3["honest_output_exposes_only_figure"],
             s3["tight_screen_taught"], s3["delivered_after_relayout"],
             s3["taught_after_success"]))
    s4 = r["step4_drawn_dual"]
    print("  [4] drawn verified=%s co_visible=%s | dual claim=%s"
          % (s4["drawn_verified"], s4["drawn_co_visible"], s4["dual_claim_ok"]))
    s5 = r["step5_locked_block"]
    print("  [5] locked block rows=%d fits4x12=%s fits4x8=%s"
          % (s5["block_rows"], s5["fits_4x12"], s5["fits_4x8"]))
    s6 = r["step6_separate"]
    print("  [6] preprint checks ok=%s | small co_visible_now=%s"
          % (s6["preprint_checks_ok"], s6["small_local_co_visible_now"]))
    s7 = r["step7_engineer_duty"]
    print("  [7] version duty: %s" % s7["version_duty"])
    print("      visibility duty: %s" % s7["visibility_duty"])


if __name__ == "__main__":
    sys.path.insert(0, ROOT)
    raise SystemExit(main())
