"""馆方交付的唯一权威介质：物理承载、账簿落盘与权威指针。

介质是旧工作台断网后会**独自拿走并读取**的东西，因此它必须是磁盘上真实
存在的文件，而不是内存状态。两份介质（五代兼容簿 / 六代新制簿）可以同时
存在于现场，但任何时刻只有一份由权威指针指定为"唯一权威"。

权威指针通过同目录临时文件 + ``os.replace`` 原子改写：掉电要么发生在替换
前（仍是旧权威），要么发生在替换后（已是新权威），不存在半切换状态。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from .catalog import (
    GEN5,
    GEN6,
    CatalogEntry,
    decode_for_reader,
    encode_ledger_g5,
    encode_ledger_g6,
)
from .errors import BusinessError
from .security import canonical_json, sha256_bytes
from .store import Store, utc_now

V5_LEDGER_NAME = "ledger-v5.json"
V6_LEDGER_NAME = "ledger-v6.json"
AUTHORITY_NAME = "authority.json"


class Medium:
    """一份物理权威介质的句柄，负责自己目录下的账簿文件。"""

    def __init__(self, store: Store, medium_id: str) -> None:
        self.store = store
        self.medium_id = medium_id
        self.dir = store.root / "media" / medium_id

    # -- 基础文件原子写 ---------------------------------------------------

    def _atomic_write_json(self, name: str, payload: Dict[str, Any]) -> str:
        self.dir.mkdir(parents=True, exist_ok=True)
        target = self.dir / name
        tmp = target.with_name(name + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
        Store._fsync_directory(self.dir)
        return sha256_bytes(canonical_json(payload))

    def path(self, name: str) -> Path:
        return self.dir / name

    def exists(self, name: str = "") -> bool:
        if not name:
            return self.dir.is_dir()
        return (self.dir / name).is_file()

    # -- 账簿写入 ---------------------------------------------------------

    def write_ledger_g5(self, entries: List[CatalogEntry]) -> str:
        # 含 IN_LIBRARY 时这里直接抛 CatalogError：普通兼容簿不允许无损降级。
        payload = encode_ledger_g5(entries)
        return self.write_ledger_g5_payload(payload)

    def write_ledger_g5_payload(self, payload: Dict[str, Any]) -> str:
        # 供密封兼容簿使用：payload 已由 encode_ledger_g5(seal_unknown=True) 构建。
        return self._atomic_write_json(V5_LEDGER_NAME, payload)

    def write_ledger_g6(self, entries: List[CatalogEntry]) -> str:
        payload = encode_ledger_g6(entries)
        digest = self._atomic_write_json(V6_LEDGER_NAME, payload)
        return digest

    def read_ledger_payload(self, generation: int) -> Dict[str, Any]:
        name = V5_LEDGER_NAME if generation == GEN5 else V6_LEDGER_NAME
        path = self.dir / name
        if not path.is_file():
            raise BusinessError(f"介质 {self.medium_id} 上没有第 {generation} 代账簿: {name}")
        return json.loads(path.read_text(encoding="utf-8"))

    def read_for(self, reader_generation: int, generation: int) -> List[CatalogEntry]:
        """模拟某一代程序从这份介质离线读取账簿。"""
        return decode_for_reader(self.read_ledger_payload(generation), reader_generation)

    def ledger_digest(self, generation: int) -> Optional[str]:
        name = V5_LEDGER_NAME if generation == GEN5 else V6_LEDGER_NAME
        path = self.dir / name
        if not path.is_file():
            return None
        return sha256_bytes(canonical_json(json.loads(path.read_text(encoding="utf-8"))))


class AuthorityLedger:
    """权威指针的持久读写。"""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.path = store.root / "media" / AUTHORITY_NAME

    def write(
        self,
        *,
        medium_id: str,
        generation: int,
        contract: str,
        promoted: bool,
        digest: Optional[str] = None,
        note: str = "",
    ) -> None:
        payload = {
            "schema": "museum-authority/v1",
            "medium_id": medium_id,
            "ledger_generation": generation,
            "contract": contract,
            "promoted": bool(promoted),
            "ledger_digest": digest,
            "note": note,
            "updated_at": utc_now(),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(AUTHORITY_NAME + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)
        Store._fsync_directory(self.path.parent)

    def read(self) -> Optional[Dict[str, Any]]:
        if not self.path.is_file():
            return None
        return json.loads(self.path.read_text(encoding="utf-8"))
