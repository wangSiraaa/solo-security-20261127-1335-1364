from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any

from .errors import CollationError, ConflictDetected, UnknownRecordError
from .product import Evaluation, find_shortest_conflict


def canonical_json(value: Any) -> str:
    """稳定序列化：同一声明内容无论键顺序如何都得到同一哈希。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def content_hash(value: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _safe_record_id(value: str, label: str) -> str:
    if not isinstance(value, str) or not value or value in {".", ".."} or "/" in value or "\\" in value:
        raise UnknownRecordError(f"{label} 必须是不含路径分隔符的非空字符串")
    return value


@dataclass(frozen=True)
class CabinetRecord:
    cabinet_id: str
    codebook_hash: str
    manual_hash: str
    status: str
    conflict: dict | None
    activated_at: str

    def to_dict(self) -> dict:
        return {
            "cabinet_id": self.cabinet_id,
            "codebook_hash": self.codebook_hash,
            "manual_hash": self.manual_hash,
            "status": self.status,
            "conflict": self.conflict,
            "activated_at": self.activated_at,
        }


@dataclass(frozen=True)
class Receipt:
    receipt_id: str
    cabinet_id: str
    tape: str
    decision: str
    action: str | None
    evaluation: dict
    codebook_hash: str
    manual_hash: str
    created_at: str

    def to_dict(self) -> dict:
        return {
            "receipt_id": self.receipt_id,
            "cabinet_id": self.cabinet_id,
            "tape": self.tape,
            "decision": self.decision,
            "action": self.action,
            "evaluation": self.evaluation,
            "codebook_hash": self.codebook_hash,
            "manual_hash": self.manual_hash,
            "created_at": self.created_at,
        }


class Archive:
    """纯文件、内容寻址的离线柜档。

    版单和手册按规范化哈希保存，因此同一份版单可被多台柜离线复用；替代字模
    即使同名也会因内容不同得到新哈希。回条保存当时的两个哈希，之后可按原依据
    重新计算并查回。
    """

    def __init__(self, store_dir: str | Path = ".collation_room"):
        self.root = Path(store_dir)
        self.codebooks_dir = self.root / "codebooks"
        self.manuals_dir = self.root / "manuals"
        self.cabinets_dir = self.root / "cabinets"
        self.receipts_dir = self.root / "receipts"
        for directory in (
            self.root,
            self.codebooks_dir,
            self.manuals_dir,
            self.cabinets_dir,
            self.receipts_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _read_json(path: Path) -> dict:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)

    @staticmethod
    def _write_json(path: Path, value: dict) -> None:
        temporary = path.with_suffix(path.suffix + ".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
        temporary.replace(path)

    def put_codebook(self, codebook) -> dict:
        raw = codebook.to_dict()
        digest = content_hash(raw)
        record = {"hash": digest, "raw": raw}
        self._write_json(self.codebooks_dir / f"{digest[7:]}.json", record)
        return record

    def put_manual(self, manual) -> dict:
        raw = manual.to_dict()
        digest = content_hash(raw)
        record = {"hash": digest, "raw": raw}
        self._write_json(self.manuals_dir / f"{digest[7:]}.json", record)
        return record
    def _load(self, directory: Path, digest: str) -> dict:
        if not digest.startswith("sha256:"):
            raise UnknownRecordError("哈希必须以 sha256: 开头")
        path = directory / f"{digest[7:]}.json"
        if not path.exists():
            raise UnknownRecordError(f"柜档中没有 {digest}")
        record = self._read_json(path)
        if content_hash(record["raw"]) != digest:
            raise CollationError(f"内容损坏或被改写：{digest}")
        return record

    def load_codebook(self, digest: str):
        from .codebook import Codebook

        return Codebook.from_dict(self._load(self.codebooks_dir, digest)["raw"])

    def load_manual(self, digest: str):
        from .manual import Manual

        return Manual.from_dict(self._load(self.manuals_dir, digest)["raw"])

    def list_codebooks(self) -> list[dict]:
        return [self._read_json(path) for path in sorted(self.codebooks_dir.glob("*.json"))]

    def list_manuals(self) -> list[dict]:
        return [self._read_json(path) for path in sorted(self.manuals_dir.glob("*.json"))]

    def activate_cabinet(
        self,
        cabinet_id: str,
        codebook,
        manual,
        *,
        allow_conflict: bool = False,
        created_at: str = "",
    ) -> CabinetRecord:
        cabinet_id = _safe_record_id(cabinet_id, "柜号")
        codebook_record = self.put_codebook(codebook)
        manual_record = self.put_manual(manual)
        witness = find_shortest_conflict(codebook, manual)
        conflict = witness.to_dict() if witness is not None else None
        status = "conflict_held" if conflict else "active"
        if conflict and not allow_conflict:
            raise ConflictDetected(
                f"柜 {cabinet_id!r} 暂缓启用：最短冲突带 {witness.tape!r} 可签不同动作",
                conflict,
            )

        record = CabinetRecord(
            cabinet_id=cabinet_id,
            codebook_hash=codebook_record["hash"],
            manual_hash=manual_record["hash"],
            status=status,
            conflict=conflict,
            activated_at=created_at,
        )
        self._write_json(self.cabinets_dir / f"{cabinet_id}.json", record.to_dict())
        return record

    def get_cabinet(self, cabinet_id: str) -> CabinetRecord:
        cabinet_id = _safe_record_id(cabinet_id, "柜号")
        path = self.cabinets_dir / f"{cabinet_id}.json"
        if not path.exists():
            raise UnknownRecordError(f"没有柜号 {cabinet_id!r}")
        return CabinetRecord(**self._read_json(path))

    def list_cabinets(self) -> list[CabinetRecord]:
        return [CabinetRecord(**self._read_json(path)) for path in sorted(self.cabinets_dir.glob("*.json"))]

    def issue_receipt(
        self,
        cabinet_id: str,
        evaluation: Evaluation,
        *,
        receipt_id: str | None = None,
        created_at: str = "",
    ) -> Receipt:
        cabinet = self.get_cabinet(cabinet_id)
        if receipt_id is not None:
            receipt_id = _safe_record_id(receipt_id, "回条号")
        action = evaluation.actions[0] if len(evaluation.actions) == 1 else None
        if evaluation.conflict:
            action = None
        if receipt_id is None:
            basis = canonical_json(
                {
                    "cabinet": cabinet_id,
                    "tape": evaluation.tape,
                    "codebook": cabinet.codebook_hash,
                    "manual": cabinet.manual_hash,
                }
            )
            receipt_id = "rcpt_" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]
        receipt = Receipt(
            receipt_id=receipt_id,
            cabinet_id=cabinet_id,
            tape=evaluation.tape,
            decision=evaluation.decision,
            action=action,
            evaluation=evaluation.to_dict(),
            codebook_hash=cabinet.codebook_hash,
            manual_hash=cabinet.manual_hash,
            created_at=created_at,
        )
        self._write_json(self.receipts_dir / f"{receipt_id}.json", receipt.to_dict())
        return receipt

    def get_receipt(self, receipt_id: str) -> Receipt:
        receipt_id = _safe_record_id(receipt_id, "回条号")
        path = self.receipts_dir / f"{receipt_id}.json"
        if not path.exists():
            raise UnknownRecordError(f"没有回条 {receipt_id!r}")
        return Receipt(**self._read_json(path))

    def list_receipts(self) -> list[Receipt]:
        return [Receipt(**self._read_json(path)) for path in sorted(self.receipts_dir.glob("*.json"))]

    def recheck_receipt(self, receipt_id: str) -> dict:
        """按回条保存的版单/手册哈希重新验带，并比较原决定。"""
        receipt = self.get_receipt(receipt_id)
        codebook = self.load_codebook(receipt.codebook_hash)
        manual = self.load_manual(receipt.manual_hash)
        from .product import evaluate_tape

        current = evaluate_tape(receipt.tape, codebook, manual)
        return {
            "receipt": receipt.to_dict(),
            "current": current.to_dict(),
            "same_decision": current.decision == receipt.decision,
            "same_actions": current.actions == receipt.evaluation["actions"],
        }
