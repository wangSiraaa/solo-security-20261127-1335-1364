#!/usr/bin/env python3
"""ticket_desk.py -- 课前领件 / 匿名售票席 (pre-class claim desk entry point).

Demonstrates the whole pre-class claim flow described by the brief, using only
the normal sample/verification machinery:

  * mint anonymous passes (new anonymous pass + a set of local pieces),
  * claim fixed regions A / B / C from *actual cut pieces* (rotation-invariant),
  * show A and B cannot be held by one pass while C stays claimable,
  * show cross-terminal / reload / rotation claims are idempotent and never
    revoke C,
  * show a claim only counts after delivery is confirmed,
  * show policy reclassification C->B is re-evaluated against the original
    region and cannot defeat an earlier A,
  * show class closure forbids reading even an already-claimed piece,
  * exercise BOTH coordination strategies (scope lock, two-terminal commit),
  * have two terminals ("两台") cross-check every result.

    python3 ticket_desk.py --issuance out/issuance --out out/claims

Everything is written under ``out/claims`` as JSON (+ any view material), so a
classroom assistant can re-verify the receipts offline.
"""
import argparse
import os
import sys

from platedoc import issue, layout, regions, claims, coordination
from platedoc.pngcodec import read_png, write_png
from platedoc.transforms import crop, rotate_k, scale_nn
from platedoc.common import sha256_hex
from platedoc.iohelp import ensure_dir, save_json, load_json

PUBLISHER_SEED = bytes.fromhex(
    "5e11ad0000000000000000000000000000000000000000000000000000a11e5e")
DESK_SEED = bytes.fromhex(
    "d35c00000000000000000000000000000000000000000000000000000000d35c")


def _seed(tag):
    """Deterministic 32-byte signing seed from a short tag."""
    import hashlib
    return hashlib.sha256(DESK_SEED + tag).digest()


def _cut(plate, rect, rot=0, fac=1):
    """Cut a canonical region and apply permitted distorting transforms."""
    return scale_nn(rotate_k(crop(plate, *rect), rot), fac)


def _snip(out_dir, name, img):
    path = os.path.join(out_dir, name)
    write_png(path, img)
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="课前领件售票席 (claim desk)")
    ap.add_argument("--issuance", default="out/issuance")
    ap.add_argument("--out", default="out/claims")
    ap.add_argument("--comp", type=int, default=0)
    ap.add_argument("--edition", type=int, default=0)
    args = ap.parse_args(argv)

    out = ensure_dir(args.out)
    pieces_dir = ensure_dir(os.path.join(out, "pieces"))

    manifest = load_json(os.path.join(args.issuance, "edition_manifest.json"))
    spec = load_json(os.path.join(args.issuance, "layout_spec.json"))
    plate = read_png(os.path.join(args.issuance, "plates",
                                  "plate_c%d_e%d.png" % (args.comp,
                                                         args.edition)))
    report = {"issuance": args.issuance, "comp": args.comp,
              "edition": args.edition, "sections": {}}

    R = regions.CLAIM_REGION_RECTS

    # -------- 0. local piece set + two terminals' independent classification
    print("[0] 建立局部与匿名证 / local piece set + anonymous pass")
    piece_imgs = {
        "A_plain": _cut(plate, R["A"]),
        "A_rot": _cut(plate, R["A"], rot=1, fac=2),
        "B_plain": _cut(plate, R["B"]),
        "B_rot": _cut(plate, R["B"], rot=3),
        "C_plain": _cut(plate, R["C"]),
        "C_rot": _cut(plate, R["C"], rot=2, fac=2),
    }
    piece_paths = {k: _snip(pieces_dir, k + ".png", v)
                   for k, v in piece_imgs.items()}

    def classify(name):
        img = read_png(piece_paths[name])
        return regions.classify_piece(img, manifest, spec)

    # two terminals classify the same pieces independently -> must agree
    term1 = {n: classify(n) for n in piece_imgs}
    term2 = {n: regions.classify_piece(read_png(piece_paths[n]),
                                       manifest, spec) for n in piece_imgs}
    agree = all((term1[n]["canonical_range"] == term2[n]["canonical_range"] and
                 term1[n]["member_regions"] == term2[n]["member_regions"])
                for n in piece_imgs)
    report["sections"]["classification"] = {
        "terminal_agreement": agree,
        "regions": {n: {"members": term1[n]["member_regions"],
                        "range": term1[n]["canonical_range"],
                        "rotation_deg": term1[n]["rotation_deg"],
                        "edition": term1[n]["edition"]} for n in piece_imgs},
    }
    assert agree, "terminals disagree on a piece's canonical region"

    # -------- 1. A and B cannot be held by one pass; C always claimable
    print("[1] A 与 B 同证互斥；C 中性可领 / A xor B, C neutral")
    eng = claims.ClaimEngine()
    p1 = eng.register_pass(key_seed=_seed(b"p1"))
    ra = eng.attempt_claim(p1.pass_id, term1["A_plain"],
                           source_sha256=sha256_hex(
                               open(piece_paths["A_plain"], "rb").read()))
    assert ra["status"] == "pending", ra
    eng.confirm_delivery(ra["claim"].claim_id)
    rb = eng.attempt_claim(p1.pass_id, term1["B_plain"])
    rc = eng.attempt_claim(p1.pass_id, term1["C_plain"])
    rcp = eng.confirm_delivery(rc["claim"].claim_id)
    report["sections"]["exclusion"] = {
        "claim_A": ra["status"], "claim_B": rb["status"],
        "claim_B_reason": rb.get("reason"),
        "claim_C": rc["status"],
        "active": [c.region_id for c in eng.active_claims(p1.pass_id)],
    }
    assert rb["status"] == "denied" and rb["reason"] == "exclusive_pair_conflict"
    assert rcp["status"] == "delivered"
    assert set(c.region_id for c in eng.active_claims(p1.pass_id)) == {"A", "C"}

    # -------- 2. cross-terminal / reload / rotation: idempotent, C survives
    print("[2] 换机/重开/转直角：幂等且 C 不失权 / idempotent, C not revoked")
    ra2 = eng.attempt_claim(p1.pass_id, term2["A_rot"])     # other machine, turned
    rb_rot = eng.attempt_claim(p1.pass_id, term2["B_rot"])  # turned B, still denied
    c_before = set(c.claim_id for c in eng.active_claims(p1.pass_id))
    report["sections"]["idempotency"] = {
        "reclaim_A_other_terminal": ra2["status"],
        "reclaim_A_same_claim": (ra2.get("claim").claim_id ==
                                 ra["claim"].claim_id),
        "turned_B_still_denied": rb_rot["status"] == "denied",
        "C_still_active": any(c.region_id == "C"
                              for c in eng.active_claims(p1.pass_id)),
        "active_unchanged": c_before == set(c.claim_id
                                             for c in eng.active_claims(
                                                 p1.pass_id)),
    }
    assert ra2["status"] == "already_claimed"
    assert ra2["claim"].claim_id == ra["claim"].claim_id
    assert rb_rot["status"] == "denied"
    assert any(c.region_id == "C" for c in eng.active_claims(p1.pass_id))

    # -------- 3. undelivered attempt never counts as seen
    print("[3] 未确认真发=未领 / undelivered attempt never counts")
    p2 = eng.register_pass(key_seed=_seed(b"p2"))
    att = eng.attempt_claim(p2.pass_id, term1["C_plain"])
    before = eng.read_claim(p2.pass_id, att["claim"].claim_id)
    conf = eng.confirm_delivery(att["claim"].claim_id)
    after = eng.read_claim(p2.pass_id, att["claim"].claim_id)
    report["sections"]["delivery"] = {
        "read_before_confirm": before,
        "read_after_confirm": after["authorized"],
    }
    assert before["authorized"] is False
    assert after["authorized"] is True

    # -------- 4. policy revision C->B vs an earlier A holder
    print("[4] 正当修订 C→B：已领 A 者不可再读覆盖 B 的件 / reclass C to B")
    eng2 = claims.ClaimEngine()
    holder = eng2.register_pass(key_seed=_seed(b"holder"))
    ca = eng2.attempt_claim(holder.pass_id, term1["A_plain"])
    eng2.confirm_delivery(ca["claim"].claim_id)
    cc = eng2.attempt_claim(holder.pass_id, term1["C_plain"])
    eng2.confirm_delivery(cc["claim"].claim_id)
    assert cc["status"] == "pending"      # C is neutral pre-class
    new_policy = claims.reclassify(eng2.policy, "C", "B", version=2)
    rev = eng2.revise_policy(new_policy)
    read_c = eng2.read_claim(holder.pass_id, cc["claim"].claim_id)
    read_a = eng2.read_claim(holder.pass_id, ca["claim"].claim_id)
    report["sections"]["revision"] = {
        "reclass": new_policy.to_dict(),
        "adjustments": rev["adjustments"],
        "read_new_B_after_reclass": read_c,
        "read_A_still_ok": read_a["authorized"],
    }
    assert read_c["authorized"] is False   # now conflicts with earlier A
    assert read_a["authorized"] is True    # earlier A unaffected

    # -------- 5. a pass that did NOT hold A may read the new B (when eligible)
    print("[5] 未领 A 的证在合资格时可读新 B / no-A holder may read new B")
    fresh = eng2.register_pass(key_seed=_seed(b"fresh"))
    fr = eng2.attempt_claim(fresh.pass_id, term1["C_plain"])
    eng2.confirm_delivery(fr["claim"].claim_id)
    read_fr = eng2.read_claim(fresh.pass_id, fr["claim"].claim_id)
    report["sections"]["revision_fresh"] = {"read_new_B": read_fr["authorized"]}
    assert read_fr["authorized"] is True

    # -------- 6. class closes: even a valid delivered claim cannot be read
    print("[6] 闭场后不可读本次应答 / class closed forbids reading")
    eng2.close_class()
    read_closed = eng2.read_claim(fresh.pass_id, fr["claim"].claim_id)
    report["sections"]["closure"] = {"read_after_close": read_closed}
    assert read_closed["authorized"] is False
    assert read_closed["reason"] == "class closed"

    # -------- 7. signed out-of-band view material, terminal-verifiable
    print("[7] 线路外可独立核验的视图区材料 / signed view material")
    lock_eng = claims.ClaimEngine()
    lp = lock_eng.register_pass(key_seed=_seed(b"lockholder"))
    la = lock_eng.attempt_claim(lp.pass_id, term1["A_plain"])
    lock_eng.confirm_delivery(la["claim"].claim_id)
    mat = coordination.build_view_material(term1["A_rot"], lock_eng.policy,
                                           pass_id=lp.pass_id,
                                           issuer_seed=_seed(b"issuer"))
    vok, vwhy = coordination.verify_view_material(mat)
    cok, cwhy = coordination.verify_material_consistency(mat, lock_eng.policy)
    report["sections"]["view_material"] = {
        "signature_ok": vok, "signature_why": vwhy,
        "consistent": cok, "consistent_why": cwhy,
        "labels": mat["labels"], "rotation_deg": mat["rotation_deg"],
    }
    assert vok and cok

    # -------- 8. Strategy 1: scope lock + continued resend
    print("[8] 策略一：锁一份可兑现课前范围并延续重发 / scope lock")
    lock = coordination.lock_scope(lock_eng, lp.pass_id)
    lock.attach_endpoint("terminal-1")
    lock.attach_endpoint("terminal-2")
    lock.attach_endpoint("terminal-3")
    lock.mark_connected("terminal-1")
    lm = coordination.build_view_material(term1["A_rot"], lock_eng.policy,
                                          pass_id=lp.pass_id, lock=lock,
                                          issuer_seed=_seed(b"issuer"))
    ok_resend = coordination.resend_under_lock(lock, lm, lock.lock_id,
                                                lock.version)
    lock.bump_version()
    stale = coordination.resend_under_lock(lock, lm, lock.lock_id,
                                            lock.version - 1)
    wrongid = coordination.resend_under_lock(lock, lm, "other-lock",
                                              lock.version)
    report["sections"]["scope_lock"] = {
        "lock": lock.to_dict(),
        "resend_ok": ok_resend, "stale_resend": stale,
        "wrong_lock": wrongid,
    }
    assert ok_resend["accepted"] and not stale["accepted"] \
        and not wrongid["accepted"]

    # -------- 9. Strategy 2: two-terminal commit coordination
    print("[9] 策略二：两终端提交来源与交付承诺 / two-terminal commit")
    ceng = claims.ClaimEngine()
    tc = coordination.TwoTerminalCoordinator(ceng)
    tp = ceng.register_pass(key_seed=_seed(b"twoterm"))
    # simultaneous: terminal-1 asks A, terminal-2 asks B (same pass)
    qa = tc.submit("terminal-1", tp.pass_id, term1["A_plain"],
                   sha256_hex(open(piece_paths["A_plain"], "rb").read()))
    qb = tc.submit("terminal-2", tp.pass_id, term1["B_plain"],
                   sha256_hex(open(piece_paths["B_plain"], "rb").read()))
    qc = tc.submit("terminal-2", tp.pass_id, term1["C_plain"],
                   sha256_hex(open(piece_paths["C_plain"], "rb").read()))
    cma = tc.commit(qa["request_id"])
    cmb = tc.commit(qb["request_id"])
    cmc = tc.commit(qc["request_id"])
    audit1 = tc.audit_terminal("terminal-1", tp.pass_id)
    audit2 = tc.audit_terminal("terminal-2", tp.pass_id)
    report["sections"]["two_terminal"] = {
        "submit": {"A": qa["state"], "B": qb["state"], "C": qc["state"]},
        "commit": {"A": cma, "B": cmb, "C": cmc},
        "audit_terminal_1": audit1, "audit_terminal_2": audit2,
        "active": [c.region_id for c in ceng.active_claims(tp.pass_id)],
    }
    assert cma["status"] == "delivered"          # A won
    assert cmb["status"] == "rejected"           # B lost to A
    assert cmc["status"] == "delivered"          # C non-conflicting
    got = set(c.region_id for c in ceng.active_claims(tp.pass_id))
    assert got == {"A", "C"}, got
    assert any(d["region_id"] == "A" for d in audit1["delivered"])
    assert any(r["region_id"] == "B" for r in audit2["rejected"])

    save_json(os.path.join(out, "claim_report.json"), report)
    _print_summary(report)
    return 0


def _print_summary(report):
    print("\n" + "=" * 64)
    print("课前领件总结 / CLAIM SUMMARY")
    print("=" * 64)
    s = report["sections"]
    print("  terminals agree on regions:", s["classification"]["terminal_agreement"])
    print("  A then B denied (xor):", s["exclusion"]["claim_B_reason"],
          "| active:", s["exclusion"]["active"])
    print("  rotated reclaim idempotent:", s["idempotency"]
          ["reclaim_A_other_terminal"],
          "| C still active:", s["idempotency"]["C_still_active"])
    print("  read before/after delivery:",
          s["delivery"]["read_before_confirm"]["authorized"], "->",
          s["delivery"]["read_after_confirm"])
    print("  reclass C->B: A-holder reads new B:",
          s["revision"]["read_new_B_after_reclass"]["authorized"],
          "| fresh holder reads:", s["revision_fresh"]["read_new_B"])
    print("  class closed read:", s["closure"]["read_after_close"]["reason"])
    print("  view material signed/consistent:", s["view_material"]
          ["signature_ok"], "/", s["view_material"]["consistent"])
    print("  scope-lock resend ok:", s["scope_lock"]["resend_ok"]["accepted"],
          "| stale refused:", not s["scope_lock"]["stale_resend"]["accepted"])
    print("  two-terminal active:", s["two_terminal"]["active"])


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    raise SystemExit(main())
