"""仅追加的哈希链事件日志。

两条铁律：

1. **正式日志与预览日志是两个物理文件**。后台进入预览只写预览账，
   永远不会在正式在架账里留下记录，因此预览不可能“凑出”一次公开。
2. 每条正式事件都带 ``prev_hash`` 与自身 ``entry_hash``，删改任意
   一行都会让后续链条全部失配；重启后状态只靠重放日志得到，没有
   第二份可被悄悄改写的“权威状态”。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from .primitives import canonical, digest_object


class ChainBrokenError(Exception):
    """重放时发现哈希链断裂（文件被删改）。"""


@dataclass(frozen=True)
class Event:
    seq: int
    ts: int
    actor: str
    type: str
    data: dict[str, Any]
    prev_hash: str
    entry_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "ts": self.ts,
            "actor": self.actor,
            "type": self.type,
            "data": self.data,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
        }


GENESIS_HASH = "0" * 64


class AppendLog:
    """JSON Lines 哈希链日志，追加后 fsync，进程重启可直接重开。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._tail_hash = GENESIS_HASH
        self._seq = 0
        if self.path.exists():
            # 构造即完整验链重放：序号与尾哈希只来自可信的链条，
            # 避免“只扫文件不验链”导致重启后复用旧序号。
            for event in self.replay():
                self._tail_hash = event.entry_hash
                self._seq = event.seq

    # ----------------------------- 持久化写入 ----------------------------- #
    def _line_count(self) -> int:
        if not self.path.exists():
            return 0
        with self.path.open("r", encoding="utf-8") as fh:
            return sum(1 for line in fh if line.strip())

    def append(self, ts: int, actor: str, type_: str,
               data: dict[str, Any]) -> Event:
        # 写入前以磁盘实际行数与尾哈希为权威，防止同进程内多个句柄
        # （如机构对象与独立查看进程共享日志）造成序号复用。
        disk_seq = self._line_count()
        if disk_seq != self._seq:
            # 缓存与磁盘脱节：重新验链重放，以磁盘链条为准。
            for event in self.replay():
                self._tail_hash = event.entry_hash
                self._seq = event.seq
        event = Event(
            seq=self._seq + 1,
            ts=ts,
            actor=actor,
            type=type_,
            data=data,
            prev_hash=self._tail_hash,
            entry_hash="",
        )
        body = {
            "seq": event.seq,
            "ts": event.ts,
            "actor": event.actor,
            "type": event.type,
            "data": event.data,
            "prev_hash": event.prev_hash,
        }
        entry_hash = digest_object(body)
        record = dict(body, entry_hash=entry_hash)
        # 单行原子追加（O_APPEND），随后 fsync，模拟“落盘后才可见”。
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False,
                                separators=(",", ":")) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        self._tail_hash = entry_hash
        self._seq = event.seq
        return Event(**record)

    # ------------------------------- 读取 -------------------------------- #
    def _read_all(self) -> Iterator[Event]:
        with self.path.open("r", encoding="utf-8") as fh:
            for line_no, line in enumerate(fh, start=1):
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                    event = Event(**record)
                except Exception as exc:  # noqa: BLE001
                    raise ChainBrokenError(
                        f"{self.path} 第 {line_no} 行无法解析: {exc}") from exc
                yield event

    def replay(self) -> list[Event]:
        """重放并逐行验链；返回按序事件列表。"""
        events: list[Event] = []
        prev = GENESIS_HASH
        for event in self._read_all():
            body = {
                "seq": event.seq,
                "ts": event.ts,
                "actor": event.actor,
                "type": event.type,
                "data": event.data,
                "prev_hash": event.prev_hash,
            }
            if event.seq != len(events) + 1:
                raise ChainBrokenError(
                    f"{self.path} 序号不连续: 期望 {len(events) + 1}，"
                    f"实得 {event.seq}")
            if event.prev_hash != prev:
                raise ChainBrokenError(
                    f"{self.path} 第 {event.seq} 条 prev_hash 失配")
            if event.entry_hash != digest_object(body):
                raise ChainBrokenError(
                    f"{self.path} 第 {event.seq} 条内容哈希失配")
            prev = event.entry_hash
            events.append(event)
        return events

    @property
    def tail_hash(self) -> str:
        return self._tail_hash

    @property
    def size(self) -> int:
        return self._seq


def atomic_write_json(path: str | Path, obj: Any) -> Path:
    """临时文件 + fsync + rename，保证组清单等文档要么旧、要么新。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return path


def read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


__all__ = [
    "AppendLog",
    "ChainBrokenError",
    "Event",
    "GENESIS_HASH",
    "atomic_write_json",
    "read_json",
    "canonical",
]
