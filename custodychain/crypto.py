"""保全链用的消息认证（HMAC-SHA256）与规范化编码。

全部是虚构设备与本地消息校验（标准库），不接触真实硬件、也不作真实
安全用途。每个保管点、采样岗、复核室各持一把密钥；交接事件由“实际
执行动作的一方”签名，复核室只接受签名可验、且绑定到本次会话 nonce 的
事件，上一班的旧记录因 nonce 不符被拒收。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from typing import Any


def canon(obj: Any) -> bytes:
    """JSON 可序列化对象的确定性规范化字节。"""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def mac(key: bytes, obj: Any) -> str:
    """对 ``obj`` 的规范化形式计算 HMAC-SHA256。"""
    return hmac.new(key, canon(obj), hashlib.sha256).hexdigest()


def verify_mac(key: bytes, obj: Any, tag: str) -> bool:
    """常数时间校验 HMAC 标签。"""
    return hmac.compare_digest(mac(key, obj), tag)


def content_fingerprint(material: bytes) -> str:
    """内瓶内容的指纹：瓶的“原样”身份只由内容决定，与外套标签无关。"""
    return hashlib.sha256(material).hexdigest()


def fresh_nonce(nbytes: int = 16) -> str:
    """每个班次/会话一把新鲜随机 nonce，旧班记录无法重放。"""
    return secrets.token_hex(nbytes)
