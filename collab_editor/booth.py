"""Standalone recitation booth (朗诵台).

The booth is deliberately *independent* of the editor parent.  It owns:

* a ledger of **receipts** -- releases it has actually received and can play
  (``实收可播本``), each pinned by the frozen text hash;
* its own **live programs** (现场节目), each bound to one received release.

Two guarantees:

1. It can only arrange on-screen/read text for a release it has actually
   received and re-verified; it never pulls a moved live surface.
2. It never silently re-slices: ``recite`` returns the receipt's pinned text
   byte-for-byte, and ``detect_drift`` reports (without silently correcting) any
   live text that differs from what was released.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List

from .theater import Theater, _text_hash
from .workspace import read_json, write_json


class Booth:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.path = self.root / "booth.json"
        if not self.path.exists():
            raise FileNotFoundError(f"not a booth workspace: {self.root}")
        self.state = read_json(self.path)

    @classmethod
    def init(cls, root: str | Path, *, name: str = "recitation-booth", force: bool = False) -> "Booth":
        root = Path(root)
        path = root / "booth.json"
        if path.exists() and not force:
            raise FileExistsError(f"booth already exists: {root}")
        root.mkdir(parents=True, exist_ok=True)
        _chmod_dir(root, 0o700)
        state = {"schema": "collab-booth/v1", "name": name, "receipts": {}, "programs": {}}
        booth = cls.__new__(cls)
        booth.root = root
        booth.path = path
        booth.state = state
        booth.save()
        return booth

    def save(self) -> None:
        write_json(self.path, self.state, mode=0o600)
        _chmod_dir(self.root, 0o700)

    # ------------------------------------------------------------- receipts
    def receive(self, theater: Theater, release_id: str) -> Dict[str, Any]:
        """Accept an actual release artifact and pin its playable text.

        Re-verifies the release ticket from scratch; a release that fails
        verification is refused, so a corrupted delivery cannot reach the stage.
        """
        record = theater.state["releases"].get(release_id)
        if record is None:
            raise KeyError(release_id)
        check = Theater.verify_ticket(record["ticket"])
        if not check["ok"] or check["text_hash"] != record["text_hash"]:
            raise AssertionError(f"release {release_id} failed verification on receipt")
        receipt = {
            "release_id": release_id,
            "target": record["target"],
            "text": record["text"],
            "text_hash": record["text_hash"],
            "verified": True,
            "prev_release": record.get("prev_release"),
        }
        self.state["receipts"][release_id] = receipt
        self.save()
        return receipt

    def has_receipt(self, release_id: str) -> bool:
        return release_id in self.state["receipts"]

    # ------------------------------------------------------------- programs
    def program(self, name: str, release_id: str) -> Dict[str, Any]:
        """Open a live program bound to a received release (自己开的现场节目)."""
        if not self.has_receipt(release_id):
            raise PermissionError(
                f"release {release_id} has not been received; the booth cannot open it"
            )
        program = {
            "name": name,
            "release_id": release_id,
            "target": self.state["receipts"][release_id]["target"],
            "text_hash": self.state["receipts"][release_id]["text_hash"],
        }
        self.state["programs"][name] = program
        self.save()
        return program

    def programs(self) -> List[str]:
        return sorted(self.state["programs"])

    def recite(self, program: str) -> Dict[str, Any]:
        """Arrange on-screen/read text for a program (上屏/朗读文字).

        Returns the receipt's pinned text, re-checked against its hash.  It does
        not consult the live theater surface, so no text is silently cut.
        """
        record = self.state["programs"].get(program)
        if record is None:
            raise KeyError(program)
        receipt = self.state["receipts"][record["release_id"]]
        actual_hash = _text_hash(receipt["text"])
        if actual_hash != receipt["text_hash"] or actual_hash != record["text_hash"]:
            raise AssertionError(f"program {program} receipt no longer matches its hash")
        return {
            "program": program,
            "release_id": receipt["release_id"],
            "target": receipt["target"],
            "playable_text": receipt["text"],
            "text_hash": receipt["text_hash"],
            "verified": True,
        }

    # --------------------------------------------------------------- checks
    def check_previous(self, release_id: str) -> Dict[str, Any]:
        """查上一个实际发行件 using *this booth's own receipts*."""
        receipt = self.state["receipts"].get(release_id)
        if receipt is None:
            raise KeyError(f"booth has not received {release_id}")
        prev_id = receipt.get("prev_release")
        if prev_id is None:
            return {"release_id": release_id, "prev_release": None, "chain_ok": True, "changed": True}
        prev = self.state["receipts"].get(prev_id)
        if prev is None:
            return {
                "release_id": release_id,
                "prev_release": prev_id,
                "chain_ok": False,
                "reason": "previous release not received",
            }
        the_same = prev["text"] == receipt["text"]
        return {
            "release_id": release_id,
            "prev_release": prev_id,
            "chain_ok": prev["target"] == receipt["target"],
            "changed": not the_same,
            "prev_hash": prev["text_hash"],
            "hash": receipt["text_hash"],
        }

    def detect_drift(self, program: str, live_text: str) -> Dict[str, Any]:
        """Report -- never silently correct -- live text that differs from release."""
        record = self.state["programs"].get(program)
        if record is None:
            raise KeyError(program)
        receipt = self.state["receipts"][record["release_id"]]
        drifted = live_text != receipt["text"]
        return {
            "program": program,
            "release_id": receipt["release_id"],
            "drifted": drifted,
            "released_hash": receipt["text_hash"],
            "live_hash": _text_hash(live_text),
            "note": "booth keeps the released text; drift is surfaced, not auto-applied",
        }

    def digest(self) -> Dict[str, Any]:
        return {
            "name": self.state["name"],
            "receipts": sorted(self.state["receipts"]),
            "programs": {name: self.state["programs"][name]["release_id"] for name in self.programs()},
        }


def _chmod_dir(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass
