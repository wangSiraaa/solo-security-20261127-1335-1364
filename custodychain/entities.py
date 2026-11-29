"""保全链上的实体：内瓶、可更换外套、探头、参与方密钥簿与封签。

身份模型（全篇关键）
--------------------
* **内瓶** :class:`Bottle` 的身份是不可变的 ``bottle_id`` 加内容指纹
  ``content_fp``；它在首次交存时由采样岗登记，此后无论换几次外套、移几
  次架都不变。
* **外套标签** ``jacket_label`` 是贴在可更换外套上的瓶号，工人可以手填、
  可以更换，因此它只是显示信息，**永不**作为身份或归属来源。
* **探头** :class:`Probe` 可被同一支用于不同的瓶。每次测量在签名字段里
  同时写下探头身份与“被测内瓶的内容指纹”，于是一支探头上午对甲瓶量出
  的记录，无法被当作乙瓶的证据交进来（指纹对不上即拒收）。
* 每个参与方（采样岗、保管点/架、复核室）在 :class:`KeyDirectory` 里有一
  把密钥；事件由实际执行动作的一方签名。
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .crypto import content_fingerprint, mac, verify_mac


# --------------------------------------------------------------------------
# 内瓶与可更换外套
# --------------------------------------------------------------------------
@dataclass
class Bottle:
    """一只内瓶：不可变身份 + 可变外套标签。

    ``bottle_id`` 与 ``content_fp`` 是“原样”依据；``jacket_label`` 只是贴
    在可更换外套上、工人可手填可更换的瓶号，不参与身份判定。
    """

    bottle_id: str
    content_fp: str
    jacket_label: str

    @classmethod
    def create(cls, bottle_id: str, material: bytes, jacket_label: Optional[str] = None) -> "Bottle":
        return cls(bottle_id, content_fingerprint(material), jacket_label or bottle_id)

    def relabel(self, new_label: str) -> None:
        """更换外套（换瓶号）。内瓶身份与内容指纹保持不变。"""
        self.jacket_label = new_label

    def identity(self) -> Dict[str, str]:
        """复核室认瓶只看这两项，不看外套标签。"""
        return {"bottle_id": self.bottle_id, "content_fp": self.content_fp}


# --------------------------------------------------------------------------
# 探头：可复用于不同瓶，测量记录绑定被测内瓶
# --------------------------------------------------------------------------
class Probe:
    """一支采样探头，带出厂密钥；同一支可对不同瓶做测量。"""

    def __init__(self, probe_id: str, secret: Optional[bytes] = None):
        self.probe_id = probe_id
        self._secret = secret if secret is not None else secrets.token_bytes(32)

    @property
    def fingerprint(self) -> str:
        return content_fingerprint(self._secret)

    def measure(self, bottle: Bottle, nonce: str, reading: float) -> dict:
        """对某只内瓶读数并签名。

        记录同时绑定探头身份、**被测内瓶的内容指纹**、本次会话 nonce 与读
        数。正因为被测瓶被写进签名字段，同一探头对甲瓶的测量不能被改挂到
        乙瓶名下——乙瓶的内容指纹不同，验签即失败。
        """
        body = {
            "probe_id": self.probe_id,
            "bottle_id": bottle.bottle_id,
            "content_fp": bottle.content_fp,
            "nonce": nonce,
            "reading": reading,
        }
        return {**body, "tag": mac(self._secret, body)}

    def verify_measurement(self, record: dict, nonce: str) -> bool:
        """校验一份测量记录确由本探头在本会话对记录所指内瓶出具。"""
        if record.get("probe_id") != self.probe_id or record.get("nonce") != nonce:
            return False
        body = {k: record.get(k) for k in ("probe_id", "bottle_id", "content_fp", "nonce", "reading")}
        return verify_mac(self._secret, body, record.get("tag", ""))


class ProbeKit:
    """探头登记簿：复核室据此独立验测量记录，不依赖经手人的说法。"""

    def __init__(self, probes: Optional[List[Probe]] = None):
        self._probes: Dict[str, Probe] = {p.probe_id: p for p in (probes or [])}

    def add(self, probe: Probe) -> None:
        self._probes[probe.probe_id] = probe

    def probe(self, probe_id: str) -> Probe:
        return self._probes[probe_id]

    def verify_measurement(self, record: dict, nonce: str, expected_fp: Optional[str] = None) -> bool:
        """验一份测量记录；``expected_fp`` 给出当前内瓶指纹以防止张瓶李戴。"""
        pid = record.get("probe_id")
        if pid not in self._probes:
            return False
        if expected_fp is not None and record.get("content_fp") != expected_fp:
            return False
        return self._probes[pid].verify_measurement(record, nonce)


# --------------------------------------------------------------------------
# 参与方密钥簿（采样岗 / 保管点 / 复核室）
# --------------------------------------------------------------------------
class KeyDirectory:
    """参与方公钥簿：名字 -> 密钥。本地模拟，名字即角色身份。"""

    def __init__(self) -> None:
        self._keys: Dict[str, bytes] = {}

    def register(self, actor: str, key: Optional[bytes] = None) -> bytes:
        key = key if key is not None else secrets.token_bytes(32)
        self._keys[actor] = key
        return key

    def key_of(self, actor: str) -> bytes:
        return self._keys[actor]

    def has(self, actor: str) -> bool:
        return actor in self._keys

    def sign(self, actor: str, body: dict) -> str:
        return mac(self._keys[actor], body)

    def verify(self, actor: str, body: dict, tag: str) -> bool:
        if actor not in self._keys:
            return False
        return verify_mac(self._keys[actor], body, tag)


# --------------------------------------------------------------------------
# 随瓶封签（封签路线用）
# --------------------------------------------------------------------------
@dataclass
class Seal:
    """一次性随瓶封签，绑定内瓶内容指纹；破损即显式失效。"""

    seal_id: str
    content_fp: str
    intact: bool = True
    log: List[str] = field(default_factory=list)

    def inspect(self, station: str) -> bool:
        """某站检查封签；留下可复核的检查记录。"""
        self.log.append(f"{station}:{'ok' if self.intact else 'broken'}")
        return self.intact

    def damage(self) -> None:
        """模拟封签在搬运中受损。"""
        self.intact = False
