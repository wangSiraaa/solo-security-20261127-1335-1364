"""工位时钟报告的是含两端的整数分钟区间，例如 [24, 26] 表示 24、25、26 三分钟。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Interval:
    """不可变的闭区间 [lo, hi]，单位为分钟序号。"""

    lo: int
    hi: int

    def __post_init__(self) -> None:
        if not isinstance(self.lo, int) or not isinstance(self.hi, int):
            raise TypeError("区间端点必须是整数分钟")
        if self.lo > self.hi:
            raise ValueError(f"非法区间：{self.lo} > {self.hi}")

    def minutes(self) -> range:
        """逐分钟枚举，含两端。"""
        return range(self.lo, self.hi + 1)

    def contains(self, other: "Interval") -> bool:
        """self 是否完整覆盖 other（每分钟都在 self 内）。"""
        return self.lo <= other.lo and other.hi <= self.hi

    def uncovered_minutes(self, other: "Interval") -> list[int]:
        """other 中没有被 self 覆盖的分钟，按升序返回。"""
        covered = set(self.minutes())
        return [m for m in other.minutes() if m not in covered]

    def as_pair(self) -> list[int]:
        return [self.lo, self.hi]
