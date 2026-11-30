"""复用与主项目一致的 HMAC-SHA256 原语（本地虚构密钥，无真实硬件）。"""

from probestation.crypto import canon, fresh_nonce, key_fingerprint, mac, verify_mac

__all__ = ["canon", "fresh_nonce", "key_fingerprint", "mac", "verify_mac"]
