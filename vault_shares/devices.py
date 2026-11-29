"""收件设备：普通灯箱与校准双路读头。

- LightBox：断电仍可看，只做物理叠片（OR）。没有读头、没有校准数据，
  也无法逐格 XOR 或逆置换；视口不够宽时只能看到被截断的合影。
- DualReader：两路独立读头分别扫两片，先逐格 XOR，再按校准逆置换还原。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Sequence

from .grids import Grid, Share, ShareKind
from .split import apply_inverse, decode_visual, or_stack, xor_combine


class Status(str, Enum):
    DECODED = "decoded"                 # 完整读出，可进入承诺比对
    INCOMPLETE_VIEWPORT = "incomplete"  # 视口/读幅不足，横向像素对不完整
    WRONG_MEDIUM = "wrong_medium"       # 设备与片的版式不匹配
    UNSUPPORTED = "unsupported"         # 该室根本没有这类设备


@dataclass(frozen=True)
class ReadingOutcome:
    status: Status
    detail: str
    grid: Grid | None = None
    visible_width: int | None = None

    @property
    def ok(self) -> bool:
        return self.status is Status.DECODED


@dataclass
class LightBox:
    """普通灯箱：纯光学，断电可用。width 是它能完整照亮的物理宽度。"""

    width: int
    powered: bool = False  # 灯箱断不停机：该字段仅用于演示断电仍可看

    def read(self, first: Share, second: Share) -> ReadingOutcome:
        if first.kind is not ShareKind.VISUAL or second.kind is not ShareKind.VISUAL:
            photo = self.overlay_photo(first, second)
            return ReadingOutcome(
                Status.WRONG_MEDIUM,
                "灯箱只收透明片；原尺寸编码格在灯箱上只有两层合影，无法证明写了哪句",
                grid=photo,
            )
        if first.grid.width != second.grid.width:
            return ReadingOutcome(
                Status.WRONG_MEDIUM,
                "两片物理宽度不一致，无法对齐叠放",
            )
        physical_width = first.grid.width
        visible = min(physical_width, self.width)
        if visible < physical_width:
            # 必须看到完整横向像素对：奇数视口丢掉最后半个对，按已完整的对截断。
            pair_visible = visible - (visible % 2)
            cropped_a = _crop_width(first.grid, pair_visible)
            cropped_b = _crop_width(second.grid, pair_visible)
            partial = decode_visual(cropped_a, cropped_b)
            return ReadingOutcome(
                Status.INCOMPLETE_VIEWPORT,
                f"灯箱宽 {self.width} 格，片宽 {physical_width} 格，横向像素对被截断，"
                f"仅完整照亮 {pair_visible} 格，现场看不到完整说明，按缺件回单",
                grid=partial,
                visible_width=pair_visible,
            )
        decoded = decode_visual(first.grid, second.grid)
        return ReadingOutcome(
            Status.DECODED,
            "两片叠放，按完整横向像素对在灯箱上读出说明",
            grid=decoded,
            visible_width=physical_width,
        )

    def overlay_photo(self, first: Share, second: Share) -> Grid | None:
        """灯箱视角的“合影”：不管版式，只把两层物理叠在一起（OR）。

        数字编码格没有逐格编码通道、灯箱也没有校准逆置换，这张合影只证明
        现场看见两层墨，不能还原任何一句说明。
        """

        if first.grid.width != second.grid.width or first.grid.height != second.grid.height:
            return None
        return or_stack(first.grid, second.grid)


@dataclass
class DualReader:
    """校准双路读头：分别读两片、逐格合成。width 是读头可扫的物理宽度。"""

    width: int
    calibration: dict[str, Sequence[int]] = field(default_factory=dict)

    def read(self, first: Share, second: Share, *, order_id: str) -> ReadingOutcome:
        if first.kind is not ShareKind.DIGITAL or second.kind is not ShareKind.DIGITAL:
            return ReadingOutcome(
                Status.WRONG_MEDIUM,
                "双路读头只收原尺寸编码格；透明片没有逐格编码通道",
            )
        if first.grid.width != second.grid.width:
            return ReadingOutcome(
                Status.WRONG_MEDIUM,
                "两片编码格尺寸不一致",
            )
        if first.grid.width > self.width:
            return ReadingOutcome(
                Status.INCOMPLETE_VIEWPORT,
                f"读头宽 {self.width} 格，片宽 {first.grid.width} 格，读幅不足",
                visible_width=self.width,
            )
        permutation = self.calibration.get(order_id)
        if permutation is None:
            return ReadingOutcome(
                Status.UNSUPPORTED,
                "读头没有这一单的校准置换，无法把编码格还原成说明",
            )
        encoded = xor_combine(first.grid, second.grid)
        restored = apply_inverse(encoded, permutation)
        return ReadingOutcome(
            Status.DECODED,
            "双路分别读取、逐格 XOR 合成，再按校准逆置换还原说明",
            grid=restored,
            visible_width=restored.width,
        )


def _crop_width(grid: Grid, width: int) -> Grid:
    return Grid.from_rows([row[:width] for row in grid.matrix])
