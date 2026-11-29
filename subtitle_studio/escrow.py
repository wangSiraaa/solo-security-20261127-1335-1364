"""独立裁定席的加密托管封套（纯标准库）。

设计取舍：环境只保证 Python 标准库，没有 ``cryptography``。因此这里用
``hashlib.scrypt`` 从裁定席口令派生密钥，用 HMAC-SHA256 计数器模式生成
密钥流（等价的加密-计数器构造），再用 HMAC-SHA255 做 Encrypt-then-MAC
封装认证。封套是自描述 JSON，任何篡改都会在 :func:`open_escrow` 时被
MAC 校验拒绝。

封套可见的元数据（外面不加密）只描述"这是给谁的托管、什么时间封的"，
不含包内容、修订来路或读者信息；敏感载荷全部在 ``ciphertext`` 里。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from typing import Any

from .canonical import canonical_bytes, canonical_hash
from .errors import EscrowSealError

_SCRYPT_N = 2 ** 14
_SCRYPT_R = 8
_SCRYPT_P = 1
_KEY_LEN = 32
_SALT_LEN = 16
_NONCE_LEN = 16


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text.encode("ascii"))


def derive_key(passphrase: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        passphrase.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_KEY_LEN,
    )


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    """HMAC-SHA256 in counter mode: stream_i = HMAC(key, nonce || counter)."""

    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def _xor(left: bytes, right: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(left, right))


def seal_escrow(
    payload: Any,
    *,
    passphrase: str,
    envelope_kind: str,
    envelope_id: str,
    public_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """把敏感载荷封进只有裁定席口令能打开的封套。"""

    salt = os.urandom(_SALT_LEN)
    nonce = os.urandom(_NONCE_LEN)
    key = derive_key(passphrase, salt)
    plaintext = canonical_bytes(payload)
    stream = _keystream(key, nonce, len(plaintext))
    ciphertext = _xor(plaintext, stream)
    mac = hmac.new(key, b"escrow-v1" + nonce + ciphertext, hashlib.sha256).digest()

    envelope = {
        "format": "ticket-escrow/v1",
        "envelope_id": envelope_id,
        "envelope_kind": envelope_kind,
        "kdf": {"name": "scrypt", "n": _SCRYPT_N, "r": _SCRYPT_R, "p": _SCRYPT_P, "dklen": _KEY_LEN},
        "salt": _b64e(salt),
        "nonce": _b64e(nonce),
        "ciphertext": _b64e(ciphertext),
        "mac": _b64e(mac),
        "payload_hash": canonical_hash(payload),
        "public_meta": dict(public_meta or {}),
    }
    # 外层指纹让馆方档案可以登记"封过什么"，但指纹不泄露明文内容。
    envelope["envelope_fingerprint"] = canonical_hash(
        {k: envelope[k] for k in ("envelope_id", "envelope_kind", "payload_hash", "salt", "nonce", "ciphertext", "mac")}
    )
    return envelope


def open_escrow(envelope: dict[str, Any], *, passphrase: str) -> Any:
    """裁定席打开封套并校验完整性；任何篡改或错口令都抛 EscrowSealError。"""

    required = ("format", "kdf", "salt", "nonce", "ciphertext", "mac", "payload_hash")
    if not all(k in envelope for k in required):
        raise EscrowSealError("escrow envelope is missing required fields")
    if envelope["format"] != "ticket-escrow/v1":
        raise EscrowSealError(f"unsupported escrow format {envelope['format']!r}")

    salt = _b64d(envelope["salt"])
    nonce = _b64d(envelope["nonce"])
    ciphertext = _b64d(envelope["ciphertext"])
    mac = _b64d(envelope["mac"])
    key = derive_key(passphrase, salt)

    expected = hmac.new(key, b"escrow-v1" + nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(expected, mac):
        raise EscrowSealError("escrow MAC mismatch: wrong passphrase or tampered envelope")

    stream = _keystream(key, nonce, len(ciphertext))
    plaintext = _xor(ciphertext, stream)
    try:
        payload = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EscrowSealError("escrow plaintext is not valid JSON") from exc

    if canonical_hash(payload) != envelope["payload_hash"]:
        raise EscrowSealError("escrow payload hash mismatch after decryption")
    return payload
