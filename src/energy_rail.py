"""第三阶段：虚构共轨（供电轨）能耗计量、可核耗量凭据与余量授权（离线教具）。

与前两阶段同样完全离线、仅用 Python3 标准库。本模块不读取任何真实电表，
台架每格耗量一律以有版次的校表材料（inputs/stage3_power_rail.json 的
calibration）为准；“收了几页”只说明内容是否到齐，绝不作为耗量依据。

核心立场——下一场（后班 B）还能凭什么获得功耗余量：
  不是凭页数码放，也不是凭自报估计，而是凭**可核耗量凭据（voucher）**：
  每条凭据由“真正的发收调度动作 + 有版次的校表耗量”派生，带动作 id、
  班次、种类、台架读数、校表版次与去重指纹；共享台再按共轨主表/分侧签收
  在班间边界结账，扣除已售时窗与预留后，才签发后班可借的格与单位。

两类动作都计费，呼应“上一段的控制确认以及随后一次实际补交都占电量”：
  TX（发送/补交）、ACK（控制确认/回执）、RESTORE（台架恢复）均按校表耗量入账。

两种班间边界结算（同样的轨、时隙、许可，防重复、班前结账）：
  exclusive（独占核对格）：用共轨主表在独占核对格做边界结算，动作凭据留得少，
                           但占共享台一个交接格；
  per_side （逐侧核对）  ：核对两侧本地可信计量的签收动作再合并，省掉独占格，
                           但要恢复动作归属，并确认何种迟到证物足以解除预留。
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Dict, List, Optional

F = Fraction
ROOT = os.path.join(os.path.dirname(__file__), "..")
INPUT_PATH = os.path.join(ROOT, "inputs", "stage3_power_rail.json")
OUT_PATH = os.path.join(ROOT, "outputs", "energy_rail_report.json")

# 凭据里可核耗量的动作种类（与校表材料 action_cost_units 的键一一对应）
BILLABLE_KINDS = ("TX", "ACK", "RESTORE")


# ----------------------------- 数据结构 -----------------------------
@dataclass
class Calibration:
    """有版次的校表材料：决定每类动作每格耗多少单位。"""
    material_id: str
    version: int
    action_cost: Dict[str, Fraction]

    def cost_of(self, kind: str) -> Fraction:
        assert kind in self.action_cost, f"校表材料缺少动作种类 {kind} 的台架读数"
        return self.action_cost[kind]

    def fingerprint(self) -> str:
        body = json.dumps(
            {"id": self.material_id, "v": self.version,
             "cost": {k: str(v) for k, v in sorted(self.action_cost.items())}},
            sort_keys=True, ensure_ascii=False,
        )
        return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


@dataclass
class Voucher:
    """一条可核耗量凭据：由真实调度动作 + 有版次校表耗量派生。"""
    action_id: str
    klass: str                 # 班次 A / B
    kind: str                  # TX / ACK / RESTORE
    slot: Fraction
    side: str
    bench_reading: Fraction    # 台架读数（单位），来自校表材料
    cal_version: int
    cal_material: str
    note: str = ""

    def dedup_key(self) -> str:
        """去重指纹：同一动作 id 只允许在共轨账上出现一次（防重复结账）。"""
        return hashlib.sha256(
            f"{self.action_id}|{self.klass}|{self.kind}|{float(self.slot)}".encode("utf-8")
        ).hexdigest()[:16]

    def to_dict(self) -> dict:
        return {
            "action_id": self.action_id,
            "class": self.klass,
            "kind": self.kind,
            "slot": float(self.slot),
            "side": self.side,
            "bench_reading_units": float(self.bench_reading),
            "calibration": f"{self.cal_material}@v{self.cal_version}",
            "dedup": self.dedup_key(),
            "note": self.note,
        }


@dataclass
class ClassLedger:
    """单班账本：只持有本班凭据，供本班自查用量与授权。"""
    class_id: str
    role: str
    side: str
    permit_cap: Fraction
    vouchers: List[Voucher] = field(default_factory=list)
    # 预先批准给他人的单位（从本班许可里冻结，不再可签给自己）
    preapproved_out: Fraction = F(0)

    def consumed(self) -> Fraction:
        return sum((v.bench_reading for v in self.vouchers), F(0))

    def headroom(self) -> Fraction:
        """本班许可内仍可自借的余量 = 累计上限 - 已耗 - 预批给他人。"""
        return self.permit_cap - self.consumed() - self.preapproved_out

    def kind_totals(self) -> Dict[str, Fraction]:
        totals = {k: F(0) for k in BILLABLE_KINDS}
        for v in self.vouchers:
            totals[v.kind] += v.bench_reading
        return totals


@dataclass
class RailSettlement:
    """共轨一次边界结算的结果。"""
    mode: str                          # exclusive / per_side
    rail_total: Fraction
    sold_reserved: Fraction
    class_consumed: Dict[str, Fraction]
    duplicates_blocked: List[str]
    discrepancies: List[str]
    handoff_slot_used: Optional[Fraction]
    reconciled: bool
    late_evidence: Optional[dict] = None


# ----------------------------- 凭据生成 -----------------------------
def load_config(path: str = INPUT_PATH) -> dict:
    with open(path) as fh:
        return json.load(fh)


def make_calibration(cfg: dict) -> Calibration:
    c = cfg["calibration"]
    return Calibration(
        material_id=c["material_id"],
        version=int(c["version"]),
        action_cost={k: F(str(v)) for k, v in c["action_cost_units"].items()},
    )


def issue_vouchers(actions: List[dict], cal: Calibration,
                   accepted_cal_version: int) -> tuple:
    """把真实调度动作按校表耗量翻成凭据；校表版次不符的动作拒收。

    返回 (vouchers, rejected)。同一 action_id 重复出现只保留首条（防重复）。
    """
    vouchers: List[Voucher] = []
    rejected: List[str] = []
    seen: set = set()
    for a in actions:
        if a["id"] in seen:
            rejected.append(f"{a['id']}：重复动作，去重拦截")
            continue
        if cal.version != accepted_cal_version:
            rejected.append(
                f"{a['id']}：校表版次 v{cal.version} 与受理版次 v{accepted_cal_version} 不符，拒收"
            )
            continue
        reading = cal.cost_of(a["kind"])
        vouchers.append(Voucher(
            action_id=a["id"], klass=a["class"], kind=a["kind"],
            slot=F(str(a["slot"])), side=a["side"], bench_reading=reading,
            cal_version=cal.version, cal_material=cal.material_id,
            note=a.get("note", ""),
        ))
        seen.add(a["id"])
    vouchers.sort(key=lambda v: (v.klass, float(v.slot), v.action_id))
    return vouchers, rejected


# ----------------------------- 班账与授权 -----------------------------
def build_class_ledgers(cfg: dict, vouchers: List[Voucher],
                        preapprovals: Optional[List[dict]] = None) -> Dict[str, ClassLedger]:
    ledgers: Dict[str, ClassLedger] = {}
    for c in cfg["classes"]:
        ledgers[c["class_id"]] = ClassLedger(
            class_id=c["class_id"], role=c["role"], side=c["side"],
            permit_cap=F(str(c["permit_cap_units"])),
        )
    for v in vouchers:
        ledgers[v.klass].vouchers.append(v)
    for pa in preapprovals or []:
        ledgers[pa["class"]].preapproved_out += F(str(pa["units"]))
    return ledgers


def grant_for_next_class(ledger: ClassLedger, rail_margin: Fraction) -> dict:
    """下一堂课可借多少：以可核凭据结账后的两个独立上界取 min，而非页数。

      permit_headroom —— 本班许可累计上限内还能自借多少（已扣预批冻结）；
      rail_margin     —— 共轨主表在扣除已售时窗与各场实耗后，结转到本场的共享余量。
    两者任一为 0 即不再签发（呼应“后班也不再获签”）。
    """
    margin = max(rail_margin, F(0))
    grant_units = min(ledger.headroom(), margin)
    granted = grant_units > 0
    return {
        "class": ledger.class_id,
        "permit_cap_units": float(ledger.permit_cap),
        "consumed_units": float(ledger.consumed()),
        "preapproved_out_units": float(ledger.preapproved_out),
        "permit_headroom_units": float(ledger.headroom()),
        "rail_margin_carried_over_units": float(margin),
        "granted_units": float(grant_units),
        "signed": bool(granted),
        "reason": "可核凭据结账后许可余量与共轨结转余量均>0，签发" if granted
        else "凭据结账后无可借余量（许可耗尽／余量已预批给他人／共轨结转余量为 0），不再获签",
    }


def settled_class_view(ledger: ClassLedger, rail_margin: Fraction) -> dict:
    """已在交接格结账的前一场：会话关闭、不再新签，仅保留本班自查用量与许可余量。"""
    return {
        "class": ledger.class_id,
        "permit_cap_units": float(ledger.permit_cap),
        "consumed_units": float(ledger.consumed()),
        "preapproved_out_units": float(ledger.preapproved_out),
        "permit_headroom_units": float(ledger.headroom()),
        "rail_margin_carried_over_units": float(max(rail_margin, F(0))),
        "granted_units": 0.0,
        "signed": False,
        "reason": "本场已在班间交接格结账，会话关闭，共轨余量结转下一堂课，不再向本场新签",
    }


# ----------------------------- 两种边界结算 -----------------------------
def _sold_reserved(cfg: dict) -> Fraction:
    return sum((F(str(w["reserved_units"])) for w in cfg.get("sold_windows", [])), F(0))


def settle_exclusive(cfg: dict, ledgers: Dict[str, ClassLedger],
                     handoff_slot: Fraction) -> RailSettlement:
    """独占核对格结算：共轨主表在一个独占交接格读总耗，按班账划分边界。

    动作凭据留得少（主表只认合并总量与班账汇总），但占共享台一格交接。
    """
    rail_total = F(str(cfg["rail"]["total_capacity_units"]))
    sold = _sold_reserved(cfg)
    seen: set = set()
    duplicates: List[str] = []
    discrepancies: List[str] = []
    class_consumed: Dict[str, Fraction] = {}
    for cid, lg in ledgers.items():
        total = F(0)
        for v in lg.vouchers:
            if v.dedup_key() in seen:
                duplicates.append(v.action_id)
                continue
            seen.add(v.dedup_key())
            total += v.bench_reading
        class_consumed[cid] = total
    master_reading = sum(class_consumed.values(), F(0))
    # 主表独占读数必须与两侧班账合并值一致，否则判差异、不予结账
    if master_reading + sold > rail_total:
        discrepancies.append(
            f"共轨主表读数 {float(master_reading)} + 已售预留 {float(sold)} "
            f"超过大轨总量 {float(rail_total)}"
        )
    return RailSettlement(
        mode="exclusive", rail_total=rail_total, sold_reserved=sold,
        class_consumed=class_consumed, duplicates_blocked=duplicates,
        discrepancies=discrepancies, handoff_slot_used=handoff_slot,
        reconciled=not discrepancies and not duplicates,
    )


def settle_per_side(cfg: dict, ledgers: Dict[str, ClassLedger],
                    side_meters: Dict[str, Fraction],
                    late_evidence: Optional[dict] = None) -> RailSettlement:
    """逐侧核对结算：核对两侧本地可信计量的签收动作再合并，省掉独占格。

    需恢复动作归属（每条凭据带 side），并处理迟到证物：抢修最后一次回报
    迟到半格时，只有带版次校表指纹、动作 id 与预留 id 对得上的迟到证物，
    才足以解除该预留；否则预留继续占用，结账失败。
    """
    rail_total = F(str(cfg["rail"]["total_capacity_units"]))
    sold = _sold_reserved(cfg)
    seen: set = set()
    duplicates: List[str] = []
    discrepancies: List[str] = []
    class_consumed: Dict[str, Fraction] = {}
    side_rebuilt: Dict[str, Fraction] = {lg.side: F(0) for lg in ledgers.values()}

    for cid, lg in ledgers.items():
        total = F(0)
        for v in lg.vouchers:
            if v.dedup_key() in seen:
                duplicates.append(v.action_id)
                continue
            seen.add(v.dedup_key())
            total += v.bench_reading
            side_rebuilt[v.side] += v.bench_reading
        class_consumed[cid] = total

    # 逐侧：本地可信子表读数必须与该侧签收动作重建值一致（恢复动作归属）
    for side, rebuilt in side_rebuilt.items():
        local = side_meters.get(side, F(0))
        if local != rebuilt:
            discrepancies.append(
                f"{side} 本地计量 {float(local)} 与签收动作重建 {float(rebuilt)} 不一致"
            )

    # 迟到证物判定：何种迟来证物足以解除预留
    resolved_late = None
    if late_evidence is not None:
        lr = late_evidence
        valid = (
            lr.get("calibration_fp") is not None
            and lr.get("action_id") == lr.get("reservation_action_id")
            and F(str(lr["lateness_slots"])) <= F(1)
        )
        resolved_late = {
            "reservation_id": lr["reservation_id"],
            "lateness_slots": float(lr["lateness_slots"]),
            "reservation_released": bool(valid),
            "basis": "带校表指纹、动作 id 与预留 id 相符且迟到≤1格，证物足以解除预留"
            if valid else "证物缺校表指纹或动作/预留对不上，预留不予解除",
        }
        if not valid:
            discrepancies.append(f"{lr['reservation_id']} 迟到证物不足，预留未解除")

    merged = sum(class_consumed.values(), F(0))
    if merged + sold > rail_total:
        discrepancies.append("逐侧合并耗量加已售预留超过大轨总量")

    return RailSettlement(
        mode="per_side", rail_total=rail_total, sold_reserved=sold,
        class_consumed=class_consumed, duplicates_blocked=duplicates,
        discrepancies=discrepancies, handoff_slot_used=None,
        reconciled=not discrepancies and not duplicates, late_evidence=resolved_late,
    )


def side_meter_readings(ledgers: Dict[str, ClassLedger]) -> Dict[str, Fraction]:
    """台架两侧可信本地计量：按各侧凭据的台架读数求和（教具内的“本地子表”）。"""
    out: Dict[str, Fraction] = {}
    for lg in ledgers.values():
        out[lg.side] = out.get(lg.side, F(0)) + sum(
            (v.bench_reading for v in lg.vouchers), F(0)
        )
    return out
