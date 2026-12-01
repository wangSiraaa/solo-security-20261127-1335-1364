#!/usr/bin/env python3
"""Self-checking tests for the pre-class claim / ticket subsystem.

    python3 test_claims.py
"""
import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from platedoc import issue, layout, regions, claims, coordination
from platedoc.pngcodec import read_png, write_png, Image
from platedoc.transforms import crop, rotate_k, scale_nn, quantize
from platedoc.common import sha256_hex

FAILED = []


def check(name, cond, detail=""):
    print("[%s] %s %s" % ("ok" if cond else "FAIL", name, detail))
    if not cond:
        FAILED.append(name)


def _seed(tag):
    return hashlib.sha256(b"test-desk" + tag).digest()


R = regions.CLAIM_REGION_RECTS
_MAN = None
_SPEC = None
_PLATE = None


def _setup():
    global _MAN, _SPEC, _PLATE
    built = layout.build_manifest(
        [{"comp": c, "edition": e, "title": ""}
         for c in (0, 1, 2) for e in range(6)], b"\x99" * 32)
    _MAN = built["manifest"]
    _SPEC = layout.layout_spec()
    img, _, _ = issue.render_edition(0, 0)
    _PLATE = img


def piece(rid, rot=0, fac=1, qb=8):
    p = scale_nn(rotate_k(crop(_PLATE, *R[rid]), rot), fac)
    if qb < 8:
        p = quantize(p, qb)
    return p


def classify(rid, **kw):
    return regions.classify_piece(piece(rid, **kw), _MAN, _SPEC)


def test_region_invariance():
    ok = True
    for rid in ("A", "B", "C"):
        for rot in range(4):
            for fac in (1, 2):
                for qb in (8, 6, 4):
                    c = classify(rid, rot=rot, fac=fac, qb=qb)
                    if c["member_regions"] != [rid] or \
                            c["canonical_range"] != list(R[rid]):
                        ok = False
    check("region identified as canonical range across rot/scale/quant", ok)


def test_partial_piece_still_region():
    # a small sub-crop of A must still resolve to A's canonical region
    x0, y0, x1, y1 = R["A"]
    sub = crop(_PLATE, x0 + 32, y0 + 32, x1 - 32, y1 - 32)
    c = regions.classify_piece(sub, _MAN, _SPEC)
    check("partial crop still maps to A", c["member_regions"] == ["A"],
          str(c["member_regions"]))


def test_xor_and_neutral():
    eng = claims.ClaimEngine()
    p = eng.register_pass(key_seed=_seed(b"xor"))
    a = eng.attempt_claim(p.pass_id, classify("A"))
    eng.confirm_delivery(a["claim"].claim_id)
    b = eng.attempt_claim(p.pass_id, classify("B"))
    c = eng.attempt_claim(p.pass_id, classify("C"))
    eng.confirm_delivery(c["claim"].claim_id)
    active = sorted(x.region_id for x in eng.active_claims(p.pass_id))
    check("A blocks B while C claimable", b["status"] == "denied"
          and b["reason"] == "exclusive_pair_conflict" and active == ["A", "C"],
          str(active))


def test_idempotent_cross_terminal_rotation():
    eng = claims.ClaimEngine()
    p = eng.register_pass(key_seed=_seed(b"idem"))
    a = eng.attempt_claim(p.pass_id, classify("A"))
    eng.confirm_delivery(a["claim"].claim_id)
    c = eng.attempt_claim(p.pass_id, classify("C"))
    eng.confirm_delivery(c["claim"].claim_id)
    before = {x.claim_id for x in eng.active_claims(p.pass_id)}
    again = eng.attempt_claim(p.pass_id, classify("A", rot=1, fac=2))
    b_rot = eng.attempt_claim(p.pass_id, classify("B", rot=3, fac=2))
    ok = (again["status"] == "already_claimed"
          and again["claim"].claim_id == a["claim"].claim_id
          and b_rot["status"] == "denied"
          and {x.claim_id for x in eng.active_claims(p.pass_id)} == before
          and any(x.region_id == "C" for x in eng.active_claims(p.pass_id)))
    check("rotated reclaim idempotent; C not revoked; turned B still denied", ok)


def test_delivery_gate():
    eng = claims.ClaimEngine()
    p = eng.register_pass(key_seed=_seed(b"delivery"))
    a = eng.attempt_claim(p.pass_id, classify("C"))
    r0 = eng.read_claim(p.pass_id, a["claim"].claim_id)
    eng.confirm_delivery(a["claim"].claim_id)
    r1 = eng.read_claim(p.pass_id, a["claim"].claim_id)
    check("undelivered not readable; delivered readable",
          r0["authorized"] is False and r1["authorized"] is True)


def test_only_holder_reads_own():
    eng = claims.ClaimEngine()
    p = eng.register_pass(key_seed=_seed(b"own1"))
    q = eng.register_pass(key_seed=_seed(b"own2"))
    a = eng.attempt_claim(p.pass_id, classify("C"))
    eng.confirm_delivery(a["claim"].claim_id)
    cross = eng.read_claim(q.pass_id, a["claim"].claim_id)
    check("a different pass cannot read another's claim",
          cross["authorized"] is False)


def test_two_conflicting_deliveries_cannot_both_confirm():
    eng = claims.ClaimEngine()
    p = eng.register_pass(key_seed=_seed(b"race"))
    a = eng.attempt_claim(p.pass_id, classify("A"))
    b = eng.attempt_claim(p.pass_id, classify("B"))
    # both are only *attempts* until confirmed; the exclusion is enforced at
    # confirmation so that an unshown page never counts as held.
    assert a["status"] == "pending" and b["status"] == "pending"
    da = eng.confirm_delivery(a["claim"].claim_id)
    db = eng.confirm_delivery(b["claim"].claim_id)
    delivered = [c for c in eng.passes[p.pass_id].claims.values() if c.delivered]
    check("first confirmed holds; the conflicting one is refused at confirm",
          da["status"] == "delivered" and db["status"] == "conflict"
          and [c.region_id for c in delivered] == ["A"])


def test_reclass_c_to_b_vs_earlier_a():
    eng = claims.ClaimEngine()
    holder = eng.register_pass(key_seed=_seed(b"holder"))
    a = eng.attempt_claim(holder.pass_id, classify("A"))
    eng.confirm_delivery(a["claim"].claim_id)
    c = eng.attempt_claim(holder.pass_id, classify("C"))
    eng.confirm_delivery(c["claim"].claim_id)
    eng.revise_policy(claims.reclassify(eng.policy, "C", "B", version=2))
    rc = eng.read_claim(holder.pass_id, c["claim"].claim_id)
    ra = eng.read_claim(holder.pass_id, a["claim"].claim_id)
    # fresh holder with no A can read the new B
    fresh = eng.register_pass(key_seed=_seed(b"fresh"))
    f = eng.attempt_claim(fresh.pass_id, classify("C"))
    eng.confirm_delivery(f["claim"].claim_id)
    rf = eng.read_claim(fresh.pass_id, f["claim"].claim_id)
    check("earlier A cannot read reclassified B; A still readable",
          rc["authorized"] is False and ra["authorized"] is True)
    check("no-A holder may read reclassified B", rf["authorized"] is True)


def test_revision_reports_by_canonical_region():
    eng = claims.ClaimEngine()
    p = eng.register_pass(key_seed=_seed(b"rev"))
    c = eng.attempt_claim(p.pass_id, classify("C"))
    eng.confirm_delivery(c["claim"].claim_id)
    rep = eng.revise_policy(claims.reclassify(eng.policy, "C", "B", version=2))
    adj = [a for a in rep["adjustments"] if a["claim_id"] == c["claim"].claim_id]
    check("revision adjustment keyed by canonical range",
          adj and adj[0]["canonical_range"] == list(R["C"])
          and adj[0]["role_before"] == "C" and adj[0]["role_after"] == "B",
          str(adj[:1]))


def test_class_closure():
    eng = claims.ClaimEngine()
    p = eng.register_pass(key_seed=_seed(b"close"))
    c = eng.attempt_claim(p.pass_id, classify("C"))
    eng.confirm_delivery(c["claim"].claim_id)
    before = eng.read_claim(p.pass_id, c["claim"].claim_id)["authorized"]
    eng.close_class()
    after = eng.read_claim(p.pass_id, c["claim"].claim_id)
    check("closed class forbids even a valid claim",
          before is True and after["authorized"] is False
          and after["reason"] == "class closed")


def test_in_class_pair_revealed():
    eng = claims.ClaimEngine()
    p = eng.register_pass(key_seed=_seed(b"inclass"))
    eng.open_class()
    a = eng.attempt_claim(p.pass_id, classify("A"))
    b = eng.attempt_claim(p.pass_id, classify("B"))
    check("at class the pair may both be claimed",
          a["status"] == "pending" and b["status"] == "pending")


def test_view_material_signed_and_consistent():
    m = coordination.build_view_material(
        classify("A", rot=1, fac=2), claims.Policy(1),
        pass_id="pass-x", issuer_seed=_seed(b"issuer"))
    ok, _ = coordination.verify_view_material(m)
    cons, _ = coordination.verify_material_consistency(m, claims.Policy(1))
    # tamper -> fails
    m2 = dict(m)
    m2["labels"] = dict(m["labels"])
    m2["labels"]["role"] = "B"
    bad, _ = coordination.verify_view_material(m2)
    check("view material verifies, is consistent, and tamper is caught",
          ok and cons and not bad)


def test_scope_lock_continuation():
    eng = claims.ClaimEngine()
    p = eng.register_pass(key_seed=_seed(b"lock"))
    a = eng.attempt_claim(p.pass_id, classify("A"))
    eng.confirm_delivery(a["claim"].claim_id)
    lock = coordination.lock_scope(eng, p.pass_id)
    lock.attach_endpoint("t1")
    lock.attach_endpoint("t2")
    lock.mark_connected("t1")
    mat = coordination.build_view_material(classify("A", rot=1), eng.policy,
                                           pass_id=p.pass_id, lock=lock,
                                           issuer_seed=_seed(b"issuer"))
    ok = coordination.resend_under_lock(lock, mat, lock.lock_id, lock.version)
    lock.bump_version()
    stale = coordination.resend_under_lock(lock, mat, lock.lock_id,
                                            lock.version - 1)
    wrong = coordination.resend_under_lock(lock, mat, "nope", lock.version)
    check("scope lock accepts a continued resend, refuses stale/wrong",
          ok["accepted"] and not stale["accepted"] and not wrong["accepted"])
    check("scope lock keeps authorization version + awaiting endpoints",
          lock.version == 2 and lock.awaiting_reconnection == {"t2"})


def test_two_terminal_commit_coordination():
    eng = claims.ClaimEngine()
    tc = coordination.TwoTerminalCoordinator(eng)
    p = eng.register_pass(key_seed=_seed(b"two"))
    qa = tc.submit("t1", p.pass_id, classify("A"), "aa")
    qb = tc.submit("t2", p.pass_id, classify("B"), "bb")
    qc = tc.submit("t2", p.pass_id, classify("C"), "cc")
    ra = tc.commit(qa["request_id"])
    rb = tc.commit(qb["request_id"])
    rc = tc.commit(qc["request_id"])
    active = sorted(x.region_id for x in eng.active_claims(p.pass_id))
    aud1 = tc.audit_terminal("t1", p.pass_id)
    aud2 = tc.audit_terminal("t2", p.pass_id)
    check("two-terminal: A delivered, B rejected, C delivered; all clear",
          ra["status"] == "delivered" and rb["status"] == "rejected"
          and rc["status"] == "delivered" and active == ["A", "C"], str(active))
    check("two-terminal audit distinguishes delivered vs attempt/rejected",
          any(d["region_id"] == "A" for d in aud1["delivered"])
          and any(r["region_id"] == "B" for r in aud2["rejected"]))


def test_two_terminal_idempotent_same_region():
    eng = claims.ClaimEngine()
    tc = coordination.TwoTerminalCoordinator(eng)
    p = eng.register_pass(key_seed=_seed(b"twoidem"))
    q1 = tc.submit("t1", p.pass_id, classify("C"), "x")
    tc.commit(q1["request_id"])
    q2 = tc.submit("t2", p.pass_id, classify("C", rot=2, fac=2), "y")
    r2 = tc.commit(q2["request_id"])
    check("two-terminal same region is idempotent (no duplicate)",
          len([c for c in eng.passes[p.pass_id].claims.values()
               if c.region_id == "C"]) == 1 and r2["status"] in
          ("already_delivered",))


def test_nonconflicting_all_allowed():
    """Handling one set of visitors+material, all non-conflicting claims pass."""
    eng = claims.ClaimEngine()
    p = eng.register_pass(key_seed=_seed(b"all"))
    a = eng.attempt_claim(p.pass_id, classify("A"))
    eng.confirm_delivery(a["claim"].claim_id)
    c = eng.attempt_claim(p.pass_id, classify("C"))
    eng.confirm_delivery(c["claim"].claim_id)
    # a second neutral-ish claim on another region set is non-conflicting
    p2 = eng.register_pass(key_seed=_seed(b"all2"))
    b = eng.attempt_claim(p2.pass_id, classify("B"))
    eng.confirm_delivery(b["claim"].claim_id)
    combined = sorted(
        [x.region_id for x in eng.active_claims(p.pass_id)] +
        [x.region_id for x in eng.active_claims(p2.pass_id)])
    check("all non-conflicting claims across passes succeed",
          combined == ["A", "B", "C"], str(combined))


def main():
    _setup()
    test_region_invariance()
    test_partial_piece_still_region()
    test_xor_and_neutral()
    test_idempotent_cross_terminal_rotation()
    test_delivery_gate()
    test_only_holder_reads_own()
    test_two_conflicting_deliveries_cannot_both_confirm()
    test_reclass_c_to_b_vs_earlier_a()
    test_revision_reports_by_canonical_region()
    test_class_closure()
    test_in_class_pair_revealed()
    test_view_material_signed_and_consistent()
    test_scope_lock_continuation()
    test_two_terminal_commit_coordination()
    test_two_terminal_idempotent_same_region()
    test_nonconflicting_all_allowed()
    print("\n" + ("ALL CLAIM TESTS PASSED" if not FAILED
                  else "FAILURES: %s" % FAILED))
    return 0 if not FAILED else 1


if __name__ == "__main__":
    raise SystemExit(main())
