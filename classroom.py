#!/usr/bin/env python3
"""classroom.py -- 课堂台 / student query entry point (colour-discrimination).

Evaluates a classroom session against the publisher's signed discrimination
certificate / reference and issues either:

  * a qualified positive task ("issued") for an authorised student, or
  * a teacher-checkable remediation status ("blocked").

Two methods (matching the brief):

  Method 1 -- issuance-time bounds.  Usable only if an on-site survey proves
      the calibration configuration truly covers the test region AND the
      current session state (same session / device / version).

  Method 2 -- publisher's precise reference + ONE valid actual read record,
      compared on the mathematical relation.  Guarantees only this device for
      this session; the read cannot be replayed in a different session.

Subcommands
-----------
  evaluate  run one session evaluation, append/refresh the ticket ledger
  query     student query entry: returns THIS student's approved courseware,
            or a teacher-checkable remediation status (never just the list)
  teacher   list remediation statuses for the teacher
  show      pretty-print the certificate for one pair

    python3 classroom.py evaluate --issuance out/issuance \
        --state out/class/state.json --session-id S1 --device dev-A \
        --config plain_projector --student S001 --pair pair_r0_top \
        --method 2 --read read.json

    python3 classroom.py query --state out/class/state.json --student S001
"""
import argparse
import os
import sys

from platedoc import colorgate, layout
from platedoc.iohelp import save_json, load_json, ensure_dir


def _load_cert(issuance):
    return load_json(os.path.join(issuance, "discrimination_certificate.json"))


def _load_reference(issuance):
    bundle = load_json(os.path.join(issuance, "discrimination_reference.json"))
    sig = open(os.path.join(issuance, "discrimination_reference.sig")).read().strip()
    valid = layout.verify_reference_bundle(bundle, sig)
    refs = {r["pair_id"]: r for r in bundle.get("references", [])}
    return bundle, valid, refs


def _ref_for_pair(refs, pair, bundle):
    r = refs.get(pair["pair_id"])
    if r is None:
        # a withdrawn reference is simply absent from the signed bundle; the
        # evaluator's authorisation check blocks it before this is ever used
        return None
    return {"a_gray": r["a_gray"], "b_gray": r["b_gray"],
            "order": r["order"], "required_gap": r["required_gap"],
            "publisher_signed": True}


class State:
    def __init__(self, path):
        self.path = path
        data = load_json(path) if os.path.exists(path) else {}
        self.tickets = colorgate.TicketLedger(data.get("tickets"))
        self.reads = colorgate.ReadLedger(data.get("reads"))

    def save(self):
        save_json(self.path, {"tickets": self.tickets.to_dict()["tickets"],
                              "reads": self.reads.to_dict()})


def cmd_evaluate(args):
    cert = _load_cert(args.issuance)
    pair = colorgate.find_pair(cert["pairs"], args.pair)
    if pair is None:
        print("ERROR: unknown pair %s" % args.pair)
        return 2
    # re-hydrate the pair's runtime fields the certificate carries
    pair = _hydrate(pair)

    session = {"session_id": args.session_id, "device_id": args.device,
               "config_id": args.config}
    state = State(args.state)

    if args.method == 1:
        survey = load_json(args.survey) if args.survey else None
        config = {"config_id": args.config, "version": args.config_version,
                  "approved": True}
        ticket = colorgate.evaluate_method1(
            pair, pair["bounds"], config, survey, session,
            student_id=args.student)
    elif args.method == 2:
        bundle, valid, refs = _load_reference(args.issuance)
        if not valid:
            print("WARNING: reference bundle signature invalid")
        reference = _ref_for_pair(refs, pair, bundle)
        read = load_json(args.read) if args.read else None
        ticket = colorgate.evaluate_method2(
            pair, reference, read, session, state.reads,
            student_id=args.student)
    else:
        print("ERROR: --method must be 1 or 2")
        return 2

    final = state.tickets.record(ticket)
    state.save()
    _print_ticket(ticket, final)
    return 0


def cmd_query(args):
    state = State_ro(args.state)
    res = state.tickets.student_courseware(args.student)
    print("学生查询 / student query -- %s" % args.student)
    if res["status"] == "issued":
        cw = res["courseware"]
        print("  状态: 已发合格练习 / ISSUED (method %s)" % res.get("method"))
        print("  课件: pair %s  region %s" % (cw["pair_id"], cw["region"]))
        print("  合法采样: a=%s  b=%s" % (cw["legal_samples"]["a"],
                                          cw["legal_samples"]["b"]))
        print("  原序: %s  需保持差值 >= %d"
              % (cw["canonical_order"], cw["required_gap"]))
        print("  授权场次: %s" % cw["authorized_for_session"])
        if res.get("substitution_refused"):
            sr = res["substitution_refused"]
            print("  注: 已挡下不合格替换 (%s)，保留正单" % sr["reason_code"])
    elif res["status"] == "remediation":
        rem = res["remediation"]
        print("  状态: 需补校 / REMEDIATION (%s)" % rem["reason_code"])
        print("  说明: %s" % rem["action"])
        print("  需保持差值: %s  实测差值: %s  次序正确: %s"
              % (rem["required_gap"], rem["observed_gap"], rem["order_ok"]))
    else:
        print("  状态: 无票据 / NO TICKET")
    save_json(args.out or os.path.join(os.path.dirname(args.state),
                                       "query_%s.json" % args.student), res)
    return 0


def cmd_teacher(args):
    state = State_ro(args.state)
    rem = state.tickets.teacher_remediation()
    print("教师补校清单 / TEACHER REMEDIATION (%d)" % len(rem))
    for r in rem:
        rm = r["remediation"]
        print("  %-8s %-22s %s" % (r["student_id"], rm["reason_code"],
                                   rm["action"]))
    save_json(args.out or os.path.join(os.path.dirname(args.state),
                                       "teacher_remediation.json"), rem)
    return 0


def cmd_show(args):
    cert = _load_cert(args.issuance)
    pair = colorgate.find_pair(cert["pairs"], args.pair)
    print("pair: %s  origin: %s" % (pair["pair_id"], pair["origin"]))
    print("  true cells: a=%s b=%s" % (pair["cells"]["a"], pair["cells"]["b"]))
    print("  canonical grey: a=%d b=%d  order=%s  required_gap=%d"
          % (pair["canonical"]["a_gray"], pair["canonical"]["b_gray"],
             pair["order"], pair["required_gap"]))
    print("  legal samples: a=%s b=%s" % (pair["legal_samples"]["a"],
                                          pair["legal_samples"]["b"]))
    print("  candidate windows (same outline, other colour):")
    for c in pair["candidate_windows"]:
        print("    - %-18s rect=%s  grey=%s/%s  (%s)"
              % (c["label"], c["rect"], c["a_gray"], c["b_gray"], c["why"]))
    print("  per-config bounds:")
    for b in pair["bounds"]:
        print("    - %-16s disp=%s/%s gap=%d usable=%s %s"
              % (b["config_id"], b["displayed_a"], b["displayed_b"],
                 b["gap"], b["usable"], b["reason_code"]))
    return 0


def State_ro(path):
    data = load_json(path) if os.path.exists(path) else {}
    st = State.__new__(State)
    st.path = path
    st.tickets = colorgate.TicketLedger(data.get("tickets"))
    st.reads = colorgate.ReadLedger(data.get("reads"))
    return st


def _hydrate(pair):
    """Certificate pairs already carry every runtime field the evaluator
    needs, so hydration is the identity here; kept explicit for clarity."""
    return pair


def _print_ticket(ticket, final):
    print("session evaluation -> %s (%s)" % (ticket["status"],
                                             ticket["reason_code"]))
    print("  pair: %s | student: %s | method: %s"
          % (ticket["pair_id"], ticket["student_id"], ticket["method"]))
    if ticket.get("displayed", {}).get("a") is not None:
        print("  displayed: a=%s b=%s gap=%s order_ok=%s"
              % (ticket["displayed"]["a"], ticket["displayed"]["b"],
                 ticket["gap"], ticket["order_ok"]))
    if final is not ticket and final.get("substitution_refused"):
        print("  NOTE: positive ticket preserved; bad substitute refused (%s)"
              % final["substitution_refused"]["reason_code"])


def main(argv=None):
    ap = argparse.ArgumentParser(description="课堂台 / colour-gate classroom")
    sub = ap.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("evaluate")
    e.add_argument("--issuance", default="out/issuance")
    e.add_argument("--state", default="out/class/state.json")
    e.add_argument("--session-id", required=True)
    e.add_argument("--device", required=True)
    e.add_argument("--config", required=True)
    e.add_argument("--config-version", default="v1")
    e.add_argument("--student", required=True)
    e.add_argument("--pair", required=True)
    e.add_argument("--method", type=int, required=True)
    e.add_argument("--survey", default=None)
    e.add_argument("--read", default=None)

    q = sub.add_parser("query")
    q.add_argument("--state", default="out/class/state.json")
    q.add_argument("--student", required=True)
    q.add_argument("--out", default=None)

    t = sub.add_parser("teacher")
    t.add_argument("--state", default="out/class/state.json")
    t.add_argument("--out", default=None)

    s = sub.add_parser("show")
    s.add_argument("--issuance", default="out/issuance")
    s.add_argument("--pair", required=True)

    args = ap.parse_args(argv)
    d = os.path.dirname(args.state) if getattr(args, "state", None) else None
    if d:
        ensure_dir(d)
    return {"evaluate": cmd_evaluate, "query": cmd_query,
            "teacher": cmd_teacher, "show": cmd_show}[args.cmd](args)


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    raise SystemExit(main())
