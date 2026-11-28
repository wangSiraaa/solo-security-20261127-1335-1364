"""合成的可信机构回执替身。

真实部署应替换为成熟凭据库（如 JWT/JWS、X.509 证书链）处理凭据；本题离线运行，
用 HMAC-SHA256 密封信封扮演“可信机构回执”。信封结构与 JWT 相似（base64url 头 +
载荷 + 签名），:class:`Keyring` 按机构名取各自的对称密钥，验封时强制校验 iss，
因此跨机构复用的回执无法在另一机构名下通过验封。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from pathlib import Path

from .models import BAD_RECEIPT, load_json

ALG = "HS256"


class Keyring:
    """机构合成密钥环：每个机构在自己的册中持有独立密钥。"""

    def __init__(self, keys: dict[str, str]):
        self._keys = dict(keys)

    @classmethod
    def load(cls, path: str | Path) -> "Keyring":
        return cls(load_json(path))

    def key_of(self, issuer: str) -> bytes:
        if issuer not in self._keys:
            raise UnknownIssuer(f"未知机构，密钥环中没有：{issuer}")
        return self._keys[issuer].encode("utf-8")


class UnknownIssuer(Exception):
    """密钥环中找不到该机构。"""


class ReceiptError(Exception):
    """回执验封失败，状态码固定为 BAD_RECEIPT。"""

    status = BAD_RECEIPT


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64url(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _signing_input(header: dict, payload: dict) -> bytes:
    head = _b64url(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    body = _b64url(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    return f"{head}.{body}".encode("ascii")


def seal(payload: dict, issuer: str, keyring: Keyring) -> str:
    """以机构密钥密封载荷，iss 取载荷中的机构字段。"""
    header = {"alg": ALG, "typ": "calib-receipt"}
    signed = _signing_input(header, payload)
    sig = hmac.new(keyring.key_of(issuer), signed, hashlib.sha256).digest()
    return f"{signed.decode('ascii')}.{_b64url(sig)}"


def open_receipt(token: str, expected_issuer: str, keyring: Keyring) -> dict:
    """验封并强制回执机构与调用方声称的机构一致；任何篡改都抛 ReceiptError。"""
    try:
        head_b64, body_b64, sig_b64 = token.split(".")
        header = json.loads(_unb64url(head_b64))
        payload = json.loads(_unb64url(body_b64))
        signature = _unb64url(sig_b64)
    except (ValueError, json.JSONDecodeError) as exc:
        raise ReceiptError("回执信封格式损坏") from exc

    if header.get("alg") != ALG or header.get("typ") != "calib-receipt":
        raise ReceiptError("回执头不受信任")
    issuer = payload.get("iss")
    if issuer != expected_issuer:
        # 跨机构复用：西册的回执拿到东册名下使用，直接拒绝。
        raise ReceiptError(f"回执机构 {issuer!r} 与读数机构 {expected_issuer!r} 不一致")
    try:
        expected = hmac.new(
            keyring.key_of(issuer), f"{head_b64}.{body_b64}".encode("ascii"), hashlib.sha256
        ).digest()
    except UnknownIssuer as exc:
        raise ReceiptError(str(exc)) from exc
    if not hmac.compare_digest(signature, expected):
        raise ReceiptError("回执签名不匹配，载荷可能被篡改")
    return payload
