# Isolation service scheduler — design & metaphor map

This project answers the core question:

> An outsourced scheduler claims two collectible-isolation orders cannot both be
> taken. How can the institution **independently prove** that this rejection is
> justified?

The institution never delegates *who gets served*. It signs its own **demands**
and **workstation commitments**, and only accepts feasibility / infeasibility
evidence that can be **recomputed** from those signed records. Supplier-supplied
"compatibility groups" are hints and are never a basis for a decision.

## Metaphor → data

| Story term                         | Code concept |
|------------------------------------|--------------|
| collectible / 藏品                  | `Requirement` (item, vault class, business day, batch no.) |
| public / private / holding vault   | `vault` field: `public`, `private`, `holding` |
| isolation order / 隔离单            | a `Requirement` in a batch for one business day |
| service window / 工位时段           | `Slot` (workstation, cabinet, [start,end), allowed vault classes) |
| workstation / 工位                 | `Workstation` with `changeover` = clearing turnaround |
| cabinet / 柜                       | `Slot.cabinet_id` |
| institution-signed demand          | `Ledger.add_requirement(signed)` |
| institution-signed commitment      | `Ledger.add_commitment(signed)` |
| rejection / 拒单                   | `Infeasible` with an independently verifiable witness |
| tight-constraint witness           | `HallWitness` — a Hall violator `|N(S)| < |S|` |
| sealing batch / 封存批号            | `Requirement.batch_no` |
| transfer route / 传送              | `Route` of two `Leg`s = one cabinet-to-cabinet relay |
| receipt / 签收单                   | `Receipt` |

## Trust model

* `Ledger` verifies every signed record on ingress with the institution key
  (`signing.verify_record`). Unsigned or tampered records are rejected.
* The engine reads **only** from the verified ledger.
* `HallWitness.verify(ledger)` / `CoreWitness.verify(ledger)` recompute the
  proof from the signed records — no trust in the scheduler required.
* `decide(..., supplier_groups=...)` accepts supplier hints but **ignores them**
  for both the decision and the certificate.

## What is implemented

1. **Feasibility + certificate** (`engine.decide`)
   * `HallWitness`: set `S` of orders whose eligible slots `N(S)` are fewer than
     `|S|` — a genuine matching obstruction. Recomputed from signed slots.
   * `CoreWitness`: a minimal infeasible core (used when a perfect eligibility
     matching exists but concrete time/cabinet/clearing conflicts make it
     impossible). Verified by exact re-search of the subset plus one-removal
     minimality.
   * Supplier `supplier_groups=` is accepted but **ignored** in the decision and
     certificate; re-labelling it cannot turn a justified rejection into an
     acceptance.
2. **Allocation re-verification** (`engine.verify_allocation`): recomputes every
   constraint after a "shift change"; `ledger.rotate_key` + `ledger.reverify()`
   prove records signed before the rotation still verify, and
   `archive_requirement` / `restore_requirement` round-trip restored demands.
3. **Two mutually isolated transfer routes** (`routes.plan_two_isolated_routes`)
   with per-workstation clearing/changeover and **exactly one cabinet-to-cabinet
   relay** per route; `routes.validate_plan` re-checks a plan (and can apply
   signed **clearing receipts**).
4. **Work-order audit** (`routes.validate_work_order` / `deliver`): catches a
   stale order whose segments share one cabinet, while the legitimate order
   still delivers on its isolated route.
5. **Clearing-receipt postponement** (`routes.redeliver_after_receipt`): a
   verified relay that a later receipt invalidates is rebuilt (or reports that
   the allocation must be redone).
6. **Incremental quotas / augmenting** (`quota.py`): institution-signed quotas,
   an inspectable augmenting/exchange `Flip` process (re-verified by the engine),
   and workstation-withdrawal impact analysis (`withdrawal_impact` /
   `revalidate_after_withdrawal`).

## Guarantees exercised by the tests

* A **private** item can never be "completed" on a **public-only** window even
  if it "fits" — `verify_allocation` rejects the vault mismatch.
* Two orders **each schedulable alone** can be **jointly infeasible**; the
  verdict carries a witness that a fresh verifier recomputes from signed records
  alone.
* The exact solver and every witness are **cross-checked against brute-force
  enumeration** over randomized signed instances (see
  `SolverCrossCheckTests`).

## Running

```bash
python -m unittest discover -s tests -t . -v
python -m isolation          # end-to-end demo
```

