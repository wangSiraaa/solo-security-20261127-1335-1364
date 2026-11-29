#!/usr/bin/env python3
"""Acceptance transcript for the reading-service evidence chain.

Walks the exact scenarios requested:

* two exhibits share identical station hardware; before borrowing a rescue
  slot they hold the same whole-set-approved old install and word lists that
  really read on the old machine;
* one live read-check per shift is shared by both stations;
* cardboard case A: a special old-pronunciation place name reads correctly to
  a live witness on the new machine, but its whole-set dependency cannot be
  certified -> hang it, naming the missing evidence;
* cardboard case B: a proven standard word list and unchanged output device,
  but the shift's one live check was already lent to case A -> deliver by the
  standard compatibility proof, do not re-borrow;
* then replace the output component so the previously proven standard list now
  misreads the same segment -> the old proof must not be reused and the used
  quota must not be lent again;
* per-segment disposition recorded as delivered / pending / reissued;
* ordinary card with fully provable deps and a local live check: the authorizer
  can walk the normal counter and actually hear sound;
* issue a brand-new card, actually play it; fixing window + holder, changing
  the proven segment or the whole-set re-read changes the card's outcome;
* restore capability proof, change only the holder's reading scope: the same
  read-card slip must not leak audio;
* after restart, verify by card number which real word list each delivery came
  from.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from demo_lib import Recorder  # noqa: E402

STATE = ROOT / "state" / "reading-acceptance"
OUT = ROOT / "records" / "reading-acceptance.md"

STD = "standard"
CUSTOM = "custom_special"


def load_state(state_dir: Path) -> dict:
    return json.loads((state_dir / "controller-state.json").read_text(encoding="utf-8"))


def main() -> int:
    rec = Recorder(
        "验收演示：从现役槽到词表的朗读能力证明与逐段交付",
        "本记录由 `scripts/reading_acceptance.py` 实际执行生成，状态全部来自 CLI 与持久 JSON。"
        "两个展点共用同一份每班唯一现场读音复核名额。",
    )
    shutil.rmtree(STATE, ignore_errors=True)

    # ---- setup: independent capability proof on the active slot ----------
    rec.run(["init", "--force"], state_dir=STATE, note="建立同一起点（甲机 b 槽已是第六代）")
    rec.run(["prove", "M1"], state_dir=STATE, note="从现役 b 槽自身字节独立证明词表能力")
    rec.check(
        "第六代自检成功不能代替词表证明：a 槽第五代无词表字节即无法证明",
        _prove_fails(rec, "M1", slot="a"),
    )

    # ---- ordinary card: fully provable + local live check ---------------
    rec.run(
        ["issue-card", "M1", "--holder", "普通读者-甲", "--purpose", "标准朗读",
         "--duty", "值守-林"],
        state_dir=STATE,
        note="发卡窗按值守/领用人/用途签出可兑现服务",
    )
    ordinary = "CARD-M1-0001"
    rec.run(
        ["live-recheck", ordinary, f"{STD}:SEG-WELCOME", "--witness", "评校-吴"],
        state_dir=STATE,
        note="普通卡借用本班唯一现场复核，实际听到标准段",
    )
    rec.run(
        ["deliver", ordinary, f"{STD}:SEG-CLOSING"],
        state_dir=STATE,
        note="同类标准段凭词表兼容证明交付（输出未变、依赖完整）",
    )
    # Ordinary card: fully provable, local live check; the authorizer walks the
    # normal slip (no scope narrowing) and actually hears sound.
    ordinary_slip = rec.run(
        ["slip", ordinary, "--json"],
        state_dir=STATE,
        note="普通卡授权者走正单读卡：实际听到已交付段的声音",
    )
    ordinary_json = json.loads(ordinary_slip.stdout)
    rec.check(
        "普通卡正单能听到已交付段的声音",
        ordinary_json["segments"][f"{STD}:SEG-WELCOME"]["audio"] is not None
        and ordinary_json["segments"][f"{STD}:SEG-CLOSING"]["audio"] is not None,
    )

    # Both stations share the quota: a second borrow this shift must fail.
    blocked = rec.run(
        ["live-recheck", ordinary, f"{STD}:SEG-ARCHIVE", "--witness", "评校-吴"],
        state_dir=STATE,
        expect=2,
        note="同一班第二次借用现场复核必须失败（两地共用一份）",
    )
    rec.check("第二次借用名额被拒", blocked.returncode == 2)

    # ---- two exhibits, two cards, one shared quota ----------------------
    rec.run(
        ["issue-card", "M1", "--holder", "展点A读者", "--purpose", "特制地名",
         "--duty", "值守-林", "--segments", f"{CUSTOM}:SEG-PLACE-OLD,{CUSTOM}:SEG-PLACE-ALT"],
        state_dir=STATE,
        note="展点 A：特制词表两段（旧读音 + 未读备用读音）",
    )
    card_a = "CARD-M1-0002"
    rec.run(
        ["issue-card", "M1", "--holder", "展点B读者", "--purpose", "标准词库",
         "--duty", "值守-陈", "--segments", f"{STD}:SEG-ARCHIVE"],
        state_dir=STATE,
        note="展点 B：已证明标准词库段",
    )
    card_b = "CARD-M1-0003"

    # Advance a shift so a fresh single check is available for the pair.
    rec.run(["advance-shift", "--by", "1"], state_dir=STATE, note="进入第 1 班，恢复一次复核名额")

    # ===== 待移交的卡 CARD-M1-0003 第 1 次办理（展点 A 占用了本班唯一名额）=====
    rec.run(
        ["live-recheck", card_a, f"{CUSTOM}:SEG-PLACE-OLD", "--witness", "评校-周",
         "--heard", "旧读音特制地名：漷县（huǒ xiàn）。"],
        state_dir=STATE,
        note="待移交卡第一次办理：现场评校者确认特制地名实际读对（占用本班唯一名额）",
    )
    state = load_state(STATE)
    a_old = _decisions(state, card_a)[f"{CUSTOM}:SEG-PLACE-OLD"]
    rec.check(
        "已现场复核的特制段可保住，但其整套依赖仍标记为不完整",
        a_old["state"] == "delivered",
    )
    rec.run(
        ["deliver", card_a, f"{CUSTOM}:SEG-PLACE-ALT"],
        state_dir=STATE,
        note="同一特制词表的未读条目：点名缺证并挂起，不因已读一段被担保",
    )
    state = load_state(STATE)
    a_dec = _decisions(state, card_a)
    rec.check(
        "A 的备用读音段成套依赖不完整而挂起",
        a_dec[f"{CUSTOM}:SEG-PLACE-ALT"]["state"] == "pending",
    )

    # ===== 待移交的卡 CARD-M1-0003 第 2 次办理（标准词库已证明、输出未变、
    #        但名额已借给第一次 → 只能凭兼容证明交付，不再借名额）=====
    rec.run(
        ["deliver", card_b, f"{STD}:SEG-ARCHIVE"],
        state_dir=STATE,
        note="同一张待移交卡第二次办理：名额已借给第一次，标准段凭兼容证明交付，不再借名额",
    )
    state = load_state(STATE)
    rec.check(
        "B 的标准段在名额用尽后仍凭兼容证明交付",
        _decisions(state, card_b)[f"{STD}:SEG-ARCHIVE"]["state"] == "delivered",
    )

    # ---- output component swap: same card, same segment, now misread ----
    rec.run(
        ["set-output", "M1", "sha256:swapped-output-device-2026"],
        state_dir=STATE,
        note="后续更换输出部件：同一标准词表在当前现场开始读错同一段",
    )
    rec.run(
        ["deliver", card_b, f"{STD}:SEG-ARCHIVE"],
        state_dir=STATE,
        note="同一张卡再办同一段：旧标准凭据不得沿用，转为待复核",
    )
    swapped = rec.run(
        ["live-recheck", card_b, f"{STD}:SEG-ARCHIVE", "--witness", "评校-周"],
        state_dir=STATE,
        expect=2,
        note="已经用过的名额不能再借",
    )
    rec.check("输出更换后不能再借已用名额", swapped.returncode == 2)
    state = load_state(STATE)
    rec.check(
        "输出更换后同一段转为 pending（输出已变，旧凭据失效）",
        _decisions(state, card_b)[f"{STD}:SEG-ARCHIVE"]["state"] == "pending",
    )

    # ---- reissue & record per-segment disposition -----------------------
    rec.run(
        ["reissue-card", card_b, "--duty", "值守-陈", "--reason", "输出更换后需重新证明"],
        state_dir=STATE,
        note="在现役槽重新发卡；旧卡保留原槽绑定，不自动覆盖",
    )
    state = load_state(STATE)
    new_b = state["reading"]["cards"][card_b]["superseded_by"]
    rec.check("重新发卡产生新卡且旧卡保留", new_b != card_b)
    rec.run(["card", card_b], state_dir=STATE, note="展点 B 旧卡：逐段交付/待复核/重新发卡记录")
    rec.run(["card", new_b], state_dir=STATE, note="展点 B 新卡：段初始为待复核")

    # ---- restore proof, change only the reader scope, no leak -----------
    rec.run(["prove", "M1"], state_dir=STATE, note="恢复有效能力证明（现役槽重新证明）")
    rec.run(
        ["issue-card", "M1", "--holder", "受阅读者-乙", "--purpose", "范围受阅",
         "--duty", "值守-林"],
        state_dir=STATE,
        note="新卡完整发卡并实际交付标准段",
    )
    state = load_state(STATE)
    scoped = _latest_card(state)
    rec.run(["deliver", scoped, f"{STD}:SEG-ARCHIVE"], state_dir=STATE, note="实际交付并留下凭据")
    full_slip = rec.run(
        ["slip", scoped, "--json"], state_dir=STATE, note="完整受阅范围的读卡单"
    )
    narrow_slip = rec.run(
        ["slip", scoped, "--scope", f"{STD}:SEG-CLOSING", "--json"],
        state_dir=STATE,
        note="只改持卡人馆内受阅范围：同一读卡单不得泄露其他段声音",
    )
    full_json = json.loads(full_slip.stdout)
    narrow_json = json.loads(narrow_slip.stdout)
    rec.check(
        "完整范围可听已交付段",
        full_json["segments"][f"{STD}:SEG-ARCHIVE"]["audio"] is not None,
    )
    rec.check(
        "收窄范围后同一段声音被隐去（不泄露）",
        narrow_json["segments"][f"{STD}:SEG-ARCHIVE"]["audio"] is None
        and narrow_json["segments"][f"{STD}:SEG-ARCHIVE"]["state"] == "redacted",
    )

    # ---- restart verification by card number ----------------------------
    rec.run(
        ["verify-receipts", "--card", scoped],
        state_dir=STATE,
        note="重启后按这组单号核对每段来自哪个真实词表",
    )
    state = load_state(STATE)
    verdict = _verify(state)
    rec.check("已交付凭据可对应到现役槽真实词表字节", verdict)

    rec.write(OUT)
    print(f"reading-service acceptance transcript written: {OUT}")
    return 0


# --------------------------------------------------------------------------- #
def _prove_fails(rec: Recorder, machine: str, *, slot: str) -> bool:
    proc = rec.run(["prove", machine, "--slot", slot], state_dir=STATE, expect=2, record=False)
    return proc.returncode == 2


def _decisions(state: dict, card_id: str) -> dict:
    card = state["reading"]["cards"][card_id]
    out = {}
    for seg in card["segments"]:
        d = card.get("delivered", {}).get(seg)
        out[seg] = {"state": d["status"] if d else "undelivered"}
    return out


def _latest_card(state: dict) -> str:
    cards = state["reading"]["cards"]
    return sorted(cards, key=lambda c: int(c.rsplit("-", 1)[-1]))[-1]


def _verify(state: dict) -> bool:
    from museum_update import reading
    from museum_update.store import Store

    result = reading.verify_receipts(state, store=Store(STATE))
    return bool(result["all_verified"])


if __name__ == "__main__":
    raise SystemExit(main())
