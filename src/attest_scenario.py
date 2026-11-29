"""校时口 + 站台开放判定（第二阶段，重启纪元场景）。

读取 inputs/session_epochs.json，跑通并落盘：
  1) 同号票面歧义：counter=2 的两张带纪元票（课程前 / 课程后）与一张无纪元票；
  2) 两路求证（预先核准钟差 vs 回条因果排序），均须处理 mixed 歧义时刻；
     - 路线 A：把本轮钟差核准附到开机号，到件区间取窄残差；
     - 路线 B：凭登记回条记录“谁先被见到”，合并上下界压低到件区间；
     - 原始偏差宽时→mixed（留待核实）；放宽一笔时差证据→仍 mixed；
  3) 开放判定：明确按时但未到开放时刻→推迟开放；已到开放时刻→现在可开；
  4) 重放：打烊后抵达的旧纪元电文不得重新获准新课；
  5) 一位在课单上的学员办件，保留发送机与读口重开记载。
产物：outputs/time_attestation_report.json
"""
from __future__ import annotations

import json
import os
import sys
from fractions import Fraction

sys.path.insert(0, os.path.dirname(__file__))

from time_attestation import (  # noqa: E402
    EpochTable,
    Receipt,
    Ticket,
    attest_arrival,
    check_replay,
    classify_ticket,
    decide_access,
)

F = Fraction
ROOT = os.path.join(os.path.dirname(__file__), "..")
OUT = os.path.join(ROOT, "outputs")


def _f(x) -> F:
    return F(str(x))


def _receipt(r: dict) -> Receipt:
    cert = r.get("certified")
    return Receipt(
        reader_epoch=int(r["reader_epoch"]),
        local=_f(r["receipt_local_utc"]),
        raw_skew=_f(r["raw_skew"]),
        certified_offset=_f(cert["offset_utc"]) if cert else None,
        residual_skew=_f(cert["residual_skew"]) if cert else None,
        certified_epoch=int(cert["epoch"]) if cert and "epoch" in cert else None,
    )


def _causal_upper(acks, referenced: str):
    for a in acks:
        if a["references"] == referenced:
            return _f(a["observed_at_control_utc"])
    return None


def main() -> None:
    with open(os.path.join(ROOT, "inputs", "session_epochs.json")) as fh:
        scn = json.load(fh)

    deadline = _f(scn["deadline_utc"])
    close_utc = _f(scn["close_utc"])
    open_utc = _f(scn["open_utc"])
    now_utc = _f(scn["now_utc"])
    later_now = _f(scn["later_now_utc"])
    boundary = _f(scn["session_boundary_utc"])

    epochs = EpochTable(scn["boot_records"])
    acks = scn["causal_acks"]
    report: dict = {}
    report["restart_records"] = epochs.restart_summary()
    report["current_epoch"] = scn["current_epoch"]
    report["schedule"] = {
        "deadline_utc": float(deadline),
        "session_boundary_utc": float(boundary),
        "open_utc": float(open_utc),
        "close_utc": float(close_utc),
    }

    # ---------------- 1) 同号票面歧义 ----------------
    counter_cases = []
    for t in scn["counter_demo"]["tickets"]:
        ticket = Ticket(
            endpoint="SENDER",
            epoch=t["epoch"],
            counter=int(scn["counter_demo"]["counter"]),
            send_local=_f(t["send_local_utc"]),
            skew=_f(t["skew"]),
        )
        cls = classify_ticket(ticket, epochs, boundary)
        cls["label"] = t["label"]
        cls["tagged_epoch"] = t["epoch"]
        counter_cases.append(cls)
    report["counter_same_number_cases"] = counter_cases

    # ---------------- 2) 逐页到件，两路求证 ----------------
    page_evidence: dict = {}
    for name, pg in scn["pages"].items():
        receipt = _receipt(pg["receipt"])
        cu = _causal_upper(acks, name)
        # 两路都先遇到同一处歧义：原始宽偏差使到件区间跨截止
        ambiguous_before = attest_arrival(receipt, epochs, deadline, use_certified=False)
        route_a = attest_arrival(receipt, epochs, deadline, use_certified=True)
        route_b = attest_arrival(receipt, epochs, deadline, use_certified=False,
                                 causal_upper=cu)
        raw_only = ambiguous_before
        page_evidence[name] = {
            "sender_epoch": pg["sender_epoch"],
            "counter": pg["counter"],
            "sender_boot_interval_utc": epochs.boot("SENDER", pg["sender_epoch"]).boot.as_floats(),
            "ambiguous_before_resolution": ambiguous_before,
            "raw_only": raw_only,
            "route_a_certified_offset": route_a,
            "route_b_causal_ack": route_b,
            "causal_ack_control_utc": None if cu is None else float(cu),
        }
    report["page_evidence"] = page_evidence

    last = scn["last_page"]

    # 控制格安排：两个可用控制格仍承两段业务回执；尾格（最后一页到后一格）求证。
    cs = scn["control_slots"]
    tail_utc = _f(cs["tail_slot_utc"])
    last_ack = report["page_evidence"][last]["route_b_causal_ack"]
    report["control_slots_plan"] = {
        "available_control_slots_utc": [float(_f(x)) for x in cs["available"]],
        "business_acks_on_control_slots": cs["business_acks"],
        "tail_slot_utc": float(tail_utc),
        "tail_slot_role": "最后一页到后一格：在两段业务回执之后承担实际求证",
        "tail_within_one_slot_of_last_page": (
            last_ack["arrival_interval_utc"] is not None
            and max(last_ack["arrival_interval_utc"]) <= float(tail_utc)
            and float(tail_utc) - scn["pages"][last]["send_local_utc"] <= 2
        ),
        "route_a_use": "占一格预先核准本轮钟差，结果附到相应开机号（纪元）",
        "route_b_use": "登记回条中记录哪一事件先被见到，末格合并前后约束",
    }

    # 放宽一笔时差证据：把最后一页的回条控制格推晚 → 即便放宽仍须处理歧义
    relaxed_cu = _f(scn["relaxed_causal_ack_utc"])
    relaxed = attest_arrival(
        _receipt(scn["pages"][last]["receipt"]), epochs, deadline,
        use_certified=False, causal_upper=relaxed_cu,
    )
    report["relaxed_evidence_case"] = {
        "description": "放宽一笔时差证据（回条控制格推晚），两路资料同时容许截止前后两结果。",
        "attestation": relaxed,
        "station_action": "hold_pending_verification",
    }

    # ---------------- 3) 开放判定 ----------------
    # 3a) 原始宽偏差（两页均 mixed）→ 留待核实
    raw_attn = {n: page_evidence[n]["raw_only"] for n in page_evidence}
    report["access_raw_wide_skew"] = decide_access(
        raw_attn, deadline=deadline, close_utc=close_utc,
        open_utc=open_utc, now_utc=now_utc, student=scn["student"],
    )

    # 3b) 路线 A 核准钟差 → 每页按时；now 早于开放 → 推迟开放
    a_attn = {n: page_evidence[n]["route_a_certified_offset"] for n in page_evidence}
    report["access_route_a_early_now"] = decide_access(
        a_attn, deadline=deadline, close_utc=close_utc,
        open_utc=open_utc, now_utc=now_utc, student=scn["student"],
    )
    # 3c) 路线 A 到达开放时刻 → 现在可开
    report["access_route_a_open_now"] = decide_access(
        a_attn, deadline=deadline, close_utc=close_utc,
        open_utc=open_utc, now_utc=later_now, student=scn["student"],
    )

    # 3d) 路线 B 回条因果 → 每页按时；已到开放时刻 → 现在可开
    b_attn = {n: page_evidence[n]["route_b_causal_ack"] for n in page_evidence}
    report["access_route_b"] = decide_access(
        b_attn, deadline=deadline, close_utc=close_utc,
        open_utc=open_utc, now_utc=later_now, student=scn["student"],
    )

    # 3e) 资格不符的旁证（不在课单 / 无资格）
    off_roster = dict(scn["student"], on_roster=False)
    no_ent = dict(scn["student"], entitlement={"name": "catalog-read", "granted": False})
    report["access_off_roster"] = decide_access(
        a_attn, deadline=deadline, close_utc=close_utc,
        open_utc=open_utc, now_utc=later_now, student=off_roster,
    )
    report["access_no_entitlement"] = decide_access(
        a_attn, deadline=deadline, close_utc=close_utc,
        open_utc=open_utc, now_utc=later_now, student=no_ent,
    )

    # ---------------- 4) 重放：打烊后旧纪元电文 ----------------
    rp = scn["replay_old_epoch"]
    rec = _receipt(rp["receipt"])
    replay_iv = rec.raw_interval()
    report["replay_old_epoch"] = {
        "frame_epoch": rp["frame"]["sender_epoch"],
        "frame_counter": rp["frame"]["counter"],
        "reader_epoch": rp["receipt"]["reader_epoch"],
        "arrival_interval_utc": replay_iv.as_floats(),
        "new_page_last_counter": scn["pages"][last]["counter"],
        "verdict": check_replay(
            rp["frame"]["sender_epoch"], rp["receipt"]["reader_epoch"],
            replay_iv, close_utc,
        ),
    }
    report["replay_old_epoch"]["access_decision"] = decide_access(
        a_attn, deadline=deadline, close_utc=close_utc,
        open_utc=open_utc, now_utc=later_now, student=scn["student"],
        source_is_replay=True,
    )

    # ---------------- 5) 学员办件记录 ----------------
    report["student_admission"] = {
        "student_id": scn["student"]["student_id"],
        "on_roster": scn["student"]["on_roster"],
        "receiver": scn["student"]["receiver"],
        "entitlement": scn["student"]["entitlement"],
        "sender_restarts": report["restart_records"]["SENDER"],
        "reader_restarts": report["restart_records"]["READER"],
    }

    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "time_attestation_report.json"), "w") as fh:
        json.dump(report, fh, indent=2, ensure_ascii=False, default=float)

    _print_summary(report)
    print("\n校时报告已写出 → outputs/time_attestation_report.json")


def _print_summary(rep: dict) -> None:
    print("== 重启纪元 ==")
    for ep, ws in rep["restart_records"].items():
        seq = ", ".join(f"e{w['epoch']}@{w['boot_interval_utc']}" for w in ws)
        print(f"  {ep}: {seq}（格号每次开机归零）")
    print("\n== 同号票面（第 2 格）纪元归属 ==")
    for c in rep["counter_same_number_cases"]:
        print(f"  {c['label']}: 可行纪元={c.get('feasible_epochs')} "
              f"相对课程={c['course_relation']} 状态={c['status']}")
    print("\n== 逐页到件（两路求证）==")
    for name, ev in rep["page_evidence"].items():
        r, a, b = ev["raw_only"], ev["route_a_certified_offset"], ev["route_b_causal_ack"]
        print(f"  {name} (e{ev['sender_epoch']} 第{ev['counter']}格):")
        print(f"    原始宽偏差 : {r['arrival_interval_utc']} → {r['deadline_class']}")
        print(f"    路线A核准钟差: {a['arrival_interval_utc']} → {a['deadline_class']}")
        print(f"    路线B回条因果: {b['arrival_interval_utc']} → {b['deadline_class']}")
    print("\n== 开放判定 ==")
    for key in ("access_raw_wide_skew", "access_route_a_early_now",
                "access_route_a_open_now", "access_route_b",
                "access_off_roster", "access_no_entitlement"):
        d = rep[key]
        print(f"  {key}: {d['status']} can_open={d['can_open']} "
              f"open_at={d.get('open_at_utc')} — {d['reason']}")
    rp = rep["replay_old_epoch"]
    print(f"\n== 重放对照 == 旧纪元 counter={rp['frame_counter']} "
          f"与新末页 counter={rp['new_page_last_counter']} 同号 → "
          f"拒绝授权={rp['verdict']['rejected_as_authorization']} "
          f"({'; '.join(rp['verdict']['reasons'])})")


if __name__ == "__main__":
    main()
