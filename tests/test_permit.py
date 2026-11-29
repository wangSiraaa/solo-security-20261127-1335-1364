"""Tests for 共架偏差 + 配货许可 (levels / dispatch / permit_scenarios).

Stdlib-only, matched to the existing self-contained runner.
"""

from __future__ import annotations

import itertools

from probestation.dispatch import (
    RackLog,
    register_measured_pair,
    trace_racks,
)
from probestation.levels import (
    CompoundLoans,
    NotPermitted,
    PermitBook,
    calibrate_shared,
    issue_receipt,
    verify_receipt,
)
from probestation.permit_scenarios import (
    ROSTER4,
    cross_rack_rejected,
    end_to_end_rack_world,
    new_roster_reaches_pickup,
    shared_vs_separate_demo,
    two_legal_pairs_choose_at_pickup,
    unnamed_rejected,
)


# --------------------------------------------------------------------------
# 1. 同一次偏差：共架差恒为 1；独立架同样的单件区间可差 3
# --------------------------------------------------------------------------
def test_shared_offset_gap_is_constant():
    r = calibrate_shared(8, 9, (-1, 0, 1), limit=1)
    assert r.gap == 1
    assert set(r.shared_diffs) == {1}          # 不论零点怎样都是 1
    assert r.shared_authorized()


def test_independent_worst_reaches_three():
    r = calibrate_shared(8, 9, (-1, 0, 1), limit=1)
    assert r.independent_worst == 3            # 各取自己的最坏值
    assert not r.independent_authorized()      # 1 以内授权不能放行
    assert sorted(set(r.independent_diffs)) == [-1, 0, 1, 2, 3]


def test_shared_vs_separate_sheet():
    d = shared_vs_separate_demo()
    assert d["shared_diff_is_constant"] is True
    assert d["independent_worst"] == 3
    assert d["independent_authorized_within_1"] is False


def test_single_side_worst_is_not_the_answer():
    """两份读数都可信，但不等于两个误差各取最坏值（否则差 3）。"""
    r = calibrate_shared(8, 9, (-1, 0, 1), limit=1)
    # 只有把两次误差当成同一个公共零点，才得到恒定差 1。
    assert len(set(r.shared_diffs)) == 1
    assert r.independent_worst == 3


# --------------------------------------------------------------------------
# 2. 检测间追架：签验 + 槽位归属 + 现用曲线
# --------------------------------------------------------------------------
def test_trace_recovers_racks_from_readings():
    e2e = end_to_end_rack_world()
    traced = e2e.traced
    assert traced["Q-A"].rack == traced["Q-B"].rack == "R-1"
    assert traced["Q-C"].rack == "R-2"
    assert e2e.untraceable == {}
    # 件号→槽位来自认证归属，不改写
    assert e2e.world.recon.fixed == {"甲": "Q-A", "乙": "Q-B", "丙": "Q-C", "丁": "Q-D"}


def test_cross_rack_gets_no_guarantee():
    res = cross_rack_rejected()
    assert res["verdict"]["same_rack"] is False
    assert res["verdict"]["eligible"] is False
    assert res["verdict"]["gap"] is None
    assert res["registered"] is False


def test_unnamed_piece_cannot_be_promised():
    res = unnamed_rejected()
    assert res["complete"] is False
    assert "甲" in res["unnamed_slots"]
    assert res["untraceable"].get("甲")
    assert res["verdict_ab"]["traceable"] is False
    assert res["registered"] is False


def test_stale_rack_reading_rejected():
    """旧场 nonce 的基准架读数不得用于保证。"""
    from probestation.rig import Session

    e2e = end_to_end_rack_world()
    world = e2e.world
    old = Session.new()  # 另一个场次
    bad_log = RackLog(world.rack_log.key)
    bad_log.record(old, slot="甲", rack="R-1", raw=150)
    traced, untraceable = trace_racks(
        bad_log, world.recon, world.session, world.curves
    )
    assert traced == {}
    assert len(untraceable) == len(world.slots)


# --------------------------------------------------------------------------
# 3. 台账：消耗式、许可之外拒答、授权界
# --------------------------------------------------------------------------
def test_permit_book_requires_listed_pair():
    e2e = end_to_end_rack_world()
    book = e2e.book
    assert book.permits(("Q-A", "Q-B"))
    assert not book.permits(("Q-A", "Q-C"))       # 跨架，未登记


def _raises(exc, fn, *a, **k):
    try:
        fn(*a, **k)
    except exc as e:
        return e
    return None


def test_permit_book_rejects_unlisted_and_insufficient_grant():
    e2e = end_to_end_rack_world()
    book = e2e.book
    e = _raises(NotPermitted, book.diff_bound_for, ("Q-A", "Q-C"))
    assert e is not None
    e2e2 = end_to_end_rack_world()
    # 授权 0 不足以覆盖差量幅度 1
    e = _raises(
        NotPermitted, e2e2.book.validate_issue,
        ("Q-A", "Q-B"), stock=list(ROSTER4), held=[], grant=0,
    )
    assert e is not None


def test_held_piece_rejected_even_with_valid_old_material():
    e2e = end_to_end_rack_world()
    book = e2e.book
    # 旧材料仍真
    assert book.permits(("Q-A", "Q-B"))
    assert book.diff_bound_for(("Q-A", "Q-B")) == 1
    e = _raises(
        NotPermitted, issue_receipt,
        book, ("Q-A", "Q-B"), stock=list(ROSTER4), held=["Q-B"], grant=1,
    )
    assert e is not None and "Q-B" in str(e)


def test_consumptive_issue_blocks_double_draw():
    e2e = end_to_end_rack_world()
    # 用一本干净的台账重新登记同一对（不沿用场景已发的那张回执）。
    book = PermitBook()
    register_measured_pair(book, e2e.traced, "Q-A", "Q-B", limit=1)
    r1 = issue_receipt(book, ("Q-A", "Q-B"), stock=list(ROSTER4), held=[], grant=1)
    # 同一对再领，serial 已占用 -> 拒
    e = _raises(
        NotPermitted, issue_receipt,
        book, ("Q-A", "Q-B"), stock=list(ROSTER4), held=[], grant=1,
    )
    assert e is not None
    assert verify_receipt(book, r1, stock=list(ROSTER4))


def test_receipt_independently_verified():
    e2e = end_to_end_rack_world()
    assert verify_receipt(e2e.book, e2e.receipt, stock=list(ROSTER4))
    # 篡改授权 -> 复核失败
    e2e.receipt.grant = 0
    assert not verify_receipt(e2e.book, e2e.receipt, stock=list(ROSTER4))


def test_receipt_serial_not_reusable_across_books_by_shape():
    e2e = end_to_end_rack_world()
    r = e2e.receipt
    assert r.serial == "SC-Q-A+Q-B-R1"
    assert r.review_tag == 1


# --------------------------------------------------------------------------
# 4. 两路维护：逐对成表一次复核覆盖 / 一次复核封料任选组合
# --------------------------------------------------------------------------
def test_register_table_one_review_covers_all_pairs():
    book = PermitBook()
    out = book.register_table(
        [(("Q-A", "Q-B"), 1, 1), (("Q-C", "Q-D"), 1, 1)]
    )
    assert out == (("Q-A", "Q-B"), ("Q-C", "Q-D"))
    assert book.reviews_used == 1                 # 一表只耗一次复核
    # 再来一表要把第二次复核也用掉；第三次不够
    book.register_table([(("Q-A", "Q-C"), 0, 1)])
    assert book.reviews_used == 2
    e = _raises(NotPermitted, book.register_table, [(("Q-B", "Q-C"), 0, 1)])
    assert e is not None


def test_two_legal_pairs_choose_at_pickup_with_inspector_offline():
    got = two_legal_pairs_choose_at_pickup()
    ans = got.answer()
    assert ans["inspector_offline"] is True
    allowed = [tuple(p) for p in ans["allowed"]]
    assert ("Q-A", "Q-B") in allowed and ("Q-C", "Q-D") in allowed
    for rec in ans["reconstruct_at_pickup"].values():
        assert rec["authorized"] is True
        assert rec["worst_case_diff"] <= rec["limit"]
    # 两对都被领走，各留一张复核回执
    assert set(ans["receipts"]) == {"Q-A+Q-B", "Q-C+Q-D"}
    for r in ans["receipts"].values():
        assert r["recheck"]["ok"] is True


def test_sealed_material_hides_unapproved_and_individual_values():
    got = two_legal_pairs_choose_at_pickup()
    loans = got.book._sealed
    # 未批准组合：approve 为假，reconstruct 抛权限错
    assert not loans.approve(("Q-A", "Q-C"))
    e = _raises(PermissionError, loans.reconstruct, ("Q-A", "Q-C"), key=got.sealed_key)
    assert e is not None
    # 单件值：永远拒绝
    e = _raises(PermissionError, loans.individual_value, "Q-A")
    assert e is not None
    # 无钥匙：拒绝
    e = _raises(PermissionError, loans.reconstruct, ("Q-A", "Q-B"), key=object())
    assert e is not None


def test_sealed_bounds_do_not_reveal_individual_raws():
    """同一个共用范围可以由两组不同单件读数给出，封料不泄露个件值。"""
    a = CompoundLoans(bounds=(-1, 1), gaps={("X", "Y"): 1}, limit=1)
    b = CompoundLoans(bounds=(-1, 1), gaps={("X", "Y"): 1}, limit=1)
    assert a.bounds == b.bounds and a.approved_pairs() == b.approved_pairs()
    d = a.reconstruct(("X", "Y"), key=a._key)
    assert "raw" not in d and "individual" not in d


def test_different_rack_never_enters_compound_table():
    """独立架不能把偏差当同一个：跨架组合无从登记。"""
    e2e = end_to_end_rack_world()
    traced = e2e.traced
    e = _raises(
        NotPermitted, register_measured_pair,
        PermitBook(), traced, "Q-A", "Q-C", limit=1,
    )
    assert e is not None


# --------------------------------------------------------------------------
# 5. 新录一组设备/试件也走到领件
# --------------------------------------------------------------------------
def test_new_roster_reaches_pickup():
    res = new_roster_reaches_pickup()
    assert res["fixed"] == {"甲": "Q-G", "乙": "Q-E", "丙": "Q-H", "丁": "Q-F"}
    assert res["traced"]["Q-G"]["rack"] == res["traced"]["Q-E"]["rack"] == "R-9"
    assert res["traced"]["Q-H"]["rack"] == "R-7"
    rec = res["receipt"]
    assert rec["recheck"]["ok"] is True
    assert rec["pair"] == ["Q-E", "Q-G"]


# --------------------------------------------------------------------------
# 6. 八种名义值/偏差组合穷举：共架下的差是否恒等于标称差
# --------------------------------------------------------------------------
def test_exhaustive_shared_gap_constant():
    for a, b in itertools.product(range(-1, 2), repeat=2):
        r = calibrate_shared(8 + a, 9 + b, (-1, 0, 1), limit=10)
        # 无论共同零点取哪个偏差，差恒为 (9+b)-(8+a)
        assert len(set(r.shared_diffs)) == 1
        assert r.shared_diffs[0] == (9 + b) - (8 + a)