"""数据模型与 JSON 装载。

所有时间区间都经 :class:`~calib.intervals.Interval` 归一化为含两端的整数分钟区间。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .intervals import Interval

# ---------------------------------------------------------------------------
# 结果状态码
# ---------------------------------------------------------------------------
ATTESTED = "ATTESTED"            # 已具名核验，可进入阈值 / 配对环节
SUSPENDED = "SUSPENDED"          # 机构失联，读数挂起（逐单路别）
NOT_QUALIFIED = "NOT_QUALIFIED"  # 不具备当分钟署名资格
OUTSIDE_WINDOW = "OUTSIDE_WINDOW"  # 读数不完全落在工单收件窗口内
CLASS_MISMATCH = "CLASS_MISMATCH"  # 适用仪器类不一致
ORG_MISMATCH = "ORG_MISMATCH"    # 机构号码跨册复用 / 回执机构与读数机构不一致
THRESHOLD_EXCEEDED = "THRESHOLD_EXCEEDED"  # 超过该工位参考带阈值
UNPAIRED = "UNPAIRED"            # 已具名且达标，但凑不齐双人双工位报告
NO_READING = "NO_READING"        # 工单点名的读数号不存在
BAD_RECEIPT = "BAD_RECEIPT"      # 回执信封验封失败或字段被改


@dataclass(frozen=True)
class Licence:
    """持证资格：(机构册, 本册号码) 唯一确定一名人员。"""

    issuer: str
    licence_id: str
    person: str
    instrument_class: str
    valid: Interval

    @staticmethod
    def from_dict(d: dict) -> "Licence":
        return Licence(
            issuer=d["issuer"],
            licence_id=str(d["id"]),
            person=d["person"],
            instrument_class=d["class"],
            valid=Interval(int(d["from"]), int(d["until_inclusive"])),
        )


@dataclass(frozen=True)
class EarlyDeparture:
    """提前离岗消息：在 arrival 分钟到达，资格末端截到 new_until_inclusive（含）。

    到达当分钟消息已生效，因此读数只要越过截断末端即不再被完全覆盖。
    """

    issuer: str
    licence_id: str
    new_until_inclusive: int
    arrival: int

    @staticmethod
    def from_dict(d: dict) -> "EarlyDeparture":
        return EarlyDeparture(
            issuer=d["issuer"],
            licence_id=str(d["id"]),
            new_until_inclusive=int(d["new_until_inclusive"]),
            arrival=int(d["arrival"]),
        )


@dataclass(frozen=True)
class Measurement:
    """工位回报的一条读数。"""

    reading_id: str
    issuer: str
    licence_id: str
    span: Interval
    point: str
    instrument_class: str
    observed: float

    @staticmethod
    def from_dict(d: dict) -> "Measurement":
        lo, hi = d["range"]
        return Measurement(
            reading_id=d["id"],
            issuer=d["issuer"],
            licence_id=str(d["licence"]),
            span=Interval(int(lo), int(hi)),
            point=d["point"],
            instrument_class=d["class"],
            observed=float(d["observed"]),
        )


@dataclass(frozen=True)
class PointTape:
    target: float
    tolerance: float


@dataclass(frozen=True)
class ReferenceTape:
    """校准室独立持有的参考带，按仪器类与工位给出期望值和阈值。"""

    instrument_class: str
    points: dict[str, PointTape]

    @staticmethod
    def from_dict(d: dict) -> "ReferenceTape":
        return ReferenceTape(
            instrument_class=d["class"],
            points={
                point: PointTape(target=float(v["target"]), tolerance=float(v["tolerance"]))
                for point, v in d.items()
                if point != "class"
            },
        )

    def threshold_check(self, m: Measurement) -> tuple[bool, float | None, float | None]:
        """返回 (是否达标, 误差绝对值, 该工位阈值)；工位或仪器类不匹配时阈值为 None。"""
        if m.instrument_class != self.instrument_class:
            return False, None, None
        tape = self.points.get(m.point)
        if tape is None:
            return False, None, None
        error = abs(m.observed - tape.target)
        return error <= tape.tolerance, error, tape.tolerance


@dataclass(frozen=True)
class ServiceOrder:
    """客户工单：以路别购买唯一一种服务。"""

    service: str
    window: Interval | None
    holders: tuple[tuple[str, str], ...]
    issuer_online: bool
    early_departure_binding: bool
    keep_roster: bool
    reading_ids: tuple[str, ...]
    issuer_override: str | None
    tape_path_override: str | None

    @staticmethod
    def from_dict(d: dict) -> "ServiceOrder":
        covers = d.get("covers")
        window = Interval(int(covers[0]), int(covers[1])) if covers is not None else None
        holders = tuple((h[0], str(h[1])) for h in d.get("holders", []))
        return ServiceOrder(
            service=d["service"],
            window=window,
            holders=holders,
            issuer_online=bool(d.get("issuer_online", True)),
            early_departure_binding=bool(d.get("early_departure_binding", False)),
            keep_roster=bool(d.get("keep_roster", False)),
            reading_ids=tuple(str(x) for x in d.get("reading_ids", [])),
            issuer_override=d.get("issuer_override"),
            tape_path_override=d.get("reference_tape"),
        )


@dataclass(frozen=True)
class Attestation:
    """持证核验向校准室签发的结果：绑定读数编号、人员与可覆盖分钟。"""

    reading_id: str
    issuer: str
    licence_id: str
    person: str
    instrument_class: str
    covered_minutes: list[int]
    route: str
    receipt_id: str


@dataclass(frozen=True)
class Pending:
    """待补读数：未能进入归档报告的读数及其原因。"""

    reading_id: str
    status: str
    detail: str
    route: str


@dataclass(frozen=True)
class ArchivedReport:
    """双人校准报告：两位不同人员、两种参考工位各一条，误差均不超阈。"""

    report_id: str
    route: str
    instrument_class: str
    members: tuple[dict, ...]
    points: tuple[str, ...]
    persons: tuple[str, ...]


def load_json(path: str | Path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def load_licences(path: str | Path) -> dict[tuple[str, str], Licence]:
    book: dict[tuple[str, str], Licence] = {}
    for raw in load_json(path):
        lic = Licence.from_dict(raw)
        key = (lic.issuer, lic.licence_id)
        if key in book:
            raise ValueError(f"册中存在重复号码：{key}")
        book[key] = lic
    return book


def load_measurements(path: str | Path) -> dict[str, Measurement]:
    return {m.reading_id: m for m in (Measurement.from_dict(d) for d in load_json(path))}


def load_orders(path: str | Path) -> list[ServiceOrder]:
    return [ServiceOrder.from_dict(d) for d in load_json(path)]


def load_early_departures(path: str | Path | None) -> dict[tuple[str, str], EarlyDeparture]:
    if not path:
        return {}
    data = load_json(path)
    rows = data if isinstance(data, list) else [data]
    return {(e.issuer, e.licence_id): e for e in (EarlyDeparture.from_dict(d) for d in rows)}
