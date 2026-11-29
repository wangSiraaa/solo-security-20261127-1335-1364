"""保全链演练场景的装配与“答案单”。

每个函数搭一套一次性的虚构世界（采样岗、两支探头、两处定号冷却架、独立
复核室），按寓言要求走链，并返回可被测试与 demo 直接断言的对象。覆盖：

* :func:`normal_order` —— 普通单：新瓶在一号架靠左，换外套再移到二号架右
  侧，物、测量与保全证据始终套得上，委托与柜齐全，实际入库；
* :func:`foreign_measurement_rejected` —— 改变源方登记，把同探头对另一只
  瓶的有效测量拿来当本瓶证据，固定复核窗口也不接收；
* :func:`occupied_cabinet_not_rewritten` —— 恢复合法起点后，复核室原保留
  柜被以前一单占用，不得写成当前已交柜；
* :func:`reopen_round` —— 一轮重开：瓶在站间停留一次，再由持单者发起查验；
* 两条证据路线分别在封签损伤、台账断段时挂起，普通换外套两路都办到底；
* :func:`declared_subdivision` —— 分装已声明时子单如实引用父实体，静默改
  指另一样件被拒。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

from .entities import Bottle, KeyDirectory, Probe, ProbeKit, Seal
from .events import CustodyLedger
from .stations import Commission, CustodyFacility, Rack, ReviewRoom
from .verify import verify_chain

# 固定角色名
SAMPLING = "sampling-station"
RACK1 = "cooling-rack-1"
RACK2 = "cooling-rack-2"
ROOM = "review-room"
HOLDER = "holder-li"

# 定号位置：一号架靠左、二号架右侧
RACK1_LEFT = "rack1/left"
RACK2_RIGHT = "rack2/right"
RACK1_MID = "rack1/mid"


@dataclass
class World:
    keys: KeyDirectory
    kit: ProbeKit
    facility: CustodyFacility
    room: ReviewRoom
    nonce: str
    probe_a: Probe
    probe_b: Probe


def build_world(cabinets: Optional[List[str]] = None) -> World:
    """搭一套一次性虚构世界并注册全部参与方密钥。"""
    keys = KeyDirectory()
    for actor in (SAMPLING, RACK1, RACK2, ROOM):
        keys.register(actor)
    kit = ProbeKit()
    probe_a = Probe("probe-A")
    probe_b = Probe("probe-B")
    kit.add(probe_a)
    kit.add(probe_b)
    facility = CustodyFacility([
        Rack.with_positions(RACK1, [RACK1_LEFT, RACK1_MID]),
        Rack.with_positions(RACK2, [RACK2_RIGHT]),
    ])
    room = ReviewRoom(ROOM, keys, cabinets or ["cab-7", "cab-8"])
    return World(keys, kit, facility, room, fresh_nonce(), probe_a, probe_b)


def fresh_nonce() -> str:
    from .crypto import fresh_nonce as _fn
    return _fn()


def commission(holder: str = HOLDER, room: str = ROOM, valid: bool = True) -> Commission:
    return Commission(holder=holder, room=room, valid=valid)


# --------------------------------------------------------------------------
# 普通单：新瓶 -> 一号架靠左 -> 换外套 -> 二号架右侧 -> 复核室入库
# --------------------------------------------------------------------------
def _start_bottle(world: World, bottle: Bottle, probe: Probe, reading: float,
                  seal: Seal) -> CustodyLedger:
    """采样岗实有点名、物理归属、标定路径，登记起点凭证并放上一号架靠左。"""
    ledger = CustodyLedger(bottle.bottle_id)
    measurement = probe.measure(bottle, world.nonce, reading)
    measurement = dict(measurement, seal_id=seal.seal_id)
    ledger.log_genesis(
        station=SAMPLING, key=world.keys.key_of(SAMPLING), nonce=world.nonce,
        bottle_id=bottle.bottle_id, content_fp=bottle.content_fp,
        jacket_label=bottle.jacket_label, physical_home=RACK1_LEFT,
        calibration_path=f"cal/{probe.probe_id}/seg0", measurement=measurement,
    )
    world.facility.racks[RACK1].place(RACK1_LEFT, bottle.bottle_id)
    return ledger


def normal_order() -> Tuple[World, Bottle, CustodyLedger, Seal, object]:
    """完整合法的普通单，封签路线与台账路线都应干净走通并实际入库。"""
    world = build_world()
    bottle = Bottle.create("bottle-甲", b"resin-batch-alpha", jacket_label="L-001")
    seal = Seal("seal-1", bottle.content_fp)
    ledger = _start_bottle(world, bottle, world.probe_a, reading=12.5, seal=seal)

    # 普通班次换外套（新瓶号），保管点证明内容指纹不变（未换内瓶）。
    old_label = bottle.jacket_label
    bottle.relabel("L-909")
    ledger.log_relabel(
        nonce=world.nonce, custodian=RACK1,
        custodian_key=world.keys.key_of(RACK1),
        bottle_id=bottle.bottle_id, content_fp=bottle.content_fp,
        old_label=old_label, new_label=bottle.jacket_label, seal_id=seal.seal_id,
    )

    # 移架：一号架靠左 -> 二号架右侧，出库/实收双方在同一事件签名。
    ledger.log_transfer(
        nonce=world.nonce, bottle_id=bottle.bottle_id,
        content_fp=bottle.content_fp, jacket_label=bottle.jacket_label,
        sender=RACK1, sender_key=world.keys.key_of(RACK1),
        receiver=RACK2, receiver_key=world.keys.key_of(RACK2),
        from_location=RACK1_LEFT, to_location=RACK2_RIGHT, seal_id=seal.seal_id,
    )
    world.facility.move(bottle.bottle_id, (RACK1, RACK1_LEFT), (RACK2, RACK2_RIGHT))

    result = world.room.intake(
        bottle=bottle, ledger=ledger, nonce=world.nonce, probe_kit=world.kit,
        seal_lookup={seal.seal_id: seal}, cabinet="cab-7", holder=HOLDER,
        retention_until="2026-12-31", commission=commission(),
        source_location=RACK2_RIGHT,
    )
    return world, bottle, ledger, seal, result


# --------------------------------------------------------------------------
# 张瓶李戴：同探头对另一只瓶的有效测量，不得作为本瓶证据
# --------------------------------------------------------------------------
def foreign_measurement_rejected() -> Tuple[World, CustodyLedger, object]:
    """改源方登记：把 probe-A 对乙瓶的有效测量挂到甲瓶的起点凭证上。

    测量本身签名有效、探头也确实存在，但记录绑定的内容指纹是乙瓶的；固定
    复核窗口验到指纹不符即拒收，绝不因为“同一支探头、读数有效”而放行。
    """
    world = build_world()
    target = Bottle.create("bottle-甲", b"resin-batch-alpha", jacket_label="L-001")
    other = Bottle.create("bottle-乙", b"resin-batch-delta", jacket_label="L-002")
    seal = Seal("seal-x", target.content_fp)

    # 合法情况下本应量 target；这里却把对 other 的测量塞进 target 的凭证。
    foreign = world.probe_a.measure(other, world.nonce, reading=99.9)
    foreign = dict(foreign, seal_id=seal.seal_id)

    ledger = CustodyLedger(target.bottle_id)
    ledger.log_genesis(
        station=SAMPLING, key=world.keys.key_of(SAMPLING), nonce=world.nonce,
        bottle_id=target.bottle_id, content_fp=target.content_fp,
        jacket_label=target.jacket_label, physical_home=RACK1_LEFT,
        calibration_path="cal/probe-A/seg0", measurement=foreign,
    )
    verdict = verify_chain(ledger, world.keys, world.nonce, world.kit,
                           seal_lookup={seal.seal_id: seal})
    return world, ledger, verdict


# --------------------------------------------------------------------------
# 占柜：恢复合法起点后，原保留柜被以前一单占用
# --------------------------------------------------------------------------
def occupied_cabinet_not_rewritten() -> Tuple[World, Bottle, CustodyLedger, Seal, object, object]:
    """先让以前一单合法占走 cab-7；当前单链路合法却不得写成已交该柜。"""
    world, prior, prior_ledger, prior_seal, prior_result = normal_order()
    assert prior_result.accepted and prior_result.cabinet == "cab-7"

    # 当前这一单：链路完全合法（另一只瓶），目标也是 cab-7。
    bottle = Bottle.create("bottle-丙", b"resin-batch-gamma", jacket_label="L-100")
    seal = Seal("seal-2", bottle.content_fp)
    ledger = _start_bottle(world, bottle, world.probe_b, reading=7.0, seal=seal)
    ledger.log_transfer(
        nonce=world.nonce, bottle_id=bottle.bottle_id,
        content_fp=bottle.content_fp, jacket_label=bottle.jacket_label,
        sender=RACK1, sender_key=world.keys.key_of(RACK1),
        receiver=RACK2, receiver_key=world.keys.key_of(RACK2),
        from_location=RACK1_LEFT, to_location=RACK2_RIGHT, seal_id=seal.seal_id,
    )
    world.facility.move(bottle.bottle_id, (RACK1, RACK1_LEFT), (RACK2, RACK2_RIGHT))

    blocked = world.room.intake(
        bottle=bottle, ledger=ledger, nonce=world.nonce, probe_kit=world.kit,
        seal_lookup={seal.seal_id: seal}, cabinet="cab-7", holder=HOLDER,
        retention_until="2026-12-31", commission=commission(),
        source_location=RACK2_RIGHT,
    )
    # 换到空柜即可正常受理，证明问题只在占用、不在链路。
    freed = world.room.intake(
        bottle=bottle, ledger=ledger, nonce=world.nonce, probe_kit=world.kit,
        seal_lookup={seal.seal_id: seal}, cabinet="cab-8", holder=HOLDER,
        retention_until="2026-12-31", commission=commission(),
        source_location=RACK2_RIGHT,
    )
    return world, bottle, ledger, seal, blocked, freed


# --------------------------------------------------------------------------
# 一轮重开：瓶在站间停留一次，再由持单者发起查验
# --------------------------------------------------------------------------
def reopen_round() -> Tuple[World, Bottle, CustodyLedger, Seal, object, object]:
    """移架途中在二号架停留（站间停留），随后持单者对同一实体发起查验。

    重开不改变内瓶身份：查验依据仍是同一条哈希链，结论与首次一致，并能
    按原入口回溯到起点凭证与每一站。
    """
    world, bottle, ledger, seal, first = normal_order()
    assert first.accepted

    # 持单者发起的“查验”：对已入库的同一实体重新独立验链。
    re_verdict = verify_chain(ledger, world.keys, world.nonce, world.kit,
                              seal_lookup={seal.seal_id: seal})
    trace = world.room.trace(bottle.bottle_id)
    return world, bottle, ledger, seal, first, (re_verdict, trace)


# --------------------------------------------------------------------------
# 路线一：封签损伤即挂起
# --------------------------------------------------------------------------
def damaged_seal_holds() -> Tuple[World, CustodyLedger, Seal, object]:
    world = build_world()
    bottle = Bottle.create("bottle-丁", b"resin-batch-epsilon", jacket_label="L-200")
    seal = Seal("seal-3", bottle.content_fp)
    ledger = _start_bottle(world, bottle, world.probe_a, reading=3.3, seal=seal)
    ledger.log_transfer(
        nonce=world.nonce, bottle_id=bottle.bottle_id,
        content_fp=bottle.content_fp, jacket_label=bottle.jacket_label,
        sender=RACK1, sender_key=world.keys.key_of(RACK1),
        receiver=RACK2, receiver_key=world.keys.key_of(RACK2),
        from_location=RACK1_LEFT, to_location=RACK2_RIGHT, seal_id=seal.seal_id,
    )
    seal.damage()  # 搬运中封签受损
    verdict = verify_chain(ledger, world.keys, world.nonce, world.kit,
                           seal_lookup={seal.seal_id: seal})
    return world, ledger, seal, verdict


# --------------------------------------------------------------------------
# 路线二：单个站出入证/观察断了即挂起（不依赖外套标签）
# --------------------------------------------------------------------------
def broken_ledger_segment_holds() -> Tuple[World, CustodyLedger, object]:
    """移架事件缺接收站实收副签：台账路线挂起；与外套标签无关。"""
    world = build_world()
    bottle = Bottle.create("bottle-戊", b"resin-batch-zeta", jacket_label="L-300")
    seal = Seal("seal-4", bottle.content_fp)
    ledger = _start_bottle(world, bottle, world.probe_a, reading=5.5, seal=seal)
    ev = ledger.log_transfer(
        nonce=world.nonce, bottle_id=bottle.bottle_id,
        content_fp=bottle.content_fp, jacket_label=bottle.jacket_label,
        sender=RACK1, sender_key=world.keys.key_of(RACK1),
        receiver=RACK2, receiver_key=world.keys.key_of(RACK2),
        from_location=RACK1_LEFT, to_location=RACK2_RIGHT, seal_id=seal.seal_id,
    )
    # 抹掉接收站的实收副签（该站出入证断了），主签名与哈希链保持原样。
    ev.counter_tag = None
    ev.counter_signer = None
    verdict = verify_chain(ledger, world.keys, world.nonce, world.kit,
                           seal_lookup={seal.seal_id: seal})
    return world, ledger, verdict


def relabel_survives_label_change() -> Tuple[World, Bottle, CustodyLedger, object]:
    """无争议的普通换外套：标签大变，两条路线仍都办到底。"""
    world = build_world()
    bottle = Bottle.create("bottle-己", b"resin-batch-eta", jacket_label="L-1")
    seal = Seal("seal-5", bottle.content_fp)
    ledger = _start_bottle(world, bottle, world.probe_a, reading=8.8, seal=seal)
    bottle.relabel("L-完全不同的新瓶号")
    ledger.log_relabel(
        nonce=world.nonce, custodian=RACK1,
        custodian_key=world.keys.key_of(RACK1),
        bottle_id=bottle.bottle_id, content_fp=bottle.content_fp,
        old_label="L-1", new_label=bottle.jacket_label, seal_id=seal.seal_id,
    )
    ledger.log_transfer(
        nonce=world.nonce, bottle_id=bottle.bottle_id,
        content_fp=bottle.content_fp, jacket_label=bottle.jacket_label,
        sender=RACK1, sender_key=world.keys.key_of(RACK1),
        receiver=RACK2, receiver_key=world.keys.key_of(RACK2),
        from_location=RACK1_LEFT, to_location=RACK2_RIGHT, seal_id=seal.seal_id,
    )
    verdict = verify_chain(ledger, world.keys, world.nonce, world.kit,
                           seal_lookup={seal.seal_id: seal})
    return world, bottle, ledger, verdict


# --------------------------------------------------------------------------
# 分装：已声明则子单如实引用父实体；静默改指另一样件被拒
# --------------------------------------------------------------------------
def declared_subdivision() -> Tuple[World, Bottle, Bottle, CustodyLedger, CustodyLedger]:
    """父瓶合法走链后声明分装，子瓶起点凭证显式引用父实体。"""
    world, parent, parent_ledger, seal, result = normal_order()
    assert result.accepted
    child = Bottle.create("bottle-子", b"resin-batch-alpha-child", jacket_label="L-child")
    parent_ledger.log_subdivide(
        nonce=world.nonce, custodian=RACK2, custodian_key=world.keys.key_of(RACK2),
        parent_bottle_id=parent.bottle_id, parent_fp=parent.content_fp,
        child_bottle_id=child.bottle_id, child_fp=child.content_fp,
        child_jacket_label=child.jacket_label,
    )
    # 子瓶自己的链，起点引用父实体。
    child_ledger = CustodyLedger(child.bottle_id)
    meas = world.probe_b.measure(child, world.nonce, reading=2.2)
    child_ledger.log_genesis(
        station=SAMPLING, key=world.keys.key_of(SAMPLING), nonce=world.nonce,
        bottle_id=child.bottle_id, content_fp=child.content_fp,
        jacket_label=child.jacket_label, physical_home=RACK2_RIGHT,
        calibration_path="cal/probe-B/seg1", measurement=meas,
    )
    return world, parent, child, parent_ledger, child_ledger


def silent_retarget_after_subdivision_rejected() -> Tuple[World, CustodyLedger, object]:
    """原单已声明分装，却让原单静默指向另一只样件：公共底线判硬伤拒收。"""
    world, parent, child, parent_ledger, _child_ledger = declared_subdivision()
    # 在父链上再追加一条分装，但 parent 字段被改成不相干的另一只瓶。
    rogue = Bottle.create("bottle-rogue", b"totally-different-stuff", jacket_label="L-r")
    parent_ledger.log_subdivide(
        nonce=world.nonce, custodian=RACK2, custodian_key=world.keys.key_of(RACK2),
        parent_bottle_id=rogue.bottle_id, parent_fp=rogue.content_fp,
        child_bottle_id="bottle-子2", child_fp=rogue.content_fp,
        child_jacket_label="L-r2",
    )
    verdict = verify_chain(parent_ledger, world.keys, world.nonce, world.kit, seal_lookup=None)
    return world, parent_ledger, verdict
