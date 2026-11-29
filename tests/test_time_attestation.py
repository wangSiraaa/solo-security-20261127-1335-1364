"""重启纪元 · 校时到件 · 开放判定 的离线回归。

运行：python3 tests/test_time_attestation.py
覆盖：
  - 同号票面（counter=2）跨两个开机纪元的歧义与开机记录拆分；
  - 两路求证：原始宽偏差 mixed → 核准钟差 / 回条因果各自收窄为 on_time；
  - 放宽一笔时差证据仍 mixed；站台留待核实；
  - 明确按时但未到开放时刻 → 推迟开放；已到开放时刻 → 现在可开；
  - 旧纪元 counter=2 重放不得重新获准新课；
  - 在课单且具资格才可开放。
"""
import os
import subprocess
import sys
from fractions import Fraction

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))

from time_attestation import (  # noqa: E402
    EpochTable,
    Interval,
    Receipt,
    Ticket,
    attest_arrival,
    check_replay,
    classify_ticket,
    decide_access,
)

F = Fraction


def _f(x):
    return F(str(x))


def _epochs():
    return EpochTable({
        "SENDER": [
            {"epoch": 0, "boot_interval": [996, 1000]},
            {"epoch": 1, "boot_interval": [1002, 1006]},
        ],
        "READER": [
            {"epoch": 0, "boot_interval": [996, 1000]},
            {"epoch": 1, "boot_interval": [1003, 1007]},
        ],
    })


def _receipt(local, raw_skew, *, cert=None, epoch=1):
    if cert is None:
        return Receipt(reader_epoch=epoch, local=_f(local), raw_skew=_f(raw_skew))
    off, res, cep = cert
    return Receipt(reader_epoch=epoch, local=_f(local), raw_skew=_f(raw_skew),
                   certified_offset=_f(off), residual_skew=_f(res),
                   certified_epoch=cep)


def _student(**kw):
    base = {"on_roster": True, "entitlement": {"granted": True}}
    base.update(kw)
    return base


def test_same_number_different_epochs():
    ep = _epochs()
    boundary = _f(1002)
    t0 = Ticket("SENDER", 0, 2, _f(998), _f(1))
    t1 = Ticket("SENDER", 1, 2, _f(1004), _f(1))
    c0 = classify_ticket(t0, ep, boundary)
    c1 = classify_ticket(t1, ep, boundary)
    assert c0["status"] == "tagged_ok" and c0["course_relation"] == "before"
    assert c1["status"] == "tagged_ok" and c1["course_relation"] == "after"

    # 未带启动号：同一格号落在两个纪元运行区间 → 同号歧义（课程前后两可）
    tu = Ticket("SENDER", None, 2, _f(1002), _f(2))
    cu = classify_ticket(tu, ep, boundary)
    assert cu["status"] == "ambiguous_epoch"
    assert set(cu["feasible_epochs"]) == {0, 1}
    assert cu["course_relation"] == "mixed"

    # 刻意用一台没有歧义的票，确认开机记录能把纪元拆开
    t_early = Ticket("SENDER", None, 2, _f(997), _f(1))
    ce = classify_ticket(t_early, ep, boundary)
    assert ce["status"] == "resolved_by_boot_records" and ce["resolved_epoch"] == 0
    print("同号票面纪元拆分测试通过")


def test_raw_skew_is_mixed_then_routes_resolve():
    ep = _epochs()
    deadline = _f(1010)
    r = _receipt(1007, 6, cert=(0, 1, 1))

    raw = attest_arrival(r, ep, deadline, use_certified=False)
    assert raw["deadline_class"] == "mixed", raw

    route_a = attest_arrival(r, ep, deadline, use_certified=True)
    assert route_a["provenance"] == "certified_offset_attached"
    assert route_a["deadline_class"] == "on_time", route_a

    route_b = attest_arrival(r, ep, deadline, use_certified=False, causal_upper=_f(1008))
    assert route_b["deadline_class"] == "on_time", route_b
    assert any(b["source"] == "ack_causal_upper_bound" for b in route_b["bars"])
    print("两路求证收窄歧义测试通过")


def test_certified_must_attach_to_boot_epoch():
    ep = _epochs()
    deadline = _f(1010)
    # 核准结果附到纪元 0，但读口本次在纪元 1 → 不可采信，回退原始宽偏差
    r = _receipt(1007, 6, cert=(0, 1, 0))
    a = attest_arrival(r, ep, deadline, use_certified=True)
    assert a["provenance"] == "raw_skew"
    assert a["deadline_class"] == "mixed"
    assert any(b["source"] == "certified_offset_not_attached_to_epoch" for b in a["bars"])
    print("核准结果须附开机号测试通过")


def test_relaxed_evidence_stays_mixed():
    ep = _epochs()
    deadline = _f(1010)
    r = _receipt(1007, 6)
    relaxed = attest_arrival(r, ep, deadline, use_certified=False, causal_upper=_f(1012))
    assert relaxed["deadline_class"] == "mixed", relaxed
    attn = {"page2": relaxed}
    d = decide_access(attn, deadline=deadline, close_utc=_f(1015),
                      open_utc=_f(1011), now_utc=_f(1012), student=_student())
    assert d["status"] == "hold_pending_verification" and not d["can_open"]
    print("放宽时差证据留待核实测试通过")


def test_open_time_gating_not_confused_with_on_time():
    ep = _epochs()
    deadline = _f(1010)
    attn = {
        "p1": attest_arrival(_receipt(1005, 6, cert=(0, 1, 1)), ep, deadline, use_certified=True),
        "p2": attest_arrival(_receipt(1007, 6, cert=(0, 1, 1)), ep, deadline, use_certified=True),
    }
    # 明确按时，但 now 早于开放时刻 → 不得“现在可开”，应推迟开放
    early = decide_access(attn, deadline=deadline, close_utc=_f(1015),
                          open_utc=_f(1011), now_utc=_f(1006), student=_student())
    assert early["status"] == "on_time_defer_open"
    assert not early["can_open"] and early["open_at_utc"] == float(_f(1011))
    # 已到开放时刻 → 现在可开
    opened = decide_access(attn, deadline=deadline, close_utc=_f(1015),
                           open_utc=_f(1011), now_utc=_f(1012), student=_student())
    assert opened["status"] == "open_now" and opened["can_open"]
    print("按时与开放时刻区分测试通过")


def test_late_and_mixed_block():
    ep = _epochs()
    deadline = _f(1010)
    late = attest_arrival(_receipt(1012, 1), ep, deadline, use_certified=False)
    assert late["deadline_class"] == "late"
    d = decide_access({"p": late}, deadline=deadline, close_utc=_f(1015),
                      open_utc=_f(1011), now_utc=_f(1012), student=_student())
    assert d["status"] == "deadline_missed" and not d["can_open"]
    print("逾窗拒绝测试通过")


def test_replay_rejected_and_roster():
    close_utc = _f(1015)
    arrival = Interval(_f(1016), _f(1020))
    v = check_replay(0, 1, arrival, close_utc)
    assert v["rejected_as_authorization"] and not v["accepted_as_authorization"]
    # 即便其它证据都按时，旧纪元来源也不得开放
    ep = _epochs()
    deadline = _f(1010)
    attn = {"p": attest_arrival(_receipt(1007, 6, cert=(0, 1, 1)), ep, deadline, use_certified=True)}
    d = decide_access(attn, deadline=deadline, close_utc=close_utc,
                      open_utc=_f(1011), now_utc=_f(1012), student=_student(),
                      source_is_replay=True)
    assert d["status"] == "replay_rejected" and not d["can_open"]
    # 不在课单 / 无资格 → 拒
    off = decide_access(attn, deadline=deadline, close_utc=close_utc,
                        open_utc=_f(1011), now_utc=_f(1012),
                        student=_student(on_roster=False))
    assert off["status"] == "denied"
    noent = decide_access(attn, deadline=deadline, close_utc=close_utc,
                          open_utc=_f(1011), now_utc=_f(1012),
                          student=_student(entitlement={"granted": False}))
    assert noent["status"] == "denied"
    print("重放拒绝与课单资格测试通过")


def test_scenario_script_runs():
    r = subprocess.run([sys.executable, os.path.join(ROOT, "src", "attest_scenario.py")],
                       cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    import json
    rep = json.load(open(os.path.join(ROOT, "outputs", "time_attestation_report.json")))
    assert rep["access_raw_wide_skew"]["status"] == "hold_pending_verification"
    assert rep["access_route_a_early_now"]["status"] == "on_time_defer_open"
    assert rep["access_route_a_open_now"]["status"] == "open_now"
    assert rep["access_route_b"]["status"] == "open_now"
    assert rep["replay_old_epoch"]["verdict"]["rejected_as_authorization"]
    assert rep["control_slots_plan"]["tail_within_one_slot_of_last_page"]
    print("场景脚本端到端测试通过")


if __name__ == "__main__":
    test_same_number_different_epochs()
    test_raw_skew_is_mixed_then_routes_resolve()
    test_certified_must_attach_to_boot_epoch()
    test_relaxed_evidence_stays_mixed()
    test_open_time_gating_not_confused_with_on_time()
    test_late_and_mixed_block()
    test_replay_rejected_and_roster()
    test_scenario_script_runs()
    print("全部校时/纪元测试通过")
