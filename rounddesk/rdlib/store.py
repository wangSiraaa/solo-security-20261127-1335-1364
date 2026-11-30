"""密封稿库与枚举（公告席地点）保护。

* 手稿以整件 SHA-256 内容定址存放，稿号与摘要一并进入所有凭据；
  改一个字就会得到不同稿号，无法复用旧凭据。
* 每个公告席地点是一条独立的枚举键：同位置先占先得，另一篇稿
  （哪怕标题逐字相同）也不能抢到前一篇已承诺的位置。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .primitives import digest_text
from .log import atomic_write_json, read_json


class StoreError(Exception):
    pass


@dataclass(frozen=True)
class SealedManuscript:
    manuscript_id: str
    title: str
    body_sha256: str
    sealed_at: int
    version: str

    def to_dict(self) -> dict:
        return {
            "manuscript_id": self.manuscript_id,
            "title": self.title,
            "version": self.version,
            "body_sha256": self.body_sha256,
            "sealed_at": self.sealed_at,
        }


class ManuscriptStore:
    """稿库：正文文件权限 0600，元数据单独落盘。"""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.bodies = self.root / "bodies"
        self.meta_dir = self.root / "meta"
        self.bodies.mkdir(parents=True, exist_ok=True)
        self.meta_dir.mkdir(parents=True, exist_ok=True)

    def seal(self, manuscript_id: str, title: str, version: str,
             body: str, sealed_at: int) -> SealedManuscript:
        meta_path = self.meta_dir / f"{manuscript_id}.json"
        if meta_path.exists():
            existing = self.load(manuscript_id)
            if existing.body_sha256 != digest_text(body):
                raise StoreError(
                    f"稿号 {manuscript_id} 已封存于不同正文，禁止覆盖")
            return existing
        body_hash = digest_text(body)
        body_path = self.bodies / f"{body_hash}.txt"
        body_path.write_text(body, encoding="utf-8")
        os.chmod(body_path, 0o600)
        record = SealedManuscript(
            manuscript_id=manuscript_id,
            title=title,
            body_sha256=body_hash,
            sealed_at=sealed_at,
            version=version,
        )
        atomic_write_json(meta_path, record.to_dict())
        return record

    def load(self, manuscript_id: str) -> SealedManuscript:
        meta_path = self.meta_dir / f"{manuscript_id}.json"
        if not meta_path.exists():
            raise StoreError(f"稿库中没有 {manuscript_id}")
        return SealedManuscript(**read_json(meta_path))

    def open_body(self, manuscript_id: str) -> str:
        record = self.load(manuscript_id)
        return (self.bodies / f"{record.body_sha256}.txt").read_text(
            encoding="utf-8")


class LocationRegistry:
    """公告席地点枚举：地点 -> 首个合法占用者（稿号, 版号）。

    占用只在公告席实际受理合法投放凭据时发生；写入后不可更改。
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            atomic_write_json(self.path, {})

    def _table(self) -> dict[str, dict[str, str]]:
        return read_json(self.path)

    def reserve(self, location: str, manuscript_id: str,
                version: str) -> None:
        table = self._table()
        holder = table.get(location)
        if holder is not None:
            if (holder["manuscript_id"] != manuscript_id
                    or holder["version"] != version):
                raise StoreError(
                    f"地点 {location} 已承诺给 "
                    f"{holder['manuscript_id']}@{holder['version']}，"
                    f"{manuscript_id}@{version} 不得抢占")
            return
        table[location] = {"manuscript_id": manuscript_id, "version": version}
        atomic_write_json(self.path, table)

    def holder(self, location: str) -> dict[str, str] | None:
        return self._table().get(location)
