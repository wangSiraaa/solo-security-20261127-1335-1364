"""External gateway view: what a forwarder is permitted to see.

The gateway may route on destination/timing and may act on the *public wake
marker* (that is its whole purpose: to ring old screens early with a generic
alarm).  It must never see the personal line or a plaintext level, and it
cannot read the sealed blob.

`forward()` produces exactly the fields a gateway may log, and tests assert
that projection contains no forbidden field and that the blob does not decrypt
without the generation key.
"""

from __future__ import annotations

from . import crypto, envelope as envmod, keys

GATEWAY_VISIBLE_FIELDS = (
    "envelope_version",
    "notice",
    "version",
    "destination",
    "generation",
    "tick",
    "until",
    "public_wake",
    "seal_sha256",
    "dispatch_sig",
)


def forward(env: dict) -> dict:
    """Project an envelope to what an external gateway may see/log."""
    view = {k: env.get(k) for k in GATEWAY_VISIBLE_FIELDS if k in env}
    exposed = envmod.envelope_exposes(view)
    if exposed:
        raise AssertionError(f"gateway view would expose {sorted(exposed)}")
    return view


def gateway_can_open_blob(env: dict) -> bool:
    """A gateway holds no generation key; prove the blob is opaque to it."""
    for gen in (2, 3):
        try:
            crypto.unseal(keys.gen_priv(gen), bytes.fromhex(env["sealed_payload"]))
            return True
        except Exception:
            continue
    return False
