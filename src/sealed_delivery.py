"""封闭课封件：固定外形制包、访问权隔离与本地记录表（纯标准库）。

题面对应
--------
- 两份讲义、两种允许组合 A=(1,2) 格 / B=(3,1) 格；当天确有两份、两人公开规格
  与课次不变，只有“组内选择”是秘密。
- 承运岗（共享线路）可见课次、每件外层规格（格数）与扣减的搬运格；若按实长扣格，
  清单即便遮住正文也会透露选择。本模块把每个逻辑件补齐到固定外形，使两种组合的
  承运视图逐字段同构。
- 制包岗按实际讲义、当班获准名单与本地传输记录封装；课堂负责人核封验讲义。
- 运达后授课室凭当天练习身份与自验封件，按实际投放签出；只有授权身份可解对应正文，
  同箱/合箱不授予任何额外读取权；无牌新到人员登记无权取阅，封件仍封存。

两路（题目要求“选一路办完两组合”，两路都实现并在 demo 中选定共同外壳一路）
- split  ：两个固定外观封件（3 格上限 / 2 格上限），无需同箱拆解，但两组合都占满 5 格。
- shell  ：不超过 4 格的共同外壳，内部按访问权分出两份；另留 1 格给既有公开样本。
  拆装流程只凭不透明单元令牌与派生别名识别，身份与实际内部分布都不公布。

加密说明：完全离线教具，不引入第三方库。AEAD 采用 HMAC-SHA256 派生密钥流加密 +
HMAC 标签（Encrypt-then-MAC，nonce 为确定性派生的固定 16 字节，封件 ID/用途绑定到
AAD，禁止跨封件重放）。生产系统应替换为 AES-GCM 等标准 AEAD。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

ROOT = os.path.join(os.path.dirname(__file__), "..")
FIXTURE = os.path.join(ROOT, "inputs", "sealed_class_fixture.json")
OUT_DIR = os.path.join(ROOT, "outputs", "sealed_delivery")

NONCE_LEN = 16
TAG_LEN = 32
ALIAS_LEN = 16
TOKEN_LEN = 32

# 封件/外壳明文头（JSON，序列化后再以等宽空格补齐到固定字节，避免头长泄露）
PLAIN_HEADER_PAD = 512
# 不透明单元令牌头（壳内每个 cell 一个，同样定长）
TOKEN_HEADER_PAD = 192
PIPE_MAGIC = "SEALED-TEACH-1"
SHELL_MAGIC = "SEALED-SHELL-1"


# --------------------------------------------------------------------------- #
# 确定性加密原语（HMAC-SHA256 密钥流 + HMAC 标签，Encrypt-then-MAC）
# --------------------------------------------------------------------------- #
def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hmac_sha256(key: bytes, *parts: bytes) -> bytes:
    msg = b"|".join(parts)
    return hmac.new(key, msg, hashlib.sha256).digest()


def derive_key(root: bytes, purpose: str, *parts: str) -> bytes:
    """用途绑定的密钥派生；同一 root 下不同 purpose/身份互不串用。"""
    return hmac_sha256(root, purpose.encode(), *(p.encode() for p in parts))


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hmac_sha256(key, b"STREAM", nonce, counter.to_bytes(8, "big"))
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def aead_seal(key: bytes, nonce: bytes, plaintext: bytes, aad: bytes) -> bytes:
    """返回 nonce(16) || ciphertext || tag(32)。tag 同时绑定 AAD 与密文。"""
    if len(nonce) != NONCE_LEN:
        raise ValueError("nonce 必须为固定 16 字节")
    stream = _keystream(key, nonce, len(plaintext))
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac_sha256(key, b"AEAD-TAG", nonce, aad, ciphertext)
    return nonce + ciphertext + tag


def aead_open(key: bytes, blob: bytes, aad: bytes) -> bytes:
    if len(blob) < NONCE_LEN + TAG_LEN:
        raise ValueError("封件长度异常，完整性核验失败")
    nonce, ciphertext, tag = blob[:NONCE_LEN], blob[NONCE_LEN:-TAG_LEN], blob[-TAG_LEN:]
    expect = hmac_sha256(key, b"AEAD-TAG", nonce, aad, ciphertext)
    if not hmac.compare_digest(tag, expect):
        raise PermissionError("封件标签核验失败（被篡改或密钥/用途不符）")
    stream = _keystream(key, nonce, len(ciphertext))
    return bytes(a ^ b for a, b in zip(ciphertext, stream))


def _pad_json(obj: dict, width: int) -> bytes:
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")
    if len(raw) > width:
        raise ValueError(f"定长头超出 {width} 字节：{len(raw)}")
    return raw + b" " * (width - len(raw))


def _unpad_json(blob: bytes) -> dict:
    return json.loads(blob.rstrip(b" ").decode("utf-8"))


# --------------------------------------------------------------------------- #
# 夹具与名单（当天获准收件人 / 练习身份）
# --------------------------------------------------------------------------- #
@dataclass
class Roster:
    """当天获准名单与授权映射；制包岗只能给获准身份封装。"""

    class_id: str
    root_secret: bytes
    block_bytes: int
    header_bytes_per_slot: int
    total_slots: int
    split_envelope_slots: List[int]
    shared_shell_slots: int
    public_sample_slots: int
    combos: Dict[str, dict]
    identities: Dict[str, dict]
    public_sample_text: str
    # 授权映射：封件 ID -> 可解身份列表（授权可被收回、恢复、改指）
    acl: Dict[str, List[str]] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str = FIXTURE) -> "Roster":
        cfg = json.load(open(path, encoding="utf-8"))
        roster = cls(
            class_id=cfg["class_id"],
            root_secret=bytes.fromhex(cfg["root_secret_hex"]),
            block_bytes=cfg["block_bytes"],
            header_bytes_per_slot=cfg["header_bytes_per_slot"],
            total_slots=cfg["total_slots"],
            split_envelope_slots=list(cfg["split_envelope_slots"]),
            shared_shell_slots=cfg["shared_shell_slots"],
            public_sample_slots=cfg["public_sample_slots"],
            combos=cfg["combos"],
            identities={row["identity"]: row for row in cfg["identities"]},
            public_sample_text=cfg["public_sample_text"],
        )
        # 初始授权：两份讲义各归其授课室
        for combo in cfg["combos"].values():
            for h in combo["handouts"]:
                roster.acl.setdefault(h["handout_id"], [h["room"]])
        return roster

    def slot_bytes(self) -> int:
        return self.block_bytes + self.header_bytes_per_slot

    def identity_key(self, identity: str) -> bytes:
        return derive_key(self.root_secret, "identity-key", self.class_id, identity)

    def handout_key(self, handout_id: str) -> bytes:
        return derive_key(self.root_secret, "handout-key", self.class_id, handout_id)

    def packing_key(self) -> bytes:
        return derive_key(self.root_secret, "packing-desk", self.class_id)

    def handout_nonce(self, handout_id: str) -> bytes:
        return derive_key(self.root_secret, "handout-nonce", self.class_id,
                          handout_id)[:NONCE_LEN]

    def cell_nonce(self, cell_id: str) -> bytes:
        return derive_key(self.root_secret, "cell-nonce", self.class_id,
                          cell_id)[:NONCE_LEN]

    def shell_nonce(self) -> bytes:
        return derive_key(self.root_secret, "shell-nonce", self.class_id)[:NONCE_LEN]

    def identity_alias(self, identity: str) -> str:
        """不透明别名：承运岗与拆装流程看不到真实身份串。"""
        return hmac_sha256(
            derive_key(self.root_secret, "alias", self.class_id),
            identity.encode(),
        ).hex()[:ALIAS_LEN]

    def cell_token(self, handout_id: str, cell_id: str) -> bytes:
        """单元令牌：只有授权身份的密钥能验证其归属。"""
        return derive_key(self.root_secret, "cell-token", self.class_id,
                          handout_id, cell_id)

    def is_authorized(self, handout_id: str, identity: str) -> bool:
        return identity in self.acl.get(handout_id, [])

    def has_badge(self, identity: str) -> bool:
        info = self.identities.get(identity)
        return bool(info and info.get("badge"))

    def retarget(self, handout_id: str, identities: List[str]) -> None:
        """改授权（题面：东室那份改成专给教案员）。"""
        for name in identities:
            if name not in self.identities:
                raise KeyError(f"身份不在当天名单：{name}")
        self.acl[handout_id] = list(identities)

    def restore(self, handout_id: str, identities: List[str]) -> None:
        self.retarget(handout_id, identities)


# --------------------------------------------------------------------------- #
# 本地记录表：哈希链 + 收讫 HMAC，模拟封件完整性与受让资格的可验台账
# --------------------------------------------------------------------------- #
class LocalLog:
    def __init__(self, class_id: str, root_secret: bytes):
        self.class_id = class_id
        self._key = derive_key(root_secret, "local-log", class_id)
        self.entries: List[dict] = []
        self._prev = bytes(32)  # 创世前像

    def _seal(self, entry: dict) -> dict:
        body = json.dumps(entry, sort_keys=True, ensure_ascii=False).encode("utf-8")
        entry = dict(entry)
        entry["prev_hash"] = self._prev.hex()
        entry["entry_hash"] = hashlib.sha256(self._prev + body).hexdigest()
        entry["receipt_hmac"] = hmac_sha256(self._key, body, self._prev).hex()
        self._prev = bytes.fromhex(entry["entry_hash"])
        self.entries.append(entry)
        return entry

    def record_pack(self, route: str, combo: str, piece_id: str, envelope_id: str,
                    slots: int, authorized: List[str], wire_sha256: str) -> dict:
        return self._seal({
            "kind": "PACK", "route": route, "combo": combo,
            "piece_id": piece_id, "envelope_id": envelope_id,
            "slots": slots, "authorized_aliases":
                sorted(authorized), "wire_sha256": wire_sha256,
        })

    def record_delivery(self, route: str, combo: str, envelope_id: str,
                        slots: int, wire_sha256: str) -> dict:
        return self._seal({
            "kind": "DELIVER", "route": route, "combo": combo,
            "envelope_id": envelope_id, "slots": slots,
            "wire_sha256": wire_sha256,
        })

    def record_open(self, combo: str, handout_id: str, identity: str,
                    granted: bool, reason: str) -> dict:
        return self._seal({
            "kind": "OPEN", "combo": combo, "handout_id": handout_id,
            "identity_alias": identity, "granted": granted, "reason": reason,
        })

    def verify_chain(self) -> bool:
        prev = bytes(32)
        for entry in self.entries:
            body_fields = {k: v for k, v in entry.items()
                           if k not in ("prev_hash", "entry_hash", "receipt_hmac")}
            body = json.dumps(body_fields, sort_keys=True,
                              ensure_ascii=False).encode("utf-8")
            if entry["prev_hash"] != prev.hex():
                return False
            if entry["entry_hash"] != hashlib.sha256(prev + body).hexdigest():
                return False
            expect = hmac_sha256(self._key, body, prev).hex()
            if not hmac.compare_digest(entry["receipt_hmac"], expect):
                return False
            prev = bytes.fromhex(entry["entry_hash"])
        return True

    def to_json(self) -> List[dict]:
        return list(self.entries)


# --------------------------------------------------------------------------- #
# 讲义与固定外形封件（split 路：两个独立封件，3 格 / 2 格上限）
# --------------------------------------------------------------------------- #
def _expand(key: bytes, label: bytes, index: int, length: int) -> bytes:
    """HMAC 计数器扩展：产出任意定长的确定性字节串（HMAC 本身仅 32 字节）。"""
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hmac_sha256(
            key, label, str(index).encode(), counter.to_bytes(8, "big")))
        counter += 1
    return bytes(out[:length])


@dataclass
class Handout:
    handout_id: str
    room: str
    units: int
    block_size: int
    blocks: List[bytes]
    plain_sha256: str

    @staticmethod
    def build(roster: Roster, spec: dict) -> "Handout":
        hid = spec["handout_id"]
        # 确定性内容单元：每个单元由讲义密钥按序号扩展到 block_size，可复跑、可自验
        hkey = roster.handout_key(hid)
        blocks = [
            _expand(hkey, b"CONTENT-UNIT", i, roster.block_bytes)
            for i in range(spec["units"])
        ]
        plain = b"".join(blocks)
        return Handout(hid, spec["room"], spec["units"],
                       roster.block_bytes, blocks, sha256_hex(plain))

    def plaintext(self) -> bytes:
        return b"".join(self.blocks)


@dataclass
class Envelope:
    envelope_id: str
    handout_id: str
    capacity_slots: int          # 固定外形上限（3 或 2）
    slot_size: int
    wire: bytes                 # 线上不透明字节（定长 = 头 + capacity*slot）
    plain_sha256: str

    def outer_slots(self) -> int:
        return self.capacity_slots


def _envelope_aad(class_id: str, envelope_id: str, handout_id: str,
                  capacity_slots: int) -> bytes:
    return json.dumps({
        "magic": PIPE_MAGIC, "class_id": class_id,
        "envelope_id": envelope_id, "handout_id": handout_id,
        "capacity_slots": capacity_slots,
    }, sort_keys=True, ensure_ascii=False).encode("utf-8")


def pack_envelope(roster: Roster, handout: Handout, capacity_slots: int,
                  combo: str, log: LocalLog) -> Envelope:
    if handout.units > capacity_slots:
        raise ValueError(f"{handout.handout_id} 实占 {handout.units} 格超出上限 {capacity_slots}")
    # 制包岗门禁：只给当天获准名单中的身份封装
    authorized = roster.acl.get(handout.handout_id, [])
    if not authorized or any(name not in roster.identities for name in authorized):
        raise PermissionError(f"制包被拒：{handout.handout_id} 无当班获准收件人")
    envelope_id = f"ENV-{handout.room}-CAP{capacity_slots}"
    # 补齐到固定外形：内容块在前，剩余格为零填充；填充在 AEAD 内侧，外部不可见
    padded_blocks = list(handout.blocks) + [
        bytes(roster.block_bytes) for _ in range(capacity_slots - handout.units)
    ]
    header = _pad_json({
        "handout_id": handout.handout_id,
        "room_alias": roster.identity_alias(handout.room),
        "capacity_slots": capacity_slots,
        "block_size": roster.block_bytes,
        "unit_count": handout.units,  # 封在密文内，承运岗看不到
        "plain_sha256": handout.plain_sha256,
        "authorized_aliases": sorted(roster.identity_alias(a) for a in authorized),
    }, PLAIN_HEADER_PAD)
    inner = header + b"".join(padded_blocks)
    aad = _envelope_aad(roster.class_id, envelope_id, handout.handout_id, capacity_slots)
    sealed = aead_seal(roster.handout_key(handout.handout_id),
                       roster.handout_nonce(handout.handout_id), inner, aad)
    wire = aad + b"\n" + sealed
    env = Envelope(envelope_id, handout.handout_id, capacity_slots,
                   roster.slot_bytes(), wire, handout.plain_sha256)
    log.record_pack("split", combo, handout.handout_id, envelope_id,
                    capacity_slots, authorized, sha256_hex(wire))
    return env


@dataclass
class OpenResult:
    granted: bool
    reason: str
    handout_id: Optional[str] = None
    plaintext: Optional[bytes] = None
    plain_sha256: Optional[str] = None
    manifest_ok: Optional[bool] = None


def open_envelope(roster: Roster, env: Envelope, identity: str,
                  combo: str, log: LocalLog) -> OpenResult:
    # 先查入班牌，再查授权；同箱不额外授权
    if not roster.has_badge(identity):
        res = OpenResult(False, "无当天入班牌：登记无权取阅，封件仍封存",
                         env.handout_id)
        log.record_open(combo, env.handout_id, identity, False, res.reason)
        return res
    if not roster.is_authorized(env.handout_id, identity):
        res = OpenResult(False, "授权名单不含该身份（合箱不授予读取权）",
                         env.handout_id)
        log.record_open(combo, env.handout_id, identity, False, res.reason)
        return res
    try:
        aad, _, sealed = env.wire.partition(b"\n")
        inner = aead_open(roster.handout_key(env.handout_id), sealed, aad)
        header = _unpad_json(inner[:PLAIN_HEADER_PAD])
        body = inner[PLAIN_HEADER_PAD:]
        blocks = [body[i * roster.block_bytes:(i + 1) * roster.block_bytes]
                  for i in range(header["capacity_slots"])]
        plain = b"".join(blocks[:header["unit_count"]])
        ok = sha256_hex(plain) == header["plain_sha256"] == env.plain_sha256
        res = OpenResult(True, "封件自验通过，按实际投放签出",
                         env.handout_id, plain, header["plain_sha256"], ok)
        log.record_open(combo, env.handout_id, identity, True, res.reason)
        return res
    except (PermissionError, ValueError, KeyError) as exc:
        res = OpenResult(False, f"封件完整性核验失败：{exc}", env.handout_id)
        log.record_open(combo, env.handout_id, identity, False, res.reason)
        return res


# --------------------------------------------------------------------------- #
# 共同外壳（shell 路：≤4 格外壳按访问权分两份，另 1 格放公开样本）
# --------------------------------------------------------------------------- #
@dataclass
class ShellCell:
    cell_id: str
    handout_id: str
    slot_index: int
    is_content: bool
    token: bytes
    sealed_blob: bytes          # 定长 cell（不透明头 + 内容/填充块）


@dataclass
class SharedShell:
    shell_id: str
    route: str
    shell_slots: int
    slot_size: int
    wire: bytes
    cell_ids_in_order: List[str]
    piece_digests: Dict[str, str]   # handout_id -> 该讲义明文摘要（封在壳内）


def _cell_aad(class_id: str, shell_id: str, cell_id: str) -> bytes:
    return json.dumps({
        "magic": "SEALED-CELL-1", "class_id": class_id,
        "shell_id": shell_id, "cell_id": cell_id,
    }, sort_keys=True, ensure_ascii=False).encode("utf-8")


def _prp_order(roster: Roster, cell_ids: List[str]) -> List[str]:
    """确定性伪随机置换：以制包密钥给 cell 编号排序，固定布局但不可从位置推归属。"""
    keys = {cid: hmac_sha256(roster.packing_key(), b"CELL-PRP", cid.encode())
            for cid in cell_ids}
    return sorted(cell_ids, key=lambda cid: keys[cid])


def pack_shared_shell(roster: Roster, handouts: List[Handout],
                      combo: str, log: LocalLog) -> SharedShell:
    shell_id = f"SHELL-{roster.class_id}"
    shell_slots = roster.shared_shell_slots
    if sum(h.units for h in handouts) > shell_slots:
        raise ValueError("讲义实占格超过共同外壳上限")
    # 两份讲义共用这 4 格：按实占分配内容格，剩余格补零；两种组合都恰好产出 4 个 cell
    cells: List[ShellCell] = []
    piece_digests: Dict[str, str] = {}
    for h in handouts:
        authorized = roster.acl.get(h.handout_id, [])
        if not authorized or any(n not in roster.identities for n in authorized):
            raise PermissionError(f"制包被拒：{h.handout_id} 无当班获准收件人")
        piece_digests[h.handout_id] = h.plain_sha256
        for idx in range(h.units):
            cell_id = f"CELL-{h.handout_id}-{idx}"
            token = roster.cell_token(h.handout_id, cell_id)
            # 不透明头：只放不透明别名与定长令牌，不出现真实房间/授权分布
            head = _pad_json({
                "cell_id": cell_id,
                "owner_alias": roster.identity_alias(h.room),
                "token": token.hex(),
                "is_content": True,
            }, TOKEN_HEADER_PAD)
            aad = _cell_aad(roster.class_id, shell_id, cell_id)
            blob = aead_seal(roster.handout_key(h.handout_id),
                             roster.cell_nonce(cell_id), head + h.blocks[idx], aad)
            cells.append(ShellCell(cell_id, h.handout_id, idx, True, token, blob))
    # 内容格不足 4 格时，用制包岗的填充 cell 补齐到固定外形（无归属、无正文）
    pad_key = derive_key(roster.root_secret, "shell-padding", roster.class_id)
    while len(cells) < shell_slots:
        idx = len(cells)
        cell_id = f"CELL-PAD-{idx}"
        head = _pad_json({
            "cell_id": cell_id, "owner_alias": "*",
            "token": hmac_sha256(pad_key, cell_id.encode()).hex(),
            "is_content": False,
        }, TOKEN_HEADER_PAD)
        aad = _cell_aad(roster.class_id, shell_id, cell_id)
        nonce = hmac_sha256(pad_key, b"PAD-NONCE", cell_id.encode())[:NONCE_LEN]
        blob = aead_seal(pad_key, nonce, head + bytes(roster.block_bytes), aad)
        cells.append(ShellCell(cell_id, "PADDING", idx, False, b"", blob))
    # 外壳内每个 cell 等长（AAD 与 AEAD 定长），置换后承运视图无法区分内容格/填充格
    ordered = _prp_order(roster, [c.cell_id for c in cells])
    by_id = {c.cell_id: c for c in cells}
    inner_header = _pad_json({
        "shell_slots": shell_slots,
        "cell_count": len(cells),
        "order": ordered,
        "piece_digests": piece_digests,
    }, PLAIN_HEADER_PAD)
    body = inner_header + b"".join(by_id[cid].sealed_blob for cid in ordered)
    shell_aad = json.dumps({
        "magic": SHELL_MAGIC, "class_id": roster.class_id,
        "shell_id": shell_id, "shell_slots": shell_slots,
    }, sort_keys=True, ensure_ascii=False).encode("utf-8")
    sealed = aead_seal(roster.packing_key(), roster.shell_nonce(), body, shell_aad)
    wire = shell_aad + b"\n" + sealed
    for h in handouts:
        log.record_pack("shell", combo, h.handout_id, shell_id,
                        shell_slots, roster.acl[h.handout_id], sha256_hex(wire))
    return SharedShell(shell_id, "shell", shell_slots,
                       roster.slot_bytes(), wire, ordered, piece_digests)


def open_shared_shell(roster: Roster, shell: SharedShell, identity: str,
                      combo: str, log: LocalLog) -> Dict[str, OpenResult]:
    """收件身份只解得出自己令牌对应的 cell；同箱其它封件保持不可读。"""
    if not roster.has_badge(identity):
        results: Dict[str, OpenResult] = {}
        for hid in shell.piece_digests:
            reason = "无当天入班牌：登记无权取阅，各室讲义仍封存"
            results[hid] = OpenResult(False, reason, hid)
            log.record_open(combo, hid, identity, False, reason)
        return results

    cell_total = NONCE_LEN + TAG_LEN + TOKEN_HEADER_PAD + roster.block_bytes
    results = {hid: OpenResult(False, "壳内未取到有效单元令牌", hid)
               for hid in shell.piece_digests}
    try:
        aad, _, sealed = shell.wire.partition(b"\n")
        body = aead_open(roster.packing_key(), sealed, aad)
        header = _unpad_json(body[:PLAIN_HEADER_PAD])
    except (PermissionError, ValueError) as exc:
        for hid in shell.piece_digests:
            reason = f"外壳核验失败：{exc}"
            results[hid] = OpenResult(False, reason, hid)
            log.record_open(combo, hid, identity, False, reason)
        return results

    # 单遍扫描：每个 cell 等长；先按“讲义密钥 + 单元令牌”判定 cell 归属，
    # 归属成立后再查 ACL——非本人 cell 解不开即跳过，合箱不授予任何读取权。
    # 用 (逻辑序号, 块) 暂存，PRP 置换后仍能按原序号拼回
    content: Dict[str, List[Tuple[int, bytes]]] = {}
    matched: Dict[str, bool] = {}
    offset = PLAIN_HEADER_PAD
    for cid in header["order"]:
        cell_aad = _cell_aad(roster.class_id, shell.shell_id, cid)
        chunk = body[offset:offset + cell_total]
        offset += cell_total
        for hid in shell.piece_digests:
            try:
                probe = aead_open(roster.handout_key(hid), chunk, cell_aad)
            except (PermissionError, ValueError):
                continue
            cell_head = _unpad_json(probe[:TOKEN_HEADER_PAD])
            expect_token = roster.cell_token(hid, cid)
            if not hmac.compare_digest(cell_head["token"], expect_token.hex()):
                continue
            # cell 归属成立；能否取走由 ACL 决定（改授权/恢复都在此生效）
            matched[hid] = True
            if roster.is_authorized(hid, identity) and cell_head["is_content"]:
                logical_idx = int(cid.rsplit("-", 1)[1])
                content.setdefault(hid, []).append(
                    (logical_idx, probe[TOKEN_HEADER_PAD:]))

    for hid, digest in shell.piece_digests.items():
        if not matched.get(hid):
            reason = "壳内未取到有效单元令牌"
            results[hid] = OpenResult(False, reason, hid)
            log.record_open(combo, hid, identity, False, reason)
        elif not roster.is_authorized(hid, identity):
            reason = "授权名单不含该身份（旁教室不能凭合箱里有它就开封）"
            results[hid] = OpenResult(False, reason, hid)
            log.record_open(combo, hid, identity, False, reason)
        else:
            plain = b"".join(block for _, block in sorted(content.get(hid, [])))
            ok = sha256_hex(plain) == digest
            results[hid] = OpenResult(
                True, "壳内单元令牌自验通过，按实际投放签出",
                hid, plain, digest, ok)
            log.record_open(combo, hid, identity, True, results[hid].reason)
    return results


# --------------------------------------------------------------------------- #
# 公开样本（1 格，可公开，仅做完整性自验）
# --------------------------------------------------------------------------- #
@dataclass
class PublicSample:
    sample_id: str
    slots: int
    wire: bytes
    plain_sha256: str


def pack_public_sample(roster: Roster, combo: str, log: LocalLog) -> PublicSample:
    sample_id = "PUBLIC-SAMPLE"
    plain = roster.public_sample_text.encode("utf-8")
    if len(plain) > roster.block_bytes:
        raise ValueError("公开样本超过 1 格容量")
    block = plain + bytes(roster.block_bytes - len(plain))
    head = _pad_json({"sample_id": sample_id, "slots": roster.public_sample_slots,
                      "plain_sha256": sha256_hex(plain)}, TOKEN_HEADER_PAD)
    aad = json.dumps({"magic": "PUBLIC-1", "class_id": roster.class_id,
                      "sample_id": sample_id}, sort_keys=True,
                     ensure_ascii=False).encode("utf-8")
    key = derive_key(roster.root_secret, "public-sample", roster.class_id)
    nonce = derive_key(roster.root_secret, "public-nonce",
                       roster.class_id)[:NONCE_LEN]
    wire = aad + b"\n" + aead_seal(key, nonce, head + block, aad)
    log.record_pack("public", combo, sample_id, sample_id,
                    roster.public_sample_slots, ["*"], sha256_hex(wire))
    return PublicSample(sample_id, roster.public_sample_slots, wire,
                        sha256_hex(plain))


def open_public_sample(roster: Roster, sample: PublicSample) -> bytes:
    aad, _, sealed = sample.wire.partition(b"\n")
    key = derive_key(roster.root_secret, "public-sample", roster.class_id)
    inner = aead_open(key, sealed, aad)
    head = _unpad_json(inner[:TOKEN_HEADER_PAD])
    block = inner[TOKEN_HEADER_PAD:]
    plain = block.rstrip(b"\x00")
    if not (sha256_hex(plain) == head["plain_sha256"] == sample.plain_sha256):
        raise ValueError("公开样本完整性核验失败")
    return plain


# --------------------------------------------------------------------------- #
# 承运视图：只含课次、外层规格、扣减格数与密文摘要；不含正文/内部分布/线长
# --------------------------------------------------------------------------- #
def carrier_view_split(roster: Roster, envelopes: List[Envelope],
                       combo: str) -> dict:
    # 承运岗只见课次、件号、固定外层格数与密文摘要；不暴露线长（线长会随 AAD/组合变化）
    return {
        "class_id": roster.class_id,
        "combo_visible": None,                 # 承运岗无从判别组内选择
        "route": "split",
        "pieces": sorted([
            {
                "envelope_id": e.envelope_id,
                "outer_slots": e.outer_slots(),
                "wire_sha256_prefix": sha256_hex(e.wire)[:16],
            } for e in envelopes
        ], key=lambda p: p["envelope_id"]),
        "total_slots_charged": sum(e.outer_slots() for e in envelopes),
    }


def carrier_view_shell(roster: Roster, shell: SharedShell,
                       sample: PublicSample, combo: str) -> dict:
    return {
        "class_id": roster.class_id,
        "combo_visible": None,
        "route": "shell",
        "pieces": sorted([
            {
                "envelope_id": shell.shell_id,
                "outer_slots": shell.shell_slots,
                "wire_sha256_prefix": sha256_hex(shell.wire)[:16],
            },
            {
                "envelope_id": sample.sample_id,
                "outer_slots": sample.slots,
                "wire_sha256_prefix": sha256_hex(sample.wire)[:16],
            },
        ], key=lambda p: p["envelope_id"]),
        "total_slots_charged": shell.shell_slots + sample.slots,
    }


def naive_manifest_view(roster: Roster, combo: str) -> dict:
    """反例：按实长扣格的朴素清单——遮住正文也会把组内选择写进外层长度。"""
    handouts = [Handout.build(roster, spec)
                for spec in roster.combos[combo]["handouts"]]
    return {
        "class_id": roster.class_id,
        "route": "naive-by-actual-length",
        "combo_visible": combo,                # 直接泄露
        "pieces": sorted([
            {"handout_id": h.handout_id, "charged_slots": h.units}
            for h in handouts
        ], key=lambda p: p["handout_id"]),
        "total_slots_charged": sum(h.units for h in handouts),
    }


# --------------------------------------------------------------------------- #
# 两路总编排
# --------------------------------------------------------------------------- #
def build_handouts(roster: Roster, combo: str) -> List[Handout]:
    return [Handout.build(roster, spec)
            for spec in roster.combos[combo]["handouts"]]


def run_split(roster: Roster, combo: str, log: LocalLog) -> dict:
    handouts = build_handouts(roster, combo)
    caps = roster.split_envelope_slots          # [3, 2]
    envelopes: List[Envelope] = []
    for h, cap in zip(handouts, caps):
        envelopes.append(pack_envelope(roster, h, cap, combo, log))
    for e in envelopes:
        log.record_delivery("split", combo, e.envelope_id,
                            e.outer_slots(), sha256_hex(e.wire))
    return {
        "combo": combo, "route": "split",
        "handouts": handouts, "envelopes": envelopes,
        "carrier_view": carrier_view_split(roster, envelopes, combo),
    }


def run_shell(roster: Roster, combo: str, log: LocalLog) -> dict:
    handouts = build_handouts(roster, combo)
    shell = pack_shared_shell(roster, handouts, combo, log)
    sample = pack_public_sample(roster, combo, log)
    log.record_delivery("shell", combo, shell.shell_id,
                        shell.shell_slots, sha256_hex(shell.wire))
    log.record_delivery("public", combo, sample.sample_id,
                        sample.slots, sha256_hex(sample.wire))
    return {
        "combo": combo, "route": "shell",
        "handouts": handouts, "shell": shell, "sample": sample,
        "carrier_view": carrier_view_shell(roster, shell, sample, combo),
    }
