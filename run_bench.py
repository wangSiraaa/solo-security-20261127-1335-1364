#!/usr/bin/env python3
"""run_bench.py -- 验收场景: bench-side confirmation of transparent sheets.

Acceptance beats (all through the normal entry points / public API):

  1. front load, head over the blue measure zone -> confirmed + receipt +
     one synthetic measurement (实验室按面装入,读头落在蓝区,启动合成测量)
  2. a visually similar reissue that only permits the back face must NOT run
     under the old permission (视图相似只许背面:拿新片到原台不可按旧允许运行)
  3. the head moved to the mirror position is refused (镜像位置挡住误接) --
     and, with a back-permitted sheet loaded back-up, the mirror hole works
  4. a rotated partial cut from the issued PNG is accepted (旋转局部可提交)
  5. a crop with no front/back evidence gets an explicit supplementary
     observation request (明确的补观测请求)
  6. scheme A: an edge piece is locked to the same sheet + same installation
  7. scheme B: binding clip + registration provide the face; the fixture
     orientation and clip open/close state must be preserved
  8. an old whole plate is never accepted as the field view (不得以旧整版替现场图)
  9. occupied positions are honoured (已占用的位置) -- via the field.py CLI

Writes out/bench/bench_report.json and prints a summary.
"""
import copy
import json
import os
import subprocess
import sys

from platedoc import bench, usereg, witness
from platedoc.pngcodec import read_png, write_png
from platedoc.transforms import crop, rotate_k, flip_lr
from platedoc.iohelp import save_json, ensure_dir, load_json, \
    protected_colour_guard

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "out", "bench")

ISS = os.path.join(OUT, "issuance")        # front, scheme A, editions 0,1
BACK = os.path.join(OUT, "backonly")       # back-only, edition 6
CLIPB = os.path.join(OUT, "clipb")         # scheme B, edition 2

_PLATES = {}


def sh(cmd):
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("command failed: %s\n%s\n%s"
                           % (" ".join(cmd), r.stdout, r.stderr))
    return r.stdout


def plate(run_dir, lid):
    key = (run_dir, lid)
    if key not in _PLATES:
        _PLATES[key] = read_png(os.path.join(
            run_dir, "plates", "plate_%s.png" % lid))
    return _PLATES[key]


def make_bench(installation):
    seed, pub = bench.bench_keypair("bench-01")
    bookings = []
    for slot, lid in (("S1", "c0_e0"), ("S2", "c0_e0"), ("S3", "c0_e6"),
                      ("S4", "c0_e2"), ("S5", "c0_e0"), ("S6", "c0_e0"),
                      ("S9", "c0_e0")):
        bookings.append({"course": "材料课", "slot": slot, "layout": lid})
    return {
        "format": "platedoc-bench-v1",
        "bench_id": "bench-01",
        "date": "2026-11-30",
        "holes": {"H_inner": [144, 440], "H_mirror": [1104, 440]},
        "bookings": bookings,
        "occupied": [],
        "current_installation": installation,
        "bench_pubkey": pub.hex(),
    }


def order(slot, lid, hole, inst, cam_offset, cam_rot=0, **kw):
    o = {"course": "材料课", "slot": slot, "layout": lid,
         "head_hole": hole, "installation_id": inst,
         "camera": {"offset": list(cam_offset), "rotation_k": cam_rot}}
    o.update(kw)
    return o


def main():
    report = {"beats": {}}
    ensure_dir(OUT)

    # ---- setup: three signed runs ----------------------------------------
    print("[0] 发行三个批次 / issuing runs (front A / back-only / scheme B)")
    sh([sys.executable, "issued.py", "--out", ISS,
        "--comps", "0", "--editions", "0,1"])
    sh([sys.executable, "issued.py", "--out", BACK,
        "--comps", "0", "--editions", "6", "--face", "back"])
    sh([sys.executable, "issued.py", "--out", CLIPB,
        "--comps", "0", "--editions", "2", "--scheme", "B"])
    runs = [bench.load_run(d) for d in (ISS, BACK, CLIPB)]
    report["runs"] = {r["id"]: {"manifest_ok": r["manifest_ok"],
                                "registration_ok": r["registration_ok"]}
                      for r in runs}

    # 辨色块不可动: protected patches must be untouched by witness planting
    guard = protected_colour_guard(plate(ISS, "c0_e0"))
    report["protected_untouched"] = (guard == [])

    reg = runs[0]["registration"]
    sites0 = usereg.layout_entry(reg, 0, 0)["face_evidence"]["witnesses"]
    report["registered_witness_sites"] = sites0

    def beat(name, fn):
        res = fn()
        report["beats"][name] = res
        ok = res.get("ok")
        print("  [%s] %s -- %s" % ("ok" if ok else "FAIL", name,
                                   res.get("expect", "")))
        return res

    print("[1] 正面装入,读头落蓝区,启动合成测量")

    def b1():
        img = crop(plate(ISS, "c0_e0"), 0, 256, 640, 736)
        o = order("S1", "c0_e0", "H_inner", "inst-01", (0, 256))
        r = bench.confirm_order(img, o, make_bench("inst-01"), runs)
        ok = r["result"] == "confirmed"
        meas = None
        if ok:
            rc = r["receipt"]
            ok = (bench.verify_receipt(rc)
                  and rc["virtual_head"]["original_xy"] == [144, 440]
                  and rc["zone"]["role"] == "measure"
                  and rc["zone"]["name"] == "blue")
            meas = bench.run_measurement(plate(ISS, "c0_e0"), rc)
        return {"ok": ok, "result": r["result"], "measurement": meas,
                "expect": "confirmed + 课时回单 + 合成测量"}
    beat("1_front_load_measure", b1)

    print("[2] 视图相似只许背面的版,不可按旧允许运行")

    def b2a():
        img = crop(plate(BACK, "c0_e6"), 0, 256, 640, 736)
        o = order("S1", "c0_e0", "H_inner", "inst-01", (0, 256))
        r = bench.confirm_order(img, o, make_bench("inst-01"), runs)
        return {"ok": r["result"] == "refused"
                and "booking_mismatch" in r["reasons"],
                "result": r["result"], "reasons": r["reasons"],
                "expect": "refused: 新片不是预约版面"}
    beat("2a_new_sheet_old_booking", b2a)

    def b2b():
        img = crop(plate(BACK, "c0_e6"), 0, 256, 640, 736)
        o = order("S3", "c0_e6", "H_inner", "inst-01", (0, 256))
        r = bench.confirm_order(img, o, make_bench("inst-01"), runs)
        return {"ok": r["result"] == "refused"
                and "face_not_permitted" in r["reasons"],
                "result": r["result"], "reasons": r["reasons"],
                "expect": "refused: 该版只许背面,当前正面"}
    beat("2b_backonly_loaded_front", b2b)

    print("[3] 镜像位置挡住误接")

    def b3a():
        img = crop(plate(ISS, "c0_e0"), 0, 256, 640, 736)
        o = order("S1", "c0_e0", "H_mirror", "inst-01", (0, 256))
        r = bench.confirm_order(img, o, make_bench("inst-01"), runs)
        return {"ok": r["result"] == "refused"
                and "head_on_observe_zone" in r["reasons"],
                "result": r["result"], "reasons": r["reasons"],
                "expect": "refused: 镜像孔位落在观察区"}
    beat("3a_mirror_hole_front_load", b3a)

    def b3b():
        img = crop(flip_lr(plate(BACK, "c0_e6")), 0, 256, 640, 736)
        o = order("S3", "c0_e6", "H_inner", "inst-01", (0, 256))
        r = bench.confirm_order(img, o, make_bench("inst-01"), runs)
        return {"ok": r["result"] == "refused"
                and "head_on_observe_zone" in r["reasons"],
                "result": r["result"], "reasons": r["reasons"],
                "expect": "refused: 背面装入时原孔位落在镜像观察区"}
    beat("3b_back_load_inner_hole", b3b)

    def b3c():
        img = crop(flip_lr(plate(BACK, "c0_e6")), 0, 256, 640, 736)
        o = order("S3", "c0_e6", "H_mirror", "inst-01", (0, 256))
        r = bench.confirm_order(img, o, make_bench("inst-01"), runs)
        ok = r["result"] == "confirmed"
        if ok:
            rc = r["receipt"]
            ok = (rc["face"] == "back"
                  and rc["virtual_head"]["original_xy"] == [143, 440]
                  and bench.verify_receipt(rc))
        return {"ok": ok, "result": r["result"],
                "expect": "confirmed: 背面装入+镜像孔位落在蓝区"}
    beat("3c_back_load_mirror_hole", b3c)

    print("[4] 旋转局部可提交现场安装")

    def b4():
        img = rotate_k(crop(plate(ISS, "c0_e0"), 0, 256, 640, 736), 1)
        o = order("S5", "c0_e0", "H_inner", "inst-01", (0, 256), cam_rot=1)
        r = bench.confirm_order(img, o, make_bench("inst-01"), runs)
        return {"ok": r["result"] == "confirmed"
                and bench.verify_receipt(r["receipt"]),
                "result": r["result"],
                "expect": "confirmed: 90° 旋转局部"}
    beat("4_rotated_crop", b4)

    print("[5] 无可辨正反的裁片 -> 明确的补观测请求")

    def b5():
        img = crop(plate(ISS, "c0_e0"), 706, 656, 766, 720)
        o = order("S6", "c0_e0", "H_inner", "inst-01", (706, 656))
        r = bench.confirm_order(img, o, make_bench("inst-01"), runs)
        kinds = [q["kind"] for q in r.get("observation_request", [])]
        return {"ok": r["result"] == "needs_more_observation"
                and "edition_mark" in kinds
                and "orientation_witness" in kinds
                and "protected_patch" in kinds,
                "result": r["result"], "request_kinds": kinds,
                "expect": "needs_more_observation + 具体补观测清单"}
    beat("5_no_face_evidence", b5)

    print("[6] 方案A: 边件锁到同一片同一次安装")

    def b6():
        s0 = sites0[0]
        bx, by = s0["block"][0] * 32, s0["block"][1] * 32
        ex0, ey0 = max(0, bx - 8), max(0, by - 8)
        edge = crop(plate(ISS, "c0_e0"), ex0, ey0, ex0 + 48, ey0 + 48)
        img = crop(plate(ISS, "c0_e0"), 0, 256, 640, 736)
        o = order("S2", "c0_e0", "H_inner", "inst-02", (0, 256),
                  edge_camera={"offset": [ex0, ey0], "rotation_k": 0})
        r = bench.confirm_order(img, o, make_bench("inst-02"), runs,
                                edge_img=edge)
        ok = (r["result"] == "confirmed"
              and r["receipt"]["edge_locked_sites"])
        return {"ok": ok, "result": r["result"],
                "locked": r["receipt"]["edge_locked_sites"] if ok else [],
                "expect": "confirmed: 边件见证锁定同一片同一次安装"}
    beat("6_edge_lock_ok", b6)

    def b6a():
        # edge piece cut from a DIFFERENT edition's plate (its own site)
        s1 = usereg.layout_entry(reg, 0, 1)["face_evidence"]["witnesses"][0]
        bx, by = s1["block"][0] * 32, s1["block"][1] * 32
        ex0, ey0 = max(0, bx - 8), max(0, by - 8)
        edge = crop(plate(ISS, "c0_e1"), ex0, ey0, ex0 + 48, ey0 + 48)
        img = crop(plate(ISS, "c0_e0"), 0, 256, 640, 736)
        o = order("S2", "c0_e0", "H_inner", "inst-02", (0, 256),
                  edge_camera={"offset": [ex0, ey0], "rotation_k": 0})
        r = bench.confirm_order(img, o, make_bench("inst-02"), runs,
                                edge_img=edge)
        return {"ok": r["result"] == "refused",
                "result": r["result"], "reasons": r["reasons"],
                "expect": "refused: 边件不是同一片(见证对不上)"}
    beat("6a_edge_other_sheet", b6a)

    def b6b():
        s0 = sites0[0]
        bx, by = s0["block"][0] * 32, s0["block"][1] * 32
        ex0, ey0 = max(0, bx - 8), max(0, by - 8)
        edge = crop(plate(ISS, "c0_e0"), ex0, ey0, ex0 + 48, ey0 + 48)
        img = crop(plate(ISS, "c0_e0"), 0, 256, 640, 736)
        o = order("S2", "c0_e0", "H_inner", "inst-OLD", (0, 256),
                  edge_camera={"offset": [ex0, ey0], "rotation_k": 0})
        r = bench.confirm_order(img, o, make_bench("inst-02"), runs,
                                edge_img=edge)
        return {"ok": r["result"] == "refused"
                and "stale_installation" in r["reasons"],
                "result": r["result"], "reasons": r["reasons"],
                "expect": "refused: 安装次别不符(非同一次安装)"}
    beat("6b_edge_stale_installation", b6b)

    print("[7] 方案B: 装订夹+制版登记提供正反,保住夹具状态")

    def b7():
        img = crop(plate(CLIPB, "c0_e2"), 0, 256, 640, 736)
        load = {"installation_id": "inst-03", "fixture_orientation_deg": 0,
                "clip_state": "closed", "clip_reading": "notch-left"}
        o = order("S4", "c0_e2", "H_inner", "inst-03", (0, 256))
        r = bench.confirm_order(img, o, make_bench("inst-03"), runs,
                                load_event=load)
        ok = r["result"] == "confirmed" and bench.verify_receipt(r["receipt"])
        # scheme B layouts carry no resident witness
        no_wit = not usereg.layout_entry(
            runs[2]["registration"], 0, 2)["face_evidence"]["witnesses"]
        return {"ok": ok and no_wit, "result": r["result"],
                "expect": "confirmed: 无常驻见证,装订夹读数+登记给出正反"}
    beat("7_scheme_b_clip", b7)

    def b7a():
        img = crop(plate(CLIPB, "c0_e2"), 0, 256, 640, 736)
        load = {"installation_id": "inst-03", "fixture_orientation_deg": 0,
                "clip_state": "open", "clip_reading": "notch-left"}
        o = order("S4", "c0_e2", "H_inner", "inst-03", (0, 256))
        r = bench.confirm_order(img, o, make_bench("inst-03"), runs,
                                load_event=load)
        return {"ok": r["result"] == "refused"
                and "clip_not_closed" in r["reasons"],
                "result": r["result"], "reasons": r["reasons"],
                "expect": "refused: 夹具开合状态未保住"}
    beat("7a_clip_open", b7a)

    def b7b():
        img = crop(plate(CLIPB, "c0_e2"), 0, 256, 640, 736)
        load = {"installation_id": "inst-03", "fixture_orientation_deg": 0,
                "clip_state": "closed", "clip_reading": "notch-right"}
        o = order("S4", "c0_e2", "H_inner", "inst-03", (0, 256))
        r = bench.confirm_order(img, o, make_bench("inst-03"), runs,
                                load_event=load)
        return {"ok": r["result"] == "refused"
                and "face_evidence_conflict" in r["reasons"],
                "result": r["result"], "reasons": r["reasons"],
                "expect": "refused: 夹读数与印记手性矛盾"}
    beat("7b_clip_conflicts_marks", b7b)

    print("[8] 旧整版不得替现场图")

    def b8():
        img = plate(ISS, "c0_e0")
        o = order("S1", "c0_e0", "H_inner", "inst-01", (0, 0))
        r = bench.confirm_order(img, o, make_bench("inst-01"), runs)
        return {"ok": r["result"] == "refused"
                and "stale_whole_plate" in r["reasons"],
                "result": r["result"], "reasons": r["reasons"],
                "expect": "refused: 旧整版不能当现场图"}
    beat("8_stale_whole_plate", b8)

    print("[9] 已占用的位置 (field.py 入口)")

    def b9():
        d = ensure_dir(os.path.join(OUT, "cli"))
        bench_json = make_bench("inst-09")
        save_json(os.path.join(d, "bench.json"), bench_json)
        img = crop(plate(ISS, "c0_e0"), 0, 256, 640, 736)
        write_png(os.path.join(d, "field.png"), img)
        o1 = order("S9", "c0_e0", "H_inner", "inst-09", (0, 256))
        save_json(os.path.join(d, "order1.json"), o1)
        s1dir = ensure_dir(os.path.join(d, "s1"))
        r1 = subprocess.run([sys.executable, "field.py", "--issuance", ISS,
                             "--issuance", BACK, "--issuance", CLIPB,
                             "--bench", os.path.join(d, "bench.json"),
                             "--order", os.path.join(d, "order1.json"),
                             "--field", os.path.join(d, "field.png"),
                             "--out", s1dir],
                            cwd=ROOT, capture_output=True, text=True)
        rep1 = load_json(os.path.join(s1dir, "result.json"))
        # second order on the same slot, resuming bench state
        o2 = order("S9", "c0_e0", "H_inner", "inst-09", (0, 256))
        save_json(os.path.join(d, "order2.json"), o2)
        s2dir = ensure_dir(os.path.join(d, "s2"))
        r2 = subprocess.run([sys.executable, "field.py", "--issuance", ISS,
                             "--issuance", BACK, "--issuance", CLIPB,
                             "--bench", os.path.join(d, "bench.json"),
                             "--order", os.path.join(d, "order2.json"),
                             "--field", os.path.join(d, "field.png"),
                             "--state", os.path.join(s1dir,
                                                     "bench_state.json"),
                             "--out", s2dir],
                            cwd=ROOT, capture_output=True, text=True)
        rep2 = load_json(os.path.join(s2dir, "result.json"))
        receipt_ok = rep1["result"] == "confirmed" and bench.verify_receipt(
            load_json(os.path.join(s1dir, "session_receipt.json")))
        return {"ok": (receipt_ok and rep2["result"] == "refused"
                       and "slot_occupied" in rep2["reasons"]),
                "first": rep1["result"], "second": rep2["result"],
                "second_reasons": rep2.get("reasons"),
                "expect": "首单确认并占位,同位再开被拒"}
    beat("9_occupied_slot_cli", b9)

    n_ok = sum(1 for b in report["beats"].values() if b.get("ok"))
    report["summary"] = {"beats_ok": n_ok, "beats_total": len(report["beats"]),
                         "protected_untouched": report["protected_untouched"]}
    save_json(os.path.join(OUT, "bench_report.json"), report)
    print("\n" + "=" * 64)
    print("验收总结 / BENCH ACCEPTANCE: %d/%d beats ok | 辨色块未改动: %s"
          % (n_ok, len(report["beats"]), report["protected_untouched"]))
    print("=" * 64)
    return 0 if n_ok == len(report["beats"]) and guard == [] else 1


if __name__ == "__main__":
    sys.path.insert(0, ROOT)
    raise SystemExit(main())
