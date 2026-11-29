"""Dispatcher (调度端): builds versioned, transferable packets for terminals.

Responsibilities (from the brief):
  * Hold the raw notices, targets, urgency, public-copy consent, publish time,
    and validity; coalesce revisions of same-numbered notices.
  * Emit a *versioned* packet per (notice, device) that is safe to hand to an
    external gateway - the personal line and plaintext level never appear in
    the envelope.
  * Record in a ledger EXACTLY which version was handed to which terminal, so
    delivery can be checked against device-side acknowledgements instead of
    trusting the dispatcher's "latest" state.

The dispatcher never claims another terminal received a version just because it
advanced its own head version.  The seal is bound to a hardware *generation*:
it is encrypted to that generation's public key, so only a device of that
generation can open it.
"""

from __future__ import annotations

import os

from . import envelope, keys, model
from .canonical import dumps, sha256_hex

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEDGER = os.path.join(ROOT, "office", "ledger.jsonl")


def build_plan(fleet: dict, packets: list, amendments: dict, selected=None) -> list:
    """Resolve (merge) notices, then choose per notice the devices it targets."""
    resolved = model.resolve(packets, amendments, selected=selected)
    plan = []
    for notice in resolved:
        for dev_name in model.target_devices(notice["target"]):
            if dev_name not in fleet:
                continue
            plan.append((notice, dev_name))
    return plan


def dispatch(fleet: dict, packets: list, amendments: dict, *, selected=None,
             outbox: str | None = None, ledger: str = LEDGER) -> list:
    """Build + sign envelopes, write them to the outbox, append to the ledger.

    Returns the ledger records (the dispatcher's *claim* of what was sent);
    delivery is proven later by terminal acks.  The seal is bound to the
    notice's `generation` (which a `replace_target` amendment can change).
    """
    keys.ensure_keyring()
    outbox = outbox or os.path.join(ROOT, "exchange", "outbox")
    os.makedirs(outbox, exist_ok=True)

    sent = []
    for notice, dev_name in build_plan(fleet, packets, amendments, selected=selected):
        gen = notice["generation"]

        env = envelope.build_envelope(
            notice, dev_name, keys.gen_pub(gen),
            dispatcher_private_key=keys.dispatcher_priv(),
        )

        fname = f"{notice['notice']}-v{notice['version']}-{dev_name}-g{gen}.json"
        model.write_json(os.path.join(outbox, fname), env)

        rec = {
            "notice": notice["notice"],
            "version": notice["version"],
            "destination": dev_name,
            "generation": gen,
            "envelope_file": fname,
            "envelope_sha256": sha256_hex(dumps(env)),
            "public_wake": env["public_wake"],
            "merged_from": notice.get("merged_from"),
        }
        model.append_jsonl(ledger, rec)
        sent.append(rec)
    return sent


def ledger_records(ledger: str = LEDGER) -> list:
    return model.read_jsonl(ledger)
