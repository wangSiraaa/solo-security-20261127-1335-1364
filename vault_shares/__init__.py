"""库门目验片：2-of-2 视觉/数字分片与本地寄送验收模拟。

术语对照（题面 -> 本包）
- 库门说明（黑白格密图）   -> Grid，取自 FontStudio 真实 lock 画布或小片测试图
- 目验片 / 透明片 / 编码格 -> Share（visual：每格展成两枚横向小格；digital：原尺寸）
- 保管人 / 席位            -> seat 1 / seat 2，两片分寄、独立目录
- 随件目录 / 寄送目录      -> MailingCatalog（只记版式、寄片号、画布尺寸）
- 合同                      -> Contract（一份；含承诺哈希、版次、所需收件能力、校准置换）
- 灯箱                      -> LightBox（断电可用；叠片 OR 遮光，要求完整横向像素对）
- 双路读头                  -> DualReader（分别读两片、逐格 XOR，再按校准逆置换）
- 正常室                    -> Room 同时具备两种设备
"""

from .grids import Grid, Share, ShareKind
from .split import make_visual_pair, make_digital_pair
from .devices import LightBox, DualReader, ReadingOutcome
from .mailer import (
    Mailer,
    Envelope,
    MailingCatalog,
    Contract,
    IssueLedger,
    open_envelope,
)
from .rooms import Room, RoomCapability, Receipt

__all__ = [
    "Grid",
    "Share",
    "ShareKind",
    "make_visual_pair",
    "make_digital_pair",
    "LightBox",
    "DualReader",
    "ReadingOutcome",
    "Mailer",
    "Envelope",
    "MailingCatalog",
    "Contract",
    "IssueLedger",
    "open_envelope",
    "Room",
    "RoomCapability",
    "Receipt",
]
