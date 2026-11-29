"""Domain helpers for the offline waiting-room notification exercise.

Terminology
-----------
notice / packet   A waiting-room notice as held by the dispatcher (原通知).
version           Monotonic revision of a notice.  Only a *versioned* packet is
                  transferable; the dispatcher ledger names the exact version
                  handed to each terminal.
target            "west" | "east" | "both".
generation        Device hardware/key generation the sealed level is bound to.
level             "urgent" | "routine".
publish_level     Dispatcher-held consent scope: may this notice's urgency be
                  disclosed publicly (as an external single-purpose marker)?
display_when_unlocked
                  Personal text (name + room).  Known ONLY to terminals and
                  never written into the gateway-visible envelope.
tick / until      Publish time and end of validity.

Terminal classes:
  * trusted  (east, south) - may unseal the urgency level inside the
               lock-screen process.
  * old      (west)        - reads only the public header; cannot unseal while
               locked; may use a consented public wake marker to ring early.
  * external (limited_west) - accepts only an external public level marker, has
               no key of its own and no unlock concept (permanently public).
"""

from __future__ import annotations

import json
import os
import tempfile

# Fields that may never appear in an envelope visible to an external gateway.
GATEWAY_FORBIDDEN_KEYS = {
    "display_when_unlocked",
    "level",          # plaintext level only ever appears sealed
    "room",
    "title",
    "patient",
}

TARGET_BOTH = "both"
# "both" expands to the staffed/main terminals of the normal shift.
BOTH_EXPANDS_TO = ("west", "east")

AMENDMENT_FIELDS = {"publish_level", "generation", "level", "tick", "until"}


def load_json(path: str):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)))
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, sort_keys=True, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def append_jsonl(path: str, obj) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(obj, sort_keys=True, ensure_ascii=False) + "\n")


def read_jsonl(path: str) -> list:
    if not os.path.exists(path):
        return []
    out = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def target_devices(notice_target: str) -> tuple:
    if notice_target == TARGET_BOTH:
        return BOTH_EXPANDS_TO
    return (notice_target,)


def is_live(notice: dict, tick: int) -> bool:
    return notice["tick"] <= tick <= notice["until"]


def base_packets(packets: list) -> dict:
    """Highest-version packet per notice id (the merge base)."""
    by_id: dict[str, dict] = {}
    for p in packets:
        cur = by_id.get(p["notice"])
        if cur is None or p["version"] > cur["version"]:
            by_id[p["notice"]] = dict(p)
    return by_id


def apply_amendments(packet: dict, amendments: dict, selected=None) -> dict:
    """Apply queued amendments to one packet, bumping its version.

    `selected` optionally restricts to named amendments so experiments can be
    run in isolation.  Provenance is recorded so a merged revision states
    exactly which revisions it combined.
    """
    notice_id = packet["notice"]
    applied = []
    merged = dict(packet)
    for name in sorted(amendments):
        if selected is not None and name not in selected:
            continue
        amd = amendments[name]
        if amd.get("notice") != notice_id:
            continue
        fields = {k: v for k, v in amd.items() if k != "notice"}
        unknown = set(fields) - AMENDMENT_FIELDS
        if unknown:
            raise ValueError(f"amendment {name!r} changes unsupported fields: {sorted(unknown)}")
        merged.update(fields)
        applied.append({"amendment": name, "fields": fields})
    if applied:
        merged["version"] = packet["version"] + len(applied)
        merged["merged_from"] = {
            "base_version": packet["version"],
            "base_tick": packet["tick"],
            "amendments": applied,
        }
    else:
        merged.pop("merged_from", None)
    return merged


def resolve(packets: list, amendments: dict, selected=None) -> list:
    """Coalesce same-numbered notices then apply the selected amendments."""
    bases = base_packets(packets)
    return [
        apply_amendments(bases[nid], amendments, selected=selected)
        for nid in sorted(bases)
    ]
