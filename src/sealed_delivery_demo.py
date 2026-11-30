"""封闭课封件演示入口（纯标准库，可独立运行）。

门禁：输入夹具 inputs/sealed_class_fixture.json 必须存在（当天获准名单与格参数），
缺失即拒绝执行。运行后把承运视图、本地记录表、各场景开封结果落盘到
outputs/sealed_delivery/，并打印关键结论。

场景
- baseline_shell ：选定的共同外壳一路，A/B 两组合各办一次（承运视图须同构）
- baseline_split ：两个固定外观封件一路，A/B 各办一次（对照实现）
- retarget       ：东室讲义改专给教案员，旁教室不能凭合箱开封
- restore        ：授权恢复回东室
- newcomer       ：新到人员无入班牌，登记无权取阅，讲义仍封存
- tamper         ：翻转封件一字节，完整性核验失败并被本地记录表留痕
- naive_leak     ：按实长扣格的朴素清单，直接把组内选择写进外层长度（反例）
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from sealed_delivery import (  # noqa: E402
    FIXTURE, OUT_DIR, LocalLog, Roster,
    run_shell, run_split, open_envelope, open_shared_shell,
    open_public_sample, naive_manifest_view,
)


def gate_check() -> dict:
    if not os.path.exists(FIXTURE):
        raise SystemExit("门禁失败：当天封件夹具 inputs/sealed_class_fixture.json 不存在")
    return json.load(open(FIXTURE, encoding="utf-8"))


def _public_view(result: dict) -> dict:
    """剥掉 bytes/对象，只留可落盘的公开字段。"""
    return json.loads(json.dumps(result, default=lambda o: None))


def _structural_view(view: dict) -> dict:
    """承运岗真正可用于判别的字段：课次、路线、件号、外层格数、扣格总数。

    密文摘要在两组合下本就不同（内容不同），属于随机密文而非可判别长度，
    故结构同构比较时剔除。
    """
    return {
        "class_id": view["class_id"],
        "route": view["route"],
        "combo_visible": view["combo_visible"],
        "pieces": [{"envelope_id": p["envelope_id"],
                    "outer_slots": p["outer_slots"]} for p in view["pieces"]],
        "total_slots_charged": view["total_slots_charged"],
    }


def baseline_shell() -> dict:
    out = {}
    views = {}
    for combo in ("A", "B"):
        roster = Roster.load()
        log = LocalLog(roster.class_id, roster.root_secret)
        res = run_shell(roster, combo, log)
        sample_plain = open_public_sample(roster, res["sample"]).decode("utf-8")
        openings = {}
        for identity in ("EAST", "WEST"):
            openings[identity] = {
                hid: {"granted": r.granted, "reason": r.reason,
                      "manifest_ok": r.manifest_ok}
                for hid, r in open_shared_shell(
                    roster, res["shell"], identity, combo, log).items()
            }
        views[combo] = _structural_view(res["carrier_view"])
        out[combo] = {
            "carrier_view": res["carrier_view"],
            "openings": openings,
            "public_sample_recovered": sample_plain,
            "local_log": log.to_json(),
            "log_chain_ok": log.verify_chain(),
        }
    out["indistinguishable"] = views["A"] == views["B"]
    return out


def baseline_split() -> dict:
    out = {}
    views = {}
    for combo in ("A", "B"):
        roster = Roster.load()
        log = LocalLog(roster.class_id, roster.root_secret)
        res = run_split(roster, combo, log)
        openings = {}
        for env, identity in zip(res["envelopes"], ("EAST", "WEST")):
            r = open_envelope(roster, env, identity, combo, log)
            openings[identity] = {
                "handout_id": r.handout_id, "granted": r.granted,
                "reason": r.reason, "manifest_ok": r.manifest_ok}
        views[combo] = _structural_view(res["carrier_view"])
        out[combo] = {
            "carrier_view": res["carrier_view"],
            "openings": openings,
            "local_log": log.to_json(),
            "log_chain_ok": log.verify_chain(),
        }
    out["indistinguishable"] = views["A"] == views["B"]
    return out


def retarget_scenario() -> dict:
    """东室那份改成专给教案员；东室与西室都不能再开，PLANNER 可开。"""
    roster = Roster.load()
    log = LocalLog(roster.class_id, roster.root_secret)
    east_id = roster.combos["A"]["handouts"][0]["handout_id"]
    roster.retarget(east_id, ["PLANNER"])
    res = run_shell(roster, "A", log)
    verdicts = {}
    for identity in ("EAST", "WEST", "PLANNER"):
        verdicts[identity] = {
            hid: {"granted": r.granted, "reason": r.reason}
            for hid, r in open_shared_shell(
                roster, res["shell"], identity, "A", log).items()
        }
    return {"verdicts": verdicts, "local_log": log.to_json(),
            "log_chain_ok": log.verify_chain()}


def restore_scenario() -> dict:
    """授权恢复回东室，东室可开、教案员失去读取权。"""
    roster = Roster.load()
    log = LocalLog(roster.class_id, roster.root_secret)
    east_id = roster.combos["A"]["handouts"][0]["handout_id"]
    roster.retarget(east_id, ["PLANNER"])
    roster.restore(east_id, ["EAST"])
    res = run_shell(roster, "A", log)
    verdicts = {}
    for identity in ("EAST", "PLANNER"):
        verdicts[identity] = {
            hid: {"granted": r.granted, "reason": r.reason,
                  "manifest_ok": r.manifest_ok}
            for hid, r in open_shared_shell(
                roster, res["shell"], identity, "A", log).items()
        }
    return {"verdicts": verdicts, "local_log": log.to_json(),
            "log_chain_ok": log.verify_chain()}


def newcomer_scenario() -> dict:
    """新到人员没领东室入班牌：登记无权取阅，东室讲义仍封存。"""
    roster = Roster.load()
    log = LocalLog(roster.class_id, roster.root_secret)
    res = run_shell(roster, "A", log)
    verdicts = {
        "NEWCOMER": {
            hid: {"granted": r.granted, "reason": r.reason}
            for hid, r in open_shared_shell(
                roster, res["shell"], "NEWCOMER", "A", log).items()
        }
    }
    # 封件仍封存：东室本人随后仍能正常打开
    verdicts["EAST_AFTER_DENIAL"] = {
        hid: {"granted": r.granted, "manifest_ok": r.manifest_ok}
        for hid, r in open_shared_shell(
            roster, res["shell"], "EAST", "A", log).items()
    }
    return {"verdicts": verdicts, "local_log": log.to_json(),
            "log_chain_ok": log.verify_chain()}


def tamper_scenario() -> dict:
    """翻转共同外壳线上一字节：外层 AEAD 标签失败，任何身份都打不开。"""
    roster = Roster.load()
    log = LocalLog(roster.class_id, roster.root_secret)
    res = run_shell(roster, "A", log)
    wire = bytearray(res["shell"].wire)
    wire[-1] ^= 0xFF
    res["shell"].wire = bytes(wire)
    verdicts = {
        "EAST": {
            hid: {"granted": r.granted, "reason": r.reason}
            for hid, r in open_shared_shell(
                roster, res["shell"], "EAST", "A", log).items()
        }
    }
    return {"verdicts": verdicts, "local_log": log.to_json(),
            "log_chain_ok": log.verify_chain()}


def naive_leak_demo() -> dict:
    roster = Roster.load()
    return {combo: naive_manifest_view(roster, combo) for combo in ("A", "B")}


def main() -> None:
    gate_check()
    os.makedirs(OUT_DIR, exist_ok=True)
    report = {
        "baseline_shell": baseline_shell(),
        "baseline_split": baseline_split(),
        "retarget": retarget_scenario(),
        "restore": restore_scenario(),
        "newcomer": newcomer_scenario(),
        "tamper": tamper_scenario(),
        "naive_leak": naive_leak_demo(),
        "selected_route": "shell",
        "selection_reason": (
            "共同外壳一路在 A/B 两组合下承运视图逐字段同构（都扣 4+1 格），"
            "且留 1 格给既有公开样本；分置封件虽无需同箱拆解，却用满 5 格、"
            "无样本位。故选 shell 一路办完两组合。"
        ),
    }
    with open(os.path.join(OUT_DIR, "sealed_report.json"), "w",
              encoding="utf-8") as fh:
        json.dump(_public_view(report), fh, indent=2, ensure_ascii=False)
    print("封件报告已写出 → outputs/sealed_delivery/sealed_report.json")

    bs, bp = report["baseline_shell"], report["baseline_split"]
    print("\n== 承运视图不可区分性 ==")
    print(f"  shell 路 A/B 同构：{bs['indistinguishable']}")
    print(f"  split 路 A/B 同构：{bp['indistinguishable']}")
    print(f"  shell 承运扣格：{bs['A']['carrier_view']['total_slots_charged']}（含公开样本 1 格）")
    print("\n== 朴素按实长扣格（反例，会泄露选择） ==")
    for combo in ("A", "B"):
        v = report["naive_leak"][combo]
        print(f"  组合 {combo}: 扣格={v['total_slots_charged']} 件={v['pieces']}")
    print("\n== 访问控制 ==")
    rt = report["retarget"]["verdicts"]
    print("  retarget：PLANNER 可开东室件 =",
          rt["PLANNER"]["HANDOUT-EAST"]["granted"],
          "；EAST/WEST 均被拒 =",
          all(not d["HANDOUT-EAST"]["granted"]
              for i, d in rt.items() if i != "PLANNER"))
    nc = report["newcomer"]["verdicts"]
    print("  newcomer：无牌人员全被拒 =",
          all(not x["granted"] for x in nc["NEWCOMER"].values()),
          "；拒后东室本人那份仍封存可开 =",
          nc["EAST_AFTER_DENIAL"]["HANDOUT-EAST"]["granted"]
          and nc["EAST_AFTER_DENIAL"]["HANDOUT-EAST"]["manifest_ok"])
    tp = report["tamper"]["verdicts"]
    print("  tamper  ：篡改后任何身份都打不开 =",
          all(not x["granted"] for d in tp.values() for x in d.values()))
    print("\n本地记录表哈希链全部有效：",
          all(k["log_chain_ok"] for k in
              (bs["A"], bs["B"], bp["A"], bp["B"], report["retarget"],
               report["restore"], report["newcomer"], report["tamper"])))


if __name__ == "__main__":
    main()
