"""Pure display adapter for the terminal classes.

Chosen contract: **consented public wake marker** governs old/public screens;
trusted devices additionally benefit from in-process unsealing of a sealed
level.  (See README "Contract".)

All inputs are *local facts* owned by the terminal: its capabilities, lock
calendar, mute window, the installed hardware generation, the personal text it
alone knows (provisioned out-of-band), the urgency it obtained (by unsealing,
or from the consented public marker), and the tick.  The adapter never sees the
dispatcher's global "latest" state - callers pass only a version this device
actually holds.

Privacy invariants
------------------
* A locked screen shows AT MOST the generic public line, and only while it
  actually rings.  Never the name, room, or condition - not even on a trusted
  device.
* Old/public screens NEVER show the personal line - not even unlocked; after
  unlock they show a generic to-do.  Only a trusted terminal, after unlock and
  having unsealed the current version, shows the real personal content.
* An envelope bound to a different hardware generation is not addressed to
  this device and is rejected outright (accepted=False): replacing a device
  generation re-addresses the notice instance.  Devices without an installed
  generation (pure external corridor screens) skip this check.

Ring vs. lines are independent: muting suppresses the ring; a locked screen
shows the generic line only when it rings.
"""

from __future__ import annotations

GENERIC_TODO = "有候诊事项，请查看"
GENERIC_PUBLIC_LINE = "有急件"


def device_class(device: dict) -> str:
    """trusted | old | external

    * trusted  - can unseal the locked urgency level in-process.
    * old      - has a generation key and an unlock calendar, but only reads
                 the public header while locked.
    * external - no key, no unlock calendar (a pure corridor screen); always
                 public.
    """
    if device.get("decode_level_when_locked"):
        return "trusted"
    if "locked_through" in device:
        return "old"
    return "external"


def is_locked(device: dict, tick: int) -> bool:
    if "locked_through" not in device:
        return True  # external screens are always public
    return tick <= device["locked_through"]


def generation_matches(device: dict, env_generation) -> bool:
    """A device with an installed generation only accepts its own generation."""
    installed = device.get("installed_generation")
    if installed is None or env_generation is None:
        return True
    return installed == env_generation


def can_unseal(device: dict, device_class_: str, env_generation) -> bool:
    if device_class_ != "trusted":
        return False
    return generation_matches(device, env_generation) and device.get("installed_generation") is not None


def present(params: dict) -> dict:
    device = params["device"]
    notice = params["notice"]
    meta = params["envelope_meta"]
    tick = params["tick"]
    personal_text = params.get("personal_text")
    unsealed = params.get("unsealed")  # dict|None: result of opening the seal
    cancelled = params.get("cancelled", False)

    cls = device_class(device)
    trusted = cls == "trusted"

    env_gen = meta.get("generation")
    gen_ok = generation_matches(device, env_gen)
    unsealable = can_unseal(device, cls, env_gen)

    live = notice["tick"] <= tick <= notice["until"]
    locked = is_locked(device, tick)
    muted = tick <= device.get("mute_through", -1)
    consent = gen_ok and meta.get("public_wake") == "urgent"  # consented public marker

    level = None
    if unsealable and unsealed:
        level = unsealed.get("level")

    result = {
        "device": params["device_name"],
        "notice": notice["notice"],
        "version": notice["version"],
        "tick": tick,
        "class": cls,
        "generation": env_gen,
        "live": live,
        "locked": locked,
        "muted": muted,
        "consent": consent,
        "gen_ok": gen_ok,
        "accepted": gen_ok,
        "unsealed_level": level,
        "rings": False,
        "ring_kind": None,
        "lines": [],
        "openable": False,
        "status": None,
        "reasons": [],
    }

    if not gen_ok:
        result["status"] = "generation_mismatch"
        result["accepted"] = False
        result["reasons"].append(
            f"envelope bound to gen {env_gen}; device installed gen {device.get('installed_generation')}"
        )
        return result
    if cancelled:
        result["status"] = "cancelled"
        result["reasons"].append("this notice version was cancelled on this device")
        return result
    if not live:
        result["status"] = "not_live"
        result["reasons"].append(
            f"not live at tick {tick} (window {notice['tick']}..{notice['until']})"
        )
        return result

    # ---- ring -----------------------------------------------------------
    if muted:
        result["reasons"].append(f"muted through tick {device.get('mute_through')}")
    elif locked:
        if trusted and level == "urgent":
            result["rings"] = True
            result["ring_kind"] = "sealed-level (in lock process)"
        elif consent:
            result["rings"] = True
            result["ring_kind"] = "consented public wake marker"
        else:
            result["reasons"].append(
                "locked; no consented marker and no sealed level -> no early ring"
            )
    else:
        result["rings"] = True
        result["ring_kind"] = "unlocked notification"

    # ---- lines ----------------------------------------------------------
    if locked:
        result["lines"] = [params.get("locked_public_line", GENERIC_PUBLIC_LINE)] if result["rings"] else []
        result["status"] = "ringing_locked" if result["rings"] else "silent_locked"
        result["reasons"].append("locked: generic public line only, never name/room/condition")
        return result

    # unlocked
    if unsealable and unsealed is not None:
        if personal_text:
            result["lines"] = [personal_text]
            result["openable"] = True
            result["status"] = "openable_unlocked"
        else:
            result["lines"] = [GENERIC_TODO]
            result["status"] = "generic_unlocked"
            result["reasons"].append("unsealed, but no locally provisioned personal text")
    else:
        result["lines"] = [params.get("generic_todo", GENERIC_TODO)]
        result["openable"] = False
        result["status"] = "generic_unlocked"
        if not trusted:
            result["reasons"].append("public screen: generic to-do only, even when unlocked")
        else:
            result["reasons"].append("cannot unseal: generic to-do only")
    return result
