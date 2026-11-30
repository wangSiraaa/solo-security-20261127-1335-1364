"""编码、摘要与签名信封原语。

设计取舍：仅使用 Python 标准库（hmac/hashlib/json），这样交付包里的
独立验证器不需要安装任何第三方包。信封是对称 MAC 而非非对称签名：
发布处持有私钥（``secret.key``，权限 0600），公告席与验证器只持有
通过带外方式分发的核验钥（``verify.key``）。核验钥能验证凭据真伪，
但不能凭空签发凭据，因此“能验”与“能签”仍然是两权分立的。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ENVELOPE_SCHEMA = "rounddesk-receipt/1"
ENCODING = "utf-8"


def canonical(obj: Any) -> bytes:
    """规范 JSON 编码：排序键、无空白，保证跨进程字节一致。"""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode(ENCODING)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest_object(obj: Any) -> str:
    return sha256_hex(canonical(obj))


def digest_text(text: str) -> str:
    return sha256_hex(text.encode(ENCODING))


# --------------------------------------------------------------------------- #
# 核验钥：发布处私钥与对外核验钥在文件层面分开存放。
# --------------------------------------------------------------------------- #
def generate_secret(path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(os.urandom(32))
    os.chmod(path, 0o600)
    return path


def load_secret(path: str | Path) -> bytes:
    return Path(path).read_bytes()


def export_verify_key(secret_path: str | Path, verify_path: str | Path) -> Path:
    """从私钥目录导出核验钥到可对外分发的位置（权限 0644）。"""
    verify_path = Path(verify_path)
    verify_path.parent.mkdir(parents=True, exist_ok=True)
    verify_path.write_bytes(Path(secret_path).read_bytes())
    os.chmod(verify_path, 0o644)
    return verify_path


# --------------------------------------------------------------------------- #
# 签名信封（投放凭据 / 公告 / 授权均复用同一结构）
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class EnvelopeError(Exception):
    """信封核验失败的统一异常，``reason`` 可直接展示给观察员。"""

    reason: str

    def __str__(self) -> str:  # pragma: no cover - 简单透传
        return self.reason


def sign_envelope(payload: dict[str, Any], *, key_id: str,
                  secret: bytes) -> dict[str, Any]:
    body = {
        "schema": ENVELOPE_SCHEMA,
        "alg": "HMAC-SHA256",
        "kid": key_id,
        "payload": payload,
    }
    body["sig"] = hmac.new(secret, canonical(body["payload"]),
                           hashlib.sha256).hexdigest()
    return body


def verify_envelope(envelope: dict[str, Any], *, key_id: str,
                    verify_key: bytes) -> dict[str, Any]:
    """核验信封并回传载荷；任何一项不符都抛出 :class:`EnvelopeError`。"""
    if not isinstance(envelope, dict):
        raise EnvelopeError("凭据不是 JSON 对象")
    if envelope.get("schema") != ENVELOPE_SCHEMA:
        raise EnvelopeError("凭据 schema 不被识别")
    if envelope.get("alg") != "HMAC-SHA256":
        raise EnvelopeError("凭据算法不被支持")
    if envelope.get("kid") != key_id:
        raise EnvelopeError("凭据钥匙标识与本机构信任钥不一致")
    payload = envelope.get("payload")
    sig = envelope.get("sig")
    if not isinstance(payload, dict) or not isinstance(sig, str):
        raise EnvelopeError("凭据结构不完整")
    expect = hmac.new(verify_key, canonical(payload),
                      hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expect, sig):
        raise EnvelopeError("凭据签名不匹配（可能被改写或伪造）")
    return payload


def b64url(data: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    import base64
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def encode_token(envelope: dict[str, Any]) -> str:
    """把信封压成单行令牌，便于编辑出单、命令行传递。"""
    return b64url(canonical(envelope))


def decode_token(token: str) -> dict[str, Any]:
    try:
        obj = json.loads(b64url_decode(token))
    except Exception as exc:  # noqa: BLE001
        raise EnvelopeError(f"令牌无法解码: {exc}") from exc
    if not isinstance(obj, dict):
        raise EnvelopeError("令牌内容不是信封对象")
    return obj
