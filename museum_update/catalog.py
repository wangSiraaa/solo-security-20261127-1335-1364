"""现场目录的数据代次模型：五代/六代编码与席位访问判定。

这一层只处理"现场业务数据"，与 :mod:`museum_update.controller` 里的程序槽
（双槽更新）完全分离。关键事实：

- 第五代账簿只认识两种状态：``PUBLIC``（公开/可外借）与 ``NO_LOAN``（不可外借）。
- 第六代增加 ``IN_LIBRARY``（凭本馆席号在馆内阅览、不得外带）。
- 第五代程序**不会读自定义扩展**，因此六代扩展只能放在单独字段，
  且绝不能参与核心访问判定。
- 任何把 ``IN_LIBRARY`` 静默改写成 ``PUBLIC`` 的做法都会让"仅馆内可阅"
  在降代后变成公开借阅——本模块不提供这种有损降级路径，遇到时一律
  失败关闭（fail closed）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .errors import CatalogError

GEN5 = 5
GEN6 = 6

# 第五代唯一能无损表达的两种核心状态。
PUBLIC = "PUBLIC"
NO_LOAN = "NO_LOAN"
# 第六代新增的核心状态：凭本馆席号在馆内阅览、不得外带。
IN_LIBRARY = "IN_LIBRARY"

GEN5_STATES = frozenset({PUBLIC, NO_LOAN})
GEN6_STATES = frozenset({PUBLIC, NO_LOAN, IN_LIBRARY})

# 席位类别。LENDING 席位（外借席）离线作业，不会回馆问任何辅助表。
SEAT_IN_HOUSE = "IN_HOUSE"
SEAT_LENDING = "LENDING"

# 五代兼容簿上的显式密封哨兵：条目存在，但五代程序无权读出其内容。
SEALED_UNREADABLE = "SEALED_UNREADABLE"

# 访问判定结果。
ALLOW = "ALLOW"
DENY = "DENY"


@dataclass(frozen=True)
class CatalogEntry:
    """一条目录展目。``extensions`` 仅第六代识别，第五代直接忽略。"""

    catalog_id: str
    title: str
    access: str
    extensions: Dict[str, Any] = field(default_factory=dict)
    # 旧程序读到新一代介质上、自己无法表示的核心状态时，保留原始枚举但
    # 标记为密封不可读；访问判定层据此失败关闭。
    sealed: bool = False

    def __post_init__(self) -> None:
        if not self.catalog_id:
            raise CatalogError("目录条目缺少 catalog_id")
        if self.access not in GEN6_STATES:
            raise CatalogError(f"未知的目录访问状态: {self.access!r}")

    def to_generic_dict(self) -> Dict[str, Any]:
        return {
            "catalog_id": self.catalog_id,
            "title": self.title,
            "access": self.access,
            "extensions": dict(self.extensions),
            "sealed": self.sealed,
        }

    @staticmethod
    def from_generic_dict(data: Dict[str, Any]) -> "CatalogEntry":
        return CatalogEntry(
            catalog_id=str(data["catalog_id"]),
            title=str(data.get("title", data["catalog_id"])),
            access=str(data["access"]),
            extensions=dict(data.get("extensions") or {}),
            sealed=bool(data.get("sealed", False)),
        )


@dataclass(frozen=True)
class AccessDecision:
    result: str
    catalog_id: str
    seat_id: str
    seat_class: str
    generation: int
    medium_generation: int
    reason: str

    @property
    def allowed(self) -> bool:
        return self.result == ALLOW


def encode_ledger_g5(entries: List[CatalogEntry], *, seal_unknown: bool = False) -> Dict[str, Any]:
    """按第五代线格式编码账簿。

    第五代线格式没有 ``IN_LIBRARY`` 也没有扩展字段。默认遇到无法无损表达
    的条目时直接拒绝，绝不降级成 ``PUBLIC``。

    ``seal_unknown=True`` 用于权威兼容簿：馆内条目仍以条目的形式留在簿上，
    但其核心状态被显式标记为 ``SEALED_UNREADABLE``，任何五代程序读到都只能
    失败关闭——条目既不丢失（旧台知道它存在、不能装作没有），也不会变公开。
    """
    sealed_ids: List[str] = []
    raw_entries: List[Dict[str, Any]] = []
    for entry in entries:
        if entry.access in GEN5_STATES:
            raw_entries.append(
                {"catalog_id": entry.catalog_id, "title": entry.title, "access": entry.access}
            )
        else:
            if not seal_unknown:
                raise CatalogError(
                    f"展目 {entry.catalog_id} 的状态 {entry.access} 无法在第五代账簿中无损表达；"
                    "禁止降级为公开状态"
                )
            sealed_ids.append(entry.catalog_id)
            raw_entries.append(
                {
                    "catalog_id": entry.catalog_id,
                    "title": entry.title,
                    # 显式密封哨兵，而非五代两态之一。
                    "access": SEALED_UNREADABLE,
                    "sealed_from": entry.access,
                }
            )
    payload = {
        "schema": "museum-catalog-ledger/v5",
        "generation": GEN5,
        "entries": raw_entries,
    }
    if sealed_ids:
        payload["sealed_entries"] = sealed_ids
    return payload


def encode_ledger_g6(entries: List[CatalogEntry]) -> Dict[str, Any]:
    """按第六代线格式编码账簿，含五代不认识的扩展字段。"""
    return {
        "schema": "museum-catalog-ledger/v6",
        "generation": GEN6,
        "entries": [
            {
                "catalog_id": e.catalog_id,
                "title": e.title,
                "access": e.access,
                # 自定义扩展：五代程序读取时必须整体忽略，不得据此放行。
                "extensions": dict(e.extensions),
            }
            for e in entries
        ],
    }


def _decode_core_entry(raw: Dict[str, Any], generation: int) -> CatalogEntry:
    catalog_id = str(raw.get("catalog_id") or "")
    title = str(raw.get("title", catalog_id))
    access = str(raw.get("access") or "")
    # 旧程序不读自定义扩展：五代解码时显式丢弃 extensions。
    extensions = dict(raw.get("extensions") or {}) if generation >= GEN6 else {}

    if generation == GEN5:
        # 兼容簿上的密封哨兵：条目保留，但对五代程序不可读。
        if access == SEALED_UNREADABLE:
            original = str(raw.get("sealed_from") or IN_LIBRARY)
            return CatalogEntry(catalog_id, title, original, {}, sealed=True)
        # 五代线格式里只可能出现它认识的两种状态；出现别的状态说明数据
        # 被混装，必须失败关闭而不是猜成 PUBLIC。
        if access not in GEN5_STATES:
            raise CatalogError(
                f"第五代账簿出现无法识别的核心状态 {access!r}（展目 {catalog_id}）；失败关闭"
            )
    elif generation == GEN6:
        if access not in GEN6_STATES:
            raise CatalogError(f"第六代账簿出现未知核心状态: {access!r}")
    else:
        raise CatalogError(f"不支持的数据代次: {generation}")
    return CatalogEntry(catalog_id, title, access, extensions)


def decode_ledger(payload: Dict[str, Any]) -> List[CatalogEntry]:
    """按账簿自带的代次与 schema 解码；代次不符或状态越界即失败关闭。"""
    schema = str(payload.get("schema") or "")
    generation = payload.get("generation")
    if generation not in (GEN5, GEN6):
        raise CatalogError(f"账簿代次不受支持: {generation!r}")
    expected_schema = f"museum-catalog-ledger/v{generation}"
    if schema != expected_schema:
        raise CatalogError(f"账簿 schema {schema!r} 与代次 {generation} 不匹配")
    raw_entries = payload.get("entries")
    if not isinstance(raw_entries, list):
        raise CatalogError("账簿 entries 必须是列表")
    return [_decode_core_entry(dict(raw), int(generation)) for raw in raw_entries]


def decode_for_reader(payload: Dict[str, Any], reader_generation: int) -> List[CatalogEntry]:
    """模拟某一代程序读取一份（可能更新代的）介质时的真实行为。

    - 旧程序不读自定义扩展；
    - 旧程序在新介质上遇到自己无法表示的核心状态（IN_LIBRARY）时，
      不抛掉整条目、也不猜成 PUBLIC，而是把该条目标记为密封不可读，
      交由访问判定失败关闭。
    """
    ledger_generation = int(payload.get("generation", 0))
    if ledger_generation not in (GEN5, GEN6):
        raise CatalogError(f"账簿代次不受支持: {ledger_generation!r}")
    if reader_generation < GEN5 or reader_generation < ledger_generation:
        # 更旧的读取方：逐条按"看不懂就密封"处理，绝不猜成 PUBLIC，也不丢条目。
        raw_entries = payload.get("entries")
        if not isinstance(raw_entries, list):
            raise CatalogError("账簿 entries 必须是列表")
        decoded: List[CatalogEntry] = []
        for raw in raw_entries:
            raw = dict(raw)
            catalog_id = str(raw.get("catalog_id") or "")
            title = str(raw.get("title", catalog_id))
            access = str(raw.get("access") or "")
            # 已经是密封哨兵的，还原其原始状态并保持密封。
            if access == SEALED_UNREADABLE:
                access = str(raw.get("sealed_from") or IN_LIBRARY)
                sealed = True
            else:
                if access not in GEN6_STATES:
                    raise CatalogError(f"账簿出现未知核心状态: {access!r}")
                sealed = access not in GEN5_STATES
            decoded.append(CatalogEntry(catalog_id, title, access, {}, sealed=sealed))
        return decoded
    return decode_ledger(payload)


def export_v5_equivalent(entries: List[CatalogEntry]) -> Dict[str, Any]:
    """生成一份"自称与新簿等效"的五代账簿。

    只要存在任何五代无法无损表达的馆内阅览权利，就必须拒绝整份等效
    账簿输出——旧台因此拿不到一份可被当成等价、实则会丢权或越权的副本。
    """
    unrepresentable = [e.catalog_id for e in entries if e.access not in GEN5_STATES]
    if unrepresentable:
        raise CatalogError(
            "不能签发五代等效账簿：以下展目含第五代无法表示的馆内阅览权利: "
            + ", ".join(unrepresentable)
        )
    return encode_ledger_g5(entries)


def find_entry(entries: List[CatalogEntry], catalog_id: str) -> Optional[CatalogEntry]:
    for entry in entries:
        if entry.catalog_id == catalog_id:
            return entry
    return None


def decide_access(
    entry: CatalogEntry,
    *,
    seat_class: str,
    running_generation: int,
    medium_generation: int,
) -> AccessDecision:
    """纯本地访问判定。

    外借席（LENDING）不会回馆问辅助表，因此所有判定只依据权威介质上的
    核心状态、当前真实运行的程序代次和席位类别。
    """
    catalog_id = entry.catalog_id

    def deny(reason: str) -> AccessDecision:
        return AccessDecision(
            DENY, catalog_id, "", seat_class, running_generation, medium_generation, reason
        )

    # 旧程序在新介质上把无法表示的条目标记为密封：一律失败关闭。
    if entry.sealed:
        return deny(
            f"展目 {catalog_id} 的状态 {entry.access} 对当前程序代次密封不可读；失败关闭"
        )

    # 数据代次与程序代次不匹配时，旧程序读不懂新核心状态，失败关闭。
    if entry.access == IN_LIBRARY:
        if running_generation < GEN6 or medium_generation < GEN6:
            return deny(
                "馆内阅览是第六代状态；第五代程序/五代介质无法表示，失败关闭而非降级公开"
            )
        if seat_class == SEAT_LENDING:
            return deny("馆内阅览不得外带：外借席无权读取")
        return AccessDecision(
            ALLOW,
            catalog_id,
            "",
            seat_class,
            running_generation,
            medium_generation,
            "凭本馆席号在馆内阅览",
        )

    if entry.access == NO_LOAN:
        return deny("展目标记为不可外借/不公开：任何席位都不得取走内容")

    if entry.access == PUBLIC:
        # 公开状态两代都能无损表达。
        return AccessDecision(
            ALLOW,
            catalog_id,
            "",
            seat_class,
            running_generation,
            medium_generation,
            "公开展目：可按正常业务入口取件",
        )

    return deny(f"未知核心状态 {entry.access!r}，失败关闭")
