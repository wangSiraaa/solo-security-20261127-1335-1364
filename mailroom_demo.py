#!/usr/bin/env python3
"""纸质班签投送叙事演示：把题目四个场景在本地字符格上完整跑一遍。

运行：python3 mailroom_demo.py
只依赖标准库；每个场景都打印真实封好外观（窗口外 ░ 为纸面遮盖）。
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from duty_tape.mailroom import Mailroom
from duty_tape.mailroom.cardmaker import CardRequest
from duty_tape.mailroom.envelopes import PREPRINTED, WINDOW
from duty_tape.protocol import (
    artifact_records,
    build_artifact,
    dependency_pin,
    seal_artifact,
)
from duty_tape.receiver import RecoveryTerminal
from duty_tape.sealer import TestSealer

CONTACTS = """person_id,name,abbr
p1,Lin Zhao,LZ
p2,Chen An,CA
p4,Zhou Ning,ZN
p5,Bartholomew Henderson-Wentworth,BH
"""
LOCKERS = """locker_id,locker_number
L1,A-101
L2,B-207
"""
DUTY = """date,shift,person_id,locker_id
2026-11-29,day,p2,L2
2026-11-29,night,p4,L1
2026-11-29,late,p5,L2
"""
NOW = "2026-11-29T08:00:00+00:00"


def mount_tape(tape_root: Path) -> None:
    sealer = TestSealer()
    contacts = build_artifact(batch="B-1", kind="contacts", generation=1,
                              body=CONTACTS, issued_at=NOW)
    lockers = build_artifact(batch="B-1", kind="lockers", generation=1,
                             body=LOCKERS, issued_at=NOW)
    duty = build_artifact(batch="B-1", kind="duty", generation=1, body=DUTY,
                          issued_at=NOW, dependencies=[dependency_pin(lockers)])
    for art in (contacts, lockers, duty):
        seal_artifact(art, sealer)
    term = RecoveryTerminal(tape_root, sealer=sealer)
    for art in (contacts, lockers, duty):
        blob = "".join(json.dumps(r, sort_keys=True) + "\n" for r in artifact_records(art))
        result = term.feed_bytes(blob.encode("utf-8"))
        assert not result["rejected"], result["rejected"]
    term.activate(reason="mailroom demo mount")


def header(title: str) -> None:
    print("\n" + "=" * 76 + f"\n{title}\n" + "=" * 76)


def main() -> None:
    work = Path(tempfile.mkdtemp(prefix="duty-mail-demo-"))
    room = Mailroom(work / "mail", work / "tape")
    mount_tape(work / "tape")
    room.activate_post("D7", "opening of duty day")
    room.intake_window(5)
    print(f"演示状态目录：{work}")

    # 场景 1：正常新单 D7 + 密文号 Z9，双行相同地址保护。
    header("场景1 正常新单：D7 投递，内卡密文号 Z9，双行地址保护一格偏移")
    card = room.make_and_save_card(
        CardRequest(person="Chen An", date="2026-11-29", secret="Z9",
                    duplicate_address=True)
    )
    print("制单查询：", json.dumps(card["inside_payload"], ensure_ascii=False))
    print("\n三种折线偏移下邮站看到的真实外观（[] 为开窗，░ 为纸面遮盖）：")
    from duty_tape.mailroom.grid import FoldedWindow, render_exterior
    grid = [(r["kind"], r["text"]) for r in card["grid"]]
    folded = FoldedWindow(fold_row=next(i for i, (k, _) in enumerate(grid) if k == "address"))
    for d in folded.machine_offsets:
        print(f"--- 折痕偏移 {d:+d} ---\n{render_exterior(grid, folded, d)}")
    piece = room.seal(card["card_id"], route=WINDOW)
    print("封装席结论：", piece["status"], "| 站外可读：", piece["exterior_reads"])
    registered = room.register(piece["piece_id"])
    print("邮站登记号：", registered["registration"], "| 识别岗：", registered["registered_post"])
    delivered = room.receive(piece["piece_id"])
    print("收件岗拆封读到：", json.dumps(delivered["received_payload"], ensure_ascii=False))

    # 场景 2：目录换代 D7 -> D8，旧 D7 卡拒封；恢复 D7。
    header("场景2 目录换代 D7→D8：旧 D7 卡不得继续投递，再恢复 D7")
    stale_card = card
    room.activate_post("D8", "only the enabled catalog target changes")
    stale = room.seal(stale_card["card_id"], route=WINDOW)
    print("旧 D7 卡在 D8 当班期：", stale["status"], "-", stale["refusal"])
    d8 = room.make_and_save_card(
        CardRequest(person="Zhou Ning", date="2026-11-29", secret="Z9",
                    duplicate_address=True)
    )
    d8_piece = room.seal(d8["card_id"], route=WINDOW)
    print("同期 D8 新卡（Zhou Ning/A-101）：", d8_piece["status"],
          d8_piece["exterior_reads"])
    room.activate_post("D7", "restore normal duty")
    print("当班目录换代链校验：", room.catalog.verify_history())

    # 场景 3：恢复 D7，但邮站锁定 D7 代号：合格密封件也拒收、不报已投。
    header("场景3 恢复 D7 但邮站锁定 D7：合格密封件拒收，且不得报已投")
    room.lock_post("D7", "mail station lockout exercise")
    locked_card = room.make_and_save_card(
        CardRequest(person="Chen An", date="2026-11-29", secret="Z9",
                    duplicate_address=True)
    )
    sealed = room.seal(locked_card["card_id"], route=WINDOW)
    print("封装仍然合格：", sealed["status"], "| 外观：", sealed["exterior_reads"])
    outcome = room.register(sealed["piece_id"])
    print("邮站结论：", outcome["status"], "-", outcome["rejection"])
    print("是否产生登记号：", "registration" in outcome,
          "| 本件账本事件：", [e["type"] for e in room.store.history(
              {"mail_rejected", "mail_registered"})
              if e.get("piece_id") == sealed["piece_id"]])

    # 场景 4a：只剩 D7 预印封，受理临时 D8。
    header("场景4a 库存只剩 D7 预印封，现场受理临时 D8")
    room.intake_preprinted("D7", 2)
    room.activate_post("D8", "temporary D8 acceptance")
    d8_plain = room.make_and_save_card(
        CardRequest(person="Zhou Ning", date="2026-11-29", secret="Z9",
                    duplicate_address=True)
    )
    pre = room.seal(d8_plain["card_id"], route=PREPRINTED)
    print("预印路线：", pre["status"], "-", pre["refusal"])
    win = room.seal(d8_plain["card_id"], route=WINDOW)
    print("窗口路线（通用封不按岗冻结）：", win["status"], win["exterior_reads"])

    # 场景 4b：地址下紧挨私码、折痕偏移可露私码的 D7 卡。
    header("场景4b 私码紧挨地址的危险 D7 卡：拒封并留住真实未用信封")
    room.activate_post("D7", "back to D7 desk")
    tight = room.make_and_save_card(
        CardRequest(person="Chen An", date="2026-11-29", secret="Z9", tight=True)
    )
    tgrid = [(r["kind"], r["text"]) for r in tight["grid"]]
    tfolded = FoldedWindow(fold_row=next(i for i, (k, _) in enumerate(tgrid) if k == "address"))
    print("+1 折痕偏移时窗口真实露出：")
    print(render_exterior(tgrid, tfolded, 1))
    refused = room.seal(tight["card_id"], route=WINDOW)
    print("封装席结论：", refused["status"], "-", refused["refusal"])
    print("失败偏移：", refused["safety"]["checks"])
    print("库存清点（held 为留住的未用封）：", json.dumps(room.stock(), ensure_ascii=False))

    # 暴露不可抹除。
    header("附：私码已露给邮站后，事后重封不能抹去既成事实")
    room.expose_and_reseal(refused["piece_id"], ["SECRET Z9"], "mis-fold observed at station")
    print(room.store.verify_journal())
    print("暴露相关事件：",
          [e["type"] for e in room.store.history({"secret_exposed", "resealed_after_exposure"})])

    print("\n全部场景完成。测试：python3 -m unittest discover -s tests -v")


if __name__ == "__main__":
    main()
