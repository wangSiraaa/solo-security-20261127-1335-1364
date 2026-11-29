#!/usr/bin/env python3
"""End-to-end sealing-to-borrow demonstration through the real CLI.

Covers both witness services (clock and relay), two pairs per service, the
contract counterfactuals, and a second entry (new film + rollback restart) whose
result is queryable by a single pair number from either museum's side.

The transcript is written to ``records/witness-borrow-demo.md``.  All state is
produced by the CLI and read back from persisted JSON.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from demo_lib import Recorder  # noqa: E402

STATE = ROOT / "state" / "witness-borrow"
OUT = ROOT / "records" / "witness-borrow-demo.md"
PACKAGE = "packages/gen6"
CAL = {"trusted_from_shift": 0, "trusted_at_local_tick": 0.0}

FILM_A = "sha256:" + "a" * 64
FILM_B = "sha256:" + "b" * 64


def load_state(state_dir: Path) -> dict:
    return json.loads((state_dir / "controller-state.json").read_text(encoding="utf-8"))


def bring_gen6(rec: Recorder, state: Path, machine: str, order_suffix: str = "") -> None:
    """Install approved gen6 onto a machine and boot it to success."""
    order = ROOT / "state" / f"order-{machine}-{order_suffix or 'g6'}.json"
    order.write_text(
        json.dumps(
            {
                "order_id": f"TICKET-{machine}-G6{('-' + order_suffix) if order_suffix else ''}",
                "package_order_id": "ORD-G6-001",
                "machine": machine,
                "package": PACKAGE,
                "target_slot": "b",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    rec.run(["install", str(order)], state_dir=state, note=f"{machine} 写入获准第六代并试启")
    rec.run(["boot", machine, "--result", "pass", "--note", "试启合格，进入工作状态"], state_dir=state)


def seal(rec: Recorder, state: Path, machine: str, film: str, *, note: str = "", extra=None):
    args = ["seal", machine, "--film", film, "--json"]
    if extra:
        args.extend(extra)
    if note:
        args.extend(["--note", note])
    proc = rec.run(args, state_dir=state, note=note or None, record=True)
    return json.loads(proc.stdout)


def submit(rec: Recorder, state: Path, pair: str, a: str, b: str, loan: str, master: str, venue: str, arrive=None, note=""):
    args = ["pair-submit", pair, "--seal-a", a, "--seal-b", b, "--loan", loan, "--master", master, "--venue", venue, "--json"]
    for who in arrive or []:
        args.extend(["--arrive", who])
    if note:
        args.extend(["--note", note])
    proc = rec.run(args, state_dir=state, note=note or None, record=True)
    return json.loads(proc.stdout)


def main() -> int:
    rec = Recorder(
        "封存见证与借片窗口：从两馆封存到唯一借用件",
        "本记录由 `scripts/witness_borrow_demo.py` 通过真实 CLI 实际执行生成。"
        "两台馆内离线控制器各自安装一种见证头；封存单以真实成功开机为根；借片窗口只凭可核对证据定先后。",
    )
    shutil.rmtree(STATE, ignore_errors=True)
    rec.run(["init", "--force"], state_dir=STATE, note="建立三台模拟机；甲机已有一次第六代成功开机身份")

    # Bring 乙机 onto approved gen6 so both museums have a real successful boot.
    bring_gen6(rec, STATE, "M2")

    # ------------------------------------------------------------------
    # Service A: clock heads.  Calibration allowed; ranges are a tolerance.
    # ------------------------------------------------------------------
    rec.run(
        ["witness-install", "M1", "--service", "clock", "--drift-bound", "1", "--json"],
        state_dir=STATE,
        note="开馆前甲、乙两馆都选用同一套钟头服务（漂移上限 1 刻度）",
    )
    rec.run(
        ["witness-install", "M2", "--service", "clock", "--drift-bound", "1", "--json"],
        state_dir=STATE,
        note="乙馆安装同型钟头",
    )

    rec.run(
        ["loan-register", "LOAN-A", "--film", FILM_A, "--territory", "甲馆", "--territory", "乙馆"],
        state_dir=STATE,
        note="登记当期首展借约：涵盖甲、乙两馆",
    )
    rec.run(
        ["master-register", "MASTER-A", "--film", FILM_A],
        state_dir=STATE,
        note="登记实际在库的唯一母版",
    )

    # Pair 1: no courier between museums.  Jia 10-12, Yi 20-22 -> disjoint.
    s1j = seal(rec, STATE, "M1", FILM_A, note="甲馆封存（本地刻度 11，可能时间 10–12）", extra=["--local-tick", "11"])
    s1y = seal(rec, STATE, "M2", FILM_A, note="乙馆封存（本地刻度 21，可能时间 20–22）", extra=["--local-tick", "21"])
    p1 = submit(rec, STATE, "PAIR-A1", s1j["seal_id"], s1y["seal_id"], "LOAN-A", "MASTER-A", "甲馆",
                arrive=["乙", "甲"], note="第一对：两馆之间没有人传过收条；收件先后为 乙→甲，但不作证据")
    rec.check("第一对：钟头范围不交叠，证据可定甲在先，签发借用件", p1["status"] == "issued" and p1["ordering"]["earlier"] == "A")
    rec.check("第一对：母版已借出，唯一借用件存在", p1["borrow_slip"]["slip_id"] == "BORROW-PAIR-A1")
    rec.check("第一对：收件顺序仅记录、不作证据", p1["arrival_order_is_evidence"] is False)

    # Pair 2: both fall at 30-33; no exchanged receipt, so ranges overlap.
    rec.run(
        ["master-register", "MASTER-A2", "--film", FILM_A],
        state_dir=STATE,
        note="另登记一份仍在库的母版，用于观察未决时母版是否留库",
    )
    s2j = seal(rec, STATE, "M1", FILM_A, note="甲馆封存（本地刻度 31.5，可能 30.5–32.5）", extra=["--local-tick", "31.5"])
    s2y = seal(rec, STATE, "M2", FILM_A, note="乙馆封存（本地刻度 31.5；与甲时间范围交叠）", extra=["--local-tick", "31.5"])
    p2 = submit(rec, STATE, "PAIR-A2", s2j["seal_id"], s2y["seal_id"], "LOAN-A", "MASTER-A2", "甲馆",
                note="第二对：两馆时间范围都落在 30–33，双方都能查到未决及原因")
    rec.check("第二对：时间交叠，无交换消息时不能定序，保留双方申领", p2["status"] == "pending" and p2["ordering"]["earlier"] == "undetermined")
    rec.check("第二对：未决时母版留在库，未签出", p2["master"]["status"] == "in_vault" and p2["borrow_slip"] is None)

    # Counterfactual 1: only relax the calibration bound so ranges overlap.
    wi = rec.run(
        ["pair-whatif", s1j["seal_id"], s1y["seal_id"], "--clock-drift", "6", "--json"],
        state_dir=STATE,
        note="反事实一：仅放宽校准界限，使第一对两段时间交叠",
    )
    w1 = json.loads(wi.stdout)
    rec.check("放宽校准界限后，原本可发的第一对变为未决", w1["earlier"] == "undetermined")

    # Counterfactual 2: territory changed to exclude the venue (keep evidence).
    rec.run(
        ["loan-register", "LOAN-A-NARROW", "--film", FILM_A, "--territory", "乙馆"],
        state_dir=STATE,
        note="反事实二：保持原证据，另立一份不涵盖甲馆的当期借约",
    )
    p3 = submit(rec, STATE, "PAIR-A3", s1j["seal_id"], s1y["seal_id"], "LOAN-A-NARROW", "MASTER-A2", "甲馆",
                note="同一对封存单、可定甲在先，但借约地域不涵盖甲馆")
    rec.check("地域不涵盖时仍可查先后（甲先），但不得签出母版", p3["ordering"]["earlier"] == "A" and p3["status"] == "pending")
    rec.check("地域不符时母版留在库", p3["master"]["status"] == "in_vault")

    # ------------------------------------------------------------------
    # Service B: relay heads (separate state, same service at both sites).
    # ------------------------------------------------------------------
    relay_state = ROOT / "state" / "witness-borrow-relay"
    shutil.rmtree(relay_state, ignore_errors=True)
    rec.run(["init", "--force"], state_dir=relay_state, note="另取干净状态演示接力头服务")
    bring_gen6(rec, relay_state, "M2")
    rec.run(["witness-install", "M1", "--service", "relay"], state_dir=relay_state, note="甲馆安装接力头（不签墙钟）")
    rec.run(["witness-install", "M2", "--service", "relay"], state_dir=relay_state, note="乙馆安装同型接力头")
    rec.run(
        ["loan-register", "LOAN-R", "--film", FILM_A, "--territory", "甲馆", "--territory", "乙馆"],
        state_dir=relay_state,
        note="登记首展借约",
    )
    rec.run(["master-register", "MASTER-R", "--film", FILM_A], state_dir=relay_state, note="登记在库母版")

    # Pair 1: two genesis chains, no courier -> never merged.
    r1j = seal(rec, relay_state, "M1", FILM_A, note="甲馆接力封存（链首）")
    r1y = seal(rec, relay_state, "M2", FILM_A, note="乙馆接力封存（另一条链首，未读到甲）")
    rp1 = submit(rec, relay_state, "PAIR-R1", r1j["seal_id"], r1y["seal_id"], "LOAN-R", "MASTER-R", "甲馆",
                 note="第一对：两条从未汇合的链各走一步，不能比较")
    rec.check("接力头：两条未汇合链不能定序，未决", rp1["status"] == "pending" and rp1["ordering"]["earlier"] == "undetermined")
    rec.check("接力头：未决时母版留在库", rp1["master"]["status"] == "in_vault")

    # Pair 2: the courier carried Jia's just-issued receipt to Yi before sealing.
    r2j = seal(rec, relay_state, "M1", FILM_A, note="甲馆新封存（快递员取走实体收条）")
    r2y = seal(rec, relay_state, "M2", FILM_A,
               note="乙馆封存前先读到甲刚出的前一张收条", extra=["--previous-seal", r2j["seal_id"]])
    rp2 = submit(rec, relay_state, "PAIR-R2", r2j["seal_id"], r2y["seal_id"], "LOAN-R", "MASTER-R", "甲馆",
                 note="第二对：乙的封存员操作前实际拿到甲刚出的收条")
    rec.check("接力头：可核对前序关系，签出实件且甲在先", rp2["status"] == "issued" and rp2["ordering"]["earlier"] == "A")

    # Counterfactual 3: drop the predecessor Yi actually received -> undetermined.
    wi2 = rec.run(
        ["pair-whatif", r2j["seal_id"], r2y["seal_id"], "--drop-predecessor", "--json"],
        state_dir=relay_state,
        note="反事实三：撤去乙实际收到的前序收条",
    )
    w2 = json.loads(wi2.stdout)
    rec.check("撤去前序收条后，原本可发的第二对回到未决", w2["earlier"] == "undetermined")

    # ------------------------------------------------------------------
    # Second entry: new film digest + rollback restart; results by one number.
    # ------------------------------------------------------------------
    rec.run(
        ["power-loss", "M1", "--note", "第二入口前掉电，本地计数可能重头开始"],
        state_dir=STATE,
        note="第二入口：记录一次掉电（本地计数可能重头开始）",
    )
    # A failure rolls M2 back to gen5, producing a new successful-boot identity.
    rec.run(
        ["boot", "M2", "--result", "fail", "--note", "回退重启：第六代自检失败，切回第五代"],
        state_dir=STATE,
        note="乙机回退重启，产生新的成功开机身份",
    )
    st = load_state(STATE)
    m2boots = st["machines"]["M2"]["successful_boots"]
    rec.check("回退后乙机拥有新的成功开机身份", m2boots[-1]["generation"] == 5 and m2boots[-1]["epoch"] != m2boots[0]["epoch"])

    s3j = seal(rec, STATE, "M1", FILM_B, note="甲馆为新底片封存（掉电后用持久成功启动台账认定身份）", extra=["--local-tick", "5"])
    s3y = seal(rec, STATE, "M2", FILM_B, note="乙馆回退后为新底片封存（新开机身份）", extra=["--local-tick", "15"])
    rec.run(["loan-register", "LOAN-B", "--film", FILM_B, "--territory", "甲馆", "--territory", "乙馆"], state_dir=STATE)
    rec.run(["master-register", "MASTER-B", "--film", FILM_B], state_dir=STATE, note="登记新底片的在库母版")
    p4 = submit(rec, STATE, "PAIR-B1", s3j["seal_id"], s3y["seal_id"], "LOAN-B", "MASTER-B", "乙馆",
                note="新底片的一对：甲 4–6 与乙 14–16 不交叠")
    rec.check("第二入口：新底片在回退重启后仍可签发并借出", p4["status"] == "issued" and p4["borrow_slip"]["slip_id"] == "BORROW-PAIR-B1")
    rec.check("第二入口：乙馆的新开机身份被绑定", s3y["boot"]["generation"] == 5)

    # A late pair for the already-dispatched MASTER-B must never re-lend it.
    s4j = seal(rec, STATE, "M1", FILM_B, note="甲馆：为已借出的底片再送一张新封存", extra=["--local-tick", "40"])
    s4y = seal(rec, STATE, "M2", FILM_B, note="乙馆：为已借出的底片再送一张新封存", extra=["--local-tick", "50"])
    p5 = submit(rec, STATE, "PAIR-B2", s4j["seal_id"], s4y["seal_id"], "LOAN-B", "MASTER-B", "乙馆",
                note="迟到的另一对：母版已借出，登记后不得重复借出")
    rec.check(
        "借用已生效后迟到的单保留申领、母版不重借",
        p5["status"] == "pending" and p5["master"]["status"] == "on_loan" and p5["borrow_slip"] is None,
    )

    # Both museums can retrieve the outcome by the single pair number.
    for requester in ("出借馆", "申请馆"):
        rec.run(
            ["lookup", "PAIR-B1", "--json"],
            state_dir=STATE,
            note=f"{requester}凭本次单号 PAIR-B1 查回处理结果",
        )
    look = json.loads(rec.run(["lookup", "BORROW-PAIR-B1", "--json"], state_dir=STATE, record=False).stdout)
    rec.check("凭单号可查回借用件及其申领对", look["kind"] == "slip" and look["pair"]["pair_id"] == "PAIR-B1")

    # A query from the other side still sees the pair and its unique slip.
    rec.run(["pair-show", "PAIR-A1"], state_dir=STATE, note="任一馆均可用申领对号查回第一对结果")

    rec.write(OUT)
    print(f"witness/borrow transcript written: {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
