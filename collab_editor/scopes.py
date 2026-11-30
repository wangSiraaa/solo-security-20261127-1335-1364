"""Target-scope vocabulary shared by the theater and the recitation booth.

There are two audiences for the single public master (社外公本):

* ``public``    -- the public version / public recitation group;
* ``rehearsal`` -- the in-house rehearsal group;
* ``all``       -- the editor parent that owns the master.

A public-version consumer may read only ``public`` (and legacy ``all``) material;
the rehearsal group may additionally read ``rehearsal`` material.  The allowlist
direction is one-way on purpose: rehearsal material is public-layer text that is
authorized for the rehearsal group yet secret from the public version.
"""
from __future__ import annotations

from typing import Optional

TARGET_PUBLIC = "public"
TARGET_REHEARSAL = "rehearsal"
TARGET_ALL = "all"
VALID_TARGETS = (TARGET_PUBLIC, TARGET_REHEARSAL, TARGET_ALL)


def normalize_target(target: Optional[str]) -> str:
    """Return a canonical target, defaulting legacy/unset values to ``all``."""
    if not target:
        return TARGET_ALL
    if target not in VALID_TARGETS:
        raise ValueError(f"unknown target scope: {target!r}")
    return target
