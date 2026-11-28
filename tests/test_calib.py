"""离线全流程测试：直接用标准库 unittest，无需第三方依赖。

运行：python3 -m unittest -v
"""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from calib.attestation import (
    ROUTE_CALLBACK,
    ROUTE_ESCROW,
    CallbackVerifier,
    EscrowVerifier,
)
from calib.intervals import Interval
from calib.models import (
    CLASS_MISMATCH,
    EarlyDeparture,
    Licence,
    Measurement,
    NOT_QUALIFIED,
    ORG_MISMATCH,
    OUTSIDE_WINDOW,
    ReferenceTape,
    ServiceOrder,
    SUSPENDED,
    THRESHOLD_EXCEEDED,
    UNPAIRED,
)
from calib.models import load_licences, load_measurements, load_orders
from calib.pipeline import ShiftInputs, run_order, run_shift
from calib.receipts import Keyring, ReceiptError, open_receipt
from calib.reports import build_reports

ROOT = Path(__file__).resolve().parent.parent
WINDOW = Interval(20, 32)


def _read_json(path: Path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _write_json(path: Path, payload) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)


def make_inputs(online_callback: bool = True, with_departure: bool = True) -> ShiftInputs:
    keyring = Keyring({"西册": "key-west", "东册": "key-east"})
    book = {
        ("西册", "07"): Licence("西册", "07", "柳", "L", Interval(18, 31)),
        ("东册", "07"): Licence("东册", "07", "樊", "L", Interval(21, 26)),
        ("东册", "08"): Licence("东册", "08", "麦", "X", Interval(13, 40)),
    }
    departures = (
        {("东册", "07"): EarlyDeparture("东册", "07", 23, 24)} if with_departure else {}
    )
    measurements = {
        "K1": Measurement("K1", "西册", "07", Interval(24, 25), "A", "L", 100),
        "K2": Measurement("K2", "东册", "07", Interval(25, 26), "B", "L", 104),
        # 边界探针与异常探针
        "K3": Measurement("K3", "西册", "07", Interval(31, 31), "A", "L", 100),
        "K4": Measurement("K4", "西册", "07", Interval(31, 32), "A", "L", 100),
        "K5": Measurement("K5", "西册", "07", Interval(19, 20), "A", "L", 100),
        "K6": Measurement("K6", "东册", "08", Interval(24, 25), "A", "X", 100),
        "K7": Measurement("K7", "西册", "07", Interval(24, 25), "A", "X", 100),
        "K8": Measurement("K8", "东册", "07", Interval(23, 23), "B", "L", 104),
    }
    tape = ReferenceTape(
        "L",
        {
            "A": _point(100, 1),
            "B": _point(104, 1),
        },
    )
    return ShiftInputs(book=book, keyring=keyring, departures=departures,
                       measurements=measurements, tape=tape)


def _point(target, tol):
    from calib.models import PointTape

    return PointTape(float(target), float(tol))


def escrow_order() -> ServiceOrder:
    return ServiceOrder(
        service=ROUTE_ESCROW,
        window=WINDOW,
        holders=(("西册", "07"), ("东册", "07")),
        issuer_online=False,
        early_departure_binding=False,
        keep_roster=False,
        reading_ids=("K1", "K2"),
        issuer_override=None,
        tape_path_override=None,
    )


def callback_order(online: bool = True) -> ServiceOrder:
    return ServiceOrder(
        service=ROUTE_CALLBACK,
        window=None,
        holders=(),
        issuer_online=online,
        early_departure_binding=True,
        keep_roster=False,
        reading_ids=("K1", "K2"),
        issuer_override=None,
        tape_path_override=None,
    )


class IntervalTests(unittest.TestCase):
    def test_closed_interval_minutes_are_inclusive(self):
        self.assertEqual(list(Interval(20, 32).minutes()), list(range(20, 33)))
        self.assertTrue(Interval(20, 32).contains(Interval(24, 25)))
        self.assertFalse(Interval(20, 32).contains(Interval(19, 20)))
        self.assertEqual(Interval(21, 26).uncovered_minutes(Interval(25, 27)), [27])

    def test_invalid_interval_rejected(self):
        with self.assertRaises(ValueError):
            Interval(30, 20)


class EscrowRouteTests(unittest.TestCase):
    def setUp(self):
        self.inputs = make_inputs()
        self.bundle = self.inputs.authority.issue_escrow(
            holders=[("西册", "07"), ("东册", "07")], window=WINDOW
        )
        self.verifier = EscrowVerifier(escrow_order(), self.bundle, self.inputs.keyring)

    def test_baseline_two_person_report_is_archived(self):
        result = run_order(escrow_order(), self.inputs, self.bundle)
        self.assertEqual(len(result.reports), 1)
        report = result.reports[0]
        self.assertEqual(report.points, ("A", "B"))
        self.assertEqual(report.persons, ("柳", "樊"))
        self.assertEqual({m["error"] for m in report.members}, {0.0})
        self.assertEqual(result.pending, ())

    def test_mutation_one_k2_upper_bound_26_to_27_kills_report_by_qualification(self):
        """改动一：K2 上端 26→27。樊资格止于 26（含），第 27 分钟无资格。"""
        order = escrow_order()
        mutated = replace(self.inputs.measurements["K2"], span=Interval(25, 27))
        inputs = replace(self.inputs, measurements={**self.inputs.measurements, "K2": mutated})
        result = run_order(order, inputs, self.bundle)
        self.assertEqual(result.reports, ())
        statuses = {p.reading_id: p.status for p in result.pending}
        self.assertEqual(statuses["K2"], NOT_QUALIFIED)
        self.assertEqual(statuses["K1"], UNPAIRED)  # 原因：资格覆盖，不是阈值

    def test_mutation_two_tape_b_target_108_kills_report_by_threshold(self):
        """改动二：参考带 B 期望 104→108。资格仍完整，失效原因变为超阈。"""
        order = escrow_order()
        tape = replace(self.inputs.tape, points={**self.inputs.tape.points,
                                                 "B": _point(108, 1)})
        inputs = replace(self.inputs, tape=tape)
        result = run_order(order, inputs, self.bundle)
        self.assertEqual(result.reports, ())
        statuses = {p.reading_id: p.status for p in result.pending}
        self.assertEqual(statuses["K2"], THRESHOLD_EXCEEDED)
        self.assertEqual(statuses["K1"], UNPAIRED)
        k2_pending = next(p for p in result.pending if p.reading_id == "K2")
        self.assertIn("108", k2_pending.detail)

    def test_offline_issuer_still_served_from_escrow(self):
        """机房断线：托管信封是班前密封的，离线照样处理后续新读数。"""
        order = replace(escrow_order(), issuer_online=False)
        verdict = self.verifier.verify(self.inputs.measurements["K1"])
        self.assertTrue(verdict.ok)
        self.assertEqual(verdict.attestation.person, "柳")
        self.assertTrue(order.service == ROUTE_ESCROW)

    def test_window_enforced_inclusive_both_ends(self):
        # 32 是窗口末端（含），31–32 合法；19 在窗口外。
        self.assertTrue(self.verifier.verify(self.inputs.measurements["K3"]).ok)
        v4 = self.verifier.verify(self.inputs.measurements["K4"])
        self.assertEqual(v4.pending.status, NOT_QUALIFIED)  # 柳资格只到 31
        v5 = self.verifier.verify(self.inputs.measurements["K5"])
        self.assertEqual(v5.pending.status, OUTSIDE_WINDOW)

    def test_escrow_period_cannot_be_brought_forward(self):
        """原证不覆盖的分钟即便在窗口内也不得署名（托管期限不得提前）。"""
        # 樊原证 21–26，读数压到 26 末端合法，压到 27 即暴露缺失分钟。
        edge = Measurement("KX", "东册", "07", Interval(26, 27), "B", "L", 104)
        verdict = self.verifier.verify(edge)
        self.assertEqual(verdict.pending.status, NOT_QUALIFIED)
        self.assertIn("27", verdict.pending.detail)

    def test_licence_number_cannot_cross_issuers(self):
        """同号 07 在两册各属一人；把读数机构改成未托管的第三册即查无条目。"""
        swapped = replace(self.inputs.measurements["K1"], issuer="南册")
        verdict = self.verifier.verify(swapped)
        self.assertEqual(verdict.pending.status, ORG_MISMATCH)

    def test_same_number_resolves_to_different_person_per_book(self):
        """07 在西册是柳、在东册是樊：两条具名结果人员不同，号码不跨册复用。"""
        v1 = self.verifier.verify(self.inputs.measurements["K1"])
        v2 = self.verifier.verify(self.inputs.measurements["K2"])
        self.assertEqual(v1.attestation.person, "柳")
        self.assertEqual(v2.attestation.person, "樊")
        self.assertNotEqual(v1.attestation.person, v2.attestation.person)

    def test_instrument_class_mismatch(self):
        verdict = self.verifier.verify(self.inputs.measurements["K7"])
        self.assertEqual(verdict.pending.status, CLASS_MISMATCH)

    def test_early_departure_not_binding_for_escrow_route(self):
        """托管路别不绑定班中离岗消息：樊仍按班前托管资格覆盖到 26。"""
        verdict = self.verifier.verify(self.inputs.measurements["K2"])
        self.assertTrue(verdict.ok)
        self.assertEqual(verdict.attestation.covered_minutes, [25, 26])

    def test_tampered_escrow_token_rejected(self):
        tampered = json.loads(json.dumps(self.bundle))
        token = tampered["sealed_holders"][0]
        tampered["sealed_holders"][0] = token[:-2] + ("AA" if token[-2:] != "AA" else "BB")
        with self.assertRaises(ReceiptError):
            EscrowVerifier(escrow_order(), tampered, self.inputs.keyring)


class CallbackRouteTests(unittest.TestCase):
    def setUp(self):
        self.inputs = make_inputs()
        self.order = callback_order(online=True)
        self.verifier = CallbackVerifier(self.order, self.inputs.authority, self.inputs.keyring)

    def test_baseline_k1_attested_k2_cut_by_early_departure(self):
        result = run_order(self.order, self.inputs)
        self.assertEqual(len(result.attestations), 1)
        self.assertEqual(result.attestations[0].reading_id, "K1")
        statuses = {p.reading_id: p.status for p in result.pending}
        self.assertEqual(statuses["K2"], NOT_QUALIFIED)
        self.assertEqual(statuses["K1"], UNPAIRED)
        self.assertEqual(result.reports, ())

    def test_early_departure_arrival_semantics(self):
        """消息第 24 分钟到达：止于 23 的读数可签，覆盖 25 的读数不可签。"""
        k8 = self.inputs.measurements["K8"]  # [23,23]
        self.assertTrue(self.verifier.verify(k8).ok)
        self.assertFalse(self.verifier.verify(self.inputs.measurements["K2"]).ok)

    def test_without_departure_message_normal_pair_is_archived(self):
        """机构在线且未改班时，逐单路别同样能交正常件。"""
        inputs = make_inputs(with_departure=False)
        verifier = CallbackVerifier(callback_order(True), inputs.authority, inputs.keyring)
        self.assertTrue(verifier.verify(inputs.measurements["K2"]).ok)
        result = run_order(callback_order(True), inputs)
        self.assertEqual(len(result.reports), 1)

    def test_issuer_offline_suspends_new_readings(self):
        order = callback_order(online=False)
        verifier = CallbackVerifier(order, self.inputs.authority, self.inputs.keyring)
        verdict = verifier.verify(self.inputs.measurements["K1"])
        self.assertIsNone(verdict.attestation)
        self.assertEqual(verdict.pending.status, SUSPENDED)

    def test_no_long_term_roster_is_enforced(self):
        bad = replace(self.order, keep_roster=True)
        with self.assertRaises(ValueError):
            CallbackVerifier(bad, self.inputs.authority, self.inputs.keyring)

    def test_short_receipt_is_bound_to_one_reading(self):
        """短期回执绑定当次读数：不同读数拿到不同回执，转借即因绑定不符被拒。"""
        bundle_k1 = self.inputs.authority.issue_reading_receipt(
            "西册", "07", "K1", Interval(24, 25), now_minute=25
        )
        other = Measurement("K9", "西册", "07", Interval(24, 25), "A", "L", 100)
        # 模拟把 K1 的回执转借到 K9：验封通过但读数号绑定对不上。
        class ReplayedAuthority:
            def __init__(self, inner, token):
                self._inner, self._token = inner, token

            def issue_reading_receipt(self, **kwargs):
                if kwargs["reading_id"] == "K9":
                    return {"receipt_id": "rcpt-K1", "token": self._token}
                return self._inner.issue_reading_receipt(**kwargs)

        replayed = CallbackVerifier(
            self.order,
            ReplayedAuthority(self.inputs.authority, bundle_k1["token"]),
            self.inputs.keyring,
        )
        verdict = replayed.verify(other)
        self.assertEqual(verdict.pending.status, "BAD_RECEIPT")
        self.assertIn("另一条读数", verdict.pending.detail)

    def test_cross_issuer_receipt_fails_seal_verification(self):
        bundle = self.inputs.authority.issue_reading_receipt(
            "西册", "07", "K1", Interval(24, 25), now_minute=25
        )
        with self.assertRaises(ReceiptError):
            open_receipt(bundle["token"], "东册", self.inputs.keyring)


class ReportPairingTests(unittest.TestCase):
    def setUp(self):
        self.inputs = make_inputs()

    def _attest(self, ids):
        bundle = self.inputs.authority.issue_escrow(
            [("西册", "07"), ("东册", "07"), ("东册", "08")], WINDOW
        )
        verifier = EscrowVerifier(escrow_order(), bundle, self.inputs.keyring)
        out = []
        for rid in ids:
            v = verifier.verify(self.inputs.measurements[rid])
            assert v.ok, v.pending
            out.append(v.attestation)
        return out

    def test_same_person_cannot_form_two_person_report(self):
        # 柳两条 A/B 读数：人员相同，不能凑双人报告。
        m_b = Measurement("K9", "西册", "07", Interval(24, 25), "B", "L", 104)
        measurements = {**self.inputs.measurements, "K9": m_b}
        inputs = replace(self.inputs, measurements=measurements)
        bundle = inputs.authority.issue_escrow([("西册", "07")], WINDOW)
        order = replace(escrow_order(), holders=(("西册", "07"),),
                        reading_ids=("K1", "K9"))
        result = run_order(order, inputs, bundle)
        self.assertEqual(result.reports, ())
        self.assertTrue(all(p.status == UNPAIRED for p in result.pending))

    def test_two_points_required(self):
        atts = self._attest(["K1", "K3"])  # 都是 A 点
        reports, pending = build_reports(
            atts, self.inputs.measurements, self.inputs.tape, ROUTE_ESCROW
        )
        self.assertEqual(reports, [])
        self.assertTrue(all(p.status == UNPAIRED for p in pending))


class FixtureFileTests(unittest.TestCase):
    """对仓库自带 JSON 场景做端到端核验，并在临时副本上做两个改动。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)
        for rel in ("issuer/licences.json", "issuer/early_departure.json",
                    "issuer/keyring.json", "plant/measurements.json",
                    "lab/service_orders.json", "lab/reference.json"):
            src = ROOT / rel
            dst = self.tmpdir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())

    def tearDown(self):
        self.tmp.cleanup()

    def _inputs(self):
        return ShiftInputs(
            book=load_licences(self.tmpdir / "issuer/licences.json"),
            keyring=Keyring.load(self.tmpdir / "issuer/keyring.json"),
            departures={("东册", "07"): EarlyDeparture("东册", "07", 23, 24)},
            measurements=load_measurements(self.tmpdir / "plant/measurements.json"),
            tape=ReferenceTape.from_dict(_read_json(self.tmpdir / "lab/reference.json")),
        )

    def test_fixture_baseline_and_both_mutations(self):
        inputs = self._inputs()
        orders = load_orders(self.tmpdir / "lab/service_orders.json")
        escrow_order_obj = next(o for o in orders if o.service == ROUTE_ESCROW)
        bundle = inputs.authority.issue_escrow(
            list(escrow_order_obj.holders), escrow_order_obj.window
        )

        # 基线：一份报告。
        base = run_order(escrow_order_obj, inputs, bundle)
        self.assertEqual(len(base.reports), 1)

        # 改动一：K2 区间上端 26→27（改临时副本，仓库参考材料不动）。
        m_path = self.tmpdir / "plant/measurements.json"
        data = _read_json(m_path)
        original = copy.deepcopy(data)
        for row in data:
            if row["id"] == "K2":
                row["range"][1] = 27
        _write_json(m_path, data)
        mut1_inputs = replace(inputs, measurements=load_measurements(m_path))
        mut1 = run_order(escrow_order_obj, mut1_inputs, bundle)
        self.assertEqual(mut1.reports, ())
        self.assertEqual(
            next(p for p in mut1.pending if p.reading_id == "K2").status, NOT_QUALIFIED
        )

        # 恢复 K2 原区间。
        _write_json(m_path, original)
        restored_inputs = replace(inputs, measurements=load_measurements(m_path))
        self.assertEqual(len(run_order(escrow_order_obj, restored_inputs, bundle).reports), 1)

        # 改动二：独立参考带 B 期望 104→108，报告因超阈消失（不同原因）。
        r_path = self.tmpdir / "lab/reference.json"
        ref = _read_json(r_path)
        ref["B"]["target"] = 108
        _write_json(r_path, ref)
        tape_b = ReferenceTape.from_dict(ref)
        mut2_inputs = replace(restored_inputs, tape=tape_b)
        mut2 = run_order(escrow_order_obj, mut2_inputs, bundle)
        self.assertEqual(mut2.reports, ())
        self.assertEqual(
            next(p for p in mut2.pending if p.reading_id == "K2").status, THRESHOLD_EXCEEDED
        )

    def test_work_order_can_swap_reading_ids_issuer_and_tape(self):
        inputs = self._inputs()
        orders = load_orders(self.tmpdir / "lab/service_orders.json")
        escrow_order_obj = next(o for o in orders if o.service == ROUTE_ESCROW)
        bundle = inputs.authority.issue_escrow(
            list(escrow_order_obj.holders), escrow_order_obj.window
        )
        # 更换读数号：只跑 K1 一条，必然凑不齐双人报告。
        single = replace(escrow_order_obj, reading_ids=("K1",))
        result = run_order(single, inputs, bundle)
        self.assertEqual(result.reports, ())
        self.assertEqual(result.pending[0].reading_id, "K1")

        # 更换机构：把读数挪到未托管的第三册名下，机构绑定校验失败。
        swapped = replace(escrow_order_obj, issuer_override="南册",
                          reading_ids=("K1", "K2"))
        result_swap = run_order(swapped, inputs, bundle)
        self.assertTrue(
            any(p.reading_id == "K1" and p.status == ORG_MISMATCH for p in result_swap.pending)
        )

        # 更换参考带：写一份更严的带子并通过工单引用。
        strict_path = self.tmpdir / "lab/strict.json"
        strict = {"class": "L",
                  "A": {"target": 100, "tolerance": 0},
                  "B": {"target": 104, "tolerance": 0}}
        _write_json(strict_path, strict)
        rebanded = replace(escrow_order_obj, tape_path_override=str(strict_path))
        result_tape = run_order(rebanded, inputs, bundle)
        # 阈值 0 时误差 0 仍达标，报告保留；再把 A 目标改成 101 即超阈。
        self.assertEqual(len(result_tape.reports), 1)
        strict["A"]["target"] = 101
        _write_json(strict_path, strict)
        result_tape2 = run_order(rebanded, inputs, bundle)
        self.assertEqual(
            next(p for p in result_tape2.pending if p.reading_id == "K1").status,
            THRESHOLD_EXCEEDED,
        )

    def test_full_shift_runs_both_routes_from_orders(self):
        inputs = self._inputs()
        orders = load_orders(self.tmpdir / "lab/service_orders.json")
        escrow_order_obj = next(o for o in orders if o.service == ROUTE_ESCROW)
        bundle = inputs.authority.issue_escrow(
            list(escrow_order_obj.holders), escrow_order_obj.window
        )
        key = (tuple(escrow_order_obj.window.as_pair()), tuple(escrow_order_obj.holders))
        results = run_shift(orders, inputs, {key: bundle})
        self.assertEqual([r.service for r in results],
                         ["shift_offline", "checked_each_reading"])
        self.assertEqual(len(results[0].reports), 1)
        self.assertEqual(results[1].reports, ())


if __name__ == "__main__":
    unittest.main()
