"""机构侧发证权威（可信机构）。

对外提供两类凭据，全部经 :mod:`calib.receipts` 密封：

* :meth:`IssuerAuthority.issue_escrow` —— 班前完整凭据方案，托管两位值班员在收件
  窗口内的真实逐分钟资格（原证不覆盖的分钟不进托管，托管期限不得提前）。
* :meth:`IssuerAuthority.issue_reading_receipt` —— 逐单回查方案，不保留长期名册，
  仅就当次读数申请的区间签发短期有效回执；机构可采纳已到达的提前离岗消息。
"""

from __future__ import annotations

from dataclasses import dataclass

from .intervals import Interval
from .models import EarlyDeparture, Licence
from .receipts import Keyring, UnknownIssuer, seal

ESCROW_KIND = "shift-escrow"
READING_KIND = "reading-receipt"


@dataclass(frozen=True)
class IssuerAuthority:
    """机构侧权威：持有本册许可证与（可选的）提前离岗消息。"""

    book: dict[tuple[str, str], Licence]
    keyring: Keyring
    departures: dict[tuple[str, str], EarlyDeparture]

    def _licence(self, issuer: str, licence_id: str) -> Licence | None:
        return self.book.get((issuer, licence_id))

    def effective_interval(
        self, issuer: str, licence_id: str, bind_departure: bool, arrival_cutoff: int | None
    ) -> Interval | None:
        """考虑提前离岗后的资格区间。

        ``arrival_cutoff`` 为当前可采纳消息的最晚到达分钟：只有在该时刻之前（含）
        到达的离岗消息才能被采纳。逐单路别按读数结束时间取值；托管路别在班前签发，
        不绑定离岗消息。
        """
        lic = self._licence(issuer, licence_id)
        if lic is None:
            return None
        result = lic.valid
        if bind_departure:
            dep = self.departures.get((issuer, licence_id))
            if dep is not None and (arrival_cutoff is None or dep.arrival <= arrival_cutoff):
                if dep.new_until_inclusive < result.lo:
                    return None  # 离岗截断到资格开始之前，等于全程无资格
                result = Interval(result.lo, min(result.hi, dep.new_until_inclusive))
        return result

    # ------------------------------------------------------------------
    # 路别一：班前完整凭据（托管凭据信封）
    # ------------------------------------------------------------------
    def issue_escrow(
        self,
        holders: list[tuple[str, str]],
        window: Interval,
        escrow_id: str = "escrow-1",
    ) -> dict:
        """把所购值班员在窗口内的真实逐分钟资格预托管进一个密封信封。

        只托管原证（或班前已知资格）实际覆盖的窗口内分钟；原证不覆盖的分钟不会被
        补出来，因此托管期限既不会延后也不会提前。
        """
        entries = []
        for issuer, licence_id in holders:
            lic = self._licence(issuer, licence_id)
            if lic is None:
                raise UnknownIssuer(f"无法托管，册中无此号码：{issuer}/{licence_id}")
            lo = max(lic.valid.lo, window.lo)
            hi = min(lic.valid.hi, window.hi)
            entries.append(
                {
                    "kind": ESCROW_KIND,
                    "escrow_id": escrow_id,
                    "iss": issuer,
                    "licence_id": licence_id,
                    "person": lic.person,
                    "class": lic.instrument_class,
                    "window": window.as_pair(),
                    # 原证不覆盖的窗口分钟天然缺失；无资格时给空分钟表。
                    "covered_minutes": list(range(lo, hi + 1)) if lo <= hi else [],
                    "original_valid": lic.valid.as_pair(),
                }
            )
        # 托管信封由各机构分别具名：每条记录各自密封，校准室按读数机构分别验封。
        sealed = [seal(entry, entry["iss"], self.keyring) for entry in entries]
        return {"escrow_id": escrow_id, "window": window.as_pair(), "sealed_holders": sealed}

    # ------------------------------------------------------------------
    # 路别二：逐单回查（短期读数回执）
    # ------------------------------------------------------------------
    def issue_reading_receipt(
        self,
        issuer: str,
        licence_id: str,
        reading_id: str,
        requested: Interval,
        now_minute: int,
        receipt_id: str | None = None,
    ) -> dict:
        """就当次读数签发短期有效回执；不留长期名册，回执只绑定这一条读数。"""
        lic = self._licence(issuer, licence_id)
        effective = self.effective_interval(
            issuer, licence_id, bind_departure=True, arrival_cutoff=now_minute
        )
        if lic is None or effective is None:
            raise UnknownIssuer(f"{issuer}/{licence_id} 在第 {now_minute} 分钟无有效资格")
        covered = [m for m in requested.minutes() if m in set(effective.minutes())]
        payload = {
            "kind": READING_KIND,
            "receipt_id": receipt_id or f"rcpt-{reading_id}",
            "iss": issuer,
            "licence_id": licence_id,
            "person": lic.person,
            "class": lic.instrument_class,
            "reading_id": reading_id,
            "requested": requested.as_pair(),
            "covered_minutes": covered,
            "issued_at": now_minute,
        }
        return {"receipt_id": payload["receipt_id"], "token": seal(payload, issuer, self.keyring)}
