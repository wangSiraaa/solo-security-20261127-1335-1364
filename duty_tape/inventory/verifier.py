"""独立验证进程（另一个进程读取各搬运主体自己拥有的视图）。

只依赖磁盘上的事实：封条视图、只追加观察链、交付回条、班次/柜位公开状态，
以及非公开核对席目录。它不相信构造器的内存结论，全部重新加载、重算判定。

用法::

    python3 -m duty_tape.inventory.verifier --root <scenarios 根目录>

整体通过退出码 0，任一断言失败退出码 1。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..sealer import TestSealer
from .ledger import InventoryLedger, InventoryError
from .model import MoverView
from .plans import (
    evaluate_mixer_public,
    evaluate_mixer_route,
    evaluate_split_route,
    route_exclusivity,
)


class CheckFailure(AssertionError):
    pass


def _expect(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailure(message)


def _ledger(scenario_dir: Path, library: str, sealer: TestSealer) -> InventoryLedger:
    return InventoryLedger(scenario_dir / library, library=library, sealer=sealer)


def _observed_subjects(ledger: InventoryLedger) -> List[str]:
    return sorted({e["subject"] for e in ledger.events() if "subject" in e})


def _check_non_collusion(views: Dict[str, MoverView]) -> Dict[str, Any]:
    """两位已核身的不同搬运主体互不串通：各自只看自己的记录。

    每条观察都必须归属其视图主体；任何主体视图里出现别人的条目即判失败。
    同一自然人跨工牌/跨馆的归并由视图按 subject 加封保证，不在此列。
    """
    for subject, view in views.items():
        foreign = sorted({
            str(o.get("subject")) for o in view.observations if o.get("subject") != subject
        })
        _expect(not foreign, f"主体 {subject} 的视图混入他人观察: {foreign}")
    ownership = {subject: len(view.observations) for subject, view in views.items()}
    return {"non_colluding": True, "owned_observation_counts": ownership}


def _load_all_views(ledger: InventoryLedger) -> Dict[str, MoverView]:
    # 只对真正产生过观察的主体强制要求视图：在册但未办任何环节的人本来就没有
    # 私簿；而一旦观察链里有其条目，视图文件缺失就直接判失败——没保存好旧见闻
    # 不能记成“从未看到”。
    views: Dict[str, MoverView] = {}
    for subject in _observed_subjects(ledger):
        path = ledger.view_path(subject)
        if not path.exists():
            raise CheckFailure(f"主体 {subject} 的视图文件缺失（不得解释为从未看到）")
        views[subject] = ledger.load_view(subject)
    _expect(views, "该账本至少应有一名产生观察的搬运主体")
    return views


def _check_common(ledger: InventoryLedger) -> Dict[str, Any]:
    chain = ledger.verify_chain()
    views = _load_all_views(ledger)
    # 同一自然人的多工牌视图必须能并起来，且并集不丢条目。
    for subject, view in views.items():
        merged = MoverView.union_badges([view])
        _expect(
            len(merged.observations) == len(view.observations),
            f"{subject} 并视图后条目数变化",
        )
    return {"chain_events": chain["events"], "subjects": sorted(views), "views": views}


def _check_s0_mixer(scenario_dir: Path, sealer: TestSealer) -> Dict[str, Any]:
    ledger = _ledger(scenario_dir, "east", sealer)
    common = _check_common(ledger)
    views = common["views"]
    _expect(set(views) == {"m1"}, "基准换袋路线应只有一名全程主体")
    mixer = evaluate_mixer_route(views["m1"])
    _expect(mixer["signable"], f"基准换袋应可签: {mixer['reasons']}")
    _expect(mixer["distinct_feasible_maps"] >= 2, "等重两件应保留两种人柜可能")
    delivery = ledger.load_delivery("LOT-1")
    _expect(delivery["all_delivered"], "两件都应送达各自正确柜")
    secret_files = list(ledger.mix_dir.glob("*.json"))
    _expect(len(secret_files) == 1, "应有一份非公开换袋密表")
    secret = json.loads(secret_files[0].read_text(encoding="utf-8"))
    _expect(secret["interchangeable"], "基准批应登记为可互换")
    return {"mixer_signable": True, "feasible_maps": mixer["distinct_feasible_maps"]}


def _check_s0_split(scenario_dir: Path, sealer: TestSealer) -> Dict[str, Any]:
    ledger = _ledger(scenario_dir, "east", sealer)
    common = _check_common(ledger)
    views = list(common["views"].values())
    split = evaluate_split_route(views)
    _expect(split["signable"], f"基准双簿应可签: {split['reasons']}")
    _expect(
        set(split["person_side_subjects"]).isdisjoint(split["locker_side_subjects"]),
        "人员段与库房段主体必须不相交",
    )
    non_collusion = _check_non_collusion(common["views"])
    # 只选一种路线：本场景选 split，并保留非公开核对席。
    exclusivity = route_exclusivity(
        "split-ledger",
        split_result=split,
        mixer_result=evaluate_mixer_route(views[0]),
    )
    _expect(exclusivity["selected_signable"], "所选双簿路线应可签")
    _expect(exclusivity["confidential_check_desk_required"], "必须另留非公开核对席")
    delivery = ledger.load_delivery("LOT-1")
    _expect(delivery["all_delivered"], "双簿路线两件都应正确送达")
    return {"split_signable": True, "groups_disjoint": True, "non_collusion": non_collusion}


def _check_s1(scenario_dir: Path, sealer: TestSealer) -> Dict[str, Any]:
    # 受阻班次不应有任何搬运观察，因此不调用常规 _check_common，只核链与门禁。
    ledger = _ledger(scenario_dir, "west", sealer)
    chain = ledger.verify_chain()
    shifts = json.loads(ledger.shifts_path.read_text(encoding="utf-8"))["shifts"]
    shift = shifts[SHIFT_DAY]
    _expect(shift["open"] is False, "缺被钉住柜号表的班次不得开放")
    reasons = shift["readiness"]["reasons"]
    _expect(any("missing sealed lockers" in r for r in reasons), f"应报缺 lockers 依赖: {reasons}")
    # 旧代查询不能顶替：活跃目录里没有 B 批 duty。
    active = ledger.terminal.current_manifest()["artifacts"]
    b_duty = shift["duty_digest"]
    _expect(active.get("duty", {}).get("digest") != b_duty, "B 批值班表不得被旧代查询顶替挂载")
    # 门禁确实拦下了本班操作：没有任何领袋/到柜观察。
    event_names = [e["event"] for e in ledger.events()]
    _expect("pickup" not in event_names and "arrival" not in event_names, "受阻班次不应产生盘点操作")
    # 恢复上游：补投 B 批 lockers 后就绪。
    from .scenarios import issue_batch, BATCH_B, _feed
    batch_b = issue_batch(sealer, BATCH_B, which="B")
    _feed(ledger, [batch_b["lockers"]])
    readiness = ledger.terminal.readiness_for(batch_b["duty"])
    _expect(readiness["ready"], f"补投精确 lockers 后应就绪: {readiness['reasons']}")
    return {"chain_events": chain["events"], "blocked_reasons": reasons, "recovered_after_exact_lockers": True}


def _check_s2(scenario_dir: Path, sealer: TestSealer) -> Dict[str, Any]:
    ledger = _ledger(scenario_dir, "east", sealer)
    _check_common(ledger)
    status = json.loads(ledger.locker_status_path.read_text(encoding="utf-8"))["lockers"]
    _expect(status["L2"]["active"] is False, "L2 应为停用")
    delivery = ledger.load_delivery("LOT-2")
    _expect(delivery["all_delivered"] is False, "停用柜位对应袋应未交付")
    _expect(delivery["results"]["BAG-1"]["delivered"] is True, "未停用的 BAG-1 应正常到柜")
    _expect(delivery["results"]["BAG-2"]["delivered"] is False, "BAG-2 应无到柜回条")
    arrivals = [e for e in ledger.events() if e["event"] == "arrival"]
    _expect(len(arrivals) == 1 and arrivals[0]["locker_id"] == "L1", "只应有 L1 一条到柜回条")
    return {"delivered_bags": ["BAG-1"], "blocked_bag": "BAG-2"}


def _check_s3(scenario_dir: Path, sealer: TestSealer) -> Dict[str, Any]:
    ledger = _ledger(scenario_dir, "east", sealer)
    common = _check_common(ledger)
    views = list(common["views"].values())
    _expect(len(views) == 1 and views[0].subject == "only", "S3 应只有一名两段都参与的主体")
    split = evaluate_split_route(views)
    mixer = evaluate_mixer_route(views[0])
    _expect(not split["signable"], "同一人在两段时双簿路线不能签")
    _expect(split["reasons"], "双簿不可签应给出同人重叠理由")
    _expect(mixer["signable"], f"等重可互换时换袋路线应有机会签: {mixer['reasons']}")
    _expect(mixer["distinct_feasible_maps"] >= 2, "换袋后应仍有两种人柜可能")
    return {"split_signable": False, "mixer_signable": True}


def _check_s4(scenario_dir: Path, sealer: TestSealer) -> Dict[str, Any]:
    ledger = _ledger(scenario_dir, "east", sealer)
    common = _check_common(ledger)
    views = common["views"]
    _expect(set(views) == {"a1", "b1"}, "S4 应有两位互不兼任主体")
    non_collusion = _check_non_collusion(views)
    split = evaluate_split_route(list(views.values()))
    _expect(split["signable"], f"分段方案在两位互斥人员下应可送: {split['reasons']}")
    # 换袋路线：验证进程只凭公开 mix 事件 + 两个互不串通主体的公开端点枚举置换。
    mix_events = [e for e in ledger.events() if e["event"] == "mix"]
    _expect(mix_events and mix_events[0]["interchangeable"] is False, "独特重量批应登记为不可互换")
    person_to_in = {
        o["person_id"]: o["bag_id"]
        for o in views["a1"].observations
        if o.get("event") == "pickup"
    }
    out_to_locker = {
        o["transport_out"]: o["locker_id"]
        for o in views["b1"].observations
        if o.get("event") == "arrival"
    }
    mixer = evaluate_mixer_public(mix_events[0], person_to_in, out_to_locker)
    _expect(not mixer["signable"], "独特重量下换袋不能给出不知对应保证")
    _expect(mixer["distinct_feasible_maps"] == 1, "公开属性应把人柜对应唯一钉死")
    delivery = ledger.load_delivery("LOT-4")
    _expect(delivery["all_delivered"], "分段方案仍应把两件送达正确柜")
    return {
        "split_signable": True,
        "mixer_signable": False,
        "feasible_maps": 1,
        "non_collusion": non_collusion,
    }


def _check_s5(scenario_dir: Path, sealer: TestSealer) -> Dict[str, Any]:
    ledger = _ledger(scenario_dir, "west", sealer)
    chain = ledger.verify_chain()
    # 即便视图文件被清空，也必须能从只追加观察链重建，且两条领袋见闻都在。
    ledger.view_path("m1").unlink()
    rebuilt = InventoryLedger(ledger.root, library=ledger.library, sealer=sealer)
    subjects = rebuilt.subjects()
    _expect(subjects == ["m1"], "主体登记应持久")
    for event in rebuilt.events():
        if event.get("subject") == "m1":
            rebuilt._refresh_view("m1")
    view = rebuilt.load_view("m1")
    pickups = [o for o in view.observations if o["event"] == "pickup"]
    _expect(len(pickups) == 2, f"换牌前后两条领袋见闻都须保留，实际 {len(pickups)}")
    badge_ids = {o["badge_id"] for o in view.observations}
    _expect(len(badge_ids) >= 2, "视图应并起两张工牌下的观察")
    return {"chain_events": chain["events"], "pickups_retained": len(pickups), "badges_merged": sorted(badge_ids)}


CHECKS = {
    "S0-mixer": _check_s0_mixer,
    "S0-split": _check_s0_split,
    "S1-foreign-duty-no-lockers": _check_s1,
    "S2-locker-disabled": _check_s2,
    "S3-single-carrier": _check_s3,
    "S4-distinct-weight": _check_s4,
    "S5-badge-switch-memory": _check_s5,
}
SHIFT_DAY = "2026-11-29-day"


def verify(root: str | Path) -> Dict[str, Any]:
    root = Path(root)
    sealer = TestSealer()
    report: Dict[str, Any] = {"root": str(root), "scenarios": {}, "passed": True}
    for name, check in CHECKS.items():
        scenario_dir = root / name
        entry: Dict[str, Any] = {"name": name}
        try:
            _expect(scenario_dir.exists(), f"场景目录缺失: {scenario_dir}")
            entry["detail"] = check(scenario_dir, sealer)
            entry["passed"] = True
        except (CheckFailure, InventoryError, KeyError, ValueError) as exc:
            entry["passed"] = False
            entry["error"] = str(exc)
            report["passed"] = False
        report["scenarios"][name] = entry
    return report


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="inventory-verifier", description=__doc__)
    parser.add_argument("--root", required=True, help="scenarios build root")
    parser.add_argument("--out", help="optional path to also write the JSON report")
    args = parser.parse_args(argv)
    report = verify(args.root)
    text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
