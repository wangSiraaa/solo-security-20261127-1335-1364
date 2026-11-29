"""Append-only hash-chained event logs for the operation examination.

Both the examination journal and the training book use this small log.  It is
the same chain construction as :mod:`duty_tape.receiver` (``prev_hash`` /
``event_hash`` over canonical JSON), so an absent grading party can verify
ordering and integrity without trusting the live terminal.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List

from ..canonical import canonical_bytes, sha256_bytes

GENESIS_HASH = "sha256:GENESIS"


class ChainError(RuntimeError):
    pass


class ChainedEventLog:
    """A durable, append-only, hash-chained JSONL log."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.touch()

    def append(self, event_type: str, **fields: Any) -> Dict[str, Any]:
        seq = 1
        prev_hash = GENESIS_HASH
        with self.path.open("r", encoding="utf-8") as f:
            lines = [line for line in f if line.strip()]
        if lines:
            seq = len(lines) + 1
            prev_hash = json.loads(lines[-1]).get("event_hash", prev_hash)
        event: Dict[str, Any] = {
            "seq": seq,
            "event": event_type,
            "prev_hash": prev_hash,
        }
        event.update(fields)
        event["event_hash"] = sha256_bytes(canonical_bytes(event))
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return event

    def history(self, event_types: Iterable[str] | None = None) -> List[Dict[str, Any]]:
        wanted = set(event_types) if event_types is not None else None
        out: List[Dict[str, Any]] = []
        with self.path.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                event = json.loads(line)
                if wanted is None or event.get("event") in wanted:
                    out.append(event)
        return out

    def verify(self) -> Dict[str, Any]:
        prev_hash = GENESIS_HASH
        count = 0
        with self.path.open("r", encoding="utf-8") as f:
            for lineno, line in enumerate(f, 1):
                if not line.strip():
                    continue
                event = json.loads(line)
                if event.get("prev_hash") != prev_hash:
                    raise ChainError(f"prev_hash mismatch at line {lineno}")
                claimed = event.get("event_hash")
                actual = sha256_bytes(
                    canonical_bytes({k: v for k, v in event.items() if k != "event_hash"})
                )
                if claimed != actual:
                    raise ChainError(f"event hash mismatch at line {lineno}")
                prev_hash = claimed
                count += 1
        return {"events": count, "tip": prev_hash, "valid": True}
