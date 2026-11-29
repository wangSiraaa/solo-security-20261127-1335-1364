"""邮务当班目录：把“启用目录的当班目标岗”做成带版本的不可变事实。

目录换代（D7 -> D8 -> D7）只追加新版本，旧版本永不抹除。制单席制卡、
封装席签封、邮站登记都只认当前版本；用旧目录制出的 D7 卡在 D8 当班期间
必须被拒绝，不能继续把 D7 地址当作正确投递。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

from ..canonical import digest_json

CATALOG_FILE = "post-catalog.json"
HISTORY_FILE = "post-catalog.jsonl"


@dataclass
class PostCatalog:
    root: Path

    @property
    def path(self) -> Path:
        return self.root / CATALOG_FILE

    @property
    def history_path(self) -> Path:
        return self.root / HISTORY_FILE

    def current(self) -> Optional[Dict[str, Any]]:
        if not self.path.exists():
            return None
        data = json.loads(self.path.read_text(encoding="utf-8"))
        # 落盘文件自校验：换代写入后被人改回旧岗会立刻被发现。
        if digest_json(data["record"]) != data["record_digest"]:
            raise RuntimeError("当班目录摘要不匹配，目录文件被篡改")
        return data["record"]

    def activate(self, post: str, *, reason: str, changed_by: str = "cardmaker") -> Dict[str, Any]:
        previous = self.current()
        generation = 1 if previous is None else previous["generation"] + 1
        if previous and previous["post"] == post:
            return previous
        record = {
            "generation": generation,
            "post": post,
            "reason": reason,
            "changed_by": changed_by,
            "previous_generation": None if previous is None else previous["generation"],
            "previous_digest": None if previous is None else digest_json(previous),
        }
        envelope = {"record": record, "record_digest": digest_json(record)}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(envelope, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)
        with self.history_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(envelope, ensure_ascii=False, sort_keys=True) + "\n")
        return record

    def verify_history(self) -> Dict[str, Any]:
        """校验换代链：每一代都指向上一代摘要，历史不可回滚/重写。"""
        if not self.history_path.exists():
            return {"generations": 0, "valid": True}
        prev_digest = None
        count = 0
        for line in self.history_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            envelope = json.loads(line)
            record = envelope["record"]
            if digest_json(record) != envelope["record_digest"]:
                return {"generations": count, "valid": False, "reason": "摘要不匹配"}
            if record["previous_digest"] != prev_digest:
                return {"generations": count, "valid": False, "reason": "换代链断裂"}
            prev_digest = envelope["record_digest"]
            count += 1
        return {"generations": count, "valid": True, "tip": prev_digest}


def active_post(catalog: PostCatalog) -> str:
    current = catalog.current()
    if current is None:
        raise RuntimeError("当班投递目录尚未启用，无法制卡")
    return current["post"]
