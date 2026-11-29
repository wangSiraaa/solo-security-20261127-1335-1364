"""Keyring management.

Two distinct key realms, deliberately separated by *file location* so the code
enforces the privacy story:

  keys/dispatcher/        dispatcher signing key.  Only the dispatcher signs.
  keys/gen-<N>/           one key PAIR per hardware generation.  Every device
                          of generation N can open a seal bound to N; a device
                          of another generation cannot.  Sealing to a
                          generation (rather than to a device name) is what
                          "密封所绑定的设备代次" means.

The dispatcher only ever reads the PUBLIC half of a generation key.  A terminal
reads the PRIVATE half of *its own* generation.  The gateway reads neither.
"""

from __future__ import annotations

import os

from . import crypto

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _keys_dir() -> str:
    return os.path.join(ROOT, "keys")


def dispatcher_priv() -> str:
    return os.path.join(_keys_dir(), "dispatcher", "priv.pem")


def dispatcher_pub() -> str:
    return os.path.join(_keys_dir(), "dispatcher", "pub.pem")


def gen_priv(generation: int) -> str:
    return os.path.join(_keys_dir(), f"gen-{generation}", "priv.pem")


def gen_pub(generation: int) -> str:
    return os.path.join(_keys_dir(), f"gen-{generation}", "pub.pem")


def ensure_keyring(generations=(2, 3)) -> None:
    """Idempotently create the dispatcher key and the generation keys."""
    if not os.path.exists(dispatcher_priv()):
        crypto.generate_keypair(dispatcher_priv(), dispatcher_pub())
    for g in generations:
        if not os.path.exists(gen_priv(g)):
            crypto.generate_keypair(gen_priv(g), gen_pub(g))
