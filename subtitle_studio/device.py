"""The physical dot-matrix screen: region writes, whole-frame updates,
capabilities, epochs, and an asynchronous receipt outbox.

The device is the single source of truth for what is actually on screen.
Writes are only accepted under a live capability:

- a ``region`` capability covers one granted rectangle (one post's side);
- a ``frame`` capability covers the whole screen (the on-site composer).

Revoking capabilities bumps the device epoch; every capability minted under
an older epoch is dead at the device immediately, even before the revoke
acknowledgement receipt is observed.  Receipts are appended to an outbox
and may be drained late — they are an audit trail, never the state itself.
State persists to JSON so a restart adopts the real screen.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .canonical import canonical_hash
from .errors import CapabilityError
from .impact import rect_contains


class DisplayDevice:
    def __init__(self, width: int, height: int, store_dir: str | Path | None = None):
        self.store_dir = Path(store_dir) if store_dir is not None else None
        self.width = width
        self.height = height
        self.matrix: list[list[int]] = [[0] * width for _ in range(height)]
        self.seq = 0
        self.epoch = 1
        self._cap_seq = 0
        self.capabilities: dict[str, dict[str, Any]] = {}
        self.outbox: list[dict[str, Any]] = []
        if self.store_dir is not None:
            self.store_dir.mkdir(parents=True, exist_ok=True)
            path = self._state_path()
            if path.exists():
                self._load(json.loads(path.read_text(encoding="utf-8")))
            else:
                self._persist()

    # ---------- persistence ----------

    def _state_path(self) -> Path:
        assert self.store_dir is not None
        return self.store_dir / "device.json"

    def _load(self, state: dict[str, Any]) -> None:
        self.width = state["width"]
        self.height = state["height"]
        self.matrix = [row[:] for row in state["matrix"]]
        self.seq = state["seq"]
        self.epoch = state["epoch"]
        self._cap_seq = state["cap_seq"]
        self.capabilities = {c["cap_id"]: c for c in state["capabilities"]}
        self.outbox = list(state["outbox"])

    def _persist(self) -> None:
        if self.store_dir is None:
            return
        state = {
            "width": self.width,
            "height": self.height,
            "matrix": self.matrix,
            "seq": self.seq,
            "epoch": self.epoch,
            "cap_seq": self._cap_seq,
            "capabilities": list(self.capabilities.values()),
            "outbox": self.outbox,
        }
        tmp = self._state_path().with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self._state_path())

    # ---------- capabilities ----------

    def issue_capability(
        self,
        kind: str,
        holder: str,
        region: list[int] | None = None,
    ) -> dict[str, Any]:
        if kind not in {"region", "frame"}:
            raise ValueError("capability kind must be 'region' or 'frame'")
        if kind == "region":
            if region is None:
                raise ValueError("a region capability needs its granted rectangle")
            x, y, w, h = region
            if not (0 <= x and 0 <= y and x + w <= self.width and y + h <= self.height):
                raise ValueError("granted region reaches outside the screen")
        self._cap_seq += 1
        cap = {
            "cap_id": f"cap_e{self.epoch}_{self._cap_seq}",
            "kind": kind,
            "holder": holder,
            "region": list(region) if region is not None else None,
            "epoch": self.epoch,
            "revoked": False,
        }
        self.capabilities[cap["cap_id"]] = cap
        self._persist()
        return {k: v for k, v in cap.items()}

    def revoke_all(self) -> dict[str, Any]:
        """Kill every outstanding capability and bump the epoch.

        The acknowledgement receipt is queued in the outbox; observers may
        see it late, but the old rights are dead at the device right now.
        """

        for cap in self.capabilities.values():
            cap["revoked"] = True
        self.epoch += 1
        receipt = {
            "seq": self.seq,
            "epoch": self.epoch,
            "op": "revoke_all",
            "note": "all capabilities revoked; epoch bumped",
        }
        self.outbox.append(receipt)
        self._persist()
        return receipt

    def _check_capability(self, cap_id: str, kind: str) -> dict[str, Any]:
        cap = self.capabilities.get(cap_id)
        if cap is None:
            raise CapabilityError(f"unknown capability {cap_id!r}")
        if cap["revoked"] or cap["epoch"] != self.epoch:
            raise CapabilityError(
                f"capability {cap_id!r} is not live (cap epoch {cap['epoch']}, device epoch {self.epoch})"
            )
        if cap["kind"] != kind:
            raise CapabilityError(f"capability {cap_id!r} is a {cap['kind']} grant, not {kind}")
        return cap

    # ---------- writes ----------

    @staticmethod
    def _check_rows(rows: list[list[int]], w: int, h: int) -> None:
        if len(rows) != h or any(len(row) != w for row in rows):
            raise CapabilityError(f"rows must be a {w}x{h} matrix")
        for row in rows:
            for value in row:
                if value not in (0, 1):
                    raise CapabilityError("rows must contain only 0/1 cells")

    def _frame_hash(self) -> str:
        return canonical_hash(self.matrix)

    def write_region(self, cap_id: str, x: int, y: int, w: int, h: int, rows: list[list[int]]) -> dict[str, Any]:
        cap = self._check_capability(cap_id, "region")
        if not rect_contains(cap["region"], [x, y, w, h]):
            raise CapabilityError(
                f"write rect {[x, y, w, h]} reaches outside granted region {cap['region']}"
            )
        self._check_rows(rows, w, h)
        for j in range(h):
            for i in range(w):
                self.matrix[y + j][x + i] = rows[j][i]
        self.seq += 1
        receipt = {
            "seq": self.seq,
            "epoch": self.epoch,
            "op": "write_region",
            "holder": cap["holder"],
            "region": [x, y, w, h],
            "frame_hash": self._frame_hash(),
        }
        self.outbox.append(receipt)
        self._persist()
        return receipt

    def write_frame(self, cap_id: str, rows: list[list[int]]) -> dict[str, Any]:
        cap = self._check_capability(cap_id, "frame")
        self._check_rows(rows, self.width, self.height)
        self.matrix = [row[:] for row in rows]
        self.seq += 1
        receipt = {
            "seq": self.seq,
            "epoch": self.epoch,
            "op": "write_frame",
            "holder": cap["holder"],
            "region": [0, 0, self.width, self.height],
            "frame_hash": self._frame_hash(),
        }
        self.outbox.append(receipt)
        self._persist()
        return receipt

    # ---------- reads ----------

    def read_back(self) -> dict[str, Any]:
        """The actual current screen: matrix, sequence, epoch, live rights."""

        return {
            "width": self.width,
            "height": self.height,
            "matrix": [row[:] for row in self.matrix],
            "seq": self.seq,
            "epoch": self.epoch,
            "frame_hash": self._frame_hash(),
            "live_capabilities": [
                {k: v for k, v in cap.items()}
                for cap in self.capabilities.values()
                if not cap["revoked"] and cap["epoch"] == self.epoch
            ],
        }

    def drain_receipts(self) -> list[dict[str, Any]]:
        """Pop every queued device receipt (they may arrive late)."""

        receipts, self.outbox = self.outbox, []
        self._persist()
        return receipts
