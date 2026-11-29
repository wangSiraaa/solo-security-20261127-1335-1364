"""邮务持久化：正式交件必须能脱离制单进程，被封装席/邮站/收件岗读回。

所有终态事实（制卡、拒封、签封、登记、拒收、签收、暴露事故）写入只追加的
哈希链 JSONL。已经露给邮站的内容是既成事实，事后重封只能再追加一条
resealed 事件，原 exposed 事件永远留在链上，不能被抹去。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from ..canonical import canonical_bytes, sha256_bytes

JOURNAL = "mail-journal.jsonl"
PIECES_DIR = "pieces"
ENVELOPES_DIR = "envelopes"
CARDS_DIR = "cards"
COUNTER_FILE = "seq.json"
LOCKLIST_FILE = "locklist.json"


class MailStore:
    def __init__(self, root: str | os.PathLike[str]):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / PIECES_DIR).mkdir(exist_ok=True)
        (self.root / ENVELOPES_DIR).mkdir(exist_ok=True)
        (self.root / CARDS_DIR).mkdir(exist_ok=True)
        self.journal_path = self.root / JOURNAL

    # ---- 只追加哈希链 -------------------------------------------------
    def append_event(self, event_type: str, **fields: Any) -> Dict[str, Any]:
        prev_hash = "sha256:GENESIS"
        if self.journal_path.exists():
            lines = self.journal_path.read_text(encoding="utf-8").splitlines()
            if lines:
                prev_hash = json.loads(lines[-1]).get("event_hash", prev_hash)
        event = {"type": event_type, "prev_hash": prev_hash, **fields}
        event["event_hash"] = sha256_bytes(canonical_bytes(event))
        with self.journal_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
        return event

    def history(self, event_types: Optional[Iterable[str]] = None) -> list:
        if not self.journal_path.exists():
            return []
        wanted = set(event_types) if event_types else None
        out = []
        for line in self.journal_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            if wanted is None or event["type"] in wanted:
                out.append(event)
        return out

    def verify_journal(self) -> Dict[str, Any]:
        prev_hash = "sha256:GENESIS"
        count = 0
        if not self.journal_path.exists():
            return {"events": 0, "valid": True, "tip": prev_hash}
        for lineno, line in enumerate(
            self.journal_path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            if not line.strip():
                continue
            event = json.loads(line)
            if event.get("prev_hash") != prev_hash:
                return {"events": count, "valid": False, "reason": f"第 {lineno} 行链断裂"}
            claimed = event.pop("event_hash")
            actual = sha256_bytes(canonical_bytes(event))
            event["event_hash"] = claimed
            if actual != claimed:
                return {"events": count, "valid": False, "reason": f"第 {lineno} 行摘要不符"}
            prev_hash = claimed
            count += 1
        return {"events": count, "valid": True, "tip": prev_hash}

    # ---- 单调序号（各号段独立计数：件号/登记号/签收号/信封号互不串号） --
    def next_seq(self, prefix: str) -> str:
        data: Dict[str, int] = {}
        counter_file = self.root / COUNTER_FILE
        if counter_file.exists():
            loaded = json.loads(counter_file.read_text(encoding="utf-8"))
            # 兼容早期单计数器格式。
            data = loaded if isinstance(loaded, dict) and "n" not in loaded else {}
        data[prefix] = data.get(prefix, 0) + 1
        counter_file.write_text(json.dumps(data), encoding="utf-8")
        return f"{prefix}{data[prefix]:04d}"

    # ---- 密封件快照：两席跨进程读回的唯一依据 -------------------------
    def piece_path(self, piece_id: str) -> Path:
        return self.root / PIECES_DIR / f"{piece_id}.json"

    def save_piece(self, piece: Dict[str, Any]) -> Path:
        path = self.piece_path(piece["piece_id"])
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(piece, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        return path

    def load_piece(self, piece_id: str) -> Dict[str, Any]:
        return json.loads(self.piece_path(piece_id).read_text(encoding="utf-8"))

    def list_pieces(self) -> list:
        return [
            json.loads(p.read_text(encoding="utf-8"))
            for p in sorted((self.root / PIECES_DIR).glob("*.json"))
        ]

    # ---- 信封库存 -----------------------------------------------------
    def envelope_path(self, envelope_id: str) -> Path:
        return self.root / ENVELOPES_DIR / f"{envelope_id}.json"

    def save_envelope(self, envelope: Dict[str, Any]) -> Path:
        path = self.envelope_path(envelope["envelope_id"])
        if path.exists():
            raise RuntimeError(f"信封 {envelope_id} 已存在，库存编号不得复用")
        path.write_text(json.dumps(envelope, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def load_envelope(self, envelope_id: str) -> Dict[str, Any]:
        return json.loads(self.envelope_path(envelope_id).read_text(encoding="utf-8"))

    def update_envelope(self, envelope: Dict[str, Any]) -> Path:
        """更新已入库信封的状态（free/held/used）；编号文件必须已存在。"""
        path = self.envelope_path(envelope["envelope_id"])
        if not path.exists():
            raise RuntimeError(f"信封 {envelope['envelope_id']} 尚未入库，不能更新状态")
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(envelope, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        return path

    def list_envelopes(self) -> list:
        return [
            json.loads(p.read_text(encoding="utf-8"))
            for p in sorted((self.root / ENVELOPES_DIR).glob("*.json"))
        ]

    # ---- 邮站拒收代号锁单（独立于当班目录） ---------------------------
    def locklist(self) -> list:
        path = self.root / LOCKLIST_FILE
        if not path.exists():
            return []
        return json.loads(path.read_text(encoding="utf-8"))

    def add_lock(self, post: str, reason: str) -> list:
        locks = self.locklist()
        if not any(x["post"] == post for x in locks):
            locks.append({"post": post, "reason": reason})
            (self.root / LOCKLIST_FILE).write_text(
                json.dumps(locks, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        return locks

    # ---- 制单工作卡（预览可在制单进程内；正式卡落盘供封装席读回） -----
    def card_path(self, card_id: str) -> Path:
        return self.root / CARDS_DIR / f"{card_id}.json"

    def save_card(self, card_id: str, doc: Dict[str, Any]) -> Path:
        path = self.card_path(card_id)
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def load_card(self, card_id: str) -> Dict[str, Any]:
        return json.loads(self.card_path(card_id).read_text(encoding="utf-8"))
