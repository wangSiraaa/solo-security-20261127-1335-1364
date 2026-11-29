"""Terminal engine (值班端 / 公共屏): receive envelopes, re-render, acknowledge.

A terminal:
  1. receives only envelopes addressed to it (from a local inbox - a copy of
     the relevant outbox files, as if they crossed the gateway);
  2. verifies the dispatcher signature;
  3. if trusted and the generation matches, unseals the level in-process;
     otherwise it relies solely on the public header / consented marker;
  4. looks up the personal line from its OWN local store (never from the
     envelope) - the `known_only_by_terminals` field;
  5. renders the surface via screen.present() at each tick;
  6. appends an acknowledgement to its own ack log.  Delivery is judged from
     these acks, NOT from the dispatcher's head version.

The terminal keeps, per notice, the minimal *local* facts needed to re-render
at any tick (version, generation, public marker, and the locally-opened level)
plus its display rows.  That lets it recompute the screen when its own lock
calendar or mute window changes, using nothing but local state.  Cancelling a
prior notice clears only THIS device's display row for it.
"""

from __future__ import annotations

import os

from . import envelope as envmod
from . import keys, model, screen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_WORKDIR = os.path.join(ROOT, "terminals")


def _state_path(workdir: str, device: str) -> str:
    return os.path.join(workdir, "state", f"{device}.json")


def _ack_path(workdir: str, device: str) -> str:
    return os.path.join(workdir, "acks", f"{device}.jsonl")


def load_state(workdir: str, device: str) -> dict:
    p = _state_path(workdir, device)
    state = model.load_json(p) if os.path.exists(p) else {"device": device}
    state.setdefault("local_text", {})
    state.setdefault("held", {})
    state.setdefault("display", {})
    state.setdefault("cancelled", {})
    return state


def save_state(workdir: str, device: str, state: dict) -> None:
    model.write_json(_state_path(workdir, device), state)


def reset(workdir: str, device: str) -> None:
    for p in (_state_path(workdir, device), _ack_path(workdir, device)):
        if os.path.exists(p):
            os.unlink(p)


def provision_local_text(workdir: str, device: str, notice_id: str, text: str) -> None:
    """Out-of-band provisioning of the personal line into a terminal.

    This is how `display_when_unlocked` reaches a trusted terminal: never
    through the gateway.  A public screen is not provisioned with the name; it
    only knows the generic text.
    """
    state = load_state(workdir, device)
    state["local_text"][notice_id] = text
    save_state(workdir, device, state)


def _verify(env: dict) -> bool:
    return envmod.verify_envelope(keys.dispatcher_pub(), env)


def _try_unseal(device_cfg: dict, env: dict) -> dict | None:
    cls = screen.device_class(device_cfg)
    if not screen.can_unseal(device_cfg, cls, env.get("generation")):
        return None  # wrong generation (or not trusted): our key cannot open it
    try:
        return envmod.unseal_payload(keys.gen_priv(env["generation"]), env)
    except Exception:
        return None


def receive(workdir: str, device: str, device_cfg: dict, inbox_files: list, *,
            held_version: int | None = None) -> list:
    """Accept envelopes addressed to this device; record held facts.

    Returns a list of status dicts (accepted / rejected / skipped).
    `held_version` simulates a terminal pinned to a specific version (used to
    prove the dispatcher cannot pretend a newer version was received).
    """
    state = load_state(workdir, device)
    results = []
    for path in inbox_files:
        env = model.load_json(path)
        if env.get("destination") != device:
            continue
        if not _verify(env):
            results.append({"device": device, "action": "receive",
                            "rejected": "bad signature",
                            "envelope_file": os.path.basename(path)})
            continue
        if held_version is not None and env["version"] != held_version:
            results.append({"device": device, "action": "receive",
                            "rejected": "version not accepted",
                            "wanted": held_version, "got": env["version"],
                            "envelope_file": os.path.basename(path)})
            continue
        notice_id = env["notice"]
        state["held"][notice_id] = {
            "notice": notice_id,
            "version": env["version"],
            "generation": env.get("generation"),
            "public_wake": env.get("public_wake"),
            "tick": env["tick"],
            "until": env["until"],
            "_unsealed": _try_unseal(device_cfg, env),  # local device memory
        }
        results.append({"device": device, "action": "receive",
                        "accepted": notice_id, "version": env["version"],
                        "generation": env.get("generation"),
                        "envelope_file": os.path.basename(path)})
    save_state(workdir, device, state)
    return results


def _render_one(device_cfg: dict, device: str, held: dict, state: dict, tick: int) -> dict:
    notice_id = held["notice"]
    notice = {"notice": notice_id, "version": held["version"],
              "tick": held["tick"], "until": held["until"]}
    env_meta = {"generation": held["generation"], "public_wake": held.get("public_wake")}
    cancelled = state["cancelled"].get(notice_id) == held["version"]
    return screen.present({
        "device": device_cfg,
        "device_name": device,
        "notice": notice,
        "envelope_meta": env_meta,
        "unsealed": held.get("_unsealed"),
        "personal_text": state["local_text"].get(notice_id),
        "tick": tick,
        "locked_public_line": "有急件",
        "generic_todo": "有候诊事项，请查看",
        "cancelled": cancelled,
    })


def render(workdir: str, device: str, device_cfg: dict, tick: int) -> list:
    """Re-render every held notice at `tick` from local state; ack the result."""
    state = load_state(workdir, device)
    surfaces = []
    for notice_id in sorted(state["held"]):
        surface = _render_one(device_cfg, device, state["held"][notice_id], state, tick)
        surfaces.append(surface)
        _apply_display(state, surface)
        _ack(workdir, device, surface, tick)
    save_state(workdir, device, state)
    return surfaces


def cancel(workdir: str, device: str, notice_id: str) -> dict:
    """Cancel a prior notice on THIS device: clear only its own display row."""
    state = load_state(workdir, device)
    held = state["held"].get(notice_id)
    version = held["version"] if held else state["display"].get(notice_id, {}).get("version")
    if held:
        state["cancelled"][notice_id] = version
    state["display"].pop(notice_id, None)  # clear only THIS device's row
    model.append_jsonl(_ack_path(workdir, device), {
        "device": device, "notice": notice_id, "version": version,
        "action": "cancel", "lines": [], "rings": False, "openable": False,
        "status": "cancelled_local",
    })
    save_state(workdir, device, state)
    return {"device": device, "notice": notice_id, "version": version, "action": "cancel"}


def _apply_display(state: dict, surface: dict) -> None:
    nid = surface["notice"]
    if surface["status"] in ("cancelled", "not_live", "generation_mismatch"):
        state["display"].pop(nid, None)
    elif surface["lines"]:
        state["display"][nid] = {
            "version": surface["version"],
            "lines": surface["lines"],
            "rings": surface["rings"],
            "openable": surface["openable"],
        }
    else:
        state["display"].pop(nid, None)


def _ack(workdir: str, device: str, surface: dict, tick: int) -> None:
    model.append_jsonl(_ack_path(workdir, device), {
        "device": device,
        "notice": surface["notice"],
        "version": surface["version"],
        "generation": surface["generation"],
        "tick": tick,
        "class": surface["class"],
        "status": surface["status"],
        "rings": surface["rings"],
        "ring_kind": surface["ring_kind"],
        "lines": surface["lines"],
        "openable": surface["openable"],
        "reasons": surface["reasons"],
    })


def acks(workdir: str, device: str) -> list:
    return model.read_jsonl(_ack_path(workdir, device))


def display(workdir: str, device: str) -> dict:
    return load_state(workdir, device)["display"]


def held(workdir: str, device: str) -> dict:
    return load_state(workdir, device)["held"]
