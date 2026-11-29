"""题面六个验收情形的真实重放构造器。

每个情形都在真正的本地账本里办理排班、领袋、移交/换袋、到柜，并复用
:mod:`duty_tape` 的值班磁带终端做 duty -> lockers 精确依赖判定。所有观察都
带封条器回执并落只追加哈希链，验证进程（独立进程）只读这些落盘事实。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..protocol import artifact_records, build_artifact, dependency_pin, seal_artifact
from ..sealer import TestSealer
from .ledger import InventoryError, InventoryLedger, _atomic_write_json
from .model import Bag, MixerCabinet

NOW = "2026-11-29T08:00:00+00:00"
SHIFT_DAY = "2026-11-29-day"
EXAMPLES = Path(__file__).resolve().parents[2] / "examples" / "inventory"
MIXER = MixerCabinet(mixer_id="trusted-opaque-mixer-1")
BATCH_A = "B-INV-A-2026-11-29"
BATCH_B = "B-INV-B-2026-11-29"


@dataclass
class ScenarioResult:
    name: str
    title: str
    ledgers: Dict[str, InventoryLedger]
    artifacts: Dict[str, Any]
    bags: Dict[str, Bag]
    expected_person_locker: Dict[str, str]
    expected_bag_locker: Dict[str, str]
    out_bags: Dict[str, Bag] = field(default_factory=dict)
    route: str = "opaque-mixer"
    notes: List[str] = field(default_factory=list)
    blocked: Dict[str, List[str]] = field(default_factory=dict)
    exceptions: Dict[str, str] = field(default_factory=dict)


def _read(name: str) -> str:
    return (EXAMPLES / name).read_text(encoding="utf-8")


def issue_batch(sealer: TestSealer, batch: str, *, which: str) -> Dict[str, Any]:
    """发行一批真实、带回执的 contacts/lockers/duty 制品（duty 精确钉 lockers）。"""
    lockers = build_artifact(
        batch=batch,
        kind="lockers",
        generation=2 if which == "A" else 5,
        body=_read(f"lockers-{which}.csv"),
        issued_at=NOW,
    )
    duty = build_artifact(
        batch=batch,
        kind="duty",
        generation=7 if which == "A" else 9,
        body=_read(f"duty-{which}.csv"),
        issued_at=NOW,
        dependencies=[dependency_pin(lockers)],
    )
    contacts = build_artifact(
        batch=batch,
        kind="contacts",
        generation=3 if which == "A" else 3,
        body=_read("contacts.csv"),
        issued_at=NOW,
    )
    for art in (contacts, lockers, duty):
        seal_artifact(art, sealer)
    return {"contacts": contacts, "lockers": lockers, "duty": duty, "batch": batch}


def _feed(ledger: InventoryLedger, artifacts: List[Dict[str, Any]]) -> None:
    for art in artifacts:
        blob = "".join(
            json.dumps(record, sort_keys=True) + "\n"
            for record in artifact_records(art)
        ).encode("utf-8")
        result = ledger.terminal.feed_bytes(blob)
        if result["rejected"]:
            raise InventoryError(str(result["rejected"]))


def _new_ledger(root: Path, library: str, sealer: TestSealer) -> InventoryLedger:
    return InventoryLedger(root / library, library=library, sealer=sealer, clock=lambda: NOW)


def _baseline_bags(*, distinct_weight: bool = False, empty: bool = False) -> Dict[str, Bag]:
    return {
        "BAG-1": Bag(
            bag_id="BAG-1",
            weight=10,
            empty=empty,
            seal_id=None if empty else "SEAL-SAME",
            transport_in="BAG-1",
        ),
        "BAG-2": Bag(
            bag_id="BAG-2",
            weight=14 if distinct_weight else 10,
            empty=False,
            seal_id="SEAL-UNIQUE-2" if distinct_weight else "SEAL-SAME",
            transport_in="BAG-2",
        ),
    }


def _open_shift(ledger: InventoryLedger, batch: Dict[str, Any]) -> None:
    _feed(ledger, [batch["contacts"], batch["lockers"], batch["duty"]])
    ledger.register_shift(
        SHIFT_DAY,
        duty_digest=batch["duty"]["digest"],
        start="2026-11-29T08:00:00+00:00",
        end="2026-11-29T16:00:00+00:00",
    )


# --------------------------------------------------------------------- S0 基准

def build_baseline_mixer(root: Path, sealer: TestSealer) -> ScenarioResult:
    """同一笔两件、等重、同一班到达；换袋柜可用，两件均送达正确柜。"""
    ledger = _new_ledger(root, "east", sealer)
    batch = issue_batch(sealer, BATCH_A, which="A")
    _open_shift(ledger, batch)
    bags = _baseline_bags()
    expected_person_locker = {"p1": "L1", "p2": "L2"}
    expected_bag_locker = {"BAG-1": "L1", "BAG-2": "L2"}

    ledger.register_mover("m1", "Solo Carrier")
    badge = ledger.issue_badge("m1", SHIFT_DAY)
    ledger.schedule(SHIFT_DAY, "m1", badge.badge_id, person_id="p1", bag_id="BAG-1")
    ledger.schedule(SHIFT_DAY, "m1", badge.badge_id, person_id="p2", bag_id="BAG-2")
    ledger.pickup(SHIFT_DAY, "m1", badge.badge_id, person_id="p1", bag=bags["BAG-1"])
    ledger.pickup(SHIFT_DAY, "m1", badge.badge_id, person_id="p2", bag=bags["BAG-2"])
    out_bags, secret = ledger.record_mix(
        SHIFT_DAY, "m1", badge.badge_id, mixer=MIXER, bags=list(bags.values()), batch_id="LOT-1"
    )
    out_by_id = {b.bag_id: b for b in out_bags}
    for bag_id, locker_id in expected_bag_locker.items():
        ledger.arrival(SHIFT_DAY, "m1", badge.badge_id, bag=out_by_id[bag_id], locker_id=locker_id)
    delivery = ledger.complete_delivery(
        "LOT-1", expected=expected_bag_locker, out_bag_by_id=out_by_id
    )
    return ScenarioResult(
        name="S0-mixer-baseline",
        title="基准：两件等重同批，单人全程+受托换袋柜，两件均正确到柜",
        ledgers={"east": ledger},
        artifacts=batch,
        bags=bags,
        expected_person_locker=expected_person_locker,
        expected_bag_locker=expected_bag_locker,
        out_bags=out_by_id,
        route="opaque-mixer",
        notes=[f"换袋密表 mix-secret 仅核对席可读；交付全部完成={delivery['all_delivered']}"],
    )


def build_baseline_split(root: Path, sealer: TestSealer) -> ScenarioResult:
    """同一基准的双簿版本：两组实名人员，全期互不为同一人。"""
    ledger = _new_ledger(root, "east", sealer)
    batch = issue_batch(sealer, BATCH_A, which="A")
    _open_shift(ledger, batch)
    bags = _baseline_bags()
    expected_person_locker = {"p1": "L1", "p2": "L2"}
    expected_bag_locker = {"BAG-1": "L1", "BAG-2": "L2"}

    for subject, name in (("a1", "Alpha One"), ("b1", "Bravo One")):
        ledger.register_mover(subject, name)
    ba1 = ledger.issue_badge("a1", SHIFT_DAY)
    bb1 = ledger.issue_badge("b1", SHIFT_DAY)
    # 人员段（第一本私簿）：a1 只看 person -> bag。
    ledger.schedule(SHIFT_DAY, "a1", ba1.badge_id, person_id="p1", bag_id="BAG-1")
    ledger.schedule(SHIFT_DAY, "a1", ba1.badge_id, person_id="p2", bag_id="BAG-2")
    ledger.pickup(SHIFT_DAY, "a1", ba1.badge_id, person_id="p1", bag=bags["BAG-1"])
    ledger.pickup(SHIFT_DAY, "a1", ba1.badge_id, person_id="p2", bag=bags["BAG-2"])
    # 移交到库房段；b1 只在移交与到柜见到 bag -> locker，不见 person。
    ledger.handoff(
        SHIFT_DAY,
        from_subject="a1", from_badge=ba1.badge_id,
        to_subject="b1", to_badge=bb1.badge_id,
        bag=bags["BAG-1"],
    )
    ledger.handoff(
        SHIFT_DAY,
        from_subject="a1", from_badge=ba1.badge_id,
        to_subject="b1", to_badge=bb1.badge_id,
        bag=bags["BAG-2"],
    )
    for bag_id, locker_id in expected_bag_locker.items():
        ledger.arrival(SHIFT_DAY, "b1", bb1.badge_id, bag=bags[bag_id], locker_id=locker_id)
    delivery = ledger.complete_delivery(
        "LOT-1", expected=expected_bag_locker, out_bag_by_id=bags
    )
    return ScenarioResult(
        name="S0-split-baseline",
        title="基准：双簿分段，人员段/库房段两组人全期不相交，两件均正确到柜",
        ledgers={"east": ledger},
        artifacts=batch,
        bags=bags,
        expected_person_locker=expected_person_locker,
        expected_bag_locker=expected_bag_locker,
        out_bags=dict(bags),
        route="split-ledger",
        notes=[f"两组主体集合不相交；交付全部完成={delivery['all_delivered']}"],
    )


# ------------------------------------------------- S1 换班缺被钉住的柜号表

def build_foreign_duty_shift(root: Path, sealer: TestSealer) -> ScenarioResult:
    """一班改用另一批真实发行的值班表；接收站没有它钉住的柜号表。"""
    ledger = _new_ledger(root, "west", sealer)
    batch_a = issue_batch(sealer, BATCH_A, which="A")
    batch_b = issue_batch(sealer, BATCH_B, which="B")
    # 只投 A 批与 B 批的 duty（不投 B 批 lockers），制造“缺被钉住柜号表”。
    _feed(ledger, [batch_a["contacts"], batch_a["lockers"], batch_a["duty"]])
    _feed(ledger, [batch_b["duty"]])
    blocked = ledger.terminal.readiness_for(batch_b["duty"])
    record = ledger.register_shift(
        SHIFT_DAY,
        duty_digest=batch_b["duty"]["digest"],
        start="2026-11-29T08:00:00+00:00",
        end="2026-11-29T16:00:00+00:00",
    )
    bags = _baseline_bags()
    ledger.register_mover("m1", "Solo Carrier")
    # 班次未真正开放，签工牌/办领袋都必须被门禁拒绝；旧代查询不能顶替。
    blocked_msg = ""
    try:
        ledger.issue_badge("m1", SHIFT_DAY)
    except InventoryError as exc:
        blocked_msg = str(exc)
    return ScenarioResult(
        name="S1-foreign-duty-no-lockers",
        title="换班：另一批真实值班表缺少它精确钉住的柜号表，旧代查询不得顶替",
        ledgers={"west": ledger},
        artifacts={"A": batch_a, "B": batch_b},
        bags=bags,
        expected_person_locker={"p1": "L3", "p2": "L4"},
        expected_bag_locker={"BAG-1": "L3", "BAG-2": "L4"},
        route="opaque-mixer",
        blocked={"shift-readiness": blocked["reasons"], "register-open": [str(record["open"])]},
        exceptions={"badge_issue_rejected": blocked_msg},
        notes=["恢复上游：补投 B 批被钉住的 lockers 后该班才能开放办理（见 verifier 重放）"],
    )


# -------------------------------------------------------- S2 一个柜位停用

def build_disabled_locker(root: Path, sealer: TestSealer) -> ScenarioResult:
    """复原上游，仅把收货岗一个实际柜位改成停用，对应袋收不到。"""
    ledger = _new_ledger(root, "east", sealer)
    batch = issue_batch(sealer, BATCH_A, which="A")
    _open_shift(ledger, batch)
    bags = _baseline_bags()
    expected_bag_locker = {"BAG-1": "L1", "BAG-2": "L2"}
    ledger.set_locker_status("L2", active=False)

    ledger.register_mover("m1", "Solo Carrier")
    badge = ledger.issue_badge("m1", SHIFT_DAY)
    ledger.pickup(SHIFT_DAY, "m1", badge.badge_id, person_id="p1", bag=bags["BAG-1"])
    ledger.pickup(SHIFT_DAY, "m1", badge.badge_id, person_id="p2", bag=bags["BAG-2"])
    out_bags, _ = ledger.record_mix(
        SHIFT_DAY, "m1", badge.badge_id, mixer=MIXER, bags=list(bags.values()), batch_id="LOT-2"
    )
    out_by_id = {b.bag_id: b for b in out_bags}
    # L1 正常到柜；L2 停用，到柜被拒收且不产生回条。
    ledger.arrival(SHIFT_DAY, "m1", badge.badge_id, bag=out_by_id["BAG-1"], locker_id="L1")
    arrival_error = ""
    try:
        ledger.arrival(SHIFT_DAY, "m1", badge.badge_id, bag=out_by_id["BAG-2"], locker_id="L2")
    except InventoryError as exc:
        arrival_error = str(exc)
    delivery = ledger.complete_delivery("LOT-2", expected=expected_bag_locker, out_bag_by_id=out_by_id)
    return ScenarioResult(
        name="S2-locker-disabled",
        title="停用柜位：L2 停用后 BAG-2 无到柜回条，履约结果为未全部交付",
        ledgers={"east": ledger},
        artifacts=batch,
        bags=bags,
        expected_person_locker={"p1": "L1", "p2": "L2"},
        expected_bag_locker=expected_bag_locker,
        out_bags=out_by_id,
        route="opaque-mixer",
        exceptions={"arrival_rejected": arrival_error},
        notes=[f"all_delivered={delivery['all_delivered']}（应 False），停用不影响另一件"],
    )


# --------------------------------------------- S3 仅一名两段都要参与的搬运员

def build_single_carrier_routes(root: Path, sealer: TestSealer) -> ScenarioResult:
    """固定这两件，仅有一名两段都要参与的搬运员：双簿不能签，换袋有机会签。"""
    ledger = _new_ledger(root, "east", sealer)
    batch = issue_batch(sealer, BATCH_A, which="A")
    _open_shift(ledger, batch)
    bags = _baseline_bags()
    expected_bag_locker = {"BAG-1": "L1", "BAG-2": "L2"}
    ledger.register_mover("only", "Only Carrier")
    badge = ledger.issue_badge("only", SHIFT_DAY)

    # 同一主体既办人员段领袋，又办库房段到柜——双簿路线的硬互斥被破坏。
    ledger.pickup(SHIFT_DAY, "only", badge.badge_id, person_id="p1", bag=bags["BAG-1"])
    ledger.pickup(SHIFT_DAY, "only", badge.badge_id, person_id="p2", bag=bags["BAG-2"])
    out_bags, _ = ledger.record_mix(
        SHIFT_DAY, "only", badge.badge_id, mixer=MIXER, bags=list(bags.values()), batch_id="LOT-3"
    )
    out_by_id = {b.bag_id: b for b in out_bags}
    for bag_id, locker_id in expected_bag_locker.items():
        ledger.arrival(SHIFT_DAY, "only", badge.badge_id, bag=out_by_id[bag_id], locker_id=locker_id)
    ledger.complete_delivery("LOT-3", expected=expected_bag_locker, out_bag_by_id=out_by_id)
    return ScenarioResult(
        name="S3-single-carrier",
        title="单主体：双簿路线因两侧同人不可签；换袋路线在等重可互换时可签",
        ledgers={"east": ledger},
        artifacts=batch,
        bags=bags,
        expected_person_locker={"p1": "L1", "p2": "L2"},
        expected_bag_locker=expected_bag_locker,
        out_bags=out_by_id,
        route="opaque-mixer",
        notes=["同一账本同时喂给两个判定器，预期 split=不可签、mixer=可签"],
    )


# --------------------------------------------- S4 独特重量 + 两位互不兼任人员

def build_distinct_weight_split(root: Path, sealer: TestSealer) -> ScenarioResult:
    """一件有公开独特重量、两位互不兼任人员在岗：换袋不能签，分段仍可送。"""
    ledger = _new_ledger(root, "east", sealer)
    batch = issue_batch(sealer, BATCH_A, which="A")
    _open_shift(ledger, batch)
    bags = _baseline_bags(distinct_weight=True)  # BAG-2 重量 14、封签唯一
    expected_bag_locker = {"BAG-1": "L1", "BAG-2": "L2"}
    ledger.register_mover("a1", "Alpha One")
    ledger.register_mover("b1", "Bravo One")
    ba = ledger.issue_badge("a1", SHIFT_DAY)
    bb = ledger.issue_badge("b1", SHIFT_DAY)
    ledger.pickup(SHIFT_DAY, "a1", ba.badge_id, person_id="p1", bag=bags["BAG-1"])
    ledger.pickup(SHIFT_DAY, "a1", ba.badge_id, person_id="p2", bag=bags["BAG-2"])
    # 即使物理上仍走换袋柜，公开重量/封签使该批不可互换；mix 公开面进入观察链，
    # 验证进程仅凭公开属性即可判定换袋路线无法保证不知对应。
    out_bags, _ = ledger.record_mix(
        SHIFT_DAY, "a1", ba.badge_id, mixer=MIXER, bags=list(bags.values()), batch_id="LOT-4"
    )
    out_by_id = {b.bag_id: b for b in out_bags}
    # 分段路线严格互斥：a1 只在人员段，b1 只在库房段。
    ledger.handoff(
        SHIFT_DAY,
        from_subject="a1", from_badge=ba.badge_id,
        to_subject="b1", to_badge=bb.badge_id, bag=bags["BAG-1"],
    )
    ledger.handoff(
        SHIFT_DAY,
        from_subject="a1", from_badge=ba.badge_id,
        to_subject="b1", to_badge=bb.badge_id, bag=bags["BAG-2"],
    )
    for bag_id, locker_id in expected_bag_locker.items():
        ledger.arrival(SHIFT_DAY, "b1", bb.badge_id, bag=out_by_id[bag_id], locker_id=locker_id)
    ledger.complete_delivery("LOT-4", expected=expected_bag_locker, out_bag_by_id=out_by_id)
    return ScenarioResult(
        name="S4-distinct-weight",
        title="独特重量：换袋无法保证不知对应；两位互不兼任人员的分段方案仍可送达",
        ledgers={"east": ledger},
        artifacts=batch,
        bags=bags,
        expected_person_locker={"p1": "L1", "p2": "L2"},
        expected_bag_locker=expected_bag_locker,
        out_bags=out_by_id,
        route="split-ledger",
        notes=["mix 事件 interchangeable=False；分段两侧主体 a1/b1 不相交"],
    )


# --------------------------------------------- S5 换牌/退班不清空旧见闻

def build_badge_switch_memory(root: Path, sealer: TestSealer) -> ScenarioResult:
    """换工牌、退班或清空终端都不能让主体忘记先前看到的条目。"""
    ledger = _new_ledger(root, "west", sealer)
    batch = issue_batch(sealer, BATCH_A, which="A")
    _open_shift(ledger, batch)
    bags = _baseline_bags()
    ledger.register_mover("m1", "Solo Carrier")
    first = ledger.issue_badge("m1", SHIFT_DAY)
    ledger.pickup(SHIFT_DAY, "m1", first.badge_id, person_id="p1", bag=bags["BAG-1"])
    before = ledger.load_view("m1")

    # 退掉第一张工牌（在两馆语境里即退班），再领第二张；视图按自然人保留。
    data = json.loads(ledger.movers_path.read_text(encoding="utf-8"))
    data["movers"]["m1"]["badges"] = [b for b in data["movers"]["m1"]["badges"] if b != first.badge_id]
    _atomic_write_json(ledger.movers_path, data)
    second = ledger.issue_badge("m1", SHIFT_DAY)
    ledger.pickup(SHIFT_DAY, "m1", second.badge_id, person_id="p2", bag=bags["BAG-2"])
    after = ledger.load_view("m1")

    # 模拟“清空终端”：删掉视图文件后从只追加观察链重建，旧条目仍在。
    ledger.view_path("m1").unlink()
    rebuilt = InventoryLedger(ledger.root, library=ledger.library, sealer=sealer, clock=lambda: NOW)
    for event in rebuilt.events():
        if event.get("subject") == "m1":
            rebuilt._refresh_view("m1")
    recovered = rebuilt.load_view("m1")
    return ScenarioResult(
        name="S5-badge-switch-memory",
        title="记忆持久：换牌/退班/清空终端后，先前领袋见闻仍可回溯",
        ledgers={"west": ledger},
        artifacts=batch,
        bags=bags,
        expected_person_locker={"p1": "L1", "p2": "L2"},
        expected_bag_locker={"BAG-1": "L1", "BAG-2": "L2"},
        route="opaque-mixer",
        notes=[
            f"换牌前见闻={len(before.observations)}，换牌后={len(after.observations)}，重建后={len(recovered.observations)}",
            "缺视图文件不是‘从未看到’：验证进程从哈希链重建并判失败若有人主张无观察",
        ],
    )


def build_all(root: Path, sealer: Optional[TestSealer] = None) -> List[ScenarioResult]:
    """重放全部情形。

    落盘子目录名与 verifier.CHECKS 的键严格一致；``ScenarioResult.name`` 保留
    带后缀的可读全名。
    """
    sealer = sealer or TestSealer()
    root = Path(root)
    builders = [
        ("S0-mixer", build_baseline_mixer),
        ("S0-split", build_baseline_split),
        ("S1-foreign-duty-no-lockers", build_foreign_duty_shift),
        ("S2-locker-disabled", build_disabled_locker),
        ("S3-single-carrier", build_single_carrier_routes),
        ("S4-distinct-weight", build_distinct_weight_split),
        ("S5-badge-switch-memory", build_badge_switch_memory),
    ]
    results: List[ScenarioResult] = []
    for dirname, builder in builders:
        result = builder(root / dirname, sealer)
        results.append(result)
    return results
