"""把机构材料、工位回报、参考带与工单串成一次完整的夜班签收流程。"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace

from .attestation import (
    ROUTE_CALLBACK,
    ROUTE_ESCROW,
    CallbackVerifier,
    EscrowVerifier,
)
from .authority import IssuerAuthority
from .models import (
    ArchivedReport,
    Attestation,
    EarlyDeparture,
    Licence,
    Measurement,
    NO_READING,
    Pending,
    ReferenceTape,
    ServiceOrder,
)
from .receipts import Keyring, ReceiptError
from .reports import build_reports


@dataclass(frozen=True)
class ShiftInputs:
    """一次夜班运行所需的全部离线材料。"""

    book: dict[tuple[str, str], Licence]
    keyring: Keyring
    departures: dict[tuple[str, str], EarlyDeparture]
    measurements: dict[str, Measurement]
    tape: ReferenceTape

    @property
    def authority(self) -> IssuerAuthority:
        return IssuerAuthority(self.book, self.keyring, self.departures)


@dataclass(frozen=True)
class OrderResult:
    service: str
    window: list[int] | None
    attestations: tuple[Attestation, ...]
    reports: tuple[ArchivedReport, ...]
    pending: tuple[Pending, ...]

    def to_dict(self) -> dict:
        return {
            "service": self.service,
            "window": self.window,
            "attestations": [
                {
                    "reading_id": a.reading_id,
                    "issuer": a.issuer,
                    "licence_id": a.licence_id,
                    "person": a.person,
                    "class": a.instrument_class,
                    "covered_minutes": a.covered_minutes,
                    "route": a.route,
                    "receipt_id": a.receipt_id,
                }
                for a in self.attestations
            ],
            "reports": [
                {
                    "report_id": r.report_id,
                    "route": r.route,
                    "class": r.instrument_class,
                    "points": list(r.points),
                    "persons": list(r.persons),
                    "members": list(r.members),
                }
                for r in self.reports
            ],
            "pending": [
                {"reading_id": p.reading_id, "status": p.status, "detail": p.detail, "route": p.route}
                for p in self.pending
            ],
        }


def _effective_measurements(order: ServiceOrder, measurements: dict[str, Measurement]):
    """工单可更换读数号（reading_ids）与机构（issuer_override）。"""
    ids = order.reading_ids or tuple(measurements)
    missing = [rid for rid in ids if rid not in measurements]
    found = [measurements[rid] for rid in ids if rid in measurements]
    if order.issuer_override:
        found = [replace(m, issuer=order.issuer_override) for m in found]
    return found, missing


def _load_tape_override(path: str | None, fallback: ReferenceTape) -> ReferenceTape:
    if not path:
        return fallback
    with open(path, "r", encoding="utf-8") as fh:
        return ReferenceTape.from_dict(json.load(fh))


def run_order(
    order: ServiceOrder,
    inputs: ShiftInputs,
    escrow_bundle: dict | None = None,
) -> OrderResult:
    measurements, missing = _effective_measurements(order, inputs.measurements)
    pending: list[Pending] = [
        Pending(rid, NO_READING, "工单点名的读数号在工位回报中不存在", order.service) for rid in missing
    ]
    attestations: list[Attestation] = []

    if order.service == ROUTE_ESCROW:
        if escrow_bundle is None:
            # 便捷路径：现场模拟班前托管（真实流程中该信封应在班前由机构密封后交校准室）。
            escrow_bundle = inputs.authority.issue_escrow(
                holders=list(order.holders), window=order.window
            )
        try:
            verifier = EscrowVerifier(order, escrow_bundle, inputs.keyring)
        except ReceiptError as exc:
            # 托管信封整体不可信时，全部读数挂为待补。
            pending.extend(
                Pending(m.reading_id, "BAD_RECEIPT", f"托管信封验封失败：{exc}", order.service)
                for m in measurements
            )
            return OrderResult(order.service, order.window.as_pair(), (), (), tuple(pending))
        for m in measurements:
            verdict = verifier.verify(m)
            if verdict.ok:
                attestations.append(verdict.attestation)
            else:
                pending.append(verdict.pending)

    elif order.service == ROUTE_CALLBACK:
        verifier = CallbackVerifier(order, inputs.authority, inputs.keyring)
        for m in measurements:
            verdict = verifier.verify(m)
            if verdict.ok:
                attestations.append(verdict.attestation)
            else:
                pending.append(verdict.pending)
    else:
        raise ValueError(f"未知路别：{order.service}（夜班只购买一种服务）")

    tape = _load_tape_override(order.tape_path_override, inputs.tape)
    reports, report_pending = build_reports(
        attestations, {m.reading_id: m for m in measurements}, tape, order.service
    )
    pending.extend(report_pending)
    return OrderResult(
        service=order.service,
        window=order.window.as_pair() if order.window else None,
        attestations=tuple(attestations),
        reports=tuple(reports),
        pending=tuple(pending),
    )


def run_shift(
    orders: list[ServiceOrder],
    inputs: ShiftInputs,
    escrow_bundles: dict | None = None,
) -> list[OrderResult]:
    """依次处理工单；托管信封按 (窗口, 持有人) 匹配班前预托管产物。"""
    results = []
    for order in orders:
        bundle = None
        if order.service == ROUTE_ESCROW and escrow_bundles:
            key = (tuple(order.window.as_pair()), tuple(order.holders))
            bundle = escrow_bundles.get(key)
        results.append(run_order(order, inputs, bundle))
    return results
