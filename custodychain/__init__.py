"""样瓶保全链（chain of custody）本地演练模拟。

回答的问题：同一支探头搬了三回，留样架上的瓶还是原来那只吗？判定只依据
“首次交存实体 + 全程绑定该实体的保全证据”，不依据工人手填、可更换外套上
的瓶号。两条证据路线（随瓶封签 / 保管点逐段签收）任一干净走通即可；封签
损伤或单站出入证断裂则挂起，绝不硬判。

标准库 HMAC-SHA256，无第三方依赖，全部为虚构设备，不作真实安全用途。
"""

from __future__ import annotations

from .crypto import canon, content_fingerprint, fresh_nonce, mac, verify_mac
from .entities import Bottle, KeyDirectory, Probe, ProbeKit, Seal
from .events import (
    GENESIS,
    INTAKE,
    RELABEL,
    SUBDIVIDE,
    TRANSFER,
    CustodyEvent,
    CustodyLedger,
    event_hash,
)
from .stations import Commission, CustodyFacility, IntakeResult, Rack, ReviewRoom
from .verify import (
    LEDGER_ROUTE,
    SEAL_ROUTE,
    ChainVerdict,
    RouteVerdict,
    verify_chain,
)

__all__ = [
    "canon", "mac", "verify_mac", "content_fingerprint", "fresh_nonce",
    "Bottle", "KeyDirectory", "Probe", "ProbeKit", "Seal",
    "CustodyEvent", "CustodyLedger", "event_hash",
    "GENESIS", "TRANSFER", "RELABEL", "SUBDIVIDE", "INTAKE",
    "Rack", "CustodyFacility", "ReviewRoom", "Commission", "IntakeResult",
    "verify_chain", "ChainVerdict", "RouteVerdict", "SEAL_ROUTE", "LEDGER_ROUTE",
]
