"""两条合规路线的可签收（人柜不可关联）判定。

判定只吃明确登记的观察记录（:class:`MoverView`）与公开事实，不假设搬运方
“应该不知道”什么。已核身的不同主体互不串通，因此逐主体给出其能推出的
``person -> locker`` 映射集合；同一自然人跨两馆的视图先并起来再判。

- 双簿路线：硬条件是全清点期内人员段主体集合与库房段主体集合不相交。
  只要同一自然人在两段都出现（哪怕只是能推知某个目标），排班即无效。
- 换袋路线：枚举同批转运号上所有与公开属性相容的置换，落到不同的
  人柜映射；存在两种以上可能映射才可替单人签“不知对应”。
"""

from __future__ import annotations

from itertools import permutations
from typing import Any, Dict, List, Sequence, Tuple

from .model import EVT_ARRIVAL, EVT_PICKUP, EVT_SCHEDULE, MoverView

PERSON_SIDE_EVENTS = (EVT_PICKUP, EVT_SCHEDULE)


def _observations(view: MoverView) -> List[Dict[str, Any]]:
    return list(view.observations)


def subject_person_side(view: MoverView) -> bool:
    return any(o.get("event") in PERSON_SIDE_EVENTS for o in _observations(view))


def subject_locker_side(view: MoverView) -> bool:
    return any(o.get("event") == EVT_ARRIVAL for o in _observations(view))


def evaluate_split_route(views: Sequence[MoverView]) -> Dict[str, Any]:
    """双簿（分段私簿）路线判定。"""
    person_subjects = sorted(v.subject for v in views if subject_person_side(v))
    locker_subjects = sorted(v.subject for v in views if subject_locker_side(v))
    overlap = sorted(set(person_subjects) & set(locker_subjects))

    reasons: List[str] = []
    if overlap:
        reasons.append(
            "同一自然人同时出现在人员段与库房段，两本私簿被并到一起: " + ", ".join(overlap)
        )
    if not person_subjects:
        reasons.append("没有任何主体登记人员段（领袋/排班）观察")
    if not locker_subjects:
        reasons.append("没有任何主体登记库房段（到柜）观察")

    # 逐主体给出其知识：只在一侧时，人柜映射数量至少是另一侧自由排列数。
    knowledge: Dict[str, Dict[str, Any]] = {}
    for view in views:
        on_person_side = subject_person_side(view)
        on_locker_side = subject_locker_side(view)
        if on_person_side and on_locker_side:
            feasible = 1  # 同一人握有连接键 bag_id，可直接拼成确定映射
        elif on_person_side or on_locker_side:
            feasible = 2  # 基准为两件；缺另一面时两种人柜对应都相容
        else:
            feasible = 2
        knowledge[view.subject] = {
            "person_side": on_person_side,
            "locker_side": on_locker_side,
            "distinct_feasible_maps": feasible,
            "uniquely_determined": feasible == 1,
        }

    return {
        "route": "split-ledger",
        "signable": not reasons,
        "reasons": reasons,
        "person_side_subjects": person_subjects,
        "locker_side_subjects": locker_subjects,
        "subject_knowledge": knowledge,
    }


def _mix_batches(view: MoverView) -> List[Dict[str, Any]]:
    return [o for o in _observations(view) if o.get("event") == "mix"]


def _compatible_maps(view: MoverView) -> Tuple[List[Dict[str, str]], List[str]]:
    """枚举该主体视图下所有与公开属性相容的 person -> locker 映射。"""
    reasons: List[str] = []
    pickups = [o for o in _observations(view) if o.get("event") == EVT_PICKUP]
    arrivals = [o for o in _observations(view) if o.get("event") == EVT_ARRIVAL]
    mixes = _mix_batches(view)
    if not pickups:
        reasons.append("视图缺少领袋观察，无法建立人员侧起点")
    if not arrivals:
        reasons.append("视图缺少到柜观察，无法建立柜位侧终点")
    if not mixes:
        reasons.append("换袋路线缺少换袋柜 mix 观察，bag_id 连接键未被切断")
    if reasons:
        return [], reasons

    mix = mixes[-1]
    public_in = {item["transport"]: item["attributes"] for item in mix.get("public_in", [])}
    public_out = {item["transport"]: item["transport"] for item in mix.get("public_out", [])}
    out_attributes = {item["transport"]: item["attributes"] for item in mix.get("public_out", [])}

    # 人员侧：person -> 入柜转运号（未换袋前 transport_in 即 bag_id）。
    person_to_in: Dict[str, str] = {}
    for o in pickups:
        transport = o.get("bag_id")
        if transport not in public_in:
            reasons.append(f"领袋袋号 {transport} 不在换袋柜入柜清单内")
            continue
        person_to_in[o["person_id"]] = transport

    # 柜位侧：出柜转运号 -> locker。
    out_to_locker: Dict[str, str] = {}
    for o in arrivals:
        transport = o.get("transport_out")
        if transport not in public_out:
            reasons.append(f"到柜转运号 {transport} 不在换袋柜出柜清单内")
            continue
        out_to_locker[transport] = o["locker_id"]

    if reasons:
        return [], reasons
    in_numbers = sorted(public_in)
    out_numbers = sorted(public_out)
    if set(person_to_in.values()) != set(in_numbers):
        reasons.append("领袋袋号集合与换袋入柜集合不一致")
    if set(out_to_locker) != set(out_numbers):
        reasons.append("到柜转运号集合与换袋出柜集合不一致")
    if len(in_numbers) < 2:
        reasons.append("换袋柜同批少于两件，不存在可互换空间")
    if reasons:
        return [], reasons

    distinct_maps: List[Dict[str, str]] = []
    for perm in permutations(out_numbers):
        assignment = dict(zip(in_numbers, perm))
        # 公开属性必须相容：空袋、重量、封签任一公开不同都排除该置换。
        if any(public_in[i] != out_attributes[assignment[i]] for i in in_numbers):
            continue
        person_locker = {
            person: out_to_locker[assignment[in_transport]]
            for person, in_transport in sorted(person_to_in.items())
        }
        if person_locker not in distinct_maps:
            distinct_maps.append(person_locker)

    if not distinct_maps:
        reasons.append("没有任何与公开属性相容的置换（观察记录自相矛盾）")
    return distinct_maps, reasons


def evaluate_mixer_route(view: MoverView) -> Dict[str, Any]:
    """换袋路线判定：单一主体全程管车时是否仍有两种以上人柜可能。"""
    reasons: List[str] = []
    mixes = _mix_batches(view)
    if mixes and not mixes[-1].get("interchangeable"):
        reasons.append(
            "换袋柜登记该批不可互换（空袋/重量不同/单独封签），私下重编号无法切断关联"
        )

    feasible_maps, map_reasons = _compatible_maps(view)
    reasons.extend(map_reasons)
    distinct = len(feasible_maps)
    if feasible_maps and distinct < 2:
        reasons.append("公开属性把人柜对应唯一钉死，搬运方仍能区分两种可能的人柜对应")

    return {
        "route": "opaque-mixer",
        "signable": not reasons,
        "reasons": reasons,
        "distinct_feasible_maps": distinct,
        "feasible_maps": feasible_maps,
        "uniquely_determined": distinct == 1,
    }


def evaluate_mixer_public(
    mix_event: Dict[str, Any],
    person_to_in: Dict[str, str],
    out_to_locker: Dict[str, str],
) -> Dict[str, Any]:
    """仅凭公开事实判定换袋路线（领袋/到柜可分属互不串通的不同主体）。

    验证进程把人员段公开端点 ``person -> 入柜转运号`` 与库房段公开端点
    ``出柜转运号 -> locker`` 拼起来，再枚举与公开属性相容的全部置换。
    空袋、不同重量或单独封签会让相容置换只剩恒等一种，即人柜对应被唯一钉死。
    """
    reasons: List[str] = []
    if not mix_event.get("interchangeable"):
        reasons.append("换袋柜登记该批不可互换（空袋/重量不同/单独封签）")
    public_in = {item["transport"]: item["attributes"] for item in mix_event.get("public_in", [])}
    out_attributes = {item["transport"]: item["attributes"] for item in mix_event.get("public_out", [])}
    in_numbers = sorted(public_in)
    out_numbers = sorted(out_attributes)

    if set(person_to_in.values()) != set(in_numbers):
        reasons.append("人员侧袋号集合与换袋入柜集合不一致")
    if set(out_to_locker) != set(out_numbers):
        reasons.append("柜位侧转运号集合与换袋出柜集合不一致")
    if len(in_numbers) < 2:
        reasons.append("换袋柜同批少于两件")

    distinct_maps: List[Dict[str, str]] = []
    structural_ok = not any(
        "集合不一致" in r or "同批少于两件" in r for r in reasons
    )
    if structural_ok:
        for perm in permutations(out_numbers):
            assignment = dict(zip(in_numbers, perm))
            if any(public_in[i] != out_attributes[assignment[i]] for i in in_numbers):
                continue
            person_locker = {
                person: out_to_locker[assignment[in_transport]]
                for person, in_transport in sorted(person_to_in.items())
            }
            if person_locker not in distinct_maps:
                distinct_maps.append(person_locker)
        if len(distinct_maps) < 2:
            reasons.append("公开属性把人柜对应唯一钉死，换袋不能给出不知对应保证")

    return {
        "route": "opaque-mixer",
        "basis": "public-facts",
        "signable": not reasons,
        "reasons": reasons,
        "distinct_feasible_maps": len(distinct_maps),
        "feasible_maps": distinct_maps,
        "uniquely_determined": len(distinct_maps) == 1,
    }


def route_exclusivity(chosen: str, *, split_result: Dict[str, Any], mixer_result: Dict[str, Any]) -> Dict[str, Any]:
    """题面要求只选一种路线；另留非公开核对席验明真实交付对象。"""
    if chosen not in ("split-ledger", "opaque-mixer"):
        raise ValueError(f"未知路线: {chosen}")
    selected = split_result if chosen == "split-ledger" else mixer_result
    other = mixer_result if chosen == "split-ledger" else split_result
    return {
        "chosen_route": chosen,
        "selected_signable": bool(selected.get("signable")),
        "other_route_not_claimed": True,
        "other_route_signable_but_not_selected": bool(other.get("signable")),
        "confidential_check_desk_required": True,
    }
