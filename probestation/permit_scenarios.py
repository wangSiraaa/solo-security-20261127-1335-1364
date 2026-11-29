"""演练装配：把探头认证站与“共架偏差 + 配货许可”接成端到端场景。

每个函数都是一张可复核的“答案单”：

* ``shared_vs_separate_demo`` —— 同一个 8/9、同一组 −1/0/1 偏差，
  共架量差恒为 1；改成两个独立架，同样的单件区间可拉出 3。
* ``end_to_end_rack_world`` —— 用一台 4 探头认证站跑一轮，从签验读数 +
  槽位归属 + 现用曲线追出每件用到的基准架，核定量差条件，登记许可，
  再由柜员用真实存货交割并留回执。
* ``two_legal_pairs_choose_at_pickup`` —— 同一轮登记两对合法组合；检测间
  到领取时已离线，订货人用封下的料任选其一都能重建保证。
* ``new_roster_reaches_pickup`` —— 新录一组设备/试件走完整流程到领件。
* ``cross_rack_rejected`` / ``held_piece_rejected`` / ``unnamed_rejected``
  —— 三种“不能出货”的可核拒绝。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Mapping, Sequence, Tuple

from .calibrate import CalibrationCurve
from .dispatch import (
    PairVerdict,
    RackLog,
    TracedPiece,
    assess_pair,
    register_measured_pair,
    trace_racks,
)
from .entities import ProbeRegistry
from .levels import (
    CompoundLoans,
    NotPermitted,
    PermitBook,
    Receipt,
    SealedKey,
    calibrate_shared,
    issue_receipt,
)
from .plan import schedule_from_codewords
from .reconstruct import reconstruct
from .rig import Rig, SamplingLog, Session

# 平衡 4 探头码：唯一列 → 每槽可被直接认出（3 拍 < 4 支，仍少于逐个叫号）。
ROSTER4 = ("Q-A", "Q-B", "Q-C", "Q-D")
CODEWORDS4: Dict[str, str] = {"Q-A": "100", "Q-B": "010", "Q-C": "001", "Q-D": "111"}
SLOTS4 = ("甲", "乙", "丙", "丁")


def make_curves(probe_ids: Sequence[str], revision: str = "cal-live") -> Dict[str, CalibrationCurve]:
    """给任意名册各建一条互不相同的分段曲线（模拟检测间现用曲线）。"""
    curves: Dict[str, CalibrationCurve] = {}
    for i, pid in enumerate(probe_ids):
        base = float(i + 1)
        curves[pid] = CalibrationCurve(pid, [(0, 0.0), (100, base), (300, base * 3)], revision)
    return curves


# --------------------------------------------------------------------------
# 1. 共架 vs 独立架：小整数答案单
# --------------------------------------------------------------------------
def shared_vs_separate_demo() -> Dict[str, object]:
    """甲=8、乙=9，各自偏差 ∈ {-1,0,1}；固定柜面条件对比共架/独立。"""
    shared = calibrate_shared(8, 9, (-1, 0, 1), limit=1)
    return {
        "shared": shared.as_dict(),
        "shared_diff_is_constant": len(set(shared.shared_diffs)) == 1,
        "independent_worst": shared.independent_worst,
        "independent_authorized_within_1": shared.independent_authorized(),
    }


# --------------------------------------------------------------------------
# 通用：跑一台认证站，产出重建 + 签验读数
# --------------------------------------------------------------------------
@dataclass
class RackWorld:
    registry: ProbeRegistry
    rig: Rig
    session: Session
    log: SamplingLog
    recon: object
    rack_log: RackLog
    curves: Dict[str, CalibrationCurve]
    slots: Tuple[str, ...]

    def traced(self):
        return trace_racks(self.rack_log, self.recon, self.session, self.curves)


def _run_station(
    roster: Sequence[str],
    slots: Sequence[str],
    insertion: Mapping[str, str],
    rack_map: Mapping[str, str],
    raws: Mapping[str, int],
    codewords: Mapping[str, str],
    exercise: str,
    curves: Mapping[str, CalibrationCurve],
    rack_key: bytes,
    suppress_receipts: Sequence[str] = (),
) -> RackWorld:
    reg = ProbeRegistry(tuple(roster))
    reg.start_exercise(exercise)
    rig = Rig(reg, tuple(slots))
    rig.insert(dict(insertion))
    bench = rig.make_bench()
    session = Session.new()
    beats, _width = schedule_from_codewords(dict(codewords))
    log = SamplingLog()
    for b, call in beats:
        log.add(bench.record_beat(b, call, session, suppress_receipts=suppress_receipts))
    vlog = log.verify(session, reg, bench.sign_key())
    recon = reconstruct(vlog.beats, reg.probe_ids, tuple(slots), vlog.authenticated)

    rack_log = RackLog(rack_key)
    for slot in slots:
        rack_log.record(session, slot=slot, rack=rack_map[slot], raw=raws[slot])
    return RackWorld(reg, rig, session, log, recon, rack_log, dict(curves), tuple(slots))


# --------------------------------------------------------------------------
# 2. 端到端：追架 → 核差 → 登记 → 交割
# --------------------------------------------------------------------------
@dataclass
class EndToEnd:
    world: RackWorld
    traced: Dict[str, TracedPiece]
    untraceable: Dict[str, str]
    verdict_ab: PairVerdict
    book: PermitBook
    receipt: Receipt

    def answer(self) -> dict:
        return {
            "fixed": dict(self.world.recon.fixed),
            "traced": {p: {"slot": t.slot, "rack": t.rack, "raw": t.raw} for p, t in self.traced.items()},
            "untraceable": dict(self.untraceable),
            "verdict_ab": self.verdict_ab.as_dict(),
            "allowed": [list(p) for p in self.book.allowed_pairs()],
            "receipt": self.receipt.as_dict(),
        }


def end_to_end_rack_world(
    insertion: Mapping[str, str] = None,
    limit: int = 1,
) -> EndToEnd:
    """甲、乙同在 R-1 架；丙在 R-2；丁在 R-1。只登记实测合格的共架对。"""
    insertion = insertion or dict(zip(SLOTS4, ROSTER4))  # 甲=Q-A, 乙=Q-B, ...
    rack_map = {"甲": "R-1", "乙": "R-1", "丙": "R-2", "丁": "R-1"}
    raws = {"甲": 150, "乙": 151, "丙": 200, "丁": 160}
    world = _run_station(
        ROSTER4, SLOTS4, insertion, rack_map, raws, CODEWORDS4,
        "EX-RACK", make_curves(ROSTER4), b"rack-key-demo",
    )
    traced, untraceable = world.traced()

    book = PermitBook()
    a, b = insertion["甲"], insertion["乙"]
    register_measured_pair(book, traced, a, b, limit=limit)
    receipt = issue_receipt(book, (a, b), stock=list(ROSTER4), held=[], grant=limit)
    return EndToEnd(
        world, traced, untraceable,
        assess_pair(traced, a, b, limit=limit), book, receipt,
    )


# --------------------------------------------------------------------------
# 3. 同一轮两对合法组合；检测间已离线，订货人到领取时才选
# --------------------------------------------------------------------------
@dataclass
class TwoPairsAtPickup:
    world: RackWorld
    book: PermitBook
    sealed_key: SealedKey
    picks: Dict[str, Receipt]

    def answer(self) -> dict:
        return {
            "allowed": [list(p) for p in self.book.allowed_pairs()],
            "inspector_offline": True,
            "reconstruct_at_pickup": {
                k: self.book.sealed_check(tuple(k.split("+")), key=self.sealed_key)
                for k in self.picks
            },
            "receipts": {k: r.as_dict() for k, r in self.picks.items()},
        }


def two_legal_pairs_choose_at_pickup() -> TwoPairsAtPickup:
    """两对都在 R-1 共架、差都在界内；一次复核封料覆盖两对。

    检测间停机后，订货人可直到领取时再选一对；核定程序用封料按所选组合
    重建保证，且不因选另一对而需要检测间在线。
    """
    insertion = dict(zip(SLOTS4, ROSTER4))
    rack_map = {"甲": "R-1", "乙": "R-1", "丙": "R-1", "丁": "R-1"}
    raws = {"甲": 150, "乙": 151, "丙": 160, "丁": 161}
    world = _run_station(
        ROSTER4, SLOTS4, insertion, rack_map, raws, CODEWORDS4,
        "EX-TWO", make_curves(ROSTER4), b"rack-key-two",
    )
    traced, _un = world.traced()
    v_ab = assess_pair(traced, "Q-A", "Q-B", limit=1)
    v_cd = assess_pair(traced, "Q-C", "Q-D", limit=1)
    assert v_ab.eligible and v_cd.eligible

    loans = CompoundLoans(
        bounds=(-1, 1),
        gaps={("Q-A", "Q-B"): int(v_ab.gap), ("Q-C", "Q-D"): int(v_cd.gap)},
        limit=1,
    )
    book = PermitBook()
    book.register_compound(loans, reviews=1)
    key = book.sealed_key()

    picks: Dict[str, Receipt] = {}
    for pair in (("Q-A", "Q-B"), ("Q-C", "Q-D")):
        picks["+".join(pair)] = issue_receipt(
            book, pair, stock=list(ROSTER4), held=[], grant=1
        )
    return TwoPairsAtPickup(world, book, key, picks)


# --------------------------------------------------------------------------
# 4. 新录一组设备/试件也走到领件
# --------------------------------------------------------------------------
def new_roster_reaches_pickup() -> Dict[str, object]:
    """换一批探头身份（Q-E..Q-H）与新插入，走完整流程直到领件。"""
    roster = ("Q-E", "Q-F", "Q-G", "Q-H")
    cw = {"Q-E": "100", "Q-F": "010", "Q-G": "001", "Q-H": "111"}
    insertion = {"甲": "Q-G", "乙": "Q-E", "丙": "Q-H", "丁": "Q-F"}
    rack_map = {"甲": "R-9", "乙": "R-9", "丙": "R-7", "丁": "R-9"}
    raws = {"甲": 300, "乙": 301, "丙": 400, "丁": 310}
    world = _run_station(
        roster, SLOTS4, insertion, rack_map, raws, cw,
        "EX-NEW", make_curves(roster), b"rack-key-new",
    )
    traced, untraceable = world.traced()
    book = PermitBook()
    register_measured_pair(book, traced, "Q-G", "Q-E", limit=1)  # 甲/乙 同 R-9 差 1
    receipt = issue_receipt(book, ("Q-G", "Q-E"), stock=list(roster), held=[], grant=1)
    return {
        "fixed": dict(world.recon.fixed),
        "traced": {p: {"slot": t.slot, "rack": t.rack, "raw": t.raw} for p, t in traced.items()},
        "untraceable": dict(untraceable),
        "receipt": receipt.as_dict(),
    }


# --------------------------------------------------------------------------
# 5. 三种可核拒绝
# --------------------------------------------------------------------------
def cross_rack_rejected(limit: int = 1) -> Dict[str, object]:
    """丙(R-2) 与 甲(R-1) 不共架：即使量值差在界内，也不给保证。"""
    e2e = end_to_end_rack_world()
    traced = e2e.traced
    v = assess_pair(traced, "Q-A", "Q-C", limit=limit)
    book = PermitBook()
    try:
        register_measured_pair(book, traced, "Q-A", "Q-C", limit=limit)
        raised = None
    except NotPermitted as exc:
        raised = str(exc)
    return {"verdict": v.as_dict(), "registered": raised is None, "reason_at_register": raised}


def held_piece_rejected() -> Dict[str, object]:
    """乙先发给另一张柜面单：旧检测材料仍真，但这张单不能再领同一对。"""
    e2e = end_to_end_rack_world()
    book = e2e.book
    # 旧材料仍真：账簿仍许可这一对，且能给出差量界。
    still_permitted = book.permits(("Q-A", "Q-B"))
    still_bound = book.diff_bound_for(("Q-A", "Q-B"))
    # 乙已被另一张柜面单领走。
    try:
        issue_receipt(book, ("Q-A", "Q-B"), stock=list(ROSTER4), held=["Q-B"], grant=1)
        raised = None
    except NotPermitted as exc:
        raised = str(exc)
    return {
        "still_permitted": still_permitted,
        "still_bound": still_bound,
        "rejected": raised,
    }


def unnamed_rejected() -> Dict[str, object]:
    """认不回探头 / 无法确定共架的测量不得写成有保证。"""
    insertion = dict(zip(SLOTS4, ROSTER4))
    rack_map = {"甲": "R-1", "乙": "R-1", "丙": "R-1", "丁": "R-1"}
    raws = {"甲": 150, "乙": 151, "丙": 160, "丁": 161}
    world = _run_station(
        ROSTER4, SLOTS4, insertion, rack_map, raws, CODEWORDS4,
        "EX-UNNAMED", make_curves(ROSTER4), b"rack-key-un",
        suppress_receipts=("Q-A",),
    )
    traced, untraceable = world.traced()
    v = assess_pair(traced, "Q-A", "Q-B", limit=1)
    # 也试登记：认不回就不许登记。
    book = PermitBook()
    try:
        register_measured_pair(book, traced, "Q-A", "Q-B", limit=1)
        raised = None
    except NotPermitted as exc:
        raised = str(exc)
    return {
        "complete": world.recon.complete,
        "fixed": dict(world.recon.fixed),
        "unnamed_slots": list(world.recon.ambiguous),
        "untraceable": dict(untraceable),
        "verdict_ab": v.as_dict(),
        "registered": raised is None,
        "reason_at_register": raised,
    }
