#!/usr/bin/env python3
"""Runnable narrative demo for the simulated cloakroom.

The cloakroom sits on top of the duty-tape recovery terminal: door bodies are
fixed locker ids (甲=L1, 乙=L2, 旁排=L3), plate numbers come from the mounted
lockers roll, and bags are physical objects identified by their seal number.

Run with:  python3 cloakroom_demo.py
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from duty_tape.cloakroom import (
    ADDRESS_STABLE,
    DOOR_PINNED,
    ClaimEndpoint,
    Cloakroom,
    IntakeWindow,
    MovingDesk,
    RelabelDesk,
)
from duty_tape.protocol import artifact_records, build_artifact, seal_artifact
from duty_tape.query import QueryEndpoint
from duty_tape.receiver import RecoveryTerminal
from duty_tape.sealer import TestSealer

NOW = "2026-11-29T08:00:00+00:00"

LOCKERS_OLD = """locker_id,locker_number
L1,01
L2,02
L3,03
"""

LOCKERS_NEW = """locker_id,locker_number
L1,02
L2,01
L3,03
"""


def header(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def locker_roll(sealer: TestSealer, body: str, generation: int, batch: str):
    art = build_artifact(batch=batch, kind="lockers", generation=generation, body=body, issued_at=NOW)
    seal_artifact(art, sealer)
    return art


def feed(root: Path, sealer: TestSealer, art) -> None:
    blob = "".join(
        json.dumps(r, sort_keys=True) + "\n" for r in artifact_records(art)
    ).encode("utf-8")
    result = RecoveryTerminal(root, sealer=sealer, clock=lambda: NOW).feed_bytes(blob)
    assert not result["rejected"], result["rejected"]


def open_room(root: Path, sealer: TestSealer) -> Cloakroom:
    terminal = RecoveryTerminal(root, sealer=sealer, clock=lambda: NOW)
    return Cloakroom(
        root,
        terminal=terminal,
        endpoint=QueryEndpoint(root, terminal=terminal),
        clock=lambda: NOW,
    )


def main() -> None:
    demo_root = Path(tempfile.mkdtemp(prefix="cloakroom-demo-"))
    print(f"demo state: {demo_root}")
    sealer = TestSealer()
    old_roll = locker_roll(sealer, LOCKERS_OLD, 1, "B-OLD-PLATES")
    new_roll = locker_roll(sealer, LOCKERS_NEW, 2, "B-NEW-PLATES")

    # ------------------------------------------------------ route 1: 原门不动
    header("路线一 · door_pinned（封袋未经同意不得挪门，旧票追同一扇门）")
    root_a = demo_root / "terminal-a"
    feed(root_a, sealer, old_roll)
    intake = IntakeWindow(root_a)
    ticket = intake.accept_storage(
        seal_id="SEAL-S",
        owner="Lin Zhao",
        description="paper envelope",
        content="certificate-S",
        door_id="L1",
        contract=DOOR_PINNED,
    )
    print("寄存：", json.dumps(ticket, ensure_ascii=False))

    feed(root_a, sealer, new_roll)
    room = open_room(root_a, sealer)
    for door in ("L1", "L2"):
        plan = room.prepare_relabel(door, candidate_digest=new_roll["digest"])
        room.accept_relabel(plan["plan_id"])
    print("换牌后门牌：", {d: open_room(root_a, sealer).physical_plate(d) for d in ("L1", "L2", "L3")})

    located = ClaimEndpoint(root_a).where_is(ticket["paper_serial"])
    print("旧票定位：门体", located["door_id"], "现门牌", located["plate_number"], "承诺封袋", located["seal_id_promised"])
    handover = ClaimEndpoint(root_a).handover(ticket["paper_serial"])
    print("领回原袋：", json.dumps(handover, ensure_ascii=False))

    # --------------------------------------------- route 1 reset: 旧代仍被锁
    header("复位一 · 恢复台只锁旧柜号代：新卷已验证也不能自称完成换签")
    root_a2 = demo_root / "terminal-a-pinned"
    feed(root_a2, sealer, old_roll)
    pinned_ticket = IntakeWindow(root_a2).accept_storage(
        seal_id="SEAL-S",
        owner="Lin Zhao",
        description="paper envelope",
        content="certificate-S",
        door_id="L1",
        contract=DOOR_PINNED,
    )
    terminal = RecoveryTerminal(root_a2, sealer=sealer, clock=lambda: NOW)
    terminal.pin_kind("lockers", old_roll["digest"])
    feed(root_a2, sealer, new_roll)
    room = open_room(root_a2, sealer)
    plan = room.prepare_relabel("L1", candidate_digest=new_roll["digest"])
    try:
        room.accept_relabel(plan["plan_id"])
    except Exception as exc:  # noqa: BLE001 - narrative demo
        print("贴签验收被拒：", str(exc)[:90], "...")
    print("物理门牌仍为：", open_room(root_a2, sealer).physical_plate("L1"))
    print("旧票照常兑付：", ClaimEndpoint(root_a2).handover(pinned_ticket["paper_serial"])["plate_number"])

    # ------------------------------------------------- route 2: 旧号永久有效
    header("路线二 · address_stable（旧票上的对外柜号永远能领到原袋）")
    root_b = demo_root / "terminal-b"
    feed(root_b, sealer, old_roll)
    stable_ticket = IntakeWindow(root_b).accept_storage(
        seal_id="SEAL-S",
        owner="Lin Zhao",
        description="paper envelope",
        content="certificate-S",
        door_id="L1",
        contract=ADDRESS_STABLE,
    )
    feed(root_b, sealer, new_roll)
    room = open_room(root_b, sealer)
    for door in ("L1", "L2"):
        plan = room.prepare_relabel(door, candidate_digest=new_roll["digest"])
        room.accept_relabel(plan["plan_id"])

    mover = MovingDesk(open_room(root_b, sealer))
    custody = mover.entrust(stable_ticket["order_id"])
    received = MovingDesk(open_room(root_b, sealer)).deliver_to_destination(custody["custody_id"])
    print("途中保管与到袋证据：", custody["custody_id"], "->", received["to_door_id"],
          "同一封袋", received["seal_id"], "证据闭环", received["closed"])
    handover = ClaimEndpoint(root_b).handover(stable_ticket["paper_serial"])
    print("凭旧号 01 领回：", json.dumps(handover, ensure_ascii=False))

    # --------------------------------------------- route 2 reset: 调包成 T
    header("复位二 · 目的门把 S 换成外观一样的 T：领件端读封签，拒绝交 T")
    root_b2 = demo_root / "terminal-b-decoy"
    feed(root_b2, sealer, old_roll)
    decoy_ticket = IntakeWindow(root_b2).accept_storage(
        seal_id="SEAL-S",
        owner="Lin Zhao",
        description="paper envelope",
        content="certificate-S",
        door_id="L1",
        contract=ADDRESS_STABLE,
    )
    feed(root_b2, sealer, new_roll)
    room = open_room(root_b2, sealer)
    for door in ("L1", "L2"):
        plan = room.prepare_relabel(door, candidate_digest=new_roll["digest"])
        room.accept_relabel(plan["plan_id"])
    mover = MovingDesk(open_room(root_b2, sealer))
    custody = mover.entrust(decoy_ticket["order_id"])
    MovingDesk(open_room(root_b2, sealer)).deliver_to_destination(custody["custody_id"])
    RelabelDesk(open_room(root_b2, sealer)).swap_substitution(
        "L2",
        decoy_seal_id="SEAL-T",
        content="certificate-T",
        owner="Lin Zhao",
        description="paper envelope",
    )
    try:
        ClaimEndpoint(root_b2).handover(decoy_ticket["paper_serial"])
    except Exception as exc:  # noqa: BLE001
        print("调包兑付被拒：", str(exc))
    RelabelDesk(open_room(root_b2, sealer)).restore_original("L2")
    print("恢复原袋后兑付：", json.dumps(
        ClaimEndpoint(root_b2).handover(decoy_ticket["paper_serial"]), ensure_ascii=False
    ))

    header("旁排 03 不受甲乙换号影响")
    side = IntakeWindow(root_b2).accept_storage(
        seal_id="SEAL-U",
        owner="Wang Yi",
        description="small box",
        content="personal-items-U",
        door_id="L3",
        contract=DOOR_PINNED,
    )
    print(json.dumps(ClaimEndpoint(root_b2).handover(side["paper_serial"]), ensure_ascii=False))

    print("\nDemo 完成。运行 `python3 -m unittest discover -s tests -v` 复核全部断言。")


if __name__ == "__main__":
    main()
