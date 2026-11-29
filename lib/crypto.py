"""Thin wrapper around the OpenSSL CLI.

We deliberately avoid third-party crypto packages (the offline bundle has no
network).  OpenSSL 3.x is present on the host and provides everything we need:

  * RSA-2048 keys, one pair per device *generation* (a re-flashed screen has a
    new key; the dispatcher must bind a seal to a generation, not to a name).
  * RSA-OAEP(sha256) to seal a short payload (e.g. the urgency level) so only
    the holder of that generation's private key can open it - an external
    forwarder only ever sees ciphertext.
  * RSA-PSS(sha256) signatures so a terminal can verify a packet really came
    from the dispatcher and was not edited in transit.

Keys are materialised under a keys/ directory; private keys live only in the
device's own keyring, never in the envelope.
"""

from __future__ import annotations

import os
import subprocess
import tempfile

from .canonical import dumps


class CryptoError(RuntimeError):
    pass


def _run(args, stdin: bytes | None = None) -> bytes:
    proc = subprocess.run(
        args,
        input=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0:
        raise CryptoError(
            f"openssl failed ({proc.returncode}): {proc.stderr.decode('utf-8', 'replace').strip()}"
        )
    return proc.stdout


def _write_tmp(data: bytes) -> str:
    fd, path = tempfile.mkstemp()
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    return path


def generate_keypair(private_path: str, public_path: str, bits: int = 2048) -> None:
    os.makedirs(os.path.dirname(private_path), exist_ok=True)
    os.makedirs(os.path.dirname(public_path), exist_ok=True)
    _run(["openssl", "genpkey", "-algorithm", "RSA",
          "-pkeyopt", f"rsa_keygen_bits:{bits}", "-out", private_path])
    _run(["openssl", "pkey", "-in", private_path, "-pubout", "-out", public_path])
    os.chmod(private_path, 0o600)


def _oaep_common(pubkey_or_priv: str) -> list[str]:
    return [
        "-pkeyopt", "rsa_padding_mode:oaep",
        "-pkeyopt", "rsa_oaep_md:sha256",
        "-pkeyopt", "rsa_mgf1_md:sha256",
        "-inkey", pubkey_or_priv,
    ]


def seal(public_key: str, plaintext: bytes) -> bytes:
    """RSA-OAEP encrypt to a public key. Returns ciphertext bytes."""
    pt = _write_tmp(plaintext)
    try:
        return _run(["openssl", "pkeyutl", "-encrypt", "-pubin",
                     *_oaep_common(public_key), "-in", pt])
    finally:
        os.unlink(pt)


def unseal(private_key: str, ciphertext: bytes) -> bytes:
    """RSA-OAEP decrypt with a private key."""
    ct = _write_tmp(ciphertext)
    try:
        return _run(["openssl", "pkeyutl", "-decrypt",
                     *_oaep_common(private_key), "-in", ct])
    finally:
        os.unlink(ct)


def _pss() -> list[str]:
    return ["-sigopt", "rsa_padding_mode:pss", "-sigopt", "rsa_pss_saltlen:-1"]


def sign(private_key: str, message: bytes) -> bytes:
    """RSA-PSS(sha256) signature over message bytes."""
    msg = _write_tmp(message)
    sig = msg + ".sig"
    try:
        _run(["openssl", "dgst", "-sha256", "-sign", private_key, *_pss(),
              "-out", sig, msg])
        with open(sig, "rb") as fh:
            return fh.read()
    finally:
        os.unlink(msg)
        if os.path.exists(sig):
            os.unlink(sig)


def verify(public_key: str, message: bytes, signature: bytes) -> bool:
    msg = _write_tmp(message)
    sig = _write_tmp(signature)
    try:
        proc = subprocess.run(
            ["openssl", "dgst", "-sha256", "-verify", public_key, *_pss(),
             "-signature", sig, msg],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        return proc.returncode == 0
    finally:
        os.unlink(msg)
        os.unlink(sig)


def sign_obj(private_key: str, obj) -> str:
    return sign(private_key, dumps(obj)).hex()


def verify_obj(public_key: str, obj, signature_hex: str) -> bool:
    try:
        return verify(public_key, dumps(obj), bytes.fromhex(signature_hex))
    except (ValueError, CryptoError):
        return False
