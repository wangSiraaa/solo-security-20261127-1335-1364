"""CLI: run the offline waiting-room exercises and print transcripts.

Usage:
    python3 -m lib.cli setup          # create the keyring
    python3 -m lib.cli normal         # normal day shift, west + east
    python3 -m lib.cli experiments    # the three isolated experiments
    python3 -m lib.cli other          # new confidential + old external urgent
    python3 -m lib.cli all            # everything
    python3 -m lib.cli verify         # check acks vs. dispatcher ledger
"""

from __future__ import annotations

import json
import sys

from . import keys, runner


def _line(surface: dict) -> str:
    lines = "/".join(surface["lines"]) if surface["lines"] else "-"
    ring = ("RING(" + surface["ring_kind"] + ")") if surface["rings"] else "silent"
    op = "openable" if surface["openable"] else "closed"
    return (f"  {surface['device']:>12} v{surface['version']} "
            f"[{surface['class']}] t{surface['tick']:>2} {surface['status']:<18} "
            f"{ring:<34} {lines:<24} {op}")


def print_timeline(title: str, timeline: list) -> None:
    print(f"\n=== {title} ===")
    for frame in timeline:
        print(f"tick {frame['tick']}:")
        for dev in sorted(frame["surfaces"]):
            for s in frame["surfaces"][dev]:
                print(_line(s))


def cmd_setup() -> None:
    keys.ensure_keyring()
    print("keyring ready:", keys.dispatcher_pub())


def cmd_normal() -> None:
    keys.ensure_keyring()
    r = runner.normal_shift()
    print_timeline("NORMAL SHIFT (west=old public, east=trusted)", r["timeline"])
    print("\nreceipts:")
    for dev, recs in r["receipts"].items():
        for rec in recs:
            print(f"  {dev}: {rec}")
    print("\nfinal display rows:")
    for dev, rows in r["final_display"].items():
        print(f"  {dev}: {json.dumps(rows, ensure_ascii=False)}")
    print(f"\ncancellation: {r['cancel']}")
    print(f"workdir: {r['workdir']}")


def _sig(s: dict) -> tuple:
    return (s.get("rings"), s.get("ring_kind"), tuple(s.get("lines") or []),
            s.get("status"), s.get("openable"))


def _experiment_diff(label: str, before: dict, during: dict, focus=("west", "east")) -> None:
    """Walk both timelines and print substantive per-tick differences."""
    print(f"\n--- {label}: before vs during (substantive diffs by tick) ---")
    bt = {f["tick"]: f["surfaces"] for f in before["timeline"]}
    dt = {f["tick"]: f["surfaces"] for f in during["timeline"]}
    any_diff = False
    for tick in sorted(bt):
        for dev in focus:
            b = {s["notice"]: s for s in bt[tick].get(dev, [])}
            d = {s["notice"]: s for s in dt.get(tick, {}).get(dev, [])}
            for nid in sorted(set(b) | set(d)):
                bs, ds = b.get(nid, {}), d.get(nid, {})
                if _sig(bs) != _sig(ds):
                    any_diff = True
                    print(f"  t{tick:<2} {dev}/{nid}:")
                    print(f"        before: {bs.get('status')} rings={bs.get('rings')} "
                          f"({bs.get('ring_kind')}) lines={bs.get('lines')}")
                    print(f"        during: {ds.get('status')} rings={ds.get('rings')} "
                          f"({ds.get('ring_kind')}) lines={ds.get('lines')}")
    if not any_diff:
        print("  (no substantive difference)")


def cmd_experiments() -> None:
    keys.ensure_keyring()
    print("\n########## EXP 1: ONLY u1 public consent changed ##########")
    r = runner.experiment_public_revoked()
    _experiment_diff("public_revoked", r["before"], r["during"])
    print("  (restored 'after' identical to 'before':",
          r["after"]["final_render"] == r["before"]["final_render"], ")")

    print("\n########## EXP 2: ONLY u1 seal generation changed 2->3 ##########")
    r = runner.experiment_generation_swap()
    _experiment_diff("generation_swap", r["before"], r["during"])
    print("  (restored 'after' identical to 'before':",
          r["after"]["final_render"] == r["before"]["final_render"], ")")

    print("\n########## EXP 3: packets restored; ONLY terminal lock/mute changed ##########")
    r = runner.experiment_terminal_local_lock()
    _experiment_diff("terminal mute (west mute_through->6)", r["before"], r["muted"], focus=("west",))
    _experiment_diff("terminal lock (west locked_through->10)", r["before"], r["locked_more"], focus=("west",))
    print("  (packets byte-identical across variants: ledger sha equal:",
          _ledger_sha(r["before"]) == _ledger_sha(r["muted"]) == _ledger_sha(r["locked_more"]), ")")


def _ledger_sha(result: dict) -> str:
    from .canonical import sha256_hex
    return sha256_hex([(r["notice"], r["version"], r["destination"], r["generation"])
                       for r in result["ledger"]])


def cmd_other() -> None:
    keys.ensure_keyring()
    r = runner.experiment_other_devices()
    print_timeline("OTHER DEVICES (south=trusted gen3 confidential, limited_west=old external)",
                   r["timeline"])
    print("\ngateway views (no name/level leakage):")
    for fname, view in r["gateway_views"].items():
        print(f"  {fname}: destination={view['destination']} public_wake={view['public_wake']} "
              f"gen={view['generation']} keys={sorted(view)}")
    print(f"workdir: {r['workdir']}")


def cmd_verify() -> None:
    """Cross-check dispatcher ledger claims against device acks."""
    r = runner.normal_shift(name="verify_shift")
    print("=== VERIFY: delivery from device acks ===")
    ok = True
    for dev in ("west", "east"):
        acks = r["acks"][dev]
        received = {(a["notice"], a["version"]) for a in acks if a.get("status") != "cancelled_local"}
        ledger_for_dev = {(rec["notice"], rec["version"]) for rec in r["ledger"]
                          if rec["destination"] == dev}
        missing = ledger_for_dev - received
        print(f"  {dev}: ledger says sent {sorted(ledger_for_dev)}")
        print(f"  {dev}: device ack'd   {sorted(received)}")
        if missing:
            ok = False
            print(f"  {dev}: NOT delivered per device acks: {sorted(missing)}")
    print("\n  ordinary receipt (u2 v2) at both:",
          all(any(a["notice"] == "u2" and a["version"] == 2 and a.get("status") != "cancelled_local"
                  for a in r["acks"][d]) for d in ("west", "east")))
    print("  at least one openable notice on duty side (east):",
          any(a.get("openable") for a in r["acks"]["east"]))
    print("  all ledger versions acknowledged:", ok)
    sys.exit(0 if ok else 1)


def cmd_all() -> None:
    cmd_setup()
    cmd_normal()
    cmd_experiments()
    cmd_other()
    cmd_verify()


COMMANDS = {
    "setup": cmd_setup,
    "normal": cmd_normal,
    "experiments": cmd_experiments,
    "other": cmd_other,
    "verify": cmd_verify,
    "all": cmd_all,
}


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    cmd = argv[0] if argv else "all"
    if cmd not in COMMANDS:
        print(__doc__)
        return 2
    COMMANDS[cmd]()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
