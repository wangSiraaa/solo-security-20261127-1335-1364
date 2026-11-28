"""独立参考带阈值判定与双人双工位校准报告配对。

一份可归档报告必须同时满足：

1. 两条读数都已具名核验；
2. 来自两位**不同**人员（同一人两条不算双人）；
3. 覆盖**两种**参考工位（每种各一条，仪器类一致）；
4. 每条误差不超过对应工位参考带阈值。
"""

from __future__ import annotations

from itertools import combinations

from .models import (
    ArchivedReport,
    Attestation,
    Measurement,
    Pending,
    ReferenceTape,
    THRESHOLD_EXCEEDED,
    UNPAIRED,
)


def evaluate_threshold(
    measurement: Measurement, tape: ReferenceTape
) -> tuple[bool, float | None, float | None]:
    """按独立参考带判定单条读数是否达标，返回 (达标, 误差, 阈值)。"""
    return tape.threshold_check(measurement)


def build_reports(
    attestations: list[Attestation],
    measurements: dict[str, Measurement],
    tape: ReferenceTape,
    route: str,
) -> tuple[list[ArchivedReport], list[Pending]]:
    """从具名读数中组合所有合法的双人双工位报告，其余列为待补。"""
    by_id = {a.reading_id: a for a in attestations}
    failed_threshold: set[str] = set()
    eligible: list[tuple[Attestation, Measurement, float, float]] = []

    for att in attestations:
        m = measurements[att.reading_id]
        ok, error, tolerance = evaluate_threshold(m, tape)
        if not ok:
            failed_threshold.add(m.reading_id)
            continue
        eligible.append((att, m, error, tolerance))

    archived: list[ArchivedReport] = []
    used: set[str] = set()
    # 同一报告内工位必须不同、人员必须不同；按读数号排序保证输出稳定。
    for (a1, m1, e1, t1), (a2, m2, e2, t2) in combinations(sorted(eligible, key=lambda x: x[1].reading_id), 2):
        left, right = sorted((m1, m2), key=lambda m: m.reading_id)
        if left.reading_id in used or right.reading_id in used:
            continue
        if left.point == right.point:
            continue  # 两种参考工位都要齐
        if a1.person == a2.person:
            continue  # 必须两位不同人员
        if a1.instrument_class != a2.instrument_class:
            continue
        members = []
        for att, m, error, tol in ((a1, m1, e1, t1), (a2, m2, e2, t2)):
            members.append(
                {
                    "reading_id": m.reading_id,
                    "point": m.point,
                    "person": att.person,
                    "issuer": att.issuer,
                    "licence_id": att.licence_id,
                    "covered_minutes": att.covered_minutes,
                    "observed": m.observed,
                    "error": error,
                    "tolerance": tol,
                }
            )
        report = ArchivedReport(
            report_id=f"R-{left.reading_id}-{right.reading_id}",
            route=route,
            instrument_class=a1.instrument_class,
            members=tuple(members),
            points=(left.point, right.point),
            persons=tuple(sorted({a1.person, a2.person})),
        )
        archived.append(report)
        used.update((left.reading_id, right.reading_id))

    pending: list[Pending] = []
    for reading_id in sorted(by_id):
        if reading_id in used:
            continue
        if reading_id in failed_threshold:
            m = measurements[reading_id]
            ok, error, tolerance = evaluate_threshold(m, tape)
            tape_point = tape.points.get(m.point)
            detail = (
                f"工位 {m.point} 观测值 {m.observed} 与参考带期望 {tape_point.target} "
                f"误差 {error} 超过阈值 {tolerance}"
                if tolerance is not None
                else f"参考带不覆盖仪器类/工位 {m.instrument_class}/{m.point}"
            )
            pending.append(Pending(reading_id, THRESHOLD_EXCEEDED, detail, route))
        else:
            pending.append(
                Pending(
                    reading_id,
                    UNPAIRED,
                    "已具名且达标，但凑不齐两位不同人员与两种参考工位",
                    route,
                )
            )
    return archived, pending
