"""保全链（custodychain）自检。

覆盖：实体身份模型、哈希链与签名、张瓶李戴、占柜、重开查验、两条证据路
线的挂起条件、普通换外套两路皆通、分装的静默改指拒收。stdlib only。
"""

from __future__ import annotations

from custodychain.crypto import mac
from custodychain.entities import Bottle, Probe, ProbeKit, Seal
from custodychain.events import (
    GENESIS,
    INTAKE,
    RELABEL,
    TRANSFER,
)
from custodychain.scenarios import (
    RACK1,
    RACK1_LEFT,
    RACK2,
    RACK2_RIGHT,
    ROOM,
    HOLDER,
    broken_ledger_segment_holds,
    build_world,
    commission,
    damaged_seal_holds,
    declared_subdivision,
    foreign_measurement_rejected,
    normal_order,
    occupied_cabinet_not_rewritten,
    relabel_survives_label_change,
    reopen_round,
    silent_retarget_after_subdivision_rejected,
)
from custodychain.stations import Commission
from custodychain.verify import verify_chain


# --------------------------------------------------------------------------
# 实体身份模型
# --------------------------------------------------------------------------
def test_bottle_identity_immutable_under_relabel():
    b = Bottle.create("b1", b"stuff", "old-label")
    fp = b.content_fp
    b.relabel("brand-new-label")
    assert b.jacket_label == "brand-new-label"
    assert b.bottle_id == "b1" and b.content_fp == fp  # 换外套不换内瓶
    assert set(b.identity()) == {"bottle_id", "content_fp"}


def test_same_probe_measures_two_bottles_distinct_records():
    p = Probe("probe-A")
    a = Bottle.create("a", b"mat-a")
    b = Bottle.create("b", b"mat-b")
    ra = p.measure(a, "n1", 1.0)
    rb = p.measure(b, "n1", 1.0)
    # 同探头、同读数，但绑定的内瓶指纹不同，记录不可互换。
    assert ra["probe_id"] == rb["probe_id"] == "probe-A"
    assert ra["content_fp"] != rb["content_fp"]
    kit = ProbeKit([p])
    assert kit.verify_measurement(ra, "n1", expected_fp=a.content_fp)
    assert not kit.verify_measurement(ra, "n1", expected_fp=b.content_fp)


def test_measurement_rejects_wrong_nonce_and_tamper():
    p = Probe("probe-A")
    a = Bottle.create("a", b"mat-a")
    rec = p.measure(a, "today", 1.0)
    assert p.verify_measurement(rec, "today")
    assert not p.verify_measurement(rec, "yesterday")  # 旧班 nonce
    forged = dict(rec)
    forged["reading"] = 9.9
    assert not p.verify_measurement(forged, "today")


# --------------------------------------------------------------------------
# 哈希链 / 签名
# --------------------------------------------------------------------------
def test_hash_chain_detects_tampering():
    world = build_world()
    b = Bottle.create("b1", b"mat", "L")
    seal = Seal("s1", b.content_fp)
    from custodychain.scenarios import _start_bottle
    ledger = _start_bottle(world, b, world.probe_a, 1.0, seal)
    ledger.log_transfer(
        nonce=world.nonce, bottle_id=b.bottle_id, content_fp=b.content_fp,
        jacket_label=b.jacket_label, sender=RACK1,
        sender_key=world.keys.key_of(RACK1), receiver=RACK2,
        receiver_key=world.keys.key_of(RACK2),
        from_location=RACK1_LEFT, to_location=RACK2_RIGHT, seal_id="s1",
    )
    assert ledger.verify_hash_chain() is None
    # 篡改中间事件：其自身哈希变化且下一条 prev_hash 对不上，链立即断裂。
    ledger.events[1].payload["to_location"] = "rack2/tampered"
    assert ledger.verify_hash_chain() is not None


def test_foreign_signature_rejected():
    world = build_world()
    b = Bottle.create("b1", b"mat", "L")
    seal = Seal("s1", b.content_fp)
    from custodychain.scenarios import _start_bottle
    ledger = _start_bottle(world, b, world.probe_a, 1.0, seal)
    ev = ledger.events[0]
    # 用一把未登记的钥匙伪造签名。
    ev.tag = mac(b"unknown-key", ev.signed_obj())
    verdict = verify_chain(ledger, world.keys, world.nonce, world.kit,
                           seal_lookup={"s1": seal})
    assert not verdict.base_ok
    assert any("签名不可验" in e for e in verdict.base_errors)


def test_stale_nonce_rejected():
    world = build_world()
    b = Bottle.create("b1", b"mat", "L")
    seal = Seal("s1", b.content_fp)
    from custodychain.scenarios import _start_bottle
    ledger = _start_bottle(world, b, world.probe_a, 1.0, seal)
    # 用上一班的 nonce 去验本会话的链。
    verdict = verify_chain(ledger, world.keys, "some-other-shift-nonce",
                           world.kit, seal_lookup={"s1": seal})
    assert not verdict.accepted
    assert any("nonce 不符" in e for e in verdict.reasons())


def test_body_tamper_breaks_event_id_even_on_genesis():
    """改链首事件的 body 也会被 event_id 复算发现（不依赖下一条链接）。"""
    world = build_world()
    b = Bottle.create("b1", b"mat", "L")
    seal = Seal("s1", b.content_fp)
    from custodychain.scenarios import _start_bottle
    ledger = _start_bottle(world, b, world.probe_a, 1.0, seal)
    assert ledger.verify_hash_chain() is None
    ledger.events[0].body["jacket_label"] = "FORGED-LABEL"
    assert ledger.verify_hash_chain() is not None
    # 同时签名也失效。
    verdict = verify_chain(ledger, world.keys, world.nonce, world.kit,
                           seal_lookup={"s1": seal})
    assert not verdict.base_ok


def test_probe_reuse_across_bottles_never_crosses_evidence():
    """同一支探头连续量两只瓶，两份记录各自绑定各自的内瓶，不能互换。"""
    world = build_world()
    a = Bottle.create("a", b"mat-a", "LA")
    b = Bottle.create("b", b"mat-b", "LB")
    ra = world.probe_a.measure(a, world.nonce, 1.0)
    rb = world.probe_a.measure(b, world.nonce, 1.0)
    assert ra["probe_id"] == rb["probe_id"]  # 确是同一支探头
    # 甲的记录对乙指纹验不过，反之亦然。
    assert not world.kit.verify_measurement(ra, world.nonce, expected_fp=b.content_fp)
    assert not world.kit.verify_measurement(rb, world.nonce, expected_fp=a.content_fp)
    assert world.kit.verify_measurement(ra, world.nonce, expected_fp=a.content_fp)


# --------------------------------------------------------------------------
# 普通单：两路皆通、实际入库、回溯
# --------------------------------------------------------------------------
def test_normal_order_both_routes_and_intake():
    world, bottle, ledger, seal, result = normal_order()
    assert result.accepted and result.cabinet == "cab-7"
    v = result.verdict
    assert v.base_ok and v.seal.ok and v.ledger.ok
    # 走过的站：一号架靠左 -> 二号架右侧 -> 复核室
    assert v.ledger.stations == [RACK1_LEFT, RACK2_RIGHT, ROOM]
    # 柜位确被本瓶占用，且可按原入口回溯。
    assert world.room.occupant_of("cab-7") == bottle.bottle_id
    trace = world.room.trace(bottle.bottle_id)
    assert trace["cabinet"] == "cab-7" and trace["holder"] == HOLDER


def test_normal_order_evidence_chain_matches_entity():
    world, bottle, ledger, seal, result = normal_order()
    # 物、测量、保全证据始终套在同一个不可变内瓶上。
    for ev in ledger.events:
        p = ev.payload
        if "bottle_id" in p:
            assert p["bottle_id"] == bottle.bottle_id
            assert p["content_fp"] == bottle.content_fp
    kinds = [e.kind for e in ledger.events]
    assert kinds[0] == GENESIS and TRANSFER in kinds and INTAKE in kinds


# --------------------------------------------------------------------------
# 张瓶李戴：同探头对别瓶的有效测量不得作为本瓶证据
# --------------------------------------------------------------------------
def test_foreign_measurement_rejected_even_if_validly_signed():
    world, ledger, verdict = foreign_measurement_rejected()
    assert not verdict.accepted
    assert verdict.base_errors  # 公共底线硬伤
    assert any("张瓶李戴" in e for e in verdict.base_errors)
    # 固定复核窗口同样拒收。
    res = world.room.intake(
        bottle=Bottle.create("bottle-甲", b"resin-batch-alpha", "L-001"),
        ledger=ledger, nonce=world.nonce, probe_kit=world.kit,
        seal_lookup=None, cabinet="cab-8", holder=HOLDER,
        retention_until="2026-12-31", commission=commission(),
        source_location=RACK2_RIGHT,
    )
    assert not res.accepted


# --------------------------------------------------------------------------
# 占柜：以前一单占用，不得写成当前已交柜
# --------------------------------------------------------------------------
def test_occupied_cabinet_not_rewritten_but_empty_cabinet_works():
    world, bottle, ledger, seal, blocked, freed = occupied_cabinet_not_rewritten()
    assert not blocked.accepted and blocked.cabinet == "cab-7"
    assert "以前一单" in blocked.reason
    # 当前单没有被误记为已交 cab-7，cab-7 仍属以前一单。
    assert world.room.occupant_of("cab-7") == "bottle-甲"
    # 链路本身合法：换到空柜即受理。
    assert freed.accepted and freed.cabinet == "cab-8"


def test_commission_required_for_intake():
    world, bottle, ledger, seal, _ = normal_order()
    # 释放后用失效委托重新入库另一瓶，应被拒。
    world.room.release(bottle.bottle_id)
    bad = world.room.intake(
        bottle=bottle, ledger=ledger, nonce=world.nonce, probe_kit=world.kit,
        seal_lookup={seal.seal_id: seal}, cabinet="cab-7", holder=HOLDER,
        retention_until="2026-12-31",
        commission=Commission(holder=HOLDER, room=ROOM, valid=False),
        source_location=RACK2_RIGHT,
    )
    assert not bad.accepted and "委托" in bad.reason


# --------------------------------------------------------------------------
# 重开查验：同一实体、同一链，结论一致、可回溯
# --------------------------------------------------------------------------
def test_reopen_round_same_entity_and_traceable():
    world, bottle, ledger, seal, first, (re_verdict, trace) = reopen_round()
    assert first.accepted and re_verdict.accepted
    assert trace["entry_seq"] == ledger.events[-1].seq
    # 重开不产生新内瓶身份。
    assert trace["cabinet"] == "cab-7"
    assert re_verdict.seal.ok and re_verdict.ledger.ok


# --------------------------------------------------------------------------
# 路线一：封签损伤即挂起（台账路线仍可独立成立）
# --------------------------------------------------------------------------
def test_damaged_seal_holds_seal_route_but_ledger_route_stands():
    world, ledger, seal, verdict = damaged_seal_holds()
    assert not verdict.seal.ok and verdict.seal.holds
    assert any("破损" in h for h in verdict.seal.holds)
    # 台账路线不依赖封签，仍然干净；整链因此仍可接收。
    assert verdict.ledger.ok and verdict.accepted


def test_seal_bound_to_wrong_bottle_rejected():
    world = build_world()
    b = Bottle.create("b1", b"mat", "L")
    seal = Seal("s1", b.content_fp)
    from custodychain.scenarios import _start_bottle
    ledger = _start_bottle(world, b, world.probe_a, 1.0, seal)
    # 封签完好但绑定的是另一只瓶的指纹。
    wrong = Seal("s1", "deadbeef" * 4)
    ledger.log_transfer(
        nonce=world.nonce, bottle_id=b.bottle_id, content_fp=b.content_fp,
        jacket_label=b.jacket_label, sender=RACK1,
        sender_key=world.keys.key_of(RACK1), receiver=RACK2,
        receiver_key=world.keys.key_of(RACK2),
        from_location=RACK1_LEFT, to_location=RACK2_RIGHT, seal_id="s1",
    )
    verdict = verify_chain(ledger, world.keys, world.nonce, world.kit,
                           seal_lookup={"s1": wrong})
    assert any("指纹不符" in r for r in verdict.seal.rejected)


# --------------------------------------------------------------------------
# 路线二：单站出入证断裂即挂起
# --------------------------------------------------------------------------
def test_broken_ledger_segment_holds():
    world, ledger, verdict = broken_ledger_segment_holds()
    assert not verdict.ledger.ok and verdict.ledger.holds
    assert any("实收副签" in h for h in verdict.ledger.holds)
    # 封签路线不依赖保管点副签，仍然成立。
    assert verdict.seal.ok


def test_ledger_route_detects_location_gap():
    world = build_world()
    b = Bottle.create("b1", b"mat", "L")
    seal = Seal("s1", b.content_fp)
    from custodychain.scenarios import _start_bottle
    ledger = _start_bottle(world, b, world.probe_a, 1.0, seal)
    # 出库位置谎称不是起点位置 -> 实收与出库对不上。
    ledger.log_transfer(
        nonce=world.nonce, bottle_id=b.bottle_id, content_fp=b.content_fp,
        jacket_label=b.jacket_label, sender=RACK1,
        sender_key=world.keys.key_of(RACK1), receiver=RACK2,
        receiver_key=world.keys.key_of(RACK2),
        from_location="rack1/nowhere", to_location=RACK2_RIGHT, seal_id="s1",
    )
    verdict = verify_chain(ledger, world.keys, world.nonce, world.kit,
                           seal_lookup={"s1": seal})
    assert any("位置断链" in h for h in verdict.ledger.holds)


# --------------------------------------------------------------------------
# 普通换外套：标签大变，两路都办到底
# --------------------------------------------------------------------------
def test_relabel_survives_label_change_both_routes():
    world, bottle, ledger, verdict = relabel_survives_label_change()
    assert verdict.seal.ok and verdict.ledger.ok and verdict.accepted
    labels = ledger.labels_seen()
    assert labels[0] != labels[-1]  # 外套标签确实换过
    # 但内瓶身份自始至终唯一。
    fps = {e.payload["content_fp"] for e in ledger.events if "content_fp" in e.payload}
    assert fps == {bottle.content_fp}
    assert RELABEL in [e.kind for e in ledger.events]


# --------------------------------------------------------------------------
# 分装：声明可追溯；静默改指另一样件被拒
# --------------------------------------------------------------------------
def test_declared_subdivision_links_child_to_parent():
    world, parent, child, parent_ledger, child_ledger = declared_subdivision()
    sub = next(e for e in parent_ledger.events if e.kind == "subdivide")
    assert sub.payload["parent_bottle_id"] == parent.bottle_id
    assert sub.payload["child_bottle_id"] == child.bottle_id
    # 子链自身也是一条从合法起点出发的链。
    assert child_ledger.events[0].kind == GENESIS
    assert verify_chain(child_ledger, world.keys, world.nonce, world.kit).base_ok


def test_silent_retarget_after_subdivision_rejected():
    world, ledger, verdict = silent_retarget_after_subdivision_rejected()
    assert not verdict.accepted
    assert any("静默指向另一样件" in e for e in verdict.base_errors)


# --------------------------------------------------------------------------
# 物理架位：按内瓶身份定位，不按外套标签
# --------------------------------------------------------------------------
def test_facility_locates_by_bottle_identity_not_label():
    world, bottle, ledger, seal, result = normal_order()
    # 外套已换成 L-909，但物理归属仍按 bottle_id 查到二号架右侧（入库前）。
    # 入库后瓶已交复核室，架上应为空；这里直接验证 locate 的身份语义。
    assert bottle.jacket_label == "L-909"
    # 重新造一只仅在架上的瓶验证 locate。
    b2 = Bottle.create("b2", b"x", "标签会被换掉")
    world.facility.racks[RACK1].place(RACK1_LEFT, b2.bottle_id)
    b2.relabel("完全不同标签")
    assert world.facility.locate(b2.bottle_id) == (RACK1, RACK1_LEFT)
