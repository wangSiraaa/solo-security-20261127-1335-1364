"""污染影响核算的自检（stdlib only；与主项目同一套测试运行器）。

覆盖题目要求的完整组：

* 基线：甲、乙停；丙（旁路）、丁（清洁后）在有效课程委托下可交；
* 告示位置改旁路 / 来源换另一轮：隔离范围随实际证明改变；
* 去掉丁之前的真实清洁回执：丁也暂缓；“待清洁”不切断；
* 坏签名 / 越权拒收，旁路缺凭单 -> 依据不足，fail-closed；
* 名义线路标签与探头编号不能决定路由，只认真实转运事实；
* 版本边界与协调签收；段架构信号过站未确认时不放旧料；
* 工坊：同轮安全领用、拒领挂起袋、保管交接“尚待发回”、不假装收回。
"""

from __future__ import annotations

from hopperline.central import ImpactDesk
from hopperline.derive import (
    cleaning_windows,
    derive_all,
    notice_window,
    route_of,
)
from hopperline.model import (
    BYPASS,
    HOPPER,
    LAB,
    LINE_BING,
    LINE_JIA,
    Route,
    Verdict,
    hopper_pass,
    transfer,
)
from hopperline.scenarios import (
    BAGS,
    MATERIALS,
    ROUND,
    SEGMENTS,
    WorldBuilder,
    bad_facts_world,
    baseline_world,
    clean_receipt_removed,
    notice_moved_to_bypass,
    notice_other_round,
    run_central,
    run_segmented,
)
from hopperline.workshop import CourseRequest, Workshop


# ---------------------------------------------------------------------------
# 帮助函数
# ---------------------------------------------------------------------------

def _central_verdicts(world):
    desk = run_central(world)
    return {b: v.verdict for b, v in desk.current.derivation.verdicts.items()}, desk


def _segment_verdicts(world, **kw):
    _, verdicts = run_segmented(world, **kw)
    return verdicts


def _assert_architectures_agree(world):
    vc, _ = _central_verdicts(world)
    vs = _segment_verdicts(world)
    assert vc == vs, f"两架构裁决不一致: {vc} vs {vs}"
    return vc


# ---------------------------------------------------------------------------
# 1. 基线
# ---------------------------------------------------------------------------

def test_baseline_affected_and_clear():
    world = baseline_world()
    verdicts = _assert_architectures_agree(world)
    assert verdicts["甲"] == Verdict.AFFECTED
    assert verdicts["乙"] == Verdict.AFFECTED      # 同斗同窗的别袋被连带
    assert verdicts["丙"] == Verdict.CLEAR         # 物理旁路凭单
    assert verdicts["丁"] == Verdict.CLEAR         # 真实清洁之后


def test_baseline_evidence_is_checkable():
    world = baseline_world()
    desk = run_central(world)
    d = desk.current.derivation
    jia = d.verdicts["甲"]
    assert jia.blocking_notice == "N-甲"
    assert jia.route == Route.HOPPER
    assert jia.evidence and all(isinstance(s, int) for s in jia.evidence)
    bing = d.verdicts["丙"]
    assert bing.route == Route.BYPASS and bing.voucher == "V-丙"
    ding = d.verdicts["丁"]
    assert ding.clean_receipt_seq is not None     # 清洁回执切断依据可查


def test_baseline_all_four_have_arrivals():
    world = baseline_world()
    ledger = world.ledger()
    arrivals = [f for f in ledger.facts if f.kind == "arrival"]
    assert {f.payload["bag_id"] for f in arrivals} == set(BAGS)


# ---------------------------------------------------------------------------
# 2. 告示位置 / 来源变更：隔离范围随实际证明改变
# ---------------------------------------------------------------------------

def test_notice_moved_to_bypass_clears_hopper_bags():
    world = notice_moved_to_bypass()
    verdicts = _assert_architectures_agree(world)
    assert all(v == Verdict.CLEAR for v in verdicts.values())


def test_notice_other_round_does_not_spread():
    world = notice_other_round()
    verdicts = _assert_architectures_agree(world)
    assert all(v == Verdict.CLEAR for v in verdicts.values())


def test_restore_notice_after_round_change_reaffects():
    # 换轮告示 -> 无影响；恢复本轮告示 -> 甲、乙重新受影响
    other = notice_other_round()
    assert all(v == Verdict.CLEAR for v in _segment_verdicts(other).values())
    base = baseline_world()
    verdicts = _assert_architectures_agree(base)
    assert {b for b, v in verdicts.items() if v == Verdict.AFFECTED} == {"甲", "乙"}


# ---------------------------------------------------------------------------
# 3. 清洁窗：真实回执切断，待清洁不切断
# ---------------------------------------------------------------------------

def test_pending_clean_does_not_cut_window():
    world = clean_receipt_removed()
    wins = cleaning_windows(world.ledger())
    assert wins.receipt_seqs == ()
    assert wins.pending_seqs                 # 待清洁登记确实存在
    verdicts = _assert_architectures_agree(world)
    assert verdicts["丁"] == Verdict.AFFECTED  # 没有真实回执，丁也暂缓
    assert verdicts["甲"] == Verdict.AFFECTED
    assert verdicts["乙"] == Verdict.AFFECTED
    assert verdicts["丙"] == Verdict.CLEAR


def test_real_receipt_separates_batches():
    world = baseline_world()
    wins = cleaning_windows(world.ledger())
    ledger = world.ledger()
    jia_pass = route_of(ledger, "甲")
    ding_pass = route_of(ledger, "丁")
    assert wins.window_of(jia_pass.at_seq) != wins.window_of(ding_pass.at_seq)


def test_notice_window_uses_trigger_bag_not_registration_seq():
    # 告示事后补登（seq 最大），生效窗仍取触发袋甲的过斗窗
    world = baseline_world()
    ledger = world.ledger()
    wins = cleaning_windows(ledger)
    from hopperline.derive import notices

    nview = notices(ledger)[0]
    nwin = notice_window(ledger, wins, nview)
    jiawin = wins.window_of(route_of(ledger, "甲").at_seq)
    assert nwin == jiawin == 0


# ---------------------------------------------------------------------------
# 4. 坏事实：拒收与依据不足
# ---------------------------------------------------------------------------

def test_forged_and_overreaching_envelopes_rejected():
    world, bad = bad_facts_world()
    ledger = world.ledger()
    assert len(ledger.rejected) == 2
    rejected_kinds = {(e.signer, e.payload["kind"]) for e in ledger.rejected}
    assert ("HOPPER", "hopper_pass") in rejected_kinds       # 伪造
    assert ("WORKSHOP", "hopper_pass") in rejected_kinds     # 越权
    # 被拒收的袋 戊、己 不进入任何裁决袋集合
    assert set(world.bag_ids) == set(BAGS)


def test_missing_bypass_voucher_is_unresolved():
    world, _ = bad_facts_world()
    verdicts = _assert_architectures_agree(world)
    assert verdicts["丙"] == Verdict.UNRESOLVED
    desk = run_central(world)
    assert desk.current.derivation.verdicts["丙"].reasons


# ---------------------------------------------------------------------------
# 5. 名义线路 / 探头编号不能决定路由
# ---------------------------------------------------------------------------

def test_nominal_line_label_cannot_overrule_actual_route():
    # 一只名义上挂丙线（丙有旁道）的袋，实际由料斗签名过斗 -> 必须按过斗算
    b = WorldBuilder()
    b.hopper("X", nominal_line=LINE_BING)   # 名义丙线，实际过料斗
    b.pending_clean()
    b.clean()
    b.arrivals(order=("X",))
    b.lab_notice("N-X", "X", HOPPER)
    world = b.world()
    ledger = world.ledger()
    re = route_of(ledger, "X")
    assert re.route == Route.HOPPER and re.nominal_line == LINE_BING
    desk = ImpactDesk(world.book, world.book.key_of(LAB), list(world.bag_ids))
    for env in world.envelopes:
        desk.ingest(env)
    verdicts = {k: v.verdict for k, v in desk.current.derivation.verdicts.items()}
    mesh, seg_verdicts = run_segmented(world)
    assert verdicts == seg_verdicts
    assert verdicts["X"] == Verdict.AFFECTED


def test_probe_id_never_drives_route():
    # transfer 载荷可携带任意探头编号，但路由只由 hopper/bypass 事实决定
    b = WorldBuilder()
    # 先放一条带探头编号的段内转运（名义指向旁路），再放真实过斗事实
    b.envelopes.append(
        b.book.sign("SEG_YI", transfer("P", b._next(), "LINE_YI", "SRC", HOPPER,
                                       ROUND, probe_id="PROBE-999"))
    )
    b.hopper("P", LINE_JIA)
    b.arrivals(order=("P",))
    b.lab_notice("N-P", "P", HOPPER)
    world = b.world()
    re = route_of(world.ledger(), "P")
    assert re.route == Route.HOPPER
    # 只有 transfer、没有任何过斗/旁路事实 -> UNKNOWN
    b2 = WorldBuilder()
    b2.envelopes.append(
        b2.book.sign("SEG_YI", transfer("Q", b2._next(), "LINE_YI", "SRC", HOPPER,
                                        ROUND, probe_id="PROBE-1"))
    )
    b2.arrivals(order=("Q",))
    b2.lab_notice("N-Q", "Q", HOPPER)
    assert route_of(b2.world().ledger(), "Q").route == Route.UNKNOWN


# ---------------------------------------------------------------------------
# 6. 版本边界与协调签收
# ---------------------------------------------------------------------------

def test_versions_are_immutable_and_content_addressed():
    world = baseline_world()
    desk = ImpactDesk(world.book, world.book.key_of(LAB), list(world.bag_ids))
    hashes = []
    for env in world.envelopes:
        desk.ingest(env)
        hashes.append(desk.current.content_hash)
    assert len(desk.versions) == len(world.envelopes)
    assert len(set(hashes)) == len(hashes)          # 每次事实变化产生新哈希
    # 旧版本哈希保持不变
    assert desk.versions[0].content_hash == hashes[0]
    assert desk.current.derivation.affected == ("乙", "甲") or \
        set(desk.current.derivation.affected) == {"甲", "乙"}


def test_signoff_bound_to_version_and_fail_closed_release():
    world = baseline_world()
    desk = run_central(world)
    hold = desk.sign_off("WORKSHOP", "甲", "hold")
    assert hold.accepted and desk.verify_signoff(hold)
    release = desk.sign_off("WORKSHOP", "甲", "release")
    assert not release.accepted                     # 受影响袋不放行
    ok_release = desk.sign_off("WORKSHOP", "丁", "release")
    assert ok_release.accepted


def test_notice_version_override_rederives_scope():
    # 同一事实账本内做告示修订：把生效告示版本换成“位置在旁路”的修订单
    # -> 料斗侧停用范围消失，全部 CLEAR，且产生新版本。
    world = baseline_world()
    desk = run_central(world)
    n_before = len(desk.versions)
    moved = desk.book.sign(
        LAB,
        dict(desk.ledger.facts[-1].env.payload, location=BYPASS, notice_id="N-甲-REV1"),
    )
    desk.set_notice_version([moved])
    assert len(desk.versions) == n_before + 1
    assert all(v.verdict == Verdict.CLEAR for v in
               desk.current.derivation.verdicts.values())
    # 恢复原告示版本 -> 甲、乙重新受影响（隔离范围随实际证明改变）
    original = desk.ledger.by_kind("contamination_notice")[0].env
    desk.set_notice_version([original])
    assert set(desk.current.derivation.affected) == {"甲", "乙"}


# ---------------------------------------------------------------------------
# 7. 段架构 fail-closed
# ---------------------------------------------------------------------------

def test_segmented_unconfirmed_handoff_blocks_release():
    world = baseline_world()
    mesh, verdicts = run_segmented(world, corrupt_scope=True)
    assert mesh.unconfirmed_handoffs                # 过站信号未确认留痕
    # 停用范围内的袋绝不被放行
    for bag in ("甲", "乙"):
        assert verdicts[bag] in (Verdict.AFFECTED, Verdict.UNRESOLVED)
    # 旁路凭单仍然终止传播
    assert verdicts["丙"] == Verdict.CLEAR


def test_segment_evidence_chain_includes_clean_and_pending():
    world = clean_receipt_removed()
    mesh, _ = run_segmented(world)
    chain = mesh.evidence_chain("丁")
    assert chain[HOPPER]["clean_cuts"] == []
    assert chain[HOPPER]["pending_only"]            # 只有待清洁
    chain_bing = mesh.evidence_chain("丙")
    assert chain_bing[HOPPER]["bypass_voucher"] == "V-丙"


# ---------------------------------------------------------------------------
# 8. 工坊：领用、拒领、保管交接
# ---------------------------------------------------------------------------

def _open_workshop(world):
    desk = run_central(world)
    d = desk.current.derivation
    ws = Workshop()
    for bag in world.bag_ids:
        ws.record_arrival(bag, ROUND, world.materials[bag])
        v = d.verdicts[bag]
        ws.consume(bag, v.verdict, d.version, v.blocking_notice)
    return desk, ws, d


def test_safe_same_round_claim_succeeds():
    world = baseline_world()
    _, ws, _ = _open_workshop(world)
    # 丁：清洁后 CLEAR，同轮、材料匹配、有效委托 -> 一笔可安全领用的新申请
    req = CourseRequest("REQ-DING", ROUND, MATERIALS["丁"], 1,
                        valid=True, material_of_bag=MATERIALS["丁"])
    assert ws.claim("丁", req).state == "released"
    # 丙：旁路 CLEAR，第二笔同轮安全领用
    assert ws.claim("丙", CourseRequest("REQ-BING", ROUND, MATERIALS["丙"], 1)).state == "released"


def test_affected_bag_claim_refused_and_not_faked_returned():
    world = baseline_world()
    _, ws, _ = _open_workshop(world)
    entry = ws.claim("甲", CourseRequest("REQ-JIA", ROUND, MATERIALS["甲"], 1))
    assert entry.state == "held"                    # 没有被记成 released
    # 未真正实物发回前，状态保持挂起；不能假装收回
    assert ws.entries["甲"].state == "held"


def test_invalid_delegations_rejected():
    world = baseline_world()
    _, ws, _ = _open_workshop(world)
    assert ws.claim("丙", CourseRequest("R", ROUND, MATERIALS["丙"], 1, valid=False)).state == "releasable"
    assert ws.claim("丙", CourseRequest("R", "R2", MATERIALS["丙"], 1)).state == "releasable"
    assert ws.claim("丙", CourseRequest("R", ROUND, "其它材料", 1)).state == "releasable"


def test_custodian_handover_lists_unrecovered():
    world = baseline_world()
    desk, ws, d = _open_workshop(world)
    ws.claim("丁", CourseRequest("REQ-DING", ROUND, MATERIALS["丁"], 1))
    ws.claim("丙", CourseRequest("REQ-BING", ROUND, MATERIALS["丙"], 1))
    vmap = {b: v.verdict for b, v in d.verdicts.items()}
    rmap = {b: v.route for b, v in d.verdicts.items()}
    hov = ws.handover_query("保管员-李", "N-甲", vmap, rmap)
    # 未回收 = 受影响挂起 + 依据不足；绝不假装已收回
    assert hov["unrecovered"] == ["甲", "乙"]
    assert hov["affected_held"] == ["甲", "乙"]
    assert hov["insufficient_grounds"] == []
    # “确定没过料斗”只含真旁路丙；清洁后可交的丁单独成组
    assert hov["bypass_confirmed"] == ["丙"]
    assert hov["hopper_clean_cleared"] == ["丁"]
    assert ws.custodian_sessions == (("保管员-李", "N-甲"),)
    # 实物真正发回后才可销账
    assert ws.mark_returned("甲").state == "returned"


def test_custodian_handover_marks_insufficient_grounds():
    # 退化世界里丙旁路缺凭单（UNRESOLVED）：进入“依据不足·尚待发回”，
    # 与受影响挂起袋并列在未回收清单，但单独可辨。
    world, _ = bad_facts_world()
    desk = run_central(world)
    d = desk.current.derivation
    ws = Workshop()
    for bag in world.bag_ids:
        ws.record_arrival(bag, ROUND, world.materials.get(bag, "陶土"))
        v = d.verdicts[bag]
        ws.consume(bag, v.verdict, d.version, v.blocking_notice)
    vmap = {b: v.verdict for b, v in d.verdicts.items()}
    rmap = {b: v.route for b, v in d.verdicts.items()}
    hov = ws.handover_query("保管员-王", "N-甲", vmap, rmap)
    assert hov["insufficient_grounds"] == ["丙"]
    assert set(hov["affected_held"]) == {"甲", "乙", "丁"}
    assert set(hov["unrecovered"]) == {"甲", "乙", "丙", "丁"}
    assert hov["bypass_confirmed"] == []   # 凭单不完整，不得认作“没过料斗”


def test_arrival_order_preserved():
    world = baseline_world()
    _, ws, _ = _open_workshop(world)
    assert ws.arrival_order() == BAGS


def test_architectures_agree_on_randomized_worlds():
    # 随机混合：随机路由（过斗/旁路/无事实/缺凭单）、随机清洁与待清洁、
    # 随机告示位置与轮次；两套架构对每个世界必须逐袋一致。
    import random

    from hopperline.model import LINE_YI
    from hopperline.scenarios import WorldBuilder

    rng = random.Random(20261129)
    for _ in range(60):
        b = WorldBuilder()
        bags = ["甲", "乙", "丙", "丁", "戊"]
        present = []
        for x in bags:
            roll = rng.random()
            if roll < 0.25:
                continue  # 不给任何路由事实 -> UNKNOWN
            present.append(x)
            if rng.random() < 0.5:
                b.bypass(x, voucher=None if rng.random() < 0.2 else f"V-{x}")
            else:
                b.hopper(x, rng.choice([LINE_JIA, LINE_YI, LINE_BING]))
            if rng.random() < 0.4:
                b.pending_clean()
            if rng.random() < 0.4:
                b.clean()
        b.arrivals(order=tuple(present) or ("甲",))
        b.lab_notice("N", rng.choice(bags), rng.choice([HOPPER, BYPASS]),
                     round_id=rng.choice(["R1", "R2"]))
        world = b.world()
        desk = run_central(world)
        _, seg = run_segmented(world)
        cen = {k: v.verdict for k, v in desk.current.derivation.verdicts.items()}
        assert cen == seg
