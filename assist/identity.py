"""账户身份值对象。

一个账号号只在本发行域有效：(发行域, 账号) 完全相同才是同一账户，
因此一区/08 与二区/08 是两个互不相识的身份。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AccountId:
    """带发行域的账户身份，不可变、可做字典键。"""

    issuer: str
    account: str

    def __str__(self) -> str:
        return f"{self.issuer}/{self.account}"
