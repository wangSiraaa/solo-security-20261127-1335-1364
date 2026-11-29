"""Abstract experiment harness: drives dispatcher + terminals across ticks.

Each `run_*` function is a self-contained scenario.  They all use a private
workdir under exchange/cases/<name>/ so experiments never contaminate the
normal-shift artefacts.  Every scenario prints (and returns) a structured
record; the CLI turns records into a readable transcript.
"""

from __future__ import annotations

import os
import shutil

from . import dispatcher, gateway, model, terminal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CASES = os.path.join(ROOT, "exchange", "cases")
FLEET_FILE = os.path.join(ROOT, "terminals", "fleet.json")
OUTBOUND_FILE = os.path.join(ROOT, "office", "outbound.json")


def load_inputs():
    fleet = model.load_json(FLEET_FILE)
    outbound = model.load_json(OUTBOUND_FILE)
    return fleet, outbound


def _case_dir(name: str, clean: bool = True) -> str:
    d = os.path.join(CASES, name)
    if clean and os.path.exists(d):
        shutil.rmtree(d)
    os.makedirs(os.path.join(d, "outbox"), exist_ok=True)
    return d


def _fleet_with(fleet: dict, overrides: dict) -> dict:
    """Apply per-device overrides (e.g. mute/lock) onto a copy of the fleet."""
    out = {k: dict(v) for k, v in fleet.items() if k != "view_contract"}
    for dev, patch in overrides.items():
        out.setdefault(dev, {}).update(patch)
    return out


def _outbox_files(outbox: str) -> list:
    return [os.path.join(outbox, f) for f in sorted(os.listdir(outbox)) if f.endswith(".json")]


def _provision_personals(fleet: dict, workdir: str, outbound: dict) -> None:
    """Give each TRUSTED terminal its personal line out-of-band.

    Public screens are NOT provisioned with names - they hold only the generic
    text.  This models `view_contract.known_only_by_terminals`.
    """
    packets = model.base_packets(outbound["packets"])
    for dev, cfg in fleet.items():
        if not isinstance(cfg, dict) or "installed_generation" not in cfg:
            continue
        if cfg.get("decode_level_when_locked"):
            for nid, pkt in packets.items():
                terminal.provision_local_text(workdir, dev, nid, pkt["display_when_unlocked"])


def _surface_brief(s: dict) -> dict:
    return {
        "device": s["device"], "notice": s["notice"], "version": s["version"],
        "tick": s["tick"], "class": s["class"], "status": s["status"],
        "locked": s["locked"], "muted": s["muted"], "gen_ok": s["gen_ok"],
        "consent": s["consent"], "generation": s["generation"],
        "rings": s["rings"], "ring_kind": s["ring_kind"],
        "lines": s["lines"], "openable": s["openable"],
        **({"reasons": s["reasons"]} if s.get("reasons") else {}),
    }


def normal_shift(overrides: dict | None = None, *, name: str = "normal_shift",
                 selected_amendments=(),
                 workdir: str | None = None,
                 clean: bool = True) -> dict:
    """Run the regular day shift for west + east across ticks 4..12.

    By default NO queued amendment is applied: the amendments are the isolated
    experiment knobs.  The regular shift dispatches the base packets exactly.

    Steps:
      * dispatcher merges + dispatches versioned envelopes,
      * both terminals receive,
      * at each tick each terminal re-renders from local state only,
      * the ordinary receipt (u2 v2) is expected on both,
      * a cancellation of u1 on west proves that clearing one device's row
        leaves the other device's holdings intact.
    """
    fleet_raw, outbound = load_inputs()
    fleet = _fleet_with(fleet_raw, overrides or {})
    workdir = workdir or _case_dir(name, clean=clean)
    outbox = os.path.join(workdir, "outbox")

    packets = outbound["packets"]

    sent = dispatcher.dispatch(
        fleet, packets, outbound["amendments"],
        selected=set(selected_amendments), outbox=outbox,
        ledger=os.path.join(workdir, "ledger.jsonl"),
    )

    for dev in ("west", "east"):
        terminal.reset(workdir, dev)
    _provision_personals(fleet, workdir, outbound)

    files = _outbox_files(outbox)
    receipts = {dev: terminal.receive(workdir, dev, fleet[dev], files) for dev in ("west", "east")}

    timeline = []
    for tick in range(4, 13):
        per_tick = {}
        for dev in ("west", "east"):
            per_tick[dev] = [_surface_brief(s)
                             for s in terminal.render(workdir, dev, fleet[dev], tick)]
        timeline.append({"tick": tick, "surfaces": per_tick})

    # Snapshot the regular shift result BEFORE any cancellation demo touches it.
    finals = {dev: [_surface_brief(s) for s in terminal.render(workdir, dev, fleet[dev], 8)]
              for dev in ("west", "east")}
    final_display = {dev: terminal.display(workdir, dev) for dev in ("west", "east")}
    acks_before_cancel = {dev: terminal.acks(workdir, dev) for dev in ("west", "east")}

    # Cancellation demonstration: u2 is live for BOTH terminals at tick 9 (and
    # is the "ordinary receipt" both acked).  Render at 9 so both have a u2
    # display row, then west cancels u2 - clearing only its OWN row.  East's
    # u2 row must survive.  This is checked from device state/acks, never from
    # any dispatcher head version.
    for dev in ("west", "east"):
        terminal.render(workdir, dev, fleet[dev], 9)
    before_cancel = {dev: terminal.display(workdir, dev) for dev in ("west", "east")}
    cancel_rec = terminal.cancel(workdir, "west", "u2")
    after_cancel_display = {dev: terminal.display(workdir, dev) for dev in ("west", "east")}
    after_cancel_render = {dev: [_surface_brief(s)
                                 for s in terminal.render(workdir, dev, fleet[dev], 9)]
                           for dev in ("west", "east")}

    return {
        "case": name,
        "workdir": workdir,
        "ledger": sent,
        "receipts": receipts,
        "timeline": timeline,
        "cancel": cancel_rec,
        "display_before_cancel": before_cancel,
        "display_after_cancel": after_cancel_display,
        "render_after_cancel": after_cancel_render,
        "final_display": final_display,
        "final_render": finals,
        "acks": acks_before_cancel,
    }


def experiment_public_revoked() -> dict:
    """ONLY u1's public consent is changed (publish_level -> false); restore.

    Expected: west's early lock ring via the public marker disappears (no
    consent => it must wait for unlock and then show only a generic to-do).
    east is unaffected.  Everything else (packets, generations) is unchanged.
    """
    before = normal_shift(name="exp_public_revoked/before")
    during = normal_shift(name="exp_public_revoked/during",
                          selected_amendments={"public_revoked"})
    after = normal_shift(name="exp_public_revoked/after")
    return {"experiment": "public_revoked_only_u1", "before": before,
            "during": during, "after": after}


def experiment_generation_swap() -> dict:
    """ONLY u1's seal-bound generation is changed (2 -> 3); restore.

    Expected: west (installed gen 2) receives a u1 instance bound to gen 3 and
    reports generation_mismatch - it neither rings nor opens u1 until the
    original packet/generation is restored.  east is unaffected (u1 targets
    west only).
    """
    before = normal_shift(name="exp_generation_swap/before")
    during = normal_shift(name="exp_generation_swap/during",
                          selected_amendments={"replace_target"})
    after = normal_shift(name="exp_generation_swap/after")
    return {"experiment": "generation_only_u1", "before": before,
            "during": during, "after": after}


def experiment_terminal_local_lock() -> dict:
    """Restore original packets; ONLY a terminal's own lock/mute window moves.

    Expected: moving west's mute past the urgent tick silences its early ring
    and (because it never rang) shows no locked line; extending west's lock
    keeps the generic line while locked.  Packets are byte-identical to the
    normal shift.
    """
    before = normal_shift(name="exp_terminal_local/before")
    # Only terminal-local state changes (mute extended to cover tick 5).
    muted = normal_shift(name="exp_terminal_local/mute",
                         overrides={"west": {"mute_through": 6}})
    # Only lock extended further.
    locked_more = normal_shift(name="exp_terminal_local/lock",
                               overrides={"west": {"locked_through": 10}})
    after = normal_shift(name="exp_terminal_local/after")
    return {"experiment": "terminal_local_only", "before": before,
            "muted": muted, "locked_more": locked_more, "after": after}


def experiment_other_devices() -> dict:
    """New cross-net confidential urgent + old external-level urgent.

    * A new trusted device (south, gen 3) receives a cross-net confidential
      urgent with publish_level false -> rings only by unsealing in-process.
    * An old external screen (limited_west) that ACCEPTS an external level
      marker rings early via the public marker; it has no key and never opens
      the seal.
    """
    fleet_raw, _outbound = load_inputs()
    workdir = _case_dir("exp_other_devices")
    fleet = _fleet_with(fleet_raw, {})
    outbox = os.path.join(workdir, "outbox")

    packets = [
        {"notice": "c9", "version": 1, "target": "south", "generation": 3,
         "level": "urgent", "publish_level": False,
         "display_when_unlocked": "候诊者玄石，请往 9 室", "tick": 5, "until": 8},
        {"notice": "e7", "version": 1, "target": "limited_west", "generation": 2,
         "level": "urgent", "publish_level": True,
         "display_when_unlocked": "候诊者远石，请往 7 室", "tick": 5, "until": 8},
    ]
    # south is a new trusted device on generation 3.
    fleet["south"] = {"decode_level_when_locked": True, "installed_generation": 3,
                      "locked_through": 7, "mute_through": 4}

    sent = dispatcher.dispatch(fleet, packets, {},
                               outbox=outbox,
                               ledger=os.path.join(workdir, "ledger.jsonl"))
    for dev in ("south", "limited_west"):
        terminal.reset(workdir, dev)
    for nid, pkt in ((p["notice"], p) for p in packets):
        terminal.provision_local_text(workdir, "south", nid, pkt["display_when_unlocked"])

    files = _outbox_files(outbox)
    receipts = {dev: terminal.receive(workdir, dev, fleet[dev], files)
                for dev in ("south", "limited_west")}
    timeline = []
    for tick in range(4, 13):
        timeline.append({"tick": tick, "surfaces": {
            dev: [_surface_brief(s) for s in terminal.render(workdir, dev, fleet[dev], tick)]
            for dev in ("south", "limited_west")
        }})

    views = {}
    for f in files:
        env_obj = model.load_json(f)
        views[os.path.basename(f)] = gateway.forward(env_obj)
    return {"experiment": "other_devices", "workdir": workdir, "ledger": sent,
            "receipts": receipts, "timeline": timeline, "gateway_views": views,
            "acks": {dev: terminal.acks(workdir, dev)
                     for dev in ("south", "limited_west")},
            "final_display": {dev: terminal.display(workdir, dev)
                              for dev in ("south", "limited_west")}}
