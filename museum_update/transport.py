"""Transport witness domain.

The in-museum controller only proves that bytes match an approved digest.
Once update material is shipped overnight to another museum, digest equality
cannot prove that the physical bags still satisfy the receiving agreement:
protective witnesses may be missing even though the bytes are unchanged.

This module models the shipping desk side of that business:

* exactly one seal-witness device may board a vehicle;
* a queryable consignment (交运件) binds approval references, vehicle, seals
  and the inventory counted at every handoff;
* whole-box instruments use one joint-responsibility seal chain that
  box-only transfer stations can handle without understanding inner bags;
* per-bag instruments keep an independent witness chain per bag and may
  only use routes where every station can register split bags;
* witness events are HMAC-signed by the single onboard device, so a leg
  without a registered event is a provenance gap, not a digest problem.

Persistence mirrors :mod:`museum_update.store`: atomic JSON state plus an
append-only JSONL journal.  Physical bag payloads are small directories on
disk; moving them between directories models physical custody movement.
"""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from .errors import TransportError
from .packages import verify_package
from .security import canonical_json, set_digest, sha256_bytes, sha256_file, sign_payload, verify_signature
from .store import utc_now

BOX_JOINT_SEAL = "box_joint_seal"
PER_BAG_CHAIN = "per_bag_chain"

CAP_BOX = "box"
CAP_BAG = "bag"

# Bag lifecycle states shared with the receiving store.
BAG_IN_TRANSIT = "in_transit"
BAG_ADMITTED = "admitted"
BAG_RESERVED = "reserved"
BAG_CONSUMED = "consumed"
BAG_SEALED_HOLD = "sealed_hold"


class FreightStore:
    """On-disk layout for transport evidence and simulated physical bags."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        self.transport_path = self.root / "transport-state.json"
        self.receiving_path = self.root / "receiving-state.json"
        self.journal_path = self.root / "freight-journal.jsonl"
        self.transit_root = self.root / "bags-in-transit"
        self.inventory_root = self.root / "inventory"
        self.quarantine_root = self.root / "quarantine"

    def ensure_dirs(self) -> None:
        for path in (self.root, self.transit_root, self.inventory_root, self.quarantine_root):
            path.mkdir(parents=True, exist_ok=True)

    def exists(self) -> bool:
        return self.transport_path.is_file()

    def save_transport(self, state: Dict[str, Any]) -> None:
        self._atomic_save(self.transport_path, state)

    def save_receiving(self, state: Dict[str, Any]) -> None:
        self._atomic_save(self.receiving_path, state)

    def _atomic_save(self, path: Path, state: Dict[str, Any]) -> None:
        self.ensure_dirs()
        state["saved_at"] = utc_now()
        tmp = path.with_name(path.name + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)

    def append_journal(self, event: Dict[str, Any]) -> None:
        self.ensure_dirs()
        with self.journal_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    # -- physical bag payloads (small local simulation of real material) --

    def bag_dir(self, bag_id: str, zone: str, consignment_id: Optional[str] = None) -> Path:
        base = {
            BAG_IN_TRANSIT: self.transit_root,
            BAG_ADMITTED: self.inventory_root,
            BAG_RESERVED: self.inventory_root,
            BAG_CONSUMED: self.inventory_root,
            BAG_SEALED_HOLD: self.quarantine_root,
        }[zone]
        # Namespace physical payloads by consignment so identical bag ids on
        # different vehicles never collide on the store's shelves.
        leaf = f"{consignment_id}__{bag_id}" if consignment_id else bag_id
        return base / leaf

    def move_bag(self, bag_id: str, src_zone: str, dst_zone: str,
                 src_consignment: Optional[str] = None, dst_consignment: Optional[str] = None) -> None:
        src = self.bag_dir(bag_id, src_zone, src_consignment)
        dst = self.bag_dir(bag_id, dst_zone, dst_consignment)
        if not src.is_dir():
            raise TransportError(f"实物袋目录不存在，无法移动: {src}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            raise TransportError(f"目标库位已存在同名袋: {dst}")
        shutil.move(str(src), str(dst))

    def digest_bag(self, bag_id: str, zone: str, consignment_id: Optional[str] = None) -> Dict[str, str]:
        root = self.bag_dir(bag_id, zone, consignment_id)
        digests: Dict[str, str] = {}
        for path in sorted(root.rglob("*")):
            if path.is_file():
                rel = str(path.relative_to(root)).replace("\\", "/")
                digests[rel] = sha256_file(path)
        return digests


def add_freight_event(
    store: FreightStore,
    state: Dict[str, Any],
    kind: str,
    message: str,
    **details: Any,
) -> Dict[str, Any]:
    seq = int(state.get("next_event_seq", 1))
    event = {"seq": seq, "at": utc_now(), "kind": kind, "message": message, "details": details}
    state["next_event_seq"] = seq + 1
    state.setdefault("events", []).append(event)
    store.append_journal(event)
    return event


def initial_transport_state() -> Dict[str, Any]:
    return {
        "schema": "museum-transport-state/v1",
        "next_event_seq": 1,
        "next_witness_seq": 1,
        "vehicles": {},
        "devices": {},
        "stations": {},
        "routes": {},
        "consignments": {},
        "events": [],
    }


# --------------------------------------------------------------------------- #
# Registration: vehicles, the single onboard witness device, stations, routes
# --------------------------------------------------------------------------- #


def register_vehicle(
    store: FreightStore, state: Dict[str, Any], vehicle_id: str, device_id: str, *, secret: str
) -> None:
    if vehicle_id in state["vehicles"]:
        raise TransportError(f"车辆已登记: {vehicle_id}")
    if device_id in state["devices"]:
        raise TransportError(f"见证设备已登记: {device_id}")
    state["devices"][device_id] = {"id": device_id, "vehicle_id": vehicle_id, "secret": secret}
    state["vehicles"][vehicle_id] = {"id": vehicle_id, "device_id": device_id}
    add_freight_event(store, state, "vehicle_registered", f"车辆 {vehicle_id} 绑定唯一上车见证设备 {device_id}。")
    store.save_transport(state)


def register_station(
    store: FreightStore, state: Dict[str, Any], station_id: str, *, name: str, capability: str
) -> None:
    if capability not in (CAP_BOX, CAP_BAG):
        raise TransportError("接驳能力只能是 box（整箱交接）或 bag（可登记分袋）")
    if station_id in state["stations"]:
        raise TransportError(f"接驳站已登记: {station_id}")
    state["stations"][station_id] = {"id": station_id, "name": name, "capability": capability}
    add_freight_event(
        store,
        state,
        "station_registered",
        f"接驳站 {station_id}（{name}）能力={capability}。",
        station_id=station_id,
        capability=capability,
    )
    store.save_transport(state)


def register_route(store: FreightStore, state: Dict[str, Any], route_id: str, station_ids: List[str]) -> None:
    if route_id in state["routes"]:
        raise TransportError(f"路线已登记: {route_id}")
    if not station_ids:
        raise TransportError("路线至少包含一个接驳站")
    for sid in station_ids:
        if sid not in state["stations"]:
            raise TransportError(f"路线引用未登记接驳站: {sid}")
    state["routes"][route_id] = {
        "id": route_id,
        "stations": [
            {"seq": idx, "station_id": sid, "capability": state["stations"][sid]["capability"]}
            for idx, sid in enumerate(station_ids)
        ],
    }
    add_freight_event(store, state, "route_registered", f"路线 {route_id} 登记 {len(station_ids)} 站。", route_id=route_id)
    store.save_transport(state)


# --------------------------------------------------------------------------- #
# Shipping desk: sealing a queryable consignment
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class BagSpec:
    bag_id: str
    role: str
    source_dir: Path
    approval_package: Path
    approval_order_id: str
    files: List[str]
    source_bag_id: str = ""  # staging folder name when it differs from bag_id


def _witness(
    store: FreightStore,
    state: Dict[str, Any],
    device: Dict[str, Any],
    *,
    kind: str,
    consignment_id: str,
    leg_seq: Optional[int],
    station_id: str,
    bag_ids: List[str],
    inventory: Dict[str, str],
) -> Dict[str, Any]:
    witness_seq = int(state["next_witness_seq"])
    state["next_witness_seq"] = witness_seq + 1
    body = {
        "schema": "museum-witness-event/v1",
        "witness_id": f"W-{witness_seq:05d}",
        "consignment_id": consignment_id,
        "kind": kind,
        "leg_seq": leg_seq,
        "station_id": station_id,
        "device_id": device["id"],
        "bag_ids": sorted(bag_ids),
        "bag_count": len(bag_ids),
        "inventory_digest": sha256_bytes(canonical_json(inventory)),
        "at": utc_now(),
    }
    body["signature"] = sign_payload(device["secret"], body)
    return body


def _verify_witness(state: Dict[str, Any], event: Dict[str, Any]) -> None:
    device = state["devices"].get(event["device_id"])
    if device is None or not verify_signature(device["secret"], event):
        raise TransportError(f"见证事件签名无效: {event.get('witness_id')}")


def ship_consignment(
    store: FreightStore,
    state: Dict[str, Any],
    *,
    consignment_id: str,
    instrument_type: str,
    vehicle_id: str,
    route_id: str,
    bag_specs: List[BagSpec],
    seal_designation: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    if consignment_id in state["consignments"]:
        raise TransportError(f"交运件编号已存在: {consignment_id}")
    if instrument_type not in (BOX_JOINT_SEAL, PER_BAG_CHAIN):
        raise TransportError("交运件类型只能是整箱共同责任封交件或分袋封运链")
    vehicle = state["vehicles"].get(vehicle_id)
    if vehicle is None:
        raise TransportError(f"车辆未登记: {vehicle_id}")
    route = state["routes"].get(route_id)
    if route is None:
        raise TransportError(f"路线未登记: {route_id}")
    if not bag_specs:
        raise TransportError("交运件至少封装一袋")

    # Only one witness device may be on board, and it cannot serve two
    # in-flight consignments at the same time.
    device = state["devices"][vehicle["device_id"]]
    for other in state["consignments"].values():
        if other.get("vehicle_id") == vehicle_id and other.get("status") == "in_flight":
            raise TransportError(f"车辆 {vehicle_id} 的唯一见证设备仍在另一趟在途交运件上")

    # Per-bag instruments may only follow routes where EVERY station can
    # register split bags. A box-only station cannot carry a per-bag chain.
    if instrument_type == PER_BAG_CHAIN:
        box_only = [s["station_id"] for s in route["stations"] if s["capability"] != CAP_BAG]
        if box_only:
            raise TransportError(
                f"分袋封运要求全程可登记分袋；路线 {route_id} 含整箱接驳站 {box_only}"
            )

    bags: List[Dict[str, Any]] = []
    seen_roles: Dict[str, str] = {}
    for spec in bag_specs:
        if any(b["bag_id"] == spec.bag_id for b in bags):
            raise TransportError(f"车内袋号重复: {spec.bag_id}")
        if spec.role in seen_roles:
            raise TransportError(
                f"同一车内角色 {spec.role} 只能有一袋：{seen_roles[spec.role]} 与 {spec.bag_id}；"
                "登记后不能事后声称车上多了一袋"
            )
        seen_roles[spec.role] = spec.bag_id

        # The shipping desk verifies approved bytes before sealing: every
        # bag payload must match a real publisher approval on disk.
        approved = verify_package(spec.approval_package)
        if approved.order_id != spec.approval_order_id:
            raise TransportError(
                f"袋 {spec.bag_id} 引用批准号 {spec.approval_order_id}，"
                f"实际批准号 {approved.order_id}"
            )
        for rel in spec.files:
            if rel not in approved.file_digests:
                raise TransportError(f"袋 {spec.bag_id} 的文件 {rel} 不在批准 {approved.order_id} 摘要表内")
        source_bag = spec.source_bag_id or spec.bag_id
        if not (spec.source_dir / source_bag).is_dir():
            raise TransportError(f"待封装实物袋目录不存在: {spec.source_dir / source_bag}")

        store.ensure_dirs()
        target = store.bag_dir(spec.bag_id, BAG_IN_TRANSIT, consignment_id)
        if target.exists():
            raise TransportError(f"在途区已有同名袋: {target}")
        shutil.copytree(spec.source_dir / source_bag, target)
        actual = store.digest_bag(spec.bag_id, BAG_IN_TRANSIT, consignment_id)
        expected = {rel: approved.file_digests[rel] for rel in spec.files}
        if actual != expected:
            shutil.rmtree(target, ignore_errors=True)
            raise TransportError(f"袋 {spec.bag_id} 封装时实物摘要与批准字节不一致")

        bags.append(
            {
                "bag_id": spec.bag_id,
                "role": spec.role,
                "approval_order_id": spec.approval_order_id,
                "files": sorted(spec.files),
                "digest": set_digest(actual),
                "file_digests": actual,
                "status": BAG_IN_TRANSIT,
                "zone": BAG_IN_TRANSIT,
            }
        )

    inventory = {b["bag_id"]: b["digest"] for b in bags}
    consignment: Dict[str, Any] = {
        "consignment_id": consignment_id,
        "schema": "museum-consignment/v1",
        "instrument_type": instrument_type,
        "vehicle_id": vehicle_id,
        "device_id": device["id"],
        "route_id": route_id,
        "status": "in_flight",
        "sealed_at": utc_now(),
        "bags": bags,
        "legs": [],
        "withdrawn_witness": None,
        "seal_designation": seal_designation,  # box joint-responsibility claim, if any
        "approval_order_ids": sorted({b["approval_order_id"] for b in bags}),
    }

    # Leg 0 is the shipping-desk seal itself.
    if instrument_type == BOX_JOINT_SEAL:
        seal_event = _witness(
            store, state, device,
            kind="box_seal", consignment_id=consignment_id, leg_seq=0,
            station_id="SHIPPING-DESK", bag_ids=list(inventory), inventory=inventory,
        )
    else:
        seal_event = {
            bag["bag_id"]: _witness(
                store, state, device,
                kind="bag_seal", consignment_id=consignment_id, leg_seq=0,
                station_id="SHIPPING-DESK", bag_ids=[bag["bag_id"]],
                inventory={bag["bag_id"]: bag["digest"]},
            )
            for bag in bags
        }
    consignment["legs"].append(
        {"seq": 0, "station_id": "SHIPPING-DESK", "capability": CAP_BAG, "witness": seal_event}
    )

    state["consignments"][consignment_id] = consignment
    add_freight_event(
        store,
        state,
        "consignment_sealed",
        f"发运席就 {consignment_id} 签发{'整箱共同责任封交件' if instrument_type == BOX_JOINT_SEAL else '分袋封运链'}，"
        f"封装 {len(bags)} 袋，盘点 {len(bags)} 件。",
        consignment_id=consignment_id,
        instrument_type=instrument_type,
        bag_ids=sorted(inventory),
        seal_designation=seal_designation,
    )
    store.save_transport(state)
    return consignment


# --------------------------------------------------------------------------- #
# Handoffs along the route
# --------------------------------------------------------------------------- #


def _consignment(state: Dict[str, Any], consignment_id: str) -> Dict[str, Any]:
    try:
        return state["consignments"][consignment_id]
    except KeyError as exc:
        raise TransportError(f"交运件不存在: {consignment_id}") from exc


def handoff(
    store: FreightStore,
    state: Dict[str, Any],
    consignment_id: str,
    *,
    withdraw_scope: Optional[str] = None,
    withdraw_bag_id: Optional[str] = None,
    reason: str = "",
) -> Dict[str, Any]:
    """Register the next legal handoff on the route.

    ``withdraw_scope`` models removing protective witnessing at an otherwise
    legal handoff: physical custody and the counted inventory still move,
    but no signed witness event covers that leg/scope. Bytes may stay
    identical; provenance is what breaks.
    """
    consignment = _consignment(state, consignment_id)
    if consignment["status"] != "in_flight":
        raise TransportError(f"交运件 {consignment_id} 已不在途，不能再交接")
    route = state["routes"][consignment["route_id"]]
    next_seq = len(consignment["legs"])
    if next_seq > len(route["stations"]):
        raise TransportError("路线各站均已交接，无下一程")
    station = route["stations"][next_seq - 1]
    device = state["devices"][consignment["device_id"]]

    # Physical inventory is recounted and re-digested at every handoff.
    inventory: Dict[str, str] = {}
    for bag in consignment["bags"]:
        digests = store.digest_bag(bag["bag_id"], BAG_IN_TRANSIT, consignment_id)
        if set_digest(digests) != bag["digest"]:
            raise TransportError(f"交接盘点发现袋 {bag['bag_id']} 实物摘要变化，交接中止")
        inventory[bag["bag_id"]] = bag["digest"]
    if len(inventory) != len(consignment["bags"]):
        raise TransportError("交接盘点件数与交运件 manifest 不一致")

    leg: Dict[str, Any] = {"seq": next_seq, "station_id": station["station_id"], "capability": station["capability"]}
    instrument = consignment["instrument_type"]

    if withdraw_scope == "box":
        if instrument != BOX_JOINT_SEAL:
            raise TransportError("只有整箱封交件可以撤去整箱见证")
        consignment["withdrawn_witness"] = {
            "leg_seq": next_seq, "scope": "box", "reason": reason or "整箱保护见证被撤",
        }
        leg["witness"] = None
        add_freight_event(
            store, state, "witness_withdrawn",
            f"交运件 {consignment_id} 在 {station['station_id']} 的整箱交接没有登记保护见证；"
            "实物仍在、摘要可仍相同，但全箱直接领用承诺失效。",
            consignment_id=consignment_id, leg_seq=next_seq, scope="box",
        )
    elif withdraw_scope == "bag":
        if instrument != PER_BAG_CHAIN:
            raise TransportError("只有分袋封运链可以撤去单袋见证")
        if withdraw_bag_id not in inventory:
            raise TransportError(f"撤见证目标袋不在车上: {withdraw_bag_id}")
        consignment["withdrawn_witness"] = {
            "leg_seq": next_seq, "scope": "bag", "bag_id": withdraw_bag_id,
            "reason": reason or f"袋 {withdraw_bag_id} 保护见证被撤",
        }
        per_bag: Dict[str, Any] = {}
        for bag_id in sorted(inventory):
            if bag_id == withdraw_bag_id:
                per_bag[bag_id] = None
                continue
            per_bag[bag_id] = _witness(
                store, state, device,
                kind="bag_handoff", consignment_id=consignment_id, leg_seq=next_seq,
                station_id=station["station_id"], bag_ids=[bag_id],
                inventory={bag_id: inventory[bag_id]},
            )
        leg["witness"] = per_bag
        add_freight_event(
            store, state, "witness_withdrawn",
            f"交运件 {consignment_id} 在 {station['station_id']} 交接时袋 {withdraw_bag_id} 失去保护见证；"
            "其余袋逐程见证仍然完整。",
            consignment_id=consignment_id, leg_seq=next_seq, scope="bag", bag_id=withdraw_bag_id,
        )
    else:
        if instrument == BOX_JOINT_SEAL:
            leg["witness"] = _witness(
                store, state, device,
                kind="box_handoff", consignment_id=consignment_id, leg_seq=next_seq,
                station_id=station["station_id"], bag_ids=list(inventory), inventory=inventory,
            )
        else:
            if station["capability"] != CAP_BAG:
                raise TransportError(
                    f"站 {station['station_id']} 只有整箱设备，不能登记分袋交接"
                )
            leg["witness"] = {
                bag_id: _witness(
                    store, state, device,
                    kind="bag_handoff", consignment_id=consignment_id, leg_seq=next_seq,
                    station_id=station["station_id"], bag_ids=[bag_id],
                    inventory={bag_id: inventory[bag_id]},
                )
                for bag_id in sorted(inventory)
            }
        add_freight_event(
            store, state, "handoff_witnessed",
            f"交运件 {consignment_id} 在 {station['station_id']} 完成合法交接并登记见证，盘点 {len(inventory)} 件。",
            consignment_id=consignment_id, leg_seq=next_seq,
        )

    consignment["legs"].append(leg)
    store.save_transport(state)
    return leg


def mark_arrived(store: FreightStore, state: Dict[str, Any], consignment_id: str) -> None:
    consignment = _consignment(state, consignment_id)
    route = state["routes"][consignment["route_id"]]
    if len(consignment["legs"]) != len(route["stations"]) + 1:
        raise TransportError(
            f"交运件 {consignment_id} 尚有路线未完成："
            f"{len(consignment['legs']) - 1}/{len(route['stations'])} 程"
        )
    consignment["status"] = "arrived"
    consignment["arrived_at"] = utc_now()
    add_freight_event(
        store, state, "consignment_arrived",
        f"交运件 {consignment_id} 随{consignment['vehicle_id']} 抵达目的馆交接点，等待值班库按实物见证判定。",
        consignment_id=consignment_id,
    )
    store.save_transport(state)


# --------------------------------------------------------------------------- #
# Eligibility evaluation: what may actually enter installable inventory
# --------------------------------------------------------------------------- #


def evaluate_arrival(state: Dict[str, Any], consignment_id: str) -> Dict[str, Any]:
    """Decide per bag from witness evidence alone (digests stay equal)."""
    consignment = _consignment(state, consignment_id)
    if consignment["status"] != "arrived":
        raise TransportError("只有已抵达的交运件才能评估可装机范围")

    def _verify_all_events(witness: Any) -> None:
        if isinstance(witness, dict) and "witness_id" in witness:
            _verify_witness(state, witness)  # single box-level event
        elif isinstance(witness, dict):
            for event in witness.values():  # bag_id -> per-bag event (or None)
                if event is not None:
                    _verify_witness(state, event)

    for leg in consignment["legs"]:
        if leg.get("witness") is not None:
            _verify_all_events(leg["witness"])

    withdrawn = consignment.get("withdrawn_witness")
    result: Dict[str, Any] = {
        "consignment_id": consignment_id,
        "instrument_type": consignment["instrument_type"],
        "bag_decisions": {},
    }

    if consignment["instrument_type"] == BOX_JOINT_SEAL:
        # Whole-box promise is all-or-nothing: one missing box witness means
        # no inner bag keeps the "directly issuable from this box" promise.
        box_intact = withdrawn is None and all(leg.get("witness") is not None for leg in consignment["legs"])
        for bag in consignment["bags"]:
            if box_intact:
                result["bag_decisions"][bag["bag_id"]] = {
                    "eligible": True,
                    "reason": "整箱封交件全程共同责任见证完整，全箱可按封交承诺领用",
                }
            else:
                gap = withdrawn or {"leg_seq": next(leg["seq"] for leg in consignment["legs"] if leg.get("witness") is None)}
                result["bag_decisions"][bag["bag_id"]] = {
                    "eligible": False,
                    "reason": f"整箱见证在第 {gap['leg_seq']} 程缺失；整箱接驳站不理解内袋，"
                    "任一袋失去保护见证即丧失全箱直接领用承诺，只能封存待验",
                }
        result["box_intact"] = box_intact
        return result

    # Per-bag chain: every leg of every bag must carry that bag's witness,
    # and every station must be split-capable (guaranteed at ship time, and
    # the recorded capability is re-checked here).
    for bag in consignment["bags"]:
        reasons: List[str] = []
        for leg in consignment["legs"]:
            if leg["capability"] != CAP_BAG:
                reasons.append(f"第 {leg['seq']} 程站 {leg['station_id']} 不能登记分袋")
                continue
            event = leg["witness"].get(bag["bag_id"]) if isinstance(leg.get("witness"), dict) else None
            if event is None:
                reasons.append(f"第 {leg['seq']} 程站 {leg['station_id']} 缺少该袋的登记见证")
        result["bag_decisions"][bag["bag_id"]] = {
            "eligible": not reasons,
            "reason": "分袋链每一程均有该袋的登记见证" if not reasons else "；".join(reasons),
        }
    result["box_intact"] = False
    return result


def waybill_view(state: Dict[str, Any], receiving: Dict[str, Any], consignment_id: str) -> Dict[str, Any]:
    """Merge transport and receiving-store events into a cargo-owner view."""
    consignment = _consignment(state, consignment_id)
    timeline: List[Dict[str, Any]] = []
    for event in state.get("events", []):
        if event["details"].get("consignment_id") == consignment_id:
            timeline.append({"domain": "transport", **event})
    for event in receiving.get("events", []):
        if event["details"].get("consignment_id") == consignment_id:
            timeline.append({"domain": "receiving", **event})
    timeline.sort(key=lambda e: e["seq"])

    bag_lines = []
    receiving_bags = receiving.get("bags", {})
    for bag in consignment["bags"]:
        rec = receiving_bags.get(bag["bag_id"], {})
        bag_lines.append(
            {
                "bag_id": bag["bag_id"],
                "role": bag["role"],
                "approval_order_id": bag["approval_order_id"],
                "transport_status": bag["status"],
                "store_status": rec.get("status", "未入场"),
                "location": rec.get("location"),
                "contract_id": rec.get("contract_id"),
                "disposition": rec.get("disposition"),
            }
        )
    return {
        "consignment_id": consignment_id,
        "instrument_type": consignment["instrument_type"],
        "vehicle_id": consignment["vehicle_id"],
        "route_id": consignment["route_id"],
        "status": consignment["status"],
        "bags": bag_lines,
        "timeline": timeline,
    }
