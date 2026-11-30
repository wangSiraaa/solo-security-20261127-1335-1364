"""End-to-end demo of cross-station same-event pairing (fictional rig).

Run:  python3 demo_pairing.py

Walks the headline small shift: north reads at local times 10/14/18, south
holds readings at 12/16 and one explicit signed missing cell, and shows what
each reviewed strategy and the release layer are allowed to conclude.
"""

from __future__ import annotations

from probestation.pairing import (
    DeliveryLedger,
    DeliveryPolicy,
    PairRequest,
    decide,
    pair_shift,
    verify_dual_shift,
    view_for,
)
from probestation.pairing.scenarios import (
    COMBO_X,
    N10,
    N14,
    N18,
    RECEIVER_ALLOWED,
    RECEIVER_RESTRICTED,
    S12,
    S16,
    request_for_north14,
    run_pairing,
    standard_policy,
    worked_shift_ambiguous_sign,
    worked_shift_exact_plus2,
    worked_shift_marker_gap,
    worked_shift_stale_probe,
    worked_shift_wrong_combo,
)


def hr(title: str) -> None:
    print()
    print("=" * 72)
    print(title)
    print("=" * 72)


def show(pairing) -> None:
    for o in pairing.outcomes:
        if o.status == "fixed":
            e = o.fixed_partner
            print(f"  北台 {o.north_id}(本地{o.north_time}) -> 南台 {e.south_id}"
                  f"(本地{e.south_time})  确证同次  delta={e.delta}  组合={e.combo}")
        elif o.status == "missing_only":
            print(f"  北台 {o.north_id}(本地{o.north_time}) -> 仅能对应南台缺格 "
                  f"{o.missing_met}（班初/班末）")
        elif o.status == "uncovered":
            print(f"  北台 {o.north_id}(本地{o.north_time}) -> 不可确定（无完整对齐/缺口）")
            print(f"      原因：{o.reason}")
        else:
            cands = ", ".join(f"{e.south_id}(delta={e.delta})" for e in o.partners) or "无实读候选"
            miss = f"，缺格{o.missing_met}" if o.missing_met else ""
            print(f"  北台 {o.north_id}(本地{o.north_time}) -> 待定：{cands}{miss}")
            print(f"      原因：{o.reason}")
    for g in pairing.gaps:
        print(f"  缺口：北台本地 {g.get('north_time')} -- {g['reason']}")


def main() -> None:
    hr("0. 可靠对时（南台恰快 +2）：低点先在北台 14 出现")
    built = worked_shift_exact_plus2()
    verified = verify_dual_shift(built.shift, built.keybook)
    print("  验签拒绝项:", [(r.label, r.reason) for r in verified.rejected] or "无")
    for strategy in ("offset-bound", "marker-lock"):
        print(f"  -- 策略 {strategy} --")
        _, pairing = run_pairing(built, strategy)
        show(pairing)
    edge = pair_shift(verified).outcome_for(N14).fixed_partner
    print(f"\n  结论：北台 14 与南台 {edge.south_id} 是同一次加压（不是按编号近或读数近）。")

    hr("1. 授权及限量内交件，再申请同一对则记为已交")
    policy = standard_policy()
    ledger = DeliveryLedger()
    first = decide(request_for_north14(), pair_shift(verified), policy, ledger, verified)
    for d in first:
        print(f"  {d.north_id}: {d.status} -> {d.key()}")
    second = decide(request_for_north14(), pair_shift(verified), policy, ledger, verified)
    for d in second:
        print(f"  再次申请 {d.north_id}: {d.status}")

    hr("2. 只把批准的时间差改为 -2 或 +2：北台 14 必须待定")
    amb = worked_shift_ambiguous_sign()
    v_amb = verify_dual_shift(amb.shift, amb.keybook)
    pairing = pair_shift(v_amb, "offset-bound")
    show(pairing)
    decisions = decide(request_for_north14(), pairing, standard_policy(),
                       DeliveryLedger(), v_amb)
    print("  交件决定:", [(d.north_id, d.status) for d in decisions])

    hr("3. 确证配对落在客户不能收取的夹具组合：挡住，且不可见内部值")
    wrong = worked_shift_wrong_combo()
    v_wrong = verify_dual_shift(wrong.shift, wrong.keybook)
    p_wrong = pair_shift(v_wrong)
    print("  引擎层（组合不符，无完整对齐）:")
    show(p_wrong)
    # Even when timing is certain, an unauthorised combo is withheld.
    certain = pair_shift(verified)
    policy_r = DeliveryPolicy.from_map({RECEIVER_RESTRICTED: ("FX-NONE",)})
    req_r = PairRequest("APP-R", RECEIVER_RESTRICTED, (N14,), 1, ("FX-NONE",))
    d_r = decide(req_r, certain, policy_r, DeliveryLedger(), verified)
    print("  受限申请人:", [(d.north_id, d.status, "redacted" if d.redacted else "") for d in d_r])
    print("  可见视图:", view_for(RECEIVER_RESTRICTED, d_r, policy_r))

    hr("4. 共同标记未被双方确认：未共同确认的区间留缺口")
    gap = worked_shift_marker_gap()
    v_gap = verify_dual_shift(gap.shift, gap.keybook)
    print("  被拒标记证据:", [(r.label, r.reason) for r in v_gap.rejected])
    print("  -- marker-lock：只在共同确认段内核配，其余留缺口 --")
    show(pair_shift(v_gap, "marker-lock"))
    print("  -- offset-bound：外推有界包络，保全各自本地时刻 --")
    show(pair_shift(v_gap, "offset-bound"))

    hr("5. 旧班次探头收据：时钟配对保留，但无本班定名依据，不交")
    stale = worked_shift_stale_probe()
    v_stale = verify_dual_shift(stale.shift, stale.keybook)
    p_stale = pair_shift(v_stale)
    print("  北台已认证探头:", v_stale.north.authenticated or "无（旧 nonce 收据被拒）")
    d_stale = decide(request_for_north14(), p_stale, standard_policy(),
                     DeliveryLedger(), v_stale)
    print("  交件决定:", [(d.north_id, d.status) for d in d_stale])

    print("\n完成：确证的北台14配对真实交出；无证、越权、歧义与缺口一律挡住，全程未追加测量。")


if __name__ == "__main__":
    main()
