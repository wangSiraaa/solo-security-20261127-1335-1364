"""End-to-end demo: the duty officer's shift on the training machine.

Run with ``python -m isolation``.  It walks the scenario from the prompt:

1. The institution signs its own demands + workstation commitments (+ a batch
   quota and a clearing receipt).  A supplier "compatibility group" is offered
   as a hint and ignored.
2. Two orders are each schedulable alone, but together infeasible.  We print the
   Hall witness and *independently re-verify* it from the signed records,
   showing why the rejection is justified.
3. A second business day's feasible allocation is re-verified after a shift
   change.
4. We plan two mutually isolated transfer routes (one relay each, with clearing
   turnaround), and attempt delivery: a stale work order that secretly reuses a
   cabinet is refused, while the legitimate other order still delivers.
5. A clearing receipt is postponed; an already-verified relay must be redone.
"""

from __future__ import annotations

from isolation import (
    Engine,
    Feasible,
    Infeasible,
    HallWitness,
    Key,
    KeyRing,
    Ledger,
    Item,
    Requirement,
    Commitment,
    Slot,
    WorkOrder,
    ClearingReceipt,
    ClearingBook,
    Quota,
    plan_two_isolated_routes,
    validate_plan,
    validate_work_order,
    deliver,
    redeliver_after_receipt,
    sign_record,
    sign_quota,
    sign_clearing_receipt,
    augmenting_process,
    withdrawal_impact,
)


def hr(title: str) -> None:
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def mk_slot(sid, ws, cab, day, start, end, vaults):
    return Slot(sid, ws, cab, day, start, end, frozenset(vaults))


def main() -> None:
    key = Key.generate("institution")
    ring = KeyRing({key.key_id: key})
    ledger = Ledger(ring)

    # --- signed items + demands ------------------------------------------- #
    hr("1. Institution signs its own demands, commitments, quota, receipt")
    for iid, vault in (("jade-a", "private"), ("jade-b", "private"), ("bronze", "public")):
        ledger.add_item(Item(iid, iid, vault))

    def req(rid, iid, vault, day, batch):
        r = Requirement(rid, iid, vault, day, batch)
        ledger.add_requirement(sign_record(r, key))
        return r

    ra = req("req-A", "jade-a", "private", 7, "SEAL-7")
    rb = req("req-B", "jade-b", "private", 7, "SEAL-7")

    # day 7: only ONE window admits private items (the obstruction)
    ledger.add_commitment(sign_record(Commitment("cm-1", "W1", 7, 0, (
        mk_slot("s-priv", "W1", "CAB-1", 7, 0, 2, ["private"]),
    )), key))
    ledger.add_commitment(sign_record(Commitment("cm-2", "W2", 7, 0, (
        mk_slot("s-pub", "W2", "CAB-2", 7, 0, 2, ["public"]),
    )), key))

    quota = Quota("Q-SEAL-7", "SEAL-7", 7, 2)
    q_env = sign_quota(quota, key)
    book = ClearingBook(ledger)
    book.add(sign_clearing_receipt(ClearingReceipt("CR-W1", "W1", 7, 0), key))

    print(f"signed demands: {ra.req_id} (private), {rb.req_id} (private), day 7, batch SEAL-7")
    print(f"signed quota   : {quota.batch_no} allows up to {quota.max_served} served")
    print("supplier hint  : {'s-pub': 'accepts private'}  (NOT trusted)")

    # --- the core claim --------------------------------------------------- #
    hr("2. Supplier claims both isolation orders cannot be taken together")
    eng = Engine(ledger)
    alone_a = eng.decide(["req-A"])
    alone_b = eng.decide(["req-B"])
    both = eng.decide(["req-A", "req-B"], supplier_groups={"s-pub": ["private"]})
    print(f"  req-A alone : {'feasible' if alone_a.feasible else 'infeasible'}")
    print(f"  req-B alone : {'feasible' if alone_b.feasible else 'infeasible'}")
    print(f"  together    : {'feasible' if both.feasible else 'INFEASIBLE'}")

    assert isinstance(both, Infeasible) and isinstance(both.witness, HallWitness)
    ok, msg = both.witness.verify(ledger)
    print(f"\n  independent re-verification of the witness: {'VALID' if ok else 'INVALID'}")
    print(f"    {msg}")
    desc = both.witness.describe(ledger)
    print(f"    S = {desc['req_ids']}   N(S) = {desc['N_S']}   |S|={desc['S_size']}  |N(S)|={desc['N_S_size']}")
    print("  -> the rejection is justified by a Hall violator recomputed from signed slots.")

    # supplier tampering with its hint cannot rescue the rejection
    both2 = eng.decide(["req-A", "req-B"], supplier_groups={"s-priv": ["public"]})
    print(f"  supplier re-labelled a compatibility group; verdict still: "
          f"{'feasible' if both2.feasible else 'INFEASIBLE'}")

    # --- feasible day + shift change re-verification --------------------- #
    hr("3. A feasible day, re-verified after a shift change")
    rc = Requirement("req-C", "bronze", "public", 8, "SEAL-8")
    ledger.add_requirement(sign_record(rc, key))
    ledger.add_commitment(sign_record(Commitment("cm-3", "W3", 8, 1, (
        mk_slot("s-pub2", "W3", "CAB-3", 8, 0, 2, ["public", "private"]),
    )), key))
    eng2 = Engine(ledger)
    v = eng2.decide(["req-C"])
    assert isinstance(v, Feasible)
    ledger.rotate_key(Key.generate("institution-shift2"))
    print(f"  re-verified signed records after key rotation: {ledger.reverify()}")
    ok, issues = eng2.verify_allocation(v.allocation)
    print(f"  allocation {v.allocation} re-verifies: {ok} {issues or ''}")

    # --- two isolated transfer routes + stale work order ----------------- #
    hr("4. Two mutually isolated routes (one relay each), stale work-order audit")
    ledger.add_commitment(sign_record(Commitment("cm-4", "W4", 9, 1, (
        mk_slot("x1", "W4", "CAB-A1", 9, 0, 2, ["public"]),
    )), key))
    ledger.add_commitment(sign_record(Commitment("cm-5", "W5", 9, 1, (
        mk_slot("x2", "W5", "CAB-A2", 9, 3, 5, ["public"]),
    )), key))
    ledger.add_commitment(sign_record(Commitment("cm-6", "W6", 9, 2, (
        mk_slot("y1", "W6", "CAB-B1", 9, 0, 2, ["public"]),
    )), key))
    ledger.add_commitment(sign_record(Commitment("cm-7", "W7", 9, 2, (
        mk_slot("y2", "W7", "CAB-B2", 9, 3, 5, ["public"]),
    )), key))
    # a duplicate-looking signed slot on CAB-A1, used to build the stale order
    ledger.add_commitment(sign_record(Commitment("cm-8", "W8", 9, 0, (
        mk_slot("x1-dup", "W8", "CAB-A1", 9, 0, 2, ["public"]),
    )), key))
    # an ALTERNATE second leg for req-X (different cabinet + workstation), so a
    # postponed clearing receipt can still be absorbed by redoing the relay.
    ledger.add_commitment(sign_record(Commitment("cm-9", "W9", 9, 1, (
        mk_slot("x2-alt", "W9", "CAB-A3", 9, 3, 5, ["public"]),
    )), key))

    rx = Requirement("req-X", "bronze", "public", 9, "SEAL-9")
    ry = Requirement("req-Y", "bronze", "public", 9, "SEAL-9")
    ledger.add_requirement(sign_record(rx, key))
    ledger.add_requirement(sign_record(ry, key))

    plan = plan_two_isolated_routes(ledger, "req-X", "req-Y")
    plan_ok, plan_issues = validate_plan(ledger, plan)
    print(f"  two-route plan validates: {plan_ok} {plan_issues or ''}")
    for route in plan.routes:
        cabs = route.cabinets()
        relay = sum(1 for a, b in zip(cabs, cabs[1:]) if a != b)
        print(f"    {route.req_id}: {[l.slot_id for l in route.legs]} cabinets={cabs} relays={relay}")

    from isolation import Leg

    stale = WorkOrder("req-X", (
        Leg("x1", "CAB-A1", "W4", 0, 2),
        Leg("x1-dup", "CAB-A1", "W8", 0, 2),  # same cabinet, overlapping time
    ))
    ok_s, iss_s = validate_work_order(ledger, plan, stale)
    print(f"\n  stale work order for req-X accepted? {ok_s}  -> {'; '.join(iss_s)}")
    delivered_stale, msg_stale = deliver(ledger, plan, stale)
    print(f"  deliver(stale): {delivered_stale}  ({msg_stale})")

    legit = next(r for r in plan.routes if r.req_id == "req-Y")
    good = WorkOrder("req-Y", tuple(legit.legs))
    delivered_good, msg_good = deliver(ledger, plan, good)
    print(f"  deliver(legit req-Y): {delivered_good}  ({msg_good})")
    print("  -> the stale order is refused, yet the legitimate order still delivers.")

    # --- postponed clearing receipt -> redo the relay -------------------- #
    hr("5. Institution postpones a clearing receipt -> redo the relay")
    print(f"  before: validate(plan) = {validate_plan(ledger, plan, clearing=book)[0]}")
    book.add(sign_clearing_receipt(ClearingReceipt("CR-W5", "W5", 9, 9), key))
    ok_after, issues_after = validate_plan(ledger, plan, clearing=book)
    print(f"  after postponing W5 clearing to t=9: valid = {ok_after}")
    for i in issues_after:
        print(f"    - {i}")
    new_plan, notes = redeliver_after_receipt(ledger, plan, book)
    if new_plan is not None:
        print(f"  relay redone: new plan validates = "
              f"{validate_plan(ledger, new_plan, clearing=book)[0]}")
    else:
        print("  relay cannot be redone with surviving windows; allocation must be re-made.")
        for n in notes:
            print(f"    - {n}")

    # --- augmenting / withdrawal (the other option) ---------------------- #
    hr("6. Incremental quota: augmenting process + workstation withdrawal")
    cur = {"req-A": "s-priv"}
    flips = augmenting_process(ledger, "req-B", cur)
    print(f"  augmenting process to fit req-B next to req-A: "
          f"{'none (blocked by signed capacity)' if flips is None else flips}")
    impact = withdrawal_impact(ledger, {"req-C": "s-pub2"}, ["W3"])
    print(f"  withdrawing W3 affects: {dict(impact.affected) or 'nothing'}")


if __name__ == "__main__":
    main()
